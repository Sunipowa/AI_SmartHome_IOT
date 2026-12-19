"""
Bộ xử lý Kịch bản gộp (Scenes) & Hẹn giờ tự nhiên tiếng Việt (Timers/Schedules).

- Không gọi LLM để tính toán thời gian: dùng Regex chuẩn theo múi giờ TP.HCM (GMT+7).
- Chống sụt áp phần cứng: chèn asyncio.sleep(0.25) giữa từng lệnh khi chạy lô hành động.
- Khóa an toàn tuyệt đối: KHÔNG tự động mở khóa cổng/cửa (gate/door OPEN/ON) trong kịch bản hay lịch hẹn.
- Vòng lặp nền 5 giây kiểm tra scheduled_tasks đến hạn, thực thi, lưu tin nhắn vào chat_messages
  và đẩy sự kiện `schedule_executed` qua WebSocket /ws/sensors.
"""

import asyncio
import contextlib
import difflib
import logging
import random
import re
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple, Union

import autonomy
import database as db
from text_normalizer import HAS_RAPIDFUZZ, normalize_user_input, strip_accents
from time_manager import HCM_TZ, get_hcm_datetime, get_hcm_time

if HAS_RAPIDFUZZ:
    from rapidfuzz import fuzz as _rf_fuzz
else:
    _rf_fuzz = None

logger = logging.getLogger("smart-home-backend.scheduler")

SCHEDULER_TICK_SECONDS = 5.0
RELAY_STAGGER_SECONDS = 0.25

LOCATION_LABELS_VI: Dict[str, str] = {
    "gate": "cổng chính",
    "yard": "sân",
    "balcony": "ban công",
    "living_room": "phòng khách",
    "bedroom": "phòng ngủ",
    "kitchen": "nhà bếp",
    "bathroom": "phòng tắm",
}

DEVICE_LABELS_VI: Dict[str, str] = {
    "fan": "quạt",
    "light": "đèn",
    "door": "cổng chính",
}

# ------------------------------------------------------------------------------
# 1. Bộ phân tích thời gian tiếng Việt (Regex thuần, chuẩn GMT+7)
# ------------------------------------------------------------------------------
_REL_HALF_HOUR_RE = re.compile(
    r"(?:\bsau\s+)?\bnua\s+(?:tieng|gio)\s*(?:nua)?\b",
    re.IGNORECASE,
)
_REL_HOUR_HALF_RE = re.compile(
    r"(?:\bsau\s+)?\b(\d{1,2})\s*(?:tieng|gio)\s+ruoi(?:\s+nua)?\b",
    re.IGNORECASE,
)
_REL_HOUR_MIN_RE = re.compile(
    r"(?:\bsau\s+)?\b(\d{1,2})\s*(?:tieng|gio)\s+(\d{1,2})\s*(?:phut|p)(?:\s+nua)?\b",
    re.IGNORECASE,
)
_REL_SINGLE_UNIT_RE = re.compile(
    r"(?:\bsau\s+\b(\d{1,4})\s*(giay|s|phut|p|tieng|gio)\b|\b(\d{1,4})\s*(giay|s|phut|p|tieng|gio)\s+nua\b)",
    re.IGNORECASE,
)

# Giờ cụ thể: "lúc 22h30", "22:30", "22 giờ 30", "22 giờ rưỡi", "6 giờ sáng", "8 giờ tối", "23 giờ"
_ABS_CLOCK_RE = re.compile(
    r"(?:\b(?:vao\s+)?luc\s+)?\b(\d{1,2})\s*(?:(:|h|gio)\s*(\d{1,2}|ruoi)?)\s*(sang|trua|chieu|toi|dem|khuya)?\b",
    re.IGNORECASE,
)

_CLEANUP_EDGE_RE = re.compile(
    r"^(?:(?:hay|nho|se|thi|la|roi|cho\s+toi|giup\s+toi|hen\s+gio|hen|dat\s+lich|lich\s+hen|vao\s+luc|luc|sau|nua|toi|giup|gium)\s+|[,;:\-\.]\s*)+",
    re.IGNORECASE,
)


