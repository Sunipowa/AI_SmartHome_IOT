"""
Database Layer (SQLite) cho Smart Home Backend.

- File dữ liệu: smart-home-backend/smart_home.db (WAL mode để đọc/ghi đồng thời).
- Bảng action_logs : nhật ký thao tác thiết bị của chủ nhà (kèm snapshot cảm biến).
- Bảng sensor_logs : nhật ký môi trường từ MQTT (có chống ghi trùng 60 giây).

Mỗi hàm tự mở/đóng kết nối riêng nên an toàn khi gọi từ nhiều luồng
(event loop FastAPI qua asyncio.to_thread và luồng nền của paho-mqtt).
"""

import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
import unicodedata
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from time_manager import HCM_TZ, get_hcm_datetime

logger = logging.getLogger("smart-home-backend.db")

BASE_DIR = Path(__file__).resolve().parent
_ENV_DB_PATH = os.getenv("SMART_HOME_DB_PATH", "").strip()
DB_PATH = Path(_ENV_DB_PATH) if _ENV_DB_PATH else (BASE_DIR / "smart_home.db")

VALID_ACTION_SOURCES = {
    "ai_chat",
    "manual_web",
    "mqtt_sync",
    "autonomy_safety",
    "autonomy_routine",
    "emergency_auto",
    "scene",
    "schedule",
}
SENSOR_DEDUP_WINDOW_SECONDS = 60.0
DEFAULT_QUERY_LIMIT = 50
MAX_QUERY_LIMIT = 500

_write_lock = threading.Lock()
_sensor_dedup_lock = threading.Lock()
# (location, sensor) -> (raw_value_text, monotonic_time_lần_ghi_gần_nhất)
_last_sensor_logged: Dict[Tuple[str, str], Tuple[Optional[str], float]] = {}

_NUMBER_RE = re.compile(r"-?\d+(?:[.,]\d+)?")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS action_logs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp_hcm     TEXT    NOT NULL,
    date_hcm          TEXT    NOT NULL,
    hour              INTEGER NOT NULL,
    minute            INTEGER NOT NULL,
    day_of_week       INTEGER NOT NULL,
    is_weekend        INTEGER NOT NULL,
    time_slot         TEXT    NOT NULL,
    source            TEXT    NOT NULL,
    location          TEXT    NOT NULL,
    device            TEXT    NOT NULL,
    state             TEXT    NOT NULL,
    value             REAL,
    env_snapshot_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_action_logs_location  ON action_logs(location);
CREATE INDEX IF NOT EXISTS idx_action_logs_date_hour ON action_logs(date_hcm, hour);

CREATE TABLE IF NOT EXISTS sensor_logs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp_hcm TEXT    NOT NULL,
    hour          INTEGER NOT NULL,
    day_of_week   INTEGER NOT NULL,
    location      TEXT    NOT NULL,
    sensor        TEXT    NOT NULL,
    raw_value     TEXT,
    numeric_value REAL
);
CREATE INDEX IF NOT EXISTS idx_sensor_logs_location_sensor ON sensor_logs(location, sensor);

