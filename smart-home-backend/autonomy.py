"""
Tầng AI Tự trị (Autonomy Layer) cho Smart Home:

Lớp 1 — Phản xạ an toàn khẩn cấp (Safety Reflex, ưu tiên cao nhất):
  - Khí gas MQ2 ở kitchen >= 400 ppm (hoặc có từ khóa "nguy hiểm") -> lập tức bật quạt bếp 100%,
    ghi action_logs (source="autonomy_safety") và phát autonomy_alert (critical) qua WebSocket.
  - Chế độ Vắng nhà (away_mode=True) + cảm biến chuyển động PIR ở living_room / bedroom / balcony ->
    lập tức phát cảnh báo an ninh (autonomy_alert, critical) qua WebSocket.

Lớp 2 — Bộ máy học thói quen sinh hoạt (Routine Learning & Auto-Execution):
  - learn_routines_from_db(): gom nhóm action_logs theo (is_weekend, hour, location, device),
    chọn hành động lặp lại tối thiểu 3 lần và tỷ lệ nhất quán >= 70%, lưu vào learned_routines.
  - Tác vụ nền 60 giây (khi auto_mode=True):
    + Thiết bị rủi ro thấp (light, fan): tự động thực thi (chống lặp trong ngày), ghi source="autonomy_routine",
      phát autonomy_action qua WebSocket.
    + Thiết bị an ninh nhạy cảm (gate / door): TUYỆT ĐỐI KHÔNG tự mở, chỉ phát autonomy_suggestion
      để chủ nhà xác nhận.
"""

import asyncio
from collections import Counter, defaultdict
import contextlib
from datetime import datetime, timedelta
import logging
import os
import random
import threading
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple, Union

import database as db
from time_manager import HCM_TZ, build_hcm_time, get_hcm_time

logger = logging.getLogger("smart-home-backend.autonomy")

GAS_DANGER_THRESHOLD_PPM = 400.0
TEMP_DANGER_THRESHOLD_C = 45.0
SW420_ANALOG_DANGER_THRESHOLD = 700.0
MIN_ROUTINE_SAMPLES = 3
MIN_ROUTINE_CONFIDENCE = 0.70
ROUTINE_TICK_SECONDS = 60.0
SAFETY_COOLDOWN_SECONDS = 60.0
SW420_COOLDOWN_SECONDS = 45.0
CDS_COOLDOWN_SECONDS = 300.0

LOW_RISK_DEVICES = {"light", "fan"}
SENSITIVE_DEVICES = {"door"}
AWAY_MONITORED_LOCATIONS = {"living_room", "bedroom", "balcony"}

LOCATION_LABELS_VI = {
    "gate": "cổng chính",
    "front_door": "cửa trước",
    "yard": "sân",
    "balcony": "ban công",
    "living_room": "phòng khách",
    "bedroom": "phòng ngủ",
    "kitchen": "nhà bếp",
    "bathroom": "phòng tắm",
}

DEVICE_LABELS_VI = {
    "fan": "quạt",
    "light": "đèn",
    "door": "cửa/cổng",
}

# ------------------------------------------------------------------------------
# Trạng thái cấu hình AI Tự trị
# ------------------------------------------------------------------------------
_state_lock = threading.Lock()
_auto_mode: bool = True
_away_mode: bool = False
# (location, sensor, alert_type) -> (monotonic_time, last_numeric_value)
_last_safety_trigger: Dict[Tuple[str, str, str], Tuple[float, Optional[float]]] = {}
# location -> trạng thái tối trước đó của cảm biến CDS (True=tối, False=đủ sáng, None=chưa rõ)
_last_cds_dark_state: Dict[str, Optional[bool]] = {}