def _strip_time_span(original_text: str, plain_start: int, plain_end: int) -> str:
    """Cắt bỏ cụm thời gian khỏi câu gốc (dựa trên vị trí tương ứng của chuỗi không dấu)."""
    # Do strip_accents giữ 1-1 độ dài từng ký tự (kể cả đ->d và dấu thanh tách ra), map chỉ số ký tự gốc
    orig_chars = list(original_text)
    plain_to_orig: List[int] = []
    for idx, ch in enumerate(orig_chars):
        mapped = strip_accents(ch)
        for _ in mapped:
            plain_to_orig.append(idx)

    if not plain_to_orig:
        return original_text.strip()

    s_idx = plain_to_orig[min(max(plain_start, 0), len(plain_to_orig) - 1)]
    e_idx = plain_to_orig[min(max(plain_end - 1, 0), len(plain_to_orig) - 1)] + 1

    before = original_text[:s_idx].strip(" ,;:-")
    after = original_text[e_idx:].strip(" ,;:-")
    combined = f"{before} {after}".strip()
    combined = re.sub(r"\s+", " ", combined).strip()

    # Dọn các từ nối mở đầu thừa như "hẹn giờ", "lúc", "sẽ"
    for _ in range(3):
        plain_comb = strip_accents(combined).lower()
        m = _CLEANUP_EDGE_RE.match(plain_comb)
        if not m or m.end() == 0:
            break
        # Cắt tương ứng theo độ dài đã chuẩn hóa
        rem = combined[m.end() :].strip(" ,;:-")
        if not rem:
            break
        combined = rem

    return combined.strip(" ,;:-")


def _format_day_relative_vi(target_dt: datetime, now_dt: datetime) -> str:
    if target_dt.date() == now_dt.date():
        return f"{target_dt.strftime('%H:%M')} hôm nay"
    if target_dt.date() == (now_dt + timedelta(days=1)).date():
        return f"{target_dt.strftime('%H:%M')} ngày mai"
    return target_dt.strftime("%H:%M ngày %d/%m")