CREATE TABLE IF NOT EXISTS learned_routines (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    is_weekend          INTEGER NOT NULL,
    hour                INTEGER NOT NULL,
    location            TEXT    NOT NULL,
    device              TEXT    NOT NULL,
    state               TEXT    NOT NULL,
    value               REAL,
    confidence          REAL    NOT NULL,
    sample_count        INTEGER NOT NULL,
    enabled             INTEGER NOT NULL DEFAULT 1,
    last_triggered_date TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_learned_routines_slot
    ON learned_routines(is_weekend, hour, location, device);

CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id     TEXT PRIMARY KEY,
    title          TEXT NOT NULL,
    created_at_hcm TEXT NOT NULL,
    updated_at_hcm TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_updated ON chat_sessions(updated_at_hcm DESC);

CREATE TABLE IF NOT EXISTS chat_messages (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id     TEXT    NOT NULL,
    role           TEXT    NOT NULL,
    msg_type       TEXT    NOT NULL DEFAULT 'normal',
    content        TEXT    NOT NULL,
    action_json    TEXT,
    metrics_json   TEXT,
    route          TEXT,
    web_searched   INTEGER NOT NULL DEFAULT 0,
    sources_json   TEXT,
    mqtt_published INTEGER NOT NULL DEFAULT 0,
    timestamp_hcm  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_session_id ON chat_messages(session_id, id);

CREATE TABLE IF NOT EXISTS scenes (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    triggers_json  TEXT NOT NULL,
    actions_json   TEXT NOT NULL,
    reply_template TEXT NOT NULL,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduled_tasks (
    id           TEXT PRIMARY KEY,
    description  TEXT NOT NULL,
    actions_json TEXT NOT NULL,
    execute_at   TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending',
    session_id   TEXT NOT NULL DEFAULT 'default',
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scheduled_tasks_status_exec ON scheduled_tasks(status, execute_at);
"""


# ------------------------------------------------------------------------------
# Tiện ích nội bộ
# ------------------------------------------------------------------------------
def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _clamp_limit(limit: Optional[int]) -> int:
    try:
        value = int(limit) if limit is not None else DEFAULT_QUERY_LIMIT
    except (TypeError, ValueError):
        value = DEFAULT_QUERY_LIMIT
    return max(1, min(value, MAX_QUERY_LIMIT))


def _to_numeric(value: Any) -> Optional[float]:
    """Trích xuất giá trị số từ payload cảm biến nếu có thể (bool, số, chuỗi chứa số)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return float(int(value))
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, dict) and "value" in value:
        return _to_numeric(value["value"])
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"true", "on", "yes", "detected"}:
            return 1.0
        if text in {"false", "off", "no", "clear"}:
            return 0.0
        match = _NUMBER_RE.search(text)
        if match:
            try:
                number = float(match.group(0).replace(",", "."))
                return number if math.isfinite(number) else None
            except ValueError:
                return None
    return None


def _to_raw_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _normalize_number(value: Optional[float]) -> Optional[Union[int, float]]:
    if value is None:
        return None
    return int(value) if float(value).is_integer() else value


def _parse_json(text: Optional[str]) -> Any:
    if text is None:
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return text


# ------------------------------------------------------------------------------
# API công khai của Database Layer
# ------------------------------------------------------------------------------
def init_db() -> Dict[str, Any]:
    """Tạo file smart_home.db, bật WAL mode và tạo 2 bảng nếu chưa tồn tại."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _write_lock, closing(_connect()) as conn:
        journal_mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    seeded = seed_default_scenes()
    if seeded:
        logger.info("Đã khởi tạo %d kịch bản mặc định trong bảng scenes.", seeded)
    logger.info("SQLite sẵn sàng tại %s (journal_mode=%s)", DB_PATH, journal_mode)
    return {"path": str(DB_PATH), "journal_mode": journal_mode}


def log_action(
    time_info: Dict[str, Any],
    source: str,
    location: str,
    device: str,
    state: str,
    value: Optional[Union[int, float]],
    env_snapshot: Optional[Dict[str, Any]] = None,
) -> int:
    """Ghi 1 thao tác thiết bị của chủ nhà vào action_logs. Trả về id bản ghi."""
    if source not in VALID_ACTION_SOURCES:
        raise ValueError(f"source '{source}' không hợp lệ. Chỉ chấp nhận: {sorted(VALID_ACTION_SOURCES)}")

    env_json = json.dumps(env_snapshot, ensure_ascii=False) if env_snapshot is not None else None
    numeric_value = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    with _write_lock, closing(_connect()) as conn:
        cursor = conn.execute(
            """
            INSERT INTO action_logs (
                timestamp_hcm, date_hcm, hour, minute, day_of_week, is_weekend, time_slot,
                source, location, device, state, value, env_snapshot_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                time_info["iso_time"],
                time_info["date"],
                int(time_info["hour"]),
                int(time_info["minute"]),
                int(time_info["day_of_week"]),
                1 if time_info.get("is_weekend") else 0,
                time_info["time_slot"],
                source,
                location,
                device,
                str(state).upper(),
                numeric_value,
                env_json,
            ),
        )
        conn.commit()
        return int(cursor.lastrowid)


def log_sensor(
    time_info: Dict[str, Any],
    location: str,
    sensor: str,
    raw_value: Any,
    dedup_window_seconds: float = SENSOR_DEDUP_WINDOW_SECONDS,
) -> Optional[int]:
    """
    Ghi 1 giá trị cảm biến vào sensor_logs.
    Chống spam: bỏ qua (trả về None) nếu cùng cảm biến gửi giá trị y hệt lần ghi trước
    trong vòng `dedup_window_seconds` giây.
    """
    raw_text = _to_raw_text(raw_value)
    numeric_value = _to_numeric(raw_value)
    key = (location, sensor)

    with _sensor_dedup_lock:
        now_mono = time.monotonic()
        last = _last_sensor_logged.get(key)
        if last is not None and last[0] == raw_text and (now_mono - last[1]) < dedup_window_seconds:
            return None

        with _write_lock, closing(_connect()) as conn:
            cursor = conn.execute(
                """
                INSERT INTO sensor_logs (
                    timestamp_hcm, hour, day_of_week, location, sensor, raw_value, numeric_value
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    time_info["iso_time"],
                    int(time_info["hour"]),
                    int(time_info["day_of_week"]),
                    location,
                    sensor,
                    raw_text,
                    numeric_value,
                ),
            )
            conn.commit()
            row_id = int(cursor.lastrowid)

        # Chỉ ghi nhớ mốc chống trùng sau khi INSERT thành công
        _last_sensor_logged[key] = (raw_text, now_mono)
        return row_id


def get_recent_actions(limit: int = DEFAULT_QUERY_LIMIT, location: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lấy lịch sử thao tác mới nhất (id giảm dần), có thể lọc theo location."""
    sql = "SELECT * FROM action_logs"
    params: List[Any] = []
    if location:
        sql += " WHERE location = ?"
        params.append(location)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(_clamp_limit(limit))

    with closing(_connect()) as conn:
        rows = conn.execute(sql, params).fetchall()

    result: List[Dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["is_weekend"] = bool(item["is_weekend"])
        item["value"] = _normalize_number(item["value"])
        item["env_snapshot_json"] = _parse_json(item["env_snapshot_json"])
        result.append(item)
    return result


def get_recent_sensors(limit: int = DEFAULT_QUERY_LIMIT, location: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lấy lịch sử cảm biến mới nhất (id giảm dần), có thể lọc theo location."""
    sql = "SELECT * FROM sensor_logs"
    params: List[Any] = []
    if location:
        sql += " WHERE location = ?"
        params.append(location)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(_clamp_limit(limit))

    with closing(_connect()) as conn:
        rows = conn.execute(sql, params).fetchall()

    result: List[Dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["numeric_value"] = _normalize_number(item["numeric_value"])
        result.append(item)
    return result


def get_db_stats() -> Dict[str, Any]:
    """Thống kê nhanh cho /health (không bao giờ ném lỗi ra ngoài)."""
    try:
        with closing(_connect()) as conn:
            actions = conn.execute("SELECT COUNT(*) FROM action_logs").fetchone()[0]
            sensors = conn.execute("SELECT COUNT(*) FROM sensor_logs").fetchone()[0]
            routines = conn.execute("SELECT COUNT(*) FROM learned_routines").fetchone()[0]
            sessions = conn.execute("SELECT COUNT(*) FROM chat_sessions").fetchone()[0]
            messages = conn.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0]
        return {
            "ok": True,
            "file": DB_PATH.name,
            "action_logs": actions,
            "sensor_logs": sensors,
            "learned_routines": routines,
            "chat_sessions": sessions,
            "chat_messages": messages,
        }
    except Exception as exc:
        return {"ok": False, "file": DB_PATH.name, "error": str(exc)}


# ------------------------------------------------------------------------------
# Hỗ trợ Học thói quen (learned_routines) cho Tầng AI Tự trị
# ------------------------------------------------------------------------------
def get_human_actions_for_learning() -> List[Dict[str, Any]]:
    """Lấy các thao tác chủ động của chủ nhà (ai_chat, manual_web, mqtt_sync) để học thói quen."""
    sql = """
        SELECT is_weekend, hour, location, device, state, value
        FROM action_logs
        WHERE source IN ('ai_chat', 'manual_web', 'mqtt_sync')
        ORDER BY id ASC
    """
    with closing(_connect()) as conn:
        rows = conn.execute(sql).fetchall()

    result: List[Dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["is_weekend"] = bool(item["is_weekend"])
        item["value"] = _normalize_number(item["value"])
        result.append(item)
    return result


def save_learned_routines(routines: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Lưu danh sách thói quen mới học được, giữ lại trạng thái enabled/last_triggered_date cũ nếu có."""
    with _write_lock, closing(_connect()) as conn:
        existing_rows = conn.execute(
            "SELECT is_weekend, hour, location, device, enabled, last_triggered_date FROM learned_routines"
        ).fetchall()
        preserved: Dict[Tuple[int, int, str, str], Tuple[int, Optional[str]]] = {
            (int(r["is_weekend"]), int(r["hour"]), r["location"], r["device"]): (
                int(r["enabled"]),
                r["last_triggered_date"],
            )
            for r in existing_rows
        }

        conn.execute("DELETE FROM learned_routines")
        for r in routines:
            key = (1 if r.get("is_weekend") else 0, int(r["hour"]), r["location"], r["device"])
            prev_enabled, prev_last_date = preserved.get(key, (1 if r.get("enabled", True) else 0, r.get("last_triggered_date")))
            numeric_val = float(r["value"]) if r.get("value") is not None else None
            conn.execute(
                """
                INSERT INTO learned_routines (
                    is_weekend, hour, location, device, state, value,
                    confidence, sample_count, enabled, last_triggered_date
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key[0],
                    key[1],
                    key[2],
                    key[3],
                    str(r["state"]).upper(),
                    numeric_val,
                    float(r["confidence"]),
                    int(r["sample_count"]),
                    prev_enabled,
                    prev_last_date,
                ),
            )
        conn.commit()
    return get_learned_routines()


def get_learned_routines(only_enabled: bool = False) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM learned_routines"
    if only_enabled:
        sql += " WHERE enabled = 1"
    sql += " ORDER BY is_weekend ASC, hour ASC, location ASC, device ASC"

    with closing(_connect()) as conn:
        rows = conn.execute(sql).fetchall()

    result: List[Dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["is_weekend"] = bool(item["is_weekend"])
        item["enabled"] = bool(item["enabled"])
        item["value"] = _normalize_number(item["value"])
        item["confidence"] = round(float(item["confidence"]), 2)
        result.append(item)
    return result


def mark_routine_triggered(routine_id: int, date_hcm: str) -> None:
    with _write_lock, closing(_connect()) as conn:
        conn.execute(
            "UPDATE learned_routines SET last_triggered_date = ? WHERE id = ?",
            (date_hcm, int(routine_id)),
        )
        conn.commit()


def seed_demo_actions(records: List[Dict[str, Any]]) -> int:
    """Chèn hàng loạt bản ghi thao tác mẫu vào action_logs (dùng cho /api/autonomy/seed-demo)."""
    if not records:
        return 0
    with _write_lock, closing(_connect()) as conn:
        for rec in records:
            env_json = (
                json.dumps(rec.get("env_snapshot"), ensure_ascii=False)
                if rec.get("env_snapshot") is not None
                else None
            )
            conn.execute(
                """
                INSERT INTO action_logs (
                    timestamp_hcm, date_hcm, hour, minute, day_of_week, is_weekend, time_slot,
                    source, location, device, state, value, env_snapshot_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["timestamp_hcm"],
                    rec["date_hcm"],
                    int(rec["hour"]),
                    int(rec["minute"]),
                    int(rec["day_of_week"]),
                    1 if rec.get("is_weekend") else 0,
                    rec["time_slot"],
                    rec.get("source", "manual_web"),
                    rec["location"],
                    rec["device"],
                    str(rec["state"]).upper(),
                    float(rec["value"]) if rec.get("value") is not None else None,
                    env_json,
                ),
            )
        conn.commit()
    return len(records)


# ------------------------------------------------------------------------------
# Lưu vĩnh viễn lịch sử & đa phiên chat (chat_sessions & chat_messages)
# ------------------------------------------------------------------------------
def _truncate_title(raw_title: Optional[str], max_len: int = 42) -> str:
    cleaned = re.sub(r"\s+", " ", str(raw_title or "")).strip()
    if not cleaned:
        return "Cuộc trò chuyện mới"
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"


def create_or_update_session(
    session_id: str,
    title_if_new: Optional[str],
    timestamp_hcm: str,
    preserve_title: bool = False,
) -> Dict[str, Any]:
    """
    Tạo phiên chat mới nếu chưa có (lấy tối đa 42 ký tự đầu làm tiêu đề) hoặc cập nhật updated_at_hcm.
    Khi preserve_title=True (dùng cho cảnh báo chủ động), TUYỆT ĐỐI KHÔNG ghi đè tiêu đề của phiên hiện có.
    """
    sid = (session_id or "default").strip() or "default"
    title = _truncate_title(title_if_new)

    with _write_lock, closing(_connect()) as conn:
        row = conn.execute(
            "SELECT session_id, title, created_at_hcm, updated_at_hcm FROM chat_sessions WHERE session_id = ?",
            (sid,),
        ).fetchone()
        if row is None:
            initial_title = "Cuộc trò chuyện mới" if preserve_title and not title_if_new else title
            conn.execute(
                """
                INSERT INTO chat_sessions (session_id, title, created_at_hcm, updated_at_hcm)
                VALUES (?, ?, ?, ?)
                """,
                (sid, initial_title, timestamp_hcm, timestamp_hcm),
            )
            conn.commit()
            return {
                "session_id": sid,
                "title": initial_title,
                "created_at_hcm": timestamp_hcm,
                "updated_at_hcm": timestamp_hcm,
            }

        new_title = row["title"]
        if not preserve_title and row["title"] == "Cuộc trò chuyện mới" and title_if_new and title_if_new.strip():
            new_title = title

        conn.execute(
            "UPDATE chat_sessions SET title = ?, updated_at_hcm = ? WHERE session_id = ?",
            (new_title, timestamp_hcm, sid),
        )
        conn.commit()
        return {
            "session_id": sid,
            "title": new_title,
            "created_at_hcm": row["created_at_hcm"],
            "updated_at_hcm": timestamp_hcm,
        }


def save_chat_message(
    session_id: str,
    role: str,
    content: str,
    timestamp_hcm: str,
    msg_type: str = "normal",
    action: Optional[Dict[str, Any]] = None,
    metrics: Optional[Dict[str, Any]] = None,
    route: Optional[str] = None,
    web_searched: bool = False,
    sources: Optional[List[Dict[str, str]]] = None,
    mqtt_published: bool = False,
    preserve_title: bool = False,
) -> int:
    """Lưu 1 tin nhắn (user/assistant/emergency_report/emergency_alert/autonomy_action/sensor_alert) vào chat_messages."""
    sid = (session_id or "default").strip() or "default"
    title_hint = content if (role == "user" and not preserve_title) else None
    create_or_update_session(sid, title_hint, timestamp_hcm, preserve_title=preserve_title)

    action_json = json.dumps(action, ensure_ascii=False) if action is not None else None
    metrics_json = json.dumps(metrics, ensure_ascii=False) if metrics is not None else None
    sources_json = json.dumps(sources, ensure_ascii=False) if sources else None

    with _write_lock, closing(_connect()) as conn:
        cursor = conn.execute(
            """
            INSERT INTO chat_messages (
                session_id, role, msg_type, content, action_json, metrics_json,
                route, web_searched, sources_json, mqtt_published, timestamp_hcm
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sid,
                role,
                msg_type or "normal",
                content,
                action_json,
                metrics_json,
                route,
                1 if web_searched else 0,
                sources_json,
                1 if mqtt_published else 0,
                timestamp_hcm,
            ),
        )
        conn.commit()
        return int(cursor.lastrowid)


def list_chat_sessions(limit: int = 30) -> List[Dict[str, Any]]:
    """Lấy danh sách các phiên chat sắp xếp theo updated_at_hcm mới nhất lên đầu."""
    lim = max(1, min(int(limit or 30), 200))
    sql = """
        SELECT s.session_id, s.title, s.created_at_hcm, s.updated_at_hcm,
               COUNT(m.id) AS message_count
        FROM chat_sessions s
        LEFT JOIN chat_messages m ON s.session_id = m.session_id
        GROUP BY s.session_id
        ORDER BY s.updated_at_hcm DESC, s.rowid DESC
        LIMIT ?
    """
    with closing(_connect()) as conn:
        rows = conn.execute(sql, (lim,)).fetchall()
    return [dict(r) for r in rows]


def _hydrate_chat_row(row: sqlite3.Row) -> Dict[str, Any]:
    sources = _parse_json(row["sources_json"])
    resolved_type = row["msg_type"] or "normal"
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "role": row["role"],
        "msg_type": resolved_type,
        "message_type": resolved_type,
        "content": row["content"],
        "action": _parse_json(row["action_json"]),
        "metrics": _parse_json(row["metrics_json"]),
        "route": row["route"],
        "web_searched": bool(row["web_searched"]),
        "sources": sources if isinstance(sources, list) else [],
        "mqtt_published": bool(row["mqtt_published"]),
        "timestamp_hcm": row["timestamp_hcm"],
        "timestamp": row["timestamp_hcm"],
    }


def get_session_messages(session_id: str, limit: int = 150) -> List[Dict[str, Any]]:
    """Lấy toàn bộ tin nhắn gần nhất của phiên (theo thứ tự thời gian tăng dần) để vẽ lại Web."""
    sid = (session_id or "default").strip() or "default"
    lim = max(1, min(int(limit or 150), 500))
    sql = """
        SELECT * FROM (
            SELECT * FROM chat_messages
            WHERE session_id = ?
            ORDER BY id DESC
            LIMIT ?
        ) sub
        ORDER BY id ASC
    """
    with closing(_connect()) as conn:
        rows = conn.execute(sql, (sid, lim)).fetchall()
    return [_hydrate_chat_row(r) for r in rows]


def get_recent_context_messages(session_id: str, max_messages: int = 12) -> List[Dict[str, Any]]:
    """Lấy tối đa 12 tin nhắn gần nhất để đưa vào ngữ cảnh AI (tránh tràn num_ctx)."""
    return get_session_messages(session_id=session_id, limit=max(1, min(int(max_messages or 12), 40)))


def delete_chat_session(session_id: str) -> Dict[str, Any]:
    """Xóa phiên chat và toàn bộ tin nhắn của phiên đó khỏi smart_home.db."""
    sid = (session_id or "default").strip() or "default"
    with _write_lock, closing(_connect()) as conn:
        msg_cur = conn.execute("DELETE FROM chat_messages WHERE session_id = ?", (sid,))
        sess_cur = conn.execute("DELETE FROM chat_sessions WHERE session_id = ?", (sid,))
        conn.commit()
    return {
        "session_id": sid,
        "deleted_messages": int(msg_cur.rowcount or 0),
        "deleted_sessions": int(sess_cur.rowcount or 0),
    }


def get_latest_session_id() -> str:
    """Trả về session_id hoạt động gần nhất (mặc định 'default' nếu chưa có phiên nào)."""
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT session_id FROM chat_sessions ORDER BY updated_at_hcm DESC, rowid DESC LIMIT 1"
        ).fetchone()
    return str(row["session_id"]) if row else "default"


# ------------------------------------------------------------------------------
# Kịch bản gộp (scenes) & Hẹn giờ tự nhiên (scheduled_tasks)
# ------------------------------------------------------------------------------
DEFAULT_SCENES: List[Dict[str, Any]] = [
    {
        "id": "sleep_mode",
        "name": "Đi ngủ",
        "triggers": [
            "đi ngủ",
            "tôi đi ngủ đây",
            "đi ngủ thôi",
            "chế độ đi ngủ",
            "chúc ngủ ngon",
            "ngủ thôi",
            "tắt đèn đi ngủ",
        ],
        "actions": [
            {"device": "light", "location": "living_room", "action": "OFF", "value": 0},
            {"device": "light", "location": "kitchen", "action": "OFF", "value": 0},
            {"device": "fan", "location": "kitchen", "action": "OFF", "value": 0},
            {"device": "fan", "location": "bathroom", "action": "OFF", "value": 0},
        ],
        "reply_template": (
            "Chúc bạn ngủ ngon nhé! Tôi đã bật chế độ đi ngủ, tắt các đèn và quạt không cần thiết trong nhà giúp bạn rồi."
        ),
    },
    {
        "id": "away_mode",
        "name": "Ra ngoài",
        "triggers": [
            "ra ngoài",
            "tôi ra ngoài nhé",
            "tôi đi ra ngoài",
            "chế độ ra ngoài",
            "chế độ vắng nhà",
            "đi làm đây",
            "rời khỏi nhà",
        ],
        "actions": [
            {"device": "light", "location": "living_room", "action": "OFF", "value": 0},
            {"device": "light", "location": "kitchen", "action": "OFF", "value": 0},
            {"device": "fan", "location": "kitchen", "action": "OFF", "value": 0},
            {"device": "fan", "location": "bathroom", "action": "OFF", "value": 0},
            {"device": "door", "location": "gate", "action": "CLOSE", "value": 0},
        ],
        "reply_template": (
            "Bạn đi cẩn thận nhé! Tôi đã tắt các đèn quạt trong nhà, đóng cổng và bật chế độ trông nhà giúp bạn rồi."
        ),
    },
    {
        "id": "home_mode",
        "name": "Về nhà",
        "triggers": [
            "về nhà",
            "về nhà rồi",
            "tôi về rồi",
            "chế độ về nhà",
            "về tới nhà rồi",
        ],
        "actions": [
            {"device": "light", "location": "living_room", "action": "ON", "value": 100},
            {"device": "fan", "location": "kitchen", "action": "ON", "value": 40},
        ],
        "reply_template": (
            "Chào mừng bạn về nhà! Tôi đã bật đèn phòng khách và chuẩn bị không gian thoáng mát cho bạn rồi nhé."
        ),
    },
    {
        "id": "relax_mode",
        "name": "Thư giãn",
        "triggers": [
            "thư giãn",
            "chế độ thư giãn",
            "nghỉ ngơi thôi",
            "xem phim thôi",
            "bật chế độ xem phim",
        ],
        "actions": [
            {"device": "light", "location": "living_room", "action": "ON", "value": 35},
            {"device": "light", "location": "kitchen", "action": "OFF", "value": 0},
            {"device": "fan", "location": "kitchen", "action": "ON", "value": 35},
        ],
        "reply_template": (
            "Tôi đã chuyển sang chế độ thư giãn với ánh sáng dịu nhẹ cho bạn rồi nhé, chúc bạn nghỉ ngơi thật thoải mái!"
        ),
    },
]


def _strip_accents_local(text: str) -> str:
    s = str(text or "").replace("đ", "d").replace("Đ", "D")
    return "".join(ch for ch in unicodedata.normalize("NFD", s) if unicodedata.category(ch) != "Mn").lower().strip()


def _hydrate_scene(row: sqlite3.Row) -> Dict[str, Any]:
    triggers = _parse_json(row["triggers_json"])
    actions = _parse_json(row["actions_json"])
    return {
        "id": row["id"],
        "name": row["name"],
        "triggers": triggers if isinstance(triggers, list) else [],
        "actions": actions if isinstance(actions, list) else [],
        "reply_template": row["reply_template"],
        "created_at": row["created_at"],
    }


def _hydrate_task(row: sqlite3.Row) -> Dict[str, Any]:
    actions = _parse_json(row["actions_json"])
    return {
        "id": row["id"],
        "description": row["description"],
        "actions": actions if isinstance(actions, list) else [],
        "execute_at": row["execute_at"],
        "status": row["status"],
        "session_id": row["session_id"],
        "created_at": row["created_at"],
    }


def seed_default_scenes(created_at_iso: Optional[str] = None) -> int:
    """Nạp 4 kịch bản mặc định (sleep_mode, away_mode, home_mode, relax_mode) nếu bảng scenes đang trống."""
    now_iso = created_at_iso or get_hcm_datetime().isoformat()
    with _write_lock, closing(_connect()) as conn:
        count = conn.execute("SELECT COUNT(*) FROM scenes").fetchone()[0]
        if count > 0:
            return 0
        for sc in DEFAULT_SCENES:
            conn.execute(
                """
                INSERT INTO scenes (id, name, triggers_json, actions_json, reply_template, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    sc["id"],
                    sc["name"],
                    json.dumps(sc["triggers"], ensure_ascii=False),
                    json.dumps(sc["actions"], ensure_ascii=False),
                    sc["reply_template"],
                    now_iso,
                ),
            )
        conn.commit()
    return len(DEFAULT_SCENES)


def list_scenes() -> List[Dict[str, Any]]:
    with closing(_connect()) as conn:
        rows = conn.execute("SELECT * FROM scenes ORDER BY rowid ASC").fetchall()
    return [_hydrate_scene(r) for r in rows]


def get_scene(scene_id: str) -> Optional[Dict[str, Any]]:
    sid = str(scene_id or "").strip()
    if not sid:
        return None
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM scenes WHERE id = ?", (sid,)).fetchone()
    return _hydrate_scene(row) if row else None


def upsert_scene(
    scene_id: str,
    name: str,
    triggers: List[str],
    actions: List[Dict[str, Any]],
    reply_template: str,
    created_at: Optional[str] = None,
) -> Dict[str, Any]:
    sid = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(scene_id or "").strip().lower())
    if not sid:
        raise ValueError("Mã kịch bản (id) không được để trống.")
    now_iso = created_at or get_hcm_datetime().isoformat()
    with _write_lock, closing(_connect()) as conn:
        existing = conn.execute("SELECT created_at FROM scenes WHERE id = ?", (sid,)).fetchone()
        ts = existing["created_at"] if existing else now_iso
        conn.execute(
            """
            INSERT INTO scenes (id, name, triggers_json, actions_json, reply_template, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                triggers_json = excluded.triggers_json,
                actions_json = excluded.actions_json,
                reply_template = excluded.reply_template
            """,
            (
                sid,
                str(name or sid).strip(),
                json.dumps(list(triggers or []), ensure_ascii=False),
                json.dumps(list(actions or []), ensure_ascii=False),
                str(reply_template or f"Tôi đã kích hoạt chế độ {name} cho bạn rồi nhé.").strip(),
                ts,
            ),
        )
        conn.commit()
    return get_scene(sid) or {}


def delete_scene(scene_id: str) -> bool:
    sid = str(scene_id or "").strip()
    if not sid:
        return False
    with _write_lock, closing(_connect()) as conn:
        cur = conn.execute("DELETE FROM scenes WHERE id = ?", (sid,))
        conn.commit()
    return int(cur.rowcount or 0) > 0


def create_scheduled_task(
    description: str,
    actions: List[Dict[str, Any]],
    execute_at: str,
    session_id: str = "default",
    created_at: Optional[str] = None,
    task_id: Optional[str] = None,
) -> Dict[str, Any]:
    tid = task_id or f"sch_{uuid.uuid4().hex[:10]}"
    now_iso = created_at or get_hcm_datetime().isoformat()
    sid = (session_id or "default").strip() or "default"
    with _write_lock, closing(_connect()) as conn:
        conn.execute(
            """
            INSERT INTO scheduled_tasks (id, description, actions_json, execute_at, status, session_id, created_at)
            VALUES (?, ?, ?, ?, 'pending', ?, ?)
            """,
            (
                tid,
                str(description or "Tác vụ hẹn giờ").strip(),
                json.dumps(list(actions or []), ensure_ascii=False),
                str(execute_at),
                sid,
                now_iso,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM scheduled_tasks WHERE id = ?", (tid,)).fetchone()
    return _hydrate_task(row)


def list_pending_tasks(session_id: Optional[str] = None) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM scheduled_tasks WHERE status = 'pending'"
    params: List[Any] = []
    if session_id:
        sql += " AND session_id = ?"
        params.append(session_id)
    sql += " ORDER BY execute_at ASC"
    with closing(_connect()) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_hydrate_task(r) for r in rows]


def get_task_by_id(task_id: str) -> Optional[Dict[str, Any]]:
    tid = str(task_id or "").strip()
    if not tid:
        return None
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM scheduled_tasks WHERE id = ?", (tid,)).fetchone()
    return _hydrate_task(row) if row else None


def get_due_tasks(now_hcm: Union[str, datetime]) -> List[Dict[str, Any]]:
    """Lấy toàn bộ lịch pending đã đến hoặc quá giờ thực thi (execute_at <= now_hcm)."""
    now_dt = (
        datetime.fromisoformat(now_hcm).astimezone(HCM_TZ)
        if isinstance(now_hcm, str)
        else now_hcm.astimezone(HCM_TZ)
    )
    pending = list_pending_tasks()
    due: List[Dict[str, Any]] = []
    for task in pending:
        try:
            exec_dt = datetime.fromisoformat(task["execute_at"]).astimezone(HCM_TZ)
            if exec_dt <= now_dt:
                due.append(task)
        except Exception:
            continue
    return due


def update_task_status(task_id: str, status: str) -> bool:
    tid = str(task_id or "").strip()
    st = str(status or "").strip().lower()
    if not tid or st not in {"pending", "executed", "cancelled"}:
        return False
    with _write_lock, closing(_connect()) as conn:
        cur = conn.execute("UPDATE scheduled_tasks SET status = ? WHERE id = ?", (st, tid))
        conn.commit()
    return int(cur.rowcount or 0) > 0


def cancel_task_by_id_or_keyword(identifier: str = "", cancel_all: bool = False) -> List[Dict[str, Any]]:
    """Hủy lịch hẹn theo ID chính xác, theo từ khóa mô tả hoặc hủy toàn bộ lịch đang chờ."""
    pending = list_pending_tasks()
    if not pending:
        return []

    to_cancel: List[Dict[str, Any]] = []
    ident = str(identifier or "").strip()

    if cancel_all:
        to_cancel = list(pending)
    else:
        # 1. Khớp đúng ID
        exact = [t for t in pending if t["id"] == ident]
        if exact:
            to_cancel = exact
        else:
            # 2. Khớp theo từ khóa tiếng Việt không dấu trong description
            kw_plain = _strip_accents_local(ident)
            tokens = [tok for tok in re.findall(r"[0-9a-z]+", kw_plain) if len(tok) >= 2]
            if tokens:
                scored: List[Tuple[int, Dict[str, Any]]] = []
                for t in pending:
                    desc_plain = _strip_accents_local(t["description"])
                    hits = sum(1 for tok in tokens if tok in desc_plain)
                    if hits > 0:
                        scored.append((hits, t))
                scored.sort(key=lambda x: x[0], reverse=True)
                if scored:
                    best_hits = scored[0][0]
                    to_cancel = [t for h, t in scored if h == best_hits]

    if not to_cancel:
        return []

    with _write_lock, closing(_connect()) as conn:
        for t in to_cancel:
            conn.execute("UPDATE scheduled_tasks SET status = 'cancelled' WHERE id = ?", (t["id"],))
        conn.commit()

    cancelled: List[Dict[str, Any]] = []
    for t in to_cancel:
        t_copy = dict(t)
        t_copy["status"] = "cancelled"
        cancelled.append(t_copy)
    return cancelled