def _read_float_env(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _read_int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(float(raw))
    except ValueError:
        return default


def get_sensor_threshold_config() -> Dict[str, Any]:
    """Đọc cấu hình ngưỡng cảm biến CDS và SW-420 từ biến môi trường (.env)."""
    return {
        "cds_dark_threshold": _read_float_env("CDS_DARK_THRESHOLD", 30.0),
        "cds_digital_dark_value": _read_int_env("CDS_DIGITAL_DARK_VALUE", 1),
        "sw420_vibration_threshold": _read_float_env("SW420_VIBRATION_THRESHOLD", 1.0),
        "sw420_analog_threshold": SW420_ANALOG_DANGER_THRESHOLD,
    }


def evaluate_cds_light_state(raw_value: Any) -> Dict[str, Any]:
    """
    Phân tích dữ liệu cảm biến ánh sáng CDS/LDR (hỗ trợ cả tín hiệu số DO và analog AO / %):
    - Tín hiệu chữ rõ ràng: dark/tối/thiếu sáng vs bright/sáng/đủ sáng.
    - Tín hiệu số (DO): 0/1 hoặc HIGH/LOW đối chiếu với CDS_DIGITAL_DARK_VALUE (mặc định 1 = trời tối).
    - Tín hiệu analog (AO) hoặc có đơn vị % / lux: giá trị <= CDS_DARK_THRESHOLD (mặc định 30) là tối/thiếu sáng.
    """
    cfg = get_sensor_threshold_config()
    dark_threshold = float(cfg["cds_dark_threshold"])
    digital_dark_val = int(cfg["cds_digital_dark_value"])

    raw_text = str(raw_value if raw_value is not None else "").strip()
    lower = raw_text.lower()
    numeric_val = db._to_numeric(raw_value)

    has_analog_unit = ("%" in lower) or ("lux" in lower) or ("lx" in lower)
    is_dark = False
    mode = "analog"

    if any(k in lower for k in ("dark", "tối", "toi", "thiếu sáng", "thieu sang", "night")):
        is_dark = True
        mode = "text"
    elif any(k in lower for k in ("bright", "đủ sáng", "du sang", "sáng", "sang", "day")):
        is_dark = False
        mode = "text"
    elif lower in {"high", "hi"}:
        numeric_val = 1.0
        is_dark = (1 == digital_dark_val)
        mode = "digital"
    elif lower in {"low", "lo"}:
        numeric_val = 0.0
        is_dark = (0 == digital_dark_val)
        mode = "digital"
    elif numeric_val is not None:
        if (not has_analog_unit) and numeric_val in (0.0, 1.0) and lower in {"0", "1", "true", "false"}:
            is_dark = (int(numeric_val) == digital_dark_val)
            mode = "digital"
        else:
            is_dark = (numeric_val <= dark_threshold)
            mode = "analog"

    if mode == "digital":
        val_display = f"DO={int(numeric_val)}" if numeric_val is not None else raw_text
        threshold_label = f"DO={digital_dark_val} (Trời tối)"
    elif numeric_val is not None:
        num_str = str(int(numeric_val)) if float(numeric_val).is_integer() else f"{numeric_val:.1f}"
        unit = "lux" if "lux" in lower else ("%" if "%" in lower or numeric_val <= 100 else "")
        val_display = f"{num_str}{unit}" if unit == "%" else f"{num_str} {unit}".strip()
        th_str = str(int(dark_threshold)) if dark_threshold.is_integer() else f"{dark_threshold:.1f}"
        threshold_label = f"<= {th_str} (Thiếu sáng)"
    else:
        val_display = raw_text or "--"
        threshold_label = f"<= {int(dark_threshold)}"

    return {
        "is_dark": is_dark,
        "numeric_value": numeric_val,
        "mode": mode,
        "status_vi": "Trời tối - Thiếu sáng" if is_dark else "Đủ sáng",
        "display_value": val_display,
        "threshold_label": threshold_label,
    }


def evaluate_sw420_state(raw_value: Any) -> Dict[str, Any]:
    """
    Phân tích dữ liệu cảm biến rung cảnh báo động đất SW-420:
    - Hỗ trợ tín hiệu số: 1 / HIGH / VIBRATION / EARTHQUAKE / RUNG / TRUE / DETECTED.
    - Hỗ trợ tín hiệu analog: giá trị >= 700 (hoặc >= SW420_VIBRATION_THRESHOLD nếu cấu hình ngưỡng analog > 1).
    """
    cfg = get_sensor_threshold_config()
    vib_threshold = float(cfg["sw420_vibration_threshold"])

    raw_text = str(raw_value if raw_value is not None else "").strip()
    lower = raw_text.lower()
    numeric_val = db._to_numeric(raw_value)

    is_vibrating = False
    mode = "digital"

    if lower in {"0", "false", "low", "off", "no", "none", "stable", "normal", "calm", "ổn định", "on dinh", "clear"}:
        is_vibrating = False
        numeric_val = 0.0 if numeric_val is None else numeric_val
    elif any(
        k in lower
        for k in ("high", "vibration", "vibrating", "earthquake", "quake", "rung", "động đất", "dong dat", "detected", "danger", "alert", "true", "on")
    ):
        is_vibrating = True
        numeric_val = 1.0 if numeric_val is None else numeric_val
    elif numeric_val is not None:
        if vib_threshold <= 1.0:
            if numeric_val == 1.0:
                is_vibrating = True
                mode = "digital"
            elif numeric_val >= SW420_ANALOG_DANGER_THRESHOLD:
                is_vibrating = True
                mode = "analog"
            else:
                is_vibrating = False
                mode = "analog" if numeric_val > 1.0 else "digital"
        else:
            is_vibrating = numeric_val >= vib_threshold
            mode = "analog"

    if numeric_val is not None:
        num_str = str(int(numeric_val)) if float(numeric_val).is_integer() else f"{numeric_val:.1f}"
        if mode == "digital":
            val_display = f"Rung chấn (DO={num_str})" if is_vibrating else f"Ổn định (DO={num_str})"
            threshold_label = "Tín hiệu số 1/HIGH hoặc analog >= 700"
        else:
            val_display = f"{num_str} (Analog)"
            th_num = int(vib_threshold) if vib_threshold > 1.0 else int(SW420_ANALOG_DANGER_THRESHOLD)
            threshold_label = f">= {th_num} (Analog)"
    else:
        val_display = raw_text or ("Phát hiện rung chấn" if is_vibrating else "Ổn định")
        threshold_label = "Tín hiệu số 1/HIGH hoặc analog >= 700"

    return {
        "is_vibrating": is_vibrating,
        "numeric_value": numeric_val,
        "mode": mode,
        "status_vi": "CẢNH BÁO RUNG CHẤN!" if is_vibrating else "Ổn định",
        "display_value": val_display,
        "threshold_label": threshold_label,
    }


def get_autonomy_modes() -> Dict[str, bool]:
    with _state_lock:
        return {"auto_mode": _auto_mode, "away_mode": _away_mode}


def set_autonomy_modes(
    auto_mode: Optional[bool] = None,
    away_mode: Optional[bool] = None,
) -> Dict[str, bool]:
    global _auto_mode, _away_mode
    with _state_lock:
        if auto_mode is not None:
            _auto_mode = bool(auto_mode)
        if away_mode is not None:
            _away_mode = bool(away_mode)
        return {"auto_mode": _auto_mode, "away_mode": _away_mode}


def get_autonomy_status() -> Dict[str, Any]:
    modes = get_autonomy_modes()
    routines = db.get_learned_routines()
    return {
        "auto_mode": modes["auto_mode"],
        "away_mode": modes["away_mode"],
        "routine_count": len(routines),
        "learned_routines": routines,
    }


# ------------------------------------------------------------------------------
# Lớp 1: Phản xạ an toàn khẩn cấp (Safety Reflex)
# ------------------------------------------------------------------------------
def _is_gas_dangerous(raw_value: Any) -> Tuple[bool, Optional[float]]:
    numeric = db._to_numeric(raw_value)
    text = str(raw_value or "").strip().lower()
    has_danger_word = any(k in text for k in ("nguy hiểm", "nguy hiem", "danger", "leak", "rò rỉ"))
    if numeric is not None and numeric >= GAS_DANGER_THRESHOLD_PPM:
        return True, numeric
    if has_danger_word:
        return True, numeric
    return False, numeric


def _is_pir_triggered(raw_value: Any) -> bool:
    numeric = db._to_numeric(raw_value)
    if numeric is not None:
        return numeric >= 1.0
    text = str(raw_value or "").strip().lower()
    return text in {"true", "on", "yes", "detected", "motion", "có người", "co nguoi"} or (
        "phát hiện" in text or "chuyển động" in text
    )


def _should_debounce_safety(
    location: str,
    sensor: str,
    alert_type: str,
    numeric_val: Optional[float],
    force: bool,
    cooldown_seconds: float = SAFETY_COOLDOWN_SECONDS,
) -> bool:
    """
    Chống spam trong khoảng cooldown_seconds cho cùng cặp (location, sensor, alert_type).
    Bỏ qua cooldown nếu force=True hoặc mức nguy hiểm tăng đột biến.
    """
    key = (location, sensor, alert_type)
    now_m = time.monotonic()

    if force:
        _last_safety_trigger[key] = (now_m, numeric_val)
        return False

    prev = _last_safety_trigger.get(key)
    if prev is not None:
        prev_time, prev_val = prev
        if (now_m - prev_time) < cooldown_seconds:
            # Cho phép báo ngay nếu mức nguy hiểm tăng đột biến
            is_spike = False
            if numeric_val is not None and prev_val is not None:
                if alert_type == "gas_leak" and (numeric_val >= prev_val + 100.0 or numeric_val >= prev_val * 1.2):
                    is_spike = True
                elif alert_type == "high_temp" and (numeric_val >= prev_val + 5.0):
                    is_spike = True
            if not is_spike:
                return True

    _last_safety_trigger[key] = (now_m, numeric_val)
    return False


def _summarize_other_sensors(sensor_snapshot: Optional[Dict[str, Dict[str, Any]]]) -> Tuple[Dict[str, Any], str]:
    """Tổng hợp nhanh các cảm biến khác (gas, nhiệt độ, ánh sáng) cho báo cáo khẩn cấp động đất."""
    if not sensor_snapshot:
        return {}, "Chưa có dữ liệu các cảm biến khác."

    gas_val = sensor_snapshot.get("kitchen", {}).get("gas", 0)
    gas_num = db._to_numeric(gas_val)
    gas_status = "Cảnh báo rò rỉ" if (gas_num is not None and gas_num >= GAS_DANGER_THRESHOLD_PPM) else "An toàn"
    gas_text = f"{_format_num_display(gas_num, gas_val, 'ppm')} ({gas_status})"

    temp_val = sensor_snapshot.get("yard", {}).get("temp", "--")
    temp_num = db._to_numeric(temp_val)
    temp_text = f"{_format_num_display(temp_num, temp_val, '°C')}"

    light_living = sensor_snapshot.get("living_room", {}).get("light")
    light_balcony = sensor_snapshot.get("balcony", {}).get("light")
    chosen_light = light_living if light_living not in (None, "") else light_balcony
    light_eval = evaluate_cds_light_state(chosen_light)
    light_text = f"{light_eval['display_value']} ({light_eval['status_vi']})"

    summary_dict = {
        "kitchen_gas": gas_text,
        "yard_temp": temp_text,
        "light": light_text,
    }
    summary_text = f"Khí gas bếp: {gas_text} | Nhiệt độ sân: {temp_text} | Ánh sáng: {light_text}"
    return summary_dict, summary_text


def _format_num_display(numeric_val: Optional[float], raw_value: Any, unit: str) -> str:
    if numeric_val is None:
        return str(raw_value)
    num_str = str(int(numeric_val)) if float(numeric_val).is_integer() else f"{numeric_val:.1f}"
    return f"{num_str} {unit}".strip() if unit else num_str


async def _emit_emergency_report(
    alert_type: str,
    loc: str,
    canonical_sensor: str,
    raw_value: Any,
    numeric_val: Optional[float],
    threshold_label: str,
    unit: str,
    report_text: str,
    tool_action: Optional[Dict[str, Any]],
    mqtt_published: bool,
    now_info: Dict[str, Any],
    broadcast_ws_fn: Callable[[Dict[str, Any]], Awaitable[None]],
    msg_type: str = "emergency_alert",
    route: str = "autonomy_safety",
    value_display_override: Optional[str] = None,
    extra_metrics: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Lưu thẳng báo cáo khẩn cấp vào chat_messages của phiên mới nhất (KHÔNG ghi đè tiêu đề) và đẩy emergency_report qua WebSocket."""
    loc_title = LOCATION_LABELS_VI.get(loc, loc).capitalize()
    sensor_titles = {
        "gas": "Khí gas",
        "temp": "Nhiệt độ",
        "pir": "Chuyển động",
        "light": "Ánh sáng (CDS)",
        "vibration": "Rung chấn - Động đất (SW-420)",
    }
    sensor_title = sensor_titles.get(canonical_sensor, canonical_sensor)
    value_display = value_display_override or _format_num_display(numeric_val, raw_value, unit)

    metrics: Dict[str, Any] = {
        "alert_type": alert_type,
        "location": loc,
        "location_vi": loc_title,
        "sensor": canonical_sensor,
        "sensor_vi": sensor_title,
        "value": value_display,
        "numeric_value": numeric_val,
        "threshold": threshold_label,
        "unit": unit,
        "timestamp_hcm": now_info["iso_time"],
        "formatted_time": now_info["formatted"],
    }
    if extra_metrics:
        metrics.update(extra_metrics)

    target_session_id = await asyncio.to_thread(db.get_latest_session_id)
    message_id = await asyncio.to_thread(
        db.save_chat_message,
        target_session_id,
        "assistant",
        report_text,
        now_info["iso_time"],
        msg_type,
        tool_action,
        metrics,
        route,
        False,
        None,
        mqtt_published,
        True,
    )

    report_payload = {
        "type": "emergency_report",
        "session_id": target_session_id,
        "message_id": message_id,
        "msg_type": msg_type,
        "message_type": msg_type,
        "route": route,
        "alert_type": alert_type,
        "severity": "critical",
        "location": loc,
        "sensor": canonical_sensor,
        "value": raw_value,
        "content": report_text,
        "message": report_text,
        "metrics": metrics,
        "action": tool_action,
        "mqtt_published": mqtt_published,
        "timestamp_hcm": now_info["iso_time"],
        "server_time_hcm": now_info,
    }
    await broadcast_ws_fn(report_payload)
    return report_payload


async def evaluate_safety_reflex(
    location: str,
    sensor: str,
    raw_value: Any,
    execute_device_fn: Callable[[str, str, str, Union[int, float], str], Awaitable[Dict[str, Any]]],
    broadcast_ws_fn: Callable[[Dict[str, Any]], Awaitable[None]],
    time_info: Optional[Dict[str, Any]] = None,
    force: bool = False,
    sensor_snapshot: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Kiểm tra các nhóm ngưỡng phản xạ an toàn & tự động ngay lập tức:
    1) Khí gas bếp >= 400 ppm (hoặc có chữ 'nguy hiểm' / 'rò rỉ').
    2) Nhiệt độ cao bất thường >= 45 độ C.
    3) An ninh khi Chế độ Vắng nhà bật + PIR phát hiện người ở phòng khách / phòng ngủ / ban công.
    4) Cảm biến rung SW-420 cảnh báo động đất / rung chấn mạnh (Cooldown 45s, severity=critical).
    5) Cảm biến ánh sáng CDS chuyển sang tối / thiếu sáng (Cooldown 300s, tự bật đèn nếu auto_mode=true hoặc cảnh báo nhẹ).
    """
    loc = str(location).strip().lower()
    raw_sen = str(sensor).strip().lower()
    if raw_sen in {"temp", "temperature"}:
        sen = "temp"
    elif raw_sen in {"light", "cds", "ldr"}:
        sen = "light"
    elif raw_sen in {"vibration", "sw420", "sw-420", "earthquake", "quake"}:
        sen = "vibration"
    else:
        sen = raw_sen
    now_info = time_info or get_hcm_time()
    hhmm = now_info["time"][:5]

    # 1. Khí gas rò rỉ tại nhà bếp
    if loc == "kitchen" and sen == "gas":
        is_danger, numeric_val = _is_gas_dangerous(raw_value)
        if is_danger and not _should_debounce_safety(loc, sen, "gas_leak", numeric_val, force=force):
            action_res = await execute_device_fn("kitchen", "fan", "ON", 100, "autonomy_safety")
            mqtt_pub = bool(action_res.get("mqtt_published", False))
            if mqtt_pub:
                report_text = (
                    f"Cảnh báo khẩn cấp! Lúc {hhmm}, tôi phát hiện dấu hiệu rò rỉ khí gas trong nhà bếp. "
                    "Tôi đã tự động bật quạt hút ở mức cao nhất — bạn tuyệt đối không bật lửa hay công tắc điện và hãy kiểm tra van gas ngay nhé!"
                )
            else:
                report_text = (
                    f"Cảnh báo khẩn cấp! Lúc {hhmm}, tôi phát hiện dấu hiệu rò rỉ khí gas trong nhà bếp. "
                    "Tôi đã kích hoạt lệnh bật quạt hút ở mức cao nhất nhưng hiện thiết bị chưa kết nối với hệ thống — bạn tuyệt đối không bật lửa hay công tắc điện và hãy kiểm tra van gas ngay nhé!"
                )
            tool_action = {
                "tool": "control_device",
                "args": {"location": "kitchen", "device": "fan", "state": "ON", "value": 100},
            }
            payload = await _emit_emergency_report(
                alert_type="gas_leak",
                loc="kitchen",
                canonical_sensor="gas",
                raw_value=raw_value,
                numeric_val=numeric_val,
                threshold_label="400 ppm",
                unit="ppm",
                report_text=report_text,
                tool_action=tool_action,
                mqtt_published=mqtt_pub,
                now_info=now_info,
                broadcast_ws_fn=broadcast_ws_fn,
            )
            logger.warning("SAFETY REFLEX: Khí gas bếp nguy hiểm (%s) -> bật quạt bếp 100%%.", raw_value)
            return payload

    # 2. Nhiệt độ cao bất thường / nguy cơ cháy (>= 45°C)
    if sen == "temp":
        numeric_temp = db._to_numeric(raw_value)
        if (
            numeric_temp is not None
            and numeric_temp >= TEMP_DANGER_THRESHOLD_C
            and not _should_debounce_safety(loc, sen, "high_temp", numeric_temp, force=force)
        ):
            loc_lower = LOCATION_LABELS_VI.get(loc, loc)
            temp_num = int(numeric_temp) if float(numeric_temp).is_integer() else round(numeric_temp, 1)
            report_text = (
                f"Cảnh báo khẩn cấp! Lúc {hhmm}, khu vực {loc_lower} đang có nhiệt độ tăng cao bất thường, "
                "tiềm ẩn nguy cơ quá nhiệt hoặc cháy. Bạn hãy kiểm tra ngay để đảm bảo an toàn nhé!"
            )
            payload = await _emit_emergency_report(
                alert_type="high_temp",
                loc=loc,
                canonical_sensor="temp",
                raw_value=raw_value,
                numeric_val=numeric_temp,
                threshold_label="45°C",
                unit="°C",
                report_text=report_text,
                tool_action=None,
                mqtt_published=False,
                now_info=now_info,
                broadcast_ws_fn=broadcast_ws_fn,
            )
            logger.warning("SAFETY REFLEX: Nhiệt độ cao tại %s (%s°C).", loc, temp_num)
            return payload

    # 3. An ninh khi Chế độ Vắng nhà bật + phát hiện chuyển động PIR
    modes = get_autonomy_modes()
    if modes["away_mode"] and sen == "pir" and loc in AWAY_MONITORED_LOCATIONS:
        if _is_pir_triggered(raw_value) and not _should_debounce_safety(loc, sen, "intrusion", 1.0, force=force):
            loc_lower = LOCATION_LABELS_VI.get(loc, loc)
            report_text = (
                f"Cảnh báo an ninh! Lúc {hhmm}, tôi vừa phát hiện có người di chuyển bất thường ở khu vực {loc_lower}. "
                "Bạn kiểm tra camera ngay để đảm bảo an toàn nhé."
            )
            payload = await _emit_emergency_report(
                alert_type="intrusion",
                loc=loc,
                canonical_sensor="pir",
                raw_value="Có chuyển động",
                numeric_val=1.0,
                threshold_label="Chế độ Vắng nhà (0 chuyển động)",
                unit="",
                report_text=report_text,
                tool_action=None,
                mqtt_published=False,
                now_info=now_info,
                broadcast_ws_fn=broadcast_ws_fn,
            )
            logger.warning("SAFETY REFLEX (AWAY MODE): Phát hiện chuyển động tại %s.", loc)
            return payload

    # 4. Cảm biến rung SW-420: Cảnh báo động đất / rung chấn mạnh (Cooldown 45s, severity=critical)
    if sen == "vibration":
        vib_eval = evaluate_sw420_state(raw_value)
        if vib_eval["is_vibrating"] and not _should_debounce_safety(
            loc,
            sen,
            "earthquake",
            vib_eval["numeric_value"],
            force=force,
            cooldown_seconds=SW420_COOLDOWN_SECONDS,
        ):
            other_dict, other_text = _summarize_other_sensors(sensor_snapshot)

            # Ghi nhận sự kiện khẩn cấp vào bảng action_logs trong smart_home.db
            try:
                await asyncio.to_thread(
                    db.log_action,
                    now_info,
                    "emergency_auto",
                    loc,
                    "sw420_alarm",
                    "ALERT",
                    vib_eval["numeric_value"] if vib_eval["numeric_value"] is not None else 1.0,
                    sensor_snapshot,
                )
            except Exception as exc:
                logger.warning("Không thể ghi action_logs sự kiện SW-420: %s", exc)

            # Chỉ nhắc thêm về bếp/gas bằng lời tự nhiên nếu thực sự đang có dấu hiệu bất thường gas
            gas_raw = (sensor_snapshot or {}).get("kitchen", {}).get("gas", 0)
            gas_danger, _ = _is_gas_dangerous(gas_raw)
            gas_extra_note = (
                " Ngoài ra, khu vực nhà bếp hiện cũng có dấu hiệu rò rỉ khí gas, bạn nhớ chú ý khóa van gas nếu an toàn nhé."
                if gas_danger
                else ""
            )

            report_text = (
                f"Cảnh báo khẩn cấp! Lúc {hhmm}, ngôi nhà vừa ghi nhận rung chấn mạnh, có khả năng xảy ra động đất. "
                f"Bạn hãy lập tức tránh xa cửa kính và vật dễ rơi, chú ý an toàn điện rồi tìm nơi trú ẩn ngay nhé!{gas_extra_note}"
            )
            payload = await _emit_emergency_report(
                alert_type="earthquake",
                loc=loc,
                canonical_sensor="vibration",
                raw_value=raw_value,
                numeric_val=vib_eval["numeric_value"],
                threshold_label=vib_eval["threshold_label"],
                unit="",
                report_text=report_text,
                tool_action=None,
                mqtt_published=False,
                now_info=now_info,
                broadcast_ws_fn=broadcast_ws_fn,
                msg_type="emergency_report",
                route="emergency_auto",
                value_display_override=vib_eval["display_value"],
                extra_metrics={
                    "other_sensors": other_dict,
                    "other_sensors_text": other_text,
                },
            )
            logger.warning("SAFETY REFLEX (SW-420): Phát hiện rung chấn tại %s (%s).", loc, raw_value)
            return payload

    # 5. Cảm biến ánh sáng CDS: Chuyển từ đủ sáng (hoặc chưa rõ) sang tối / thiếu sáng (Cooldown 300s)
    if sen == "light":
        cds_eval = evaluate_cds_light_state(raw_value)
        with _state_lock:
            prev_dark = _last_cds_dark_state.get(loc)
            _last_cds_dark_state[loc] = cds_eval["is_dark"]

        is_dark_transition = cds_eval["is_dark"] and (prev_dark is not True or force)
        if is_dark_transition and not _should_debounce_safety(
            loc,
            sen,
            "low_light",
            cds_eval["numeric_value"],
            force=force,
            cooldown_seconds=CDS_COOLDOWN_SECONDS,
        ):
            loc_title = LOCATION_LABELS_VI.get(loc, loc).capitalize()
            loc_lower = LOCATION_LABELS_VI.get(loc, loc)
            target_light_loc = loc if loc in {"living_room", "kitchen", "bedroom", "bathroom", "balcony"} else "living_room"
            target_loc_vi = LOCATION_LABELS_VI.get(target_light_loc, target_light_loc)

            metrics: Dict[str, Any] = {
                "alert_type": "low_light",
                "location": loc,
                "location_vi": loc_title,
                "sensor": "light",
                "sensor_vi": "Ánh sáng (CDS)",
                "value": cds_eval["display_value"],
                "numeric_value": cds_eval["numeric_value"],
                "threshold": cds_eval["threshold_label"],
                "status_vi": cds_eval["status_vi"],
                "timestamp_hcm": now_info["iso_time"],
                "formatted_time": now_info["formatted"],
            }

            target_session_id = await asyncio.to_thread(db.get_latest_session_id)

            if modes["auto_mode"]:
                action_res = await execute_device_fn(target_light_loc, "light", "ON", 100, "autonomy_routine")
                mqtt_pub = bool(action_res.get("mqtt_published", False))
                if mqtt_pub:
                    msg_text = random.choice([
                        f"Trời bắt đầu tối rồi, tôi đã tự bật đèn {target_loc_vi} lên cho sáng nhà nhé.",
                        f"Thấy {target_loc_vi} hơi tối nên tôi đã tự bật đèn lên giúp bạn rồi nhé.",
                    ])
                else:
                    msg_text = (
                        f"Trời bắt đầu tối rồi, tôi muốn tự bật đèn {target_loc_vi} lên cho sáng nhà "
                        "nhưng hiện thiết bị chưa kết nối với hệ thống nên chưa bật được ngay."
                    )
                tool_action = {
                    "tool": "control_device",
                    "args": {"location": target_light_loc, "device": "light", "state": "ON", "value": 100},
                }
                message_id = await asyncio.to_thread(
                    db.save_chat_message,
                    target_session_id,
                    "assistant",
                    msg_text,
                    now_info["iso_time"],
                    "autonomy_action",
                    tool_action,
                    metrics,
                    "autonomy_routine",
                    False,
                    None,
                    mqtt_pub,
                    True,
                )
                event_payload = {
                    "type": "autonomy_action",
                    "session_id": target_session_id,
                    "message_id": message_id,
                    "msg_type": "autonomy_action",
                    "message_type": "autonomy_action",
                    "route": "autonomy_routine",
                    "alert_type": "low_light",
                    "severity": "info",
                    "location": loc,
                    "sensor": "light",
                    "value": raw_value,
                    "content": msg_text,
                    "message": msg_text,
                    "metrics": metrics,
                    "action": tool_action,
                    "mqtt_published": mqtt_pub,
                    "timestamp_hcm": now_info["iso_time"],
                    "server_time_hcm": now_info,
                }
                await broadcast_ws_fn(event_payload)
                logger.info("CDS AUTO LIGHT: %s thiếu sáng (%s) -> bật đèn %s.", loc, raw_value, target_light_loc)
                return event_payload

            # Nếu auto_mode=False: gửi thông báo tự nhiên kèm gợi ý bật đèn
            msg_text = random.choice([
                f"{loc_title} hiện đang hơi tối, bạn có muốn tôi bật đèn lên không?",
                f"Trời ở {loc_lower} bắt đầu tối rồi, bạn có cần tôi bật đèn {target_loc_vi} lên không?",
            ])
            suggested_action = {
                "location": target_light_loc,
                "device": "light",
                "state": "ON",
                "value": 100,
            }
            message_id = await asyncio.to_thread(
                db.save_chat_message,
                target_session_id,
                "assistant",
                msg_text,
                now_info["iso_time"],
                "sensor_alert",
                None,
                metrics,
                "autonomy_sensor",
                False,
                None,
                False,
                True,
            )
            event_payload = {
                "type": "sensor_alert",
                "session_id": target_session_id,
                "message_id": message_id,
                "msg_type": "sensor_alert",
                "message_type": "sensor_alert",
                "route": "autonomy_sensor",
                "alert_type": "low_light",
                "severity": "warning",
                "location": loc,
                "sensor": "light",
                "value": raw_value,
                "content": msg_text,
                "message": msg_text,
                "metrics": metrics,
                "suggested_action": suggested_action,
                "timestamp_hcm": now_info["iso_time"],
                "server_time_hcm": now_info,
            }
            await broadcast_ws_fn(event_payload)
            logger.info("CDS LOW LIGHT ALERT: %s thiếu sáng (%s) (auto_mode=False).", loc, raw_value)
            return event_payload

    return None


# ------------------------------------------------------------------------------
# Lớp 2: Học thói quen sinh hoạt & Tự động thực thi (Routine Learning)
# ------------------------------------------------------------------------------
def learn_routines_from_db() -> List[Dict[str, Any]]:
    """
    Đọc lịch sử action_logs (từ chủ nhà), gom nhóm theo (is_weekend, hour, location, device).
    Giữ lại các hành động có tối thiểu 3 mẫu và độ nhất quán >= 70%, lưu vào learned_routines.
    """
    rows = db.get_human_actions_for_learning()
    groups: Dict[Tuple[bool, int, str, str], Counter] = defaultdict(Counter)

    for row in rows:
        key = (
            bool(row["is_weekend"]),
            int(row["hour"]),
            str(row["location"]).lower(),
            str(row["device"]).lower(),
        )
        state = str(row["state"]).upper()
        val = row["value"]
        # Chuẩn hóa giá trị mặc định nếu null
        if val is None:
            val = 0 if state in {"OFF", "CLOSE"} else 100
        groups[key][(state, val)] += 1

    learned: List[Dict[str, Any]] = []
    for (is_weekend, hour, location, device), counter in groups.items():
        total = sum(counter.values())
        if total < MIN_ROUTINE_SAMPLES:
            continue

        (top_state, top_val), top_count = counter.most_common(1)[0]
        confidence = top_count / total
        if confidence >= MIN_ROUTINE_CONFIDENCE:
            learned.append(
                {
                    "is_weekend": is_weekend,
                    "hour": hour,
                    "location": location,
                    "device": device,
                    "state": top_state,
                    "value": top_val,
                    "confidence": round(confidence, 2),
                    "sample_count": total,
                    "enabled": True,
                }
            )

    saved = db.save_learned_routines(learned)
    logger.info("Học thói quen hoàn tất: rút ra %d quy tắc từ %d bản ghi lịch sử.", len(saved), len(rows))
    return saved


def seed_demo_routines_data() -> int:
    """
    Nạp 7 ngày dữ liệu sinh hoạt mẫu vào action_logs để dễ kiểm thử và trình diễn:
    - Ngày trong tuần (Thứ 2–Thứ 6): 18h bật đèn phòng khách (100%),
      23h tắt đèn phòng khách (0%), 12h bật quạt bếp (60%).
    """
    now_dt = datetime.now(HCM_TZ).replace(minute=0, second=0, microsecond=0)
    records: List[Dict[str, Any]] = []

    default_env = {
        "kitchen": {"temp": 29.0, "gas": 0, "light": 120, "pir": 0},
        "living_room": {"temp": 28.0, "gas": 0, "light": 80, "pir": 1},
        "yard": {"temp": 30.0, "gas": 0, "light": 200, "pir": 0},
    }

    for day_offset in range(1, 8):
        target_day = now_dt - timedelta(days=day_offset)
        dow = target_day.weekday()
        is_weekend = dow >= 5

        if not is_weekend:
            day_schedule = [
                (12, 5, "kitchen", "fan", "ON", 60),
                (18, 10, "living_room", "light", "ON", 100),
                (23, 0, "living_room", "light", "OFF", 0),
            ]
        else:
            day_schedule = [
                (19, 0, "living_room", "light", "ON", 100),
                (23, 30, "living_room", "light", "OFF", 0),
            ]

        for hour, minute, loc, dev, state, val in day_schedule:
            dt = target_day.replace(hour=hour, minute=minute, second=0, microsecond=0)
            t_info = build_hcm_time(dt)
            records.append(
                {
                    "timestamp_hcm": t_info["iso_time"],
                    "date_hcm": t_info["date"],
                    "hour": t_info["hour"],
                    "minute": t_info["minute"],
                    "day_of_week": t_info["day_of_week"],
                    "is_weekend": t_info["is_weekend"],
                    "time_slot": t_info["time_slot"],
                    "source": "manual_web",
                    "location": loc,
                    "device": dev,
                    "state": state,
                    "value": val,
                    "env_snapshot": default_env,
                }
            )

    inserted = db.seed_demo_actions(records)
    logger.info("Đã nạp %d bản ghi sinh hoạt mẫu (7 ngày) vào action_logs.", inserted)
    return inserted


def _format_routine_action_text(location: str, device: str, state: str, value: Any) -> str:
    loc_vi = LOCATION_LABELS_VI.get(location, location)
    dev_vi = DEVICE_LABELS_VI.get(device, device)
    st = state.upper()
    if device == "door":
        verb = "mở" if st in {"OPEN", "ON"} else "đóng"
        return f"{verb} {dev_vi} tại {loc_vi}"
    if st == "OFF" or value == 0:
        return f"tắt {dev_vi} tại {loc_vi}"
    if device == "fan":
        return f"bật {dev_vi} mức {value}% tại {loc_vi}"
    return f"bật {dev_vi} tại {loc_vi}"


async def run_routine_tick(
    execute_device_fn: Callable[[str, str, str, Union[int, float], str], Awaitable[Dict[str, Any]]],
    broadcast_ws_fn: Callable[[Dict[str, Any]], Awaitable[None]],
) -> List[Dict[str, Any]]:
    """
    Đối chiếu giờ TP.HCM hiện tại với bảng learned_routines (chỉ chạy khi auto_mode=True).
    - light / fan: tự động thực thi & phát autonomy_action.
    - gate / door: không tự mở, chỉ phát autonomy_suggestion để chủ nhà duyệt.
    """
    modes = get_autonomy_modes()
    if not modes["auto_mode"]:
        return []

    now_info = get_hcm_time()
    today_date = now_info["date"]
    cur_hour = int(now_info["hour"])
    cur_weekend = bool(now_info["is_weekend"])

    routines = await asyncio.to_thread(db.get_learned_routines, True)
    triggered_events: List[Dict[str, Any]] = []

    for r in routines:
        if bool(r["is_weekend"]) != cur_weekend or int(r["hour"]) != cur_hour:
            continue
        if r.get("last_triggered_date") == today_date:
            continue

        loc = str(r["location"]).lower()
        dev = str(r["device"]).lower()
        state = str(r["state"]).upper()
        val = r["value"] if r["value"] is not None else (0 if state in {"OFF", "CLOSE"} else 100)

        await asyncio.to_thread(db.mark_routine_triggered, int(r["id"]), today_date)

        action_phrase = _format_routine_action_text(loc, dev, state, val)

        # Quy tắc phân quyền an toàn: gate / door tuyệt đối không tự mở
        if loc == "gate" or dev in SENSITIVE_DEVICES:
            msg = (
                f"Thấy đã đến {cur_hour:02d}h quen thuộc như mọi ngày, bạn có muốn tôi "
                f"{action_phrase} giúp bạn không?"
            )
            event = {
                "type": "autonomy_suggestion",
                "routine_id": r["id"],
                "message": msg,
                "suggested_action": {
                    "location": loc,
                    "device": dev,
                    "state": state,
                    "value": val,
                },
                "confidence": r["confidence"],
                "server_time_hcm": now_info,
            }
            await broadcast_ws_fn(event)
            triggered_events.append(event)
            logger.info("ROUTINE SUGGESTION (an ninh): %s", msg)
            continue

        # Thiết bị rủi ro thấp (light, fan): tự động thực thi
        if dev in LOW_RISK_DEVICES:
            exec_res = await execute_device_fn(loc, dev, state, val, "autonomy_routine")
            msg = (
                f"Thấy đến giờ quen thuộc như mọi ngày ({cur_hour:02d}h), "
                f"tôi đã tự {action_phrase} cho bạn rồi nhé."
            )
            tool_action = {
                "tool": "control_device",
                "args": {"location": loc, "device": dev, "state": state, "value": val},
            }
            target_sid = await asyncio.to_thread(db.get_latest_session_id)
            message_id = await asyncio.to_thread(
                db.save_chat_message,
                target_sid,
                "assistant",
                msg,
                now_info["iso_time"],
                "autonomy_action",
                tool_action,
                None,
                "autonomy_routine",
                False,
                None,
                bool(exec_res.get("mqtt_published", False)),
                True,
            )
            event = {
                "type": "autonomy_action",
                "session_id": target_sid,
                "message_id": message_id,
                "msg_type": "autonomy_action",
                "message_type": "autonomy_action",
                "routine_id": r["id"],
                "content": msg,
                "message": msg,
                "action": {
                    "location": loc,
                    "device": dev,
                    "state": state,
                    "value": val,
                    "source": "autonomy_routine",
                    "action_log_id": exec_res.get("action_log_id"),
                    "mqtt_published": exec_res.get("mqtt_published", False),
                },
                "confidence": r["confidence"],
                "server_time_hcm": now_info,
            }
            await broadcast_ws_fn(event)
            triggered_events.append(event)
            logger.info("ROUTINE AUTO-ACTION: %s", msg)

    return triggered_events


async def _autonomy_loop(
    execute_device_fn: Callable[[str, str, str, Union[int, float], str], Awaitable[Dict[str, Any]]],
    broadcast_ws_fn: Callable[[Dict[str, Any]], Awaitable[None]],
    interval: float = ROUTINE_TICK_SECONDS,
) -> None:
    # Chờ vài giây sau khi server khởi động xong mới kiểm tra tick đầu tiên
    await asyncio.sleep(5.0)
    while True:
        try:
            await run_routine_tick(execute_device_fn, broadcast_ws_fn)
        except Exception:
            logger.exception("Lỗi trong vòng lặp AI Tự trị (autonomy_loop)")
        await asyncio.sleep(interval)


def start_autonomy_task(
    execute_device_fn: Callable[[str, str, str, Union[int, float], str], Awaitable[Dict[str, Any]]],
    broadcast_ws_fn: Callable[[Dict[str, Any]], Awaitable[None]],
) -> asyncio.Task:
    return asyncio.create_task(
        _autonomy_loop(execute_device_fn, broadcast_ws_fn),
        name="autonomy-routine-loop",
    )


async def stop_autonomy_task(task: Optional[asyncio.Task]) -> None:
    if task is None:
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