def parse_vietnamese_schedule(
    text: str,
    now_hcm: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    """
    Tách thời gian tiếng Việt (tương đối & giờ cụ thể GMT+7) bằng Regex thuần.
    Trả về dict {execute_at, execute_at_iso, human_time, clock_label, remaining_command} hoặc None.
    """
    original = str(text or "").strip()
    if not original:
        return None

    now_dt = (now_hcm or get_hcm_datetime()).astimezone(HCM_TZ).replace(microsecond=0)
    plain = strip_accents(original).lower()

    # Bỏ qua nếu đây là câu hỏi xem lịch hoặc câu hủy lịch
    if is_list_schedules_intent(original) or parse_cancel_schedule_intent(original) is not None:
        return None

    # 1. Thời gian tương đối: "nửa tiếng nữa" / "nửa giờ nữa"
    m = _REL_HALF_HOUR_RE.search(plain)
    if m:
        target = now_dt + timedelta(minutes=30)
        rem = _strip_time_span(original, m.start(), m.end())
        if rem:
            return {
                "execute_at": target,
                "execute_at_iso": target.isoformat(),
                "human_time": f"nửa tiếng nữa (lúc {target.strftime('%H:%M')})",
                "clock_label": target.strftime("%H:%M"),
                "remaining_command": rem,
            }

    # 2. Thời gian tương đối: "X tiếng rưỡi nữa" / "X giờ rưỡi nữa"
    m = _REL_HOUR_HALF_RE.search(plain)
    if m:
        hours = int(m.group(1))
        if 0 <= hours <= 48:
            target = now_dt + timedelta(hours=hours, minutes=30)
            rem = _strip_time_span(original, m.start(), m.end())
            if rem:
                return {
                    "execute_at": target,
                    "execute_at_iso": target.isoformat(),
                    "human_time": f"{hours} tiếng rưỡi nữa (lúc {target.strftime('%H:%M')})",
                    "clock_label": target.strftime("%H:%M"),
                    "remaining_command": rem,
                }

    # 3. Thời gian tương đối: "X tiếng Y phút nữa"
    m = _REL_HOUR_MIN_RE.search(plain)
    if m:
        hours = int(m.group(1))
        mins = int(m.group(2))
        if 0 <= hours <= 48 and 0 <= mins < 60 and (hours > 0 or mins > 0):
            target = now_dt + timedelta(hours=hours, minutes=mins)
            rem = _strip_time_span(original, m.start(), m.end())
            if rem:
                return {
                    "execute_at": target,
                    "execute_at_iso": target.isoformat(),
                    "human_time": f"{hours} tiếng {mins} phút nữa (lúc {target.strftime('%H:%M')})",
                    "clock_label": target.strftime("%H:%M"),
                    "remaining_command": rem,
                }

    # 4. Thời gian tương đối đơn vị: "X giây nữa", "X phút nữa", "X tiếng/giờ nữa"
    m = _REL_SINGLE_UNIT_RE.search(plain)
    if m:
        num_str = m.group(1) or m.group(3)
        unit_raw = (m.group(2) or m.group(4) or "").lower()
        amount = int(num_str)
        if amount > 0:
            if unit_raw in {"giay", "s"} and amount <= 86400:
                delta = timedelta(seconds=amount)
                unit_vi = "giây"
            elif unit_raw in {"phut", "p"} and amount <= 1440:
                delta = timedelta(minutes=amount)
                unit_vi = "phút"
            elif unit_raw in {"tieng", "gio"} and amount <= 72:
                delta = timedelta(hours=amount)
                unit_vi = "tiếng"
            else:
                delta = None
                unit_vi = ""

            if delta is not None:
                target = now_dt + delta
                rem = _strip_time_span(original, m.start(), m.end())
                if rem:
                    time_hint = target.strftime("%H:%M:%S") if unit_vi == "giây" else target.strftime("%H:%M")
                    return {
                        "execute_at": target,
                        "execute_at_iso": target.isoformat(),
                        "human_time": f"{amount} {unit_vi} nữa (lúc {time_hint})",
                        "clock_label": time_hint,
                        "remaining_command": rem,
                    }

    # 5. Giờ cụ thể trong ngày (GMT+7): "lúc 22h30", "22:30", "22 giờ 30", "6 giờ sáng", "8 giờ tối"
    for m in _ABS_CLOCK_RE.finditer(plain):
        hour = int(m.group(1))
        sep = (m.group(2) or "").lower()
        min_part = (m.group(3) or "").lower()
        period = (m.group(4) or "").lower()

        if sep == ":" and not min_part.isdigit():
            continue
        if hour > 23:
            continue

        if min_part == "ruoi":
            minute = 30
        elif min_part.isdigit():
            minute = int(min_part)
            if minute > 59:
                continue
        else:
            minute = 0

        # Quy đổi sáng / trưa / chiều / tối / đêm / khuya sang hệ 24h
        if period in {"chieu", "toi", "dem"} and 1 <= hour <= 11:
            hour += 12
        elif period == "trua" and 1 <= hour <= 10:
            hour += 12
        elif period in {"sang", "khuya"} and hour == 12:
            hour = 0

        if hour > 23:
            continue

        target = now_dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target <= now_dt:
            target = target + timedelta(days=1)

        rem = _strip_time_span(original, m.start(), m.end())
        if rem:
            return {
                "execute_at": target,
                "execute_at_iso": target.isoformat(),
                "human_time": _format_day_relative_vi(target, now_dt),
                "clock_label": target.strftime("%H:%M"),
                "remaining_command": rem,
            }

    return None


# ------------------------------------------------------------------------------
# 2. Nhận diện xem lịch hẹn & hủy lịch hẹn
# ------------------------------------------------------------------------------
_LIST_SCHEDULES_RE = re.compile(
    r"\b(xem\s+(?:lai\s+)?lich\s+hen|danh\s+sach\s+(?:lich\s+hen|hen\s+gio)|"
    r"dang\s+co\s+(?:lich\s+hen|hen\s+gio)|co\s+(?:lich\s+hen|hen\s+gio)\s+nao|"
    r"cac\s+(?:lich\s+hen|hen\s+gio)|lich\s+hen\s+hien\s+tai)\b",
    re.IGNORECASE,
)

_CANCEL_SCHEDULE_RE = re.compile(
    r"\b(huy|xoa|bo|dung)\s+(?:het\s+|toan\s+bo\s+|tat\s+ca\s+)?(?:cac\s+)?(hen\s+gio|lich\s+hen|lich)\b",
    re.IGNORECASE,
)


def is_list_schedules_intent(text: str) -> bool:
    plain = re.sub(r"\s+", " ", strip_accents(str(text or "")).lower()).strip()
    return bool(_LIST_SCHEDULES_RE.search(plain))


def parse_cancel_schedule_intent(text: str) -> Optional[Dict[str, Any]]:
    plain = re.sub(r"\s+", " ", strip_accents(str(text or "")).lower()).strip()
    m = _CANCEL_SCHEDULE_RE.search(plain)
    if not m:
        return None
    cancel_all = bool(re.search(r"\b(het|toan\s+bo|tat\s+ca)\b", plain))
    after_kw = plain[m.end() :].strip(" ,;:-?!.")
    # Loại từ đệm cuối câu
    after_kw = re.sub(r"\b(di|nhe|nha|giup\s+toi|cho\s+toi|voi)\b", "", after_kw).strip()
    return {
        "cancel_all": cancel_all or (not after_kw),
        "keyword": after_kw,
    }


def format_pending_schedules_reply(tasks: List[Dict[str, Any]], now_hcm: Optional[datetime] = None) -> str:
    if not tasks:
        return "Hiện tại bạn chưa có lịch hẹn nào đang chờ thực hiện cả."
    now_dt = (now_hcm or get_hcm_datetime()).astimezone(HCM_TZ)
    lines = [f"Hiện đang có {len(tasks)} lịch hẹn đang chờ:"]
    for idx, t in enumerate(tasks, start=1):
        try:
            dt = datetime.fromisoformat(t["execute_at"]).astimezone(HCM_TZ)
            time_label = _format_day_relative_vi(dt, now_dt)
        except Exception:
            time_label = t.get("execute_at", "")
        lines.append(f"{idx}. {t['description']} — lúc {time_label}.")
    lines.append("Nếu muốn hủy lịch nào, bạn cứ nhắn tôi nhé.")
    return "\n".join(lines)


# ------------------------------------------------------------------------------
# 3. Đối khớp Kịch bản gộp (Scenes) & phân tích lệnh thiết bị nhanh
# ------------------------------------------------------------------------------
def match_scene(text: str) -> Optional[Dict[str, Any]]:
    """Đối khớp câu nói tự nhiên với danh sách kịch bản `scenes` trong SQLite."""
    plain = re.sub(r"\s+", " ", strip_accents(str(text or "")).lower()).strip()
    if not plain:
        return None

    # Nếu câu có nhắc rõ thiết bị cụ thể (trừ cụm "tắt đèn đi ngủ") thì ưu tiên lệnh thiết bị lẻ
    has_explicit_room_device = bool(
        re.search(r"\b(quat|den|cong|cua)\b", plain)
        and re.search(r"\b(phong khach|phong ngu|phong tam|nha bep|bep|ban cong|san|cong)\b", plain)
        and "che do" not in plain
    )
    if has_explicit_room_device:
        return None

    scenes = db.list_scenes()
    best_scene: Optional[Dict[str, Any]] = None
    best_score = 0.0

    for sc in scenes:
        candidates = [sc.get("name", "")] + list(sc.get("triggers") or [])
        for trig in candidates:
            trig_plain = re.sub(r"\s+", " ", strip_accents(str(trig or "")).lower()).strip()
            if not trig_plain or len(trig_plain) < 4:
                continue

            # Khớp chính xác hoặc chứa cụm trigger nguyên từ
            if trig_plain == plain or re.search(rf"\b{re.escape(trig_plain)}\b", plain):
                score = 100.0 + len(trig_plain) * 0.1
                if score > best_score:
                    best_score = score
                    best_scene = sc
                continue

            # Đối khớp mờ bằng rapidfuzz (fallback difflib)
            if _rf_fuzz is not None:
                ratio = float(_rf_fuzz.ratio(plain, trig_plain))
            else:
                ratio = difflib.SequenceMatcher(None, plain, trig_plain).ratio() * 100.0

            if ratio >= 85.0 and ratio > best_score:
                best_score = ratio
                best_scene = sc

    return best_scene


def _is_unsafe_door_open(action_item: Dict[str, Any]) -> bool:
    dev = str(action_item.get("device", "")).strip().lower()
    st = str(action_item.get("action") or action_item.get("state") or "").strip().upper()
    return dev == "door" and st in {"OPEN", "ON"}


def parse_command_to_actions_fast(command_text: str) -> Optional[Dict[str, Any]]:
    """
    Phân tích nhanh phần lệnh sau cụm thời gian (vd: 'tắt đèn phòng khách', 'bật quạt phòng ngủ',
    'bật chế độ đi ngủ') thành {actions, description, scene_id, blocked_security}.
    """
    norm = normalize_user_input(command_text)
    cleaned = norm["normalized"] or command_text.strip()
    plain = re.sub(r"\s+", " ", strip_accents(cleaned).lower()).strip()
    if not plain:
        return None

    # 1. Kiểm tra nếu là kịch bản gộp (vd: "23 giờ bật chế độ đi ngủ")
    matched_sc = match_scene(cleaned) or match_scene(command_text)
    if matched_sc:
        return {
            "actions": list(matched_sc.get("actions") or []),
            "description": f"Bật chế độ {matched_sc['name'].lower()}",
            "scene_id": matched_sc["id"],
            "blocked_security": False,
        }

    # 2. Phân tích lệnh điều khiển thiết bị đơn (nhanh, không cần chờ LLM)
    # Xác định thiết bị
    device: Optional[str] = None
    if re.search(r"\b(den|light)\b", plain):
        device = "light"
    elif re.search(r"\b(quat|fan)\b", plain):
        device = "fan"
    elif re.search(r"\b(cong|cua|door)\b", plain):
        device = "door"

    if not device:
        return None

    # Xác định trạng thái bật/tắt/mở/đóng
    if device == "door":
        if re.search(r"\b(mo|open)\b", plain):
            return {
                "actions": [],
                "description": "Mở cổng chính",
                "scene_id": None,
                "blocked_security": True,
            }
        state = "CLOSE"
        value = 0
    elif re.search(r"\b(tat|off|dung|ngung)\b", plain):
        state = "OFF"
        value = 0
    elif re.search(r"\b(bat|mo|on|chay|tang)\b", plain):
        state = "ON"
        num_m = re.search(r"\b(\d{1,3})\b", plain)
        value = max(0, min(100, int(num_m.group(1)))) if num_m else 100
    else:
        return None

    # Xác định khu vực
    location: Optional[str] = None
    if re.search(r"\b(phong khach|living_room)\b", plain):
        location = "living_room"
    elif re.search(r"\b(phong ngu|bedroom)\b", plain):
        location = "bedroom"
    elif re.search(r"\b(nha bep|bep|kitchen)\b", plain):
        location = "kitchen"
    elif re.search(r"\b(phong tam|nha tam|nha ve sinh|bathroom)\b", plain):
        location = "bathroom"
    elif re.search(r"\b(ban cong|balcony)\b", plain):
        location = "balcony"
    elif re.search(r"\b(san|yard)\b", plain):
        location = "yard"
    elif re.search(r"\b(cong|cua truoc|gate)\b", plain):
        location = "gate"
    else:
        # Mặc định an toàn theo thiết bị
        location = "gate" if device == "door" else ("kitchen" if device == "fan" else "living_room")

    loc_vi = LOCATION_LABELS_VI.get(location, location)
    dev_vi = DEVICE_LABELS_VI.get(device, device)
    if device == "door":
        desc = f"Đóng {loc_vi}"
    elif state == "OFF":
        desc = f"Tắt {dev_vi} {loc_vi}"
    elif device == "fan" and value != 100:
        desc = f"Bật {dev_vi} {loc_vi} mức {value}%"
    else:
        desc = f"Bật {dev_vi} {loc_vi}"

    return {
        "actions": [{"device": device, "location": location, "action": state, "value": value}],
        "description": desc,
        "scene_id": None,
        "blocked_security": False,
    }


# ------------------------------------------------------------------------------
# 4. Thực thi lô lệnh chống sụt áp (stagger 0.25s) & Vòng lặp nền 5 giây
# ------------------------------------------------------------------------------
async def execute_actions_batch(
    actions: List[Dict[str, Any]],
    execute_device_fn: Callable[[str, str, str, Union[int, float], str], Awaitable[Dict[str, Any]]],
    source: str = "scene",
    scene_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Chạy tuần tự từng lệnh trong mảng actions, cách nhau 0.25 giây để chống sụt áp relay/động cơ.
    Mỗi lệnh đều ghi log vào action_logs và phát đồng bộ WebSocket.
    Tuyệt đối chặn mọi lệnh tự mở khóa cổng/cửa (door OPEN/ON).
    """
    results: List[Dict[str, Any]] = []
    any_published = False
    skipped_unsafe = 0

    for idx, item in enumerate(actions or []):
        if _is_unsafe_door_open(item):
            skipped_unsafe += 1
            logger.warning("Bỏ qua lệnh mở cửa/cổng tự động trong %s vì quy tắc an toàn.", source)
            continue

        loc = str(item.get("location", "")).strip().lower()
        dev = str(item.get("device", "")).strip().lower()
        st = str(item.get("action") or item.get("state") or "OFF").strip().upper()
        val = item.get("value", 0 if st in {"OFF", "CLOSE"} else 100)

        try:
            res = await execute_device_fn(loc, dev, st, val, source)
            if res.get("mqtt_published"):
                any_published = True
            results.append(
                {
                    "location": loc,
                    "device": dev,
                    "state": st,
                    "value": val,
                    "mqtt_published": bool(res.get("mqtt_published", False)),
                    "action_log_id": res.get("action_log_id"),
                }
            )
        except Exception as exc:
            logger.warning("Lỗi khi thực thi lệnh lô (%s/%s/%s): %s", loc, dev, st, exc)

        if idx < len(actions) - 1:
            await asyncio.sleep(RELAY_STAGGER_SECONDS)

    # Đồng bộ trạng thái Chế độ Vắng nhà khi chạy kịch bản away_mode / home_mode
    if scene_id == "away_mode":
        autonomy.set_autonomy_modes(away_mode=True)
    elif scene_id == "home_mode":
        autonomy.set_autonomy_modes(away_mode=False)

    return {
        "executed_count": len(results),
        "skipped_unsafe": skipped_unsafe,
        "any_mqtt_published": any_published,
        "results": results,
    }


async def run_scheduler_tick(
    execute_device_fn: Callable[[str, str, str, Union[int, float], str], Awaitable[Dict[str, Any]]],
    broadcast_ws_fn: Callable[[Dict[str, Any]], Awaitable[None]],
) -> List[Dict[str, Any]]:
    """Quét một nhịp các lịch hẹn đến hạn, thực thi, lưu chat_messages và đẩy WebSocket."""
    now_dt = get_hcm_datetime()
    due_tasks = await asyncio.to_thread(db.get_due_tasks, now_dt)
    if not due_tasks:
        return []

    executed_events: List[Dict[str, Any]] = []
    for task in due_tasks:
        tid = task["id"]
        # Đánh dấu executed trước khi sleep giữa các relay để tránh tick tiếp theo chạy lặp
        await asyncio.to_thread(db.update_task_status, tid, "executed")

        batch_res = await execute_actions_batch(
            actions=task.get("actions") or [],
            execute_device_fn=execute_device_fn,
            source="schedule",
        )

        desc = str(task.get("description") or "thực hiện yêu cầu hẹn giờ").strip()
        desc_lower = desc[0].lower() + desc[1:] if desc else desc
        now_info = get_hcm_time()

        if batch_res["any_mqtt_published"]:
            msg_text = random.choice([
                f"Đến giờ rồi, tôi vừa {desc_lower} cho bạn xong nhé.",
                f"Đã tới giờ hẹn, tôi đã {desc_lower} giúp bạn rồi đó.",
            ])
        else:
            msg_text = (
                f"Đến giờ hẹn rồi, tôi đã ghi nhận lệnh {desc_lower} cho bạn "
                "(hiện thiết bị chưa kết nối với hệ thống nên chưa bật tắt ngay được)."
            )

        target_sid = task.get("session_id") or await asyncio.to_thread(db.get_latest_session_id)
        message_id = await asyncio.to_thread(
            db.save_chat_message,
            target_sid,
            "assistant",
            msg_text,
            now_info["iso_time"],
            "schedule_executed",
            None,
            None,
            "schedule",
            False,
            None,
            bool(batch_res["any_mqtt_published"]),
            True,
        )

        remaining_pending = await asyncio.to_thread(db.list_pending_tasks)
        event_payload = {
            "type": "schedule_executed",
            "task_id": tid,
            "session_id": target_sid,
            "message_id": message_id,
            "msg_type": "schedule_executed",
            "message_type": "schedule_executed",
            "route": "schedule",
            "description": desc,
            "content": msg_text,
            "message": msg_text,
            "executed_count": batch_res["executed_count"],
            "mqtt_published": bool(batch_res["any_mqtt_published"]),
            "pending_count": len(remaining_pending),
            "timestamp_hcm": now_info["iso_time"],
            "server_time_hcm": now_info,
        }
        await broadcast_ws_fn(event_payload)
        executed_events.append(event_payload)
        logger.info("SCHEDULE EXECUTED [%s]: %s (%d hành động).", tid, desc, batch_res["executed_count"])

    return executed_events


async def run_scheduler_loop(
    execute_device_fn: Callable[[str, str, str, Union[int, float], str], Awaitable[Dict[str, Any]]],
    broadcast_ws_fn: Callable[[Dict[str, Any]], Awaitable[None]],
    interval_seconds: float = SCHEDULER_TICK_SECONDS,
) -> None:
    """Vòng lặp nền cứ 5 giây quét lịch hẹn đến hạn trong SQLite."""
    while True:
        try:
            await run_scheduler_tick(execute_device_fn, broadcast_ws_fn)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Lỗi trong vòng lặp lịch hẹn (scheduler_loop)")
        await asyncio.sleep(interval_seconds)


def start_scheduler_task(
    execute_device_fn: Callable[[str, str, str, Union[int, float], str], Awaitable[Dict[str, Any]]],
    broadcast_ws_fn: Callable[[Dict[str, Any]], Awaitable[None]],
) -> asyncio.Task:
    return asyncio.create_task(
        run_scheduler_loop(execute_device_fn, broadcast_ws_fn),
        name="smart-home-scheduler",
    )


async def stop_scheduler_task(task: Optional[asyncio.Task]) -> None:
    if task is None:
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
