import asyncio
import difflib
import json
import logging
import os
import random
import re
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union

import paho.mqtt.client as mqtt
import requests
from dotenv import load_dotenv
from fastapi import Body, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import autonomy
import database as db
import scheduler_scenes as ss
from cloud_llm import get_cloud_health_status, parse_bool_env
from router import LOCAL_FALLBACK_MODEL, route_chat_request
from text_normalizer import normalize_user_input
from time_manager import (
    format_time_context_vi,
    get_hcm_time,
    start_clock_task,
    stop_clock_task,
)
from tts_engine import (
    DEFAULT_RATE,
    DEFAULT_VOICE,
    is_valid_mp3_bytes,
    open_speech_stream,
    synthesize_speech_mp3,
    synthesize_speech_mp3_with_meta,
)

# ------------------------------------------------------------------------------
# Cấu hình logging & đọc biến môi trường từ .env
# ------------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("smart-home-backend")

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR / "frontend-web"
FRONTEND_DIR.mkdir(parents=True, exist_ok=True)

load_dotenv(dotenv_path=BASE_DIR / ".env", override=False)

OLLAMA_ENABLED = parse_bool_env("OLLAMA_ENABLED", True)
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "smart-butler")
MQTT_ENABLED = parse_bool_env("MQTT_ENABLED", True)
MQTT_BROKER = os.getenv("MQTT_BROKER", "localhost")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USERNAME = os.getenv("MQTT_USERNAME", "").strip()
MQTT_PASSWORD = os.getenv("MQTT_PASSWORD", "").strip()

# Cửa sổ ngữ cảnh AI: tối đa 12 tin nhắn gần nhất đọc từ SQLite
MAX_CONTEXT_MESSAGES = 12
MAX_HISTORY_MESSAGES = 150

# ------------------------------------------------------------------------------
# Danh sách khu vực, thiết bị, cảm biến hợp lệ & nhãn tiếng Việt
# ------------------------------------------------------------------------------
VALID_LOCATIONS: Set[str] = {
    "gate",
    "yard",
    "balcony",
    "living_room",
    "bedroom",
    "kitchen",
    "bathroom",
}
VALID_DEVICES: Set[str] = {"fan", "light", "door"}
VALID_SENSORS: Set[str] = {"temp", "gas", "light", "pir", "vibration"}

LOCATION_LABELS: Dict[str, str] = {
    "gate": "cổng chính",
    "front_door": "cửa trước",
    "yard": "sân",
    "balcony": "ban công",
    "living_room": "phòng khách",
    "bedroom": "phòng ngủ",
    "kitchen": "nhà bếp",
    "bathroom": "phòng tắm",
}

DEVICE_LABELS: Dict[str, str] = {
    "fan": "quạt",
    "light": "đèn",
    "door": "cửa/cổng",
}

SENSOR_LABELS: Dict[str, str] = {
    "temp": "nhiệt độ",
    "gas": "khí gas",
    "light": "ánh sáng (CDS)",
    "pir": "chuyển động",
    "vibration": "rung chấn - động đất (SW-420)",
}

SENSOR_ALIASES: Dict[str, str] = {
    "temp": "temp",
    "temperature": "temp",
    "gas": "gas",
    "mq2": "gas",
    "light": "light",
    "cds": "light",
    "ldr": "light",
    "pir": "pir",
    "motion": "pir",
    "vibration": "vibration",
    "sw420": "vibration",
    "sw-420": "vibration",
    "earthquake": "vibration",
    "quake": "vibration",
}


def _normalize_sensor_name(raw_sensor: Any) -> str:
    cleaned = re.sub(r"\s+", "", str(raw_sensor or "").strip().lower())
    return SENSOR_ALIASES.get(cleaned, cleaned)

# ------------------------------------------------------------------------------
# Bộ nhớ hội thoại vĩnh viễn theo session_id trên SQLite (smart_home.db)
# ------------------------------------------------------------------------------
def _normalize_session_id(session_id: Optional[str]) -> str:
    cleaned = (session_id or "default").strip()
    return cleaned if cleaned else "default"


def get_ollama_history_messages(session_id: str) -> List[Dict[str, str]]:
    entries = db.get_recent_context_messages(session_id, max_messages=MAX_CONTEXT_MESSAGES)
    msgs: List[Dict[str, str]] = []
    for entry in entries:
        content = entry["content"]
        if entry["role"] == "assistant" and entry.get("action"):
            content = json.dumps(entry["action"], ensure_ascii=False)
        msgs.append({"role": entry["role"], "content": content})
    return msgs


def get_natural_history_messages(session_id: str) -> List[Dict[str, str]]:
    """Lịch sử hội thoại văn bản tự nhiên (tối đa 12 tin gần nhất) truyền cho Cloud LLM / Local Fallback."""
    entries = db.get_recent_context_messages(session_id, max_messages=MAX_CONTEXT_MESSAGES)
    return [{"role": entry["role"], "content": entry["content"]} for entry in entries]


def get_raw_session_entries(session_id: str) -> List[Dict[str, Any]]:
    return db.get_recent_context_messages(session_id, max_messages=MAX_CONTEXT_MESSAGES)


def append_chat_turn(
    session_id: str,
    user_message: str,
    assistant_reply: str,
    assistant_llm_content: str,
    action: Optional[Dict[str, Any]] = None,
    mqtt_published: bool = False,
    route: str = "local_iot",
    web_searched: bool = False,
    sources: Optional[List[Dict[str, str]]] = None,
) -> None:
    now_iso = get_hcm_time()["iso_time"]
    db.save_chat_message(
        session_id=session_id,
        role="user",
        content=user_message,
        timestamp_hcm=now_iso,
        msg_type="normal",
    )
    db.save_chat_message(
        session_id=session_id,
        role="assistant",
        content=assistant_reply,
        timestamp_hcm=now_iso,
        msg_type="normal",
        action=action,
        metrics=None,
        route=route,
        web_searched=bool(web_searched),
        sources=list(sources or []),
        mqtt_published=bool(mqtt_published),
    )


def get_public_chat_history(session_id: str) -> List[Dict[str, Any]]:
    return db.get_session_messages(session_id, limit=MAX_HISTORY_MESSAGES)


def clear_chat_session(session_id: str) -> int:
    res = db.delete_chat_session(session_id)
    return int(res.get("deleted_messages", 0))


# ------------------------------------------------------------------------------
# Bộ nhớ tạm sensor_cache, device_state_cache & trình quản lý WebSocket đa client
# ------------------------------------------------------------------------------
DEFAULT_SENSOR_VALUES: Dict[str, Any] = {
    "temp": 28.0,      # °C
    "gas": 0,          # 0 = an toàn / chưa phát hiện rò rỉ (ppm)
    "light": 0,        # cảm biến ánh sáng CDS (analog % / lux hoặc DO 0/1)
    "pir": 0,          # 0 = không có chuyển động, 1 = phát hiện chuyển động
    "vibration": 0,    # cảm biến rung SW-420 (0 = ổn định, 1/HIGH hoặc analog >= 700 = rung chấn)
}

sensor_cache: Dict[str, Dict[str, Any]] = {
    loc: dict(DEFAULT_SENSOR_VALUES) for loc in sorted(VALID_LOCATIONS)
}
sensor_cache_lock = threading.Lock()

# Metadata thời gian thực riêng cho 2 thẻ cảm biến mới (CDS Light & SW-420 Vibration)
sensor_meta_cache: Dict[str, Dict[str, Any]] = {
    "cds_light": {
        "has_data": False,
        "location": None,
        "location_vi": None,
        "value": None,
        "display_value": "--",
        "is_dark": None,
        "status_vi": "Chưa có dữ liệu",
        "updated_at_hcm": None,
        "updated_time": None,
    },
    "sw420_vibration": {
        "has_data": False,
        "location": None,
        "location_vi": None,
        "value": 0,
        "display_value": "Ổn định",
        "is_vibrating": False,
        "status_vi": "Ổn định",
        "updated_at_hcm": None,
        "updated_time": None,
    },
}


def _update_sensor_meta(location: str, sensor: str, raw_value: Any, time_info: Dict[str, Any]) -> None:
    loc_vi = LOCATION_LABELS.get(location, location).capitalize()
    with sensor_cache_lock:
        if sensor == "light":
            ev = autonomy.evaluate_cds_light_state(raw_value)
            sensor_meta_cache["cds_light"] = {
                "has_data": True,
                "location": location,
                "location_vi": loc_vi,
                "value": raw_value,
                "numeric_value": ev["numeric_value"],
                "display_value": ev["display_value"],
                "is_dark": ev["is_dark"],
                "status_vi": ev["status_vi"],
                "threshold": ev["threshold_label"],
                "updated_at_hcm": time_info["iso_time"],
                "updated_time": time_info["time"],
            }
        elif sensor == "vibration":
            ev = autonomy.evaluate_sw420_state(raw_value)
            sensor_meta_cache["sw420_vibration"] = {
                "has_data": True,
                "location": location,
                "location_vi": loc_vi,
                "value": raw_value,
                "numeric_value": ev["numeric_value"],
                "display_value": ev["display_value"],
                "is_vibrating": ev["is_vibrating"],
                "status_vi": ev["status_vi"],
                "threshold": ev["threshold_label"],
                "updated_at_hcm": time_info["iso_time"],
                "updated_time": time_info["time"],
            }


def get_sensor_meta_snapshot() -> Dict[str, Any]:
    with sensor_cache_lock:
        return {
            "cds_light": dict(sensor_meta_cache["cds_light"]),
            "sw420_vibration": dict(sensor_meta_cache["sw420_vibration"]),
            "thresholds": autonomy.get_sensor_threshold_config(),
        }

device_state_cache: Dict[str, Dict[str, Dict[str, Any]]] = {
    "gate": {"door": {"state": "CLOSE", "value": 0}},
    "living_room": {"light": {"state": "OFF", "value": 0}},
    "kitchen": {
        "fan": {"state": "OFF", "value": 0},
        "light": {"state": "OFF", "value": 0},
    },
    "bathroom": {"fan": {"state": "OFF", "value": 0}},
}
device_state_lock = threading.Lock()


def get_sensor_snapshot() -> Dict[str, Dict[str, Any]]:
    with sensor_cache_lock:
        return {loc: dict(values) for loc, values in sensor_cache.items()}


def get_device_snapshot() -> Dict[str, Dict[str, Dict[str, Any]]]:
    with device_state_lock:
        return {
            loc: {dev: dict(st) for dev, st in devs.items()}
            for loc, devs in device_state_cache.items()
        }


def update_device_cache(location: str, device: str, state: str, value: Union[int, float]) -> None:
    with device_state_lock:
        device_state_cache.setdefault(location, {})[device] = {
            "state": state,
            "value": value,
        }


class SensorWebSocketManager:
    """Quản lý nhiều client WebSocket cùng lúc (Web HTML, Zalo Mini App, v.v.)."""

    def __init__(self) -> None:
        self.active_connections: Set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        async with self._lock:
            self.active_connections.add(websocket)
            count = len(self.active_connections)
        logger.info("WebSocket client đã kết nối (/ws/sensors). Tổng client: %d", count)
        await websocket.send_json(
            {
                "type": "sensor_snapshot",
                "data": get_sensor_snapshot(),
                "sensor_meta": get_sensor_meta_snapshot(),
                "devices": get_device_snapshot(),
                "server_time_hcm": get_hcm_time(),
            }
        )

    async def disconnect(self, websocket: WebSocket) -> None:
        async with self._lock:
            self.active_connections.discard(websocket)
            count = len(self.active_connections)
        logger.info("WebSocket client đã ngắt kết nối (/ws/sensors). Còn lại: %d", count)

    async def broadcast(self, payload: Dict[str, Any]) -> None:
        async with self._lock:
            clients = list(self.active_connections)
        if not clients:
            return

        # Đính kèm thời gian thực TP.HCM vào mọi gói tin broadcast (sensor_update, device_update)
        payload = {**payload, "server_time_hcm": get_hcm_time()}

        disconnected = []
        for ws in clients:
            try:
                await ws.send_json(payload)
            except Exception:
                disconnected.append(ws)

        if disconnected:
            async with self._lock:
                for ws in disconnected:
                    self.active_connections.discard(ws)

    async def broadcast_sensors(self, updated_topic: Optional[str] = None) -> None:
        await self.broadcast(
            {
                "type": "sensor_update",
                "topic": updated_topic,
                "data": get_sensor_snapshot(),
                "sensor_meta": get_sensor_meta_snapshot(),
                "devices": get_device_snapshot(),
            }
        )

    async def broadcast_device_update(
        self,
        topic: str,
        location: str,
        device: str,
        state: str,
        value: Union[int, float],
        mqtt_published: bool,
        source: str = "api",
    ) -> None:
        await self.broadcast(
            {
                "type": "device_update",
                "source": source,
                "topic": topic,
                "action": {
                    "location": location,
                    "device": device,
                    "state": state,
                    "value": value,
                },
                "mqtt_published": mqtt_published,
                "devices": get_device_snapshot(),
                "data": get_sensor_snapshot(),
            }
        )


ws_manager = SensorWebSocketManager()
main_event_loop: Optional[asyncio.AbstractEventLoop] = None

# ------------------------------------------------------------------------------
# MQTT Client chạy nền (paho-mqtt loop_start)
# ------------------------------------------------------------------------------
mqtt_client: Optional[mqtt.Client] = None
mqtt_connected: bool = False
mqtt_mock_mode: bool = not MQTT_ENABLED


def _create_mqtt_client() -> mqtt.Client:
    if hasattr(mqtt, "CallbackAPIVersion"):
        return mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id="smart-home-fastapi-backend",
        )
    return mqtt.Client(client_id="smart-home-fastapi-backend")


def _on_mqtt_connect(client: mqtt.Client, userdata: Any, flags: Any, reason_code: Any, properties: Any = None) -> None:
    global mqtt_connected, mqtt_mock_mode
    is_ok = (reason_code == 0) if isinstance(reason_code, int) else (not reason_code.is_failure)
    if is_ok:
        mqtt_connected = True
        mqtt_mock_mode = False
        logger.info("Đã kết nối MQTT Broker (%s:%s).", MQTT_BROKER, MQTT_PORT)
        client.subscribe("home/+/+/status")
        logger.info("Đã subscribe topic: home/+/+/status")
    else:
        mqtt_connected = False
        logger.warning("Kết nối MQTT thất bại với mã: %s", reason_code)


def _on_mqtt_disconnect(client: mqtt.Client, userdata: Any, disconnect_flags: Any, reason_code: Any = None, properties: Any = None) -> None:
    global mqtt_connected
    mqtt_connected = False
    logger.warning("Đã ngắt kết nối khỏi MQTT Broker (%s:%s).", MQTT_BROKER, MQTT_PORT)


def _parse_sensor_payload(raw_text: str) -> Any:
    text = raw_text.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and "value" in parsed:
            return parsed["value"]
        return parsed
    except json.JSONDecodeError:
        try:
            return int(text)
        except ValueError:
            try:
                return float(text)
            except ValueError:
                return text


def _on_mqtt_message(client: mqtt.Client, userdata: Any, msg: mqtt.MQTTMessage) -> None:
    topic = msg.topic
    parts = topic.split("/")
    if len(parts) != 4 or parts[0] != "home" or parts[3] != "status":
        return

    location = parts[1].strip().lower()
    raw_sensor = parts[2].strip().lower()
    sensor = _normalize_sensor_name(raw_sensor)
    if location not in VALID_LOCATIONS or sensor not in VALID_SENSORS:
        logger.debug("Bỏ qua topic cảm biến không nằm trong danh sách hỗ trợ: %s", topic)
        return

    raw_payload = msg.payload.decode("utf-8", errors="replace")
    value = _parse_sensor_payload(raw_payload)

    with sensor_cache_lock:
        sensor_cache[location][sensor] = value

    now_info = get_hcm_time()
    _update_sensor_meta(location, sensor, value, now_info)
    logger.info("Cập nhật cảm biến %s/%s = %s", location, sensor, value)

    # Ghi nhật ký môi trường vào SQLite (tự bỏ qua nếu trùng giá trị trong 60 giây)
    try:
        db.log_sensor(now_info, location, sensor, value)
    except Exception as exc:
        logger.warning("Không thể ghi sensor_logs (%s/%s): %s", location, sensor, exc)

    if main_event_loop is not None and main_event_loop.is_running():
        snapshot_now = get_sensor_snapshot()
        asyncio.run_coroutine_threadsafe(
            ws_manager.broadcast_sensors(updated_topic=topic),
            main_event_loop,
        )
        asyncio.run_coroutine_threadsafe(
            autonomy.evaluate_safety_reflex(
                location=location,
                sensor=sensor,
                raw_value=value,
                execute_device_fn=execute_autonomy_device,
                broadcast_ws_fn=ws_manager.broadcast,
                time_info=now_info,
                force=False,
                sensor_snapshot=snapshot_now,
            ),
            main_event_loop,
        )


def start_mqtt() -> None:
    global mqtt_client, mqtt_connected, mqtt_mock_mode
    if not MQTT_ENABLED:
        mqtt_client = None
        mqtt_connected = False
        mqtt_mock_mode = True
        logger.info(
            "MQTT_ENABLED=false -> bật chế độ giả lập nhẹ [MQTT-MOCK] (không kết nối tới Broker)."
        )
        return

    mqtt_client = _create_mqtt_client()
    mqtt_client.on_connect = _on_mqtt_connect
    mqtt_client.on_disconnect = _on_mqtt_disconnect
    mqtt_client.on_message = _on_mqtt_message

    if MQTT_USERNAME:
        mqtt_client.username_pw_set(MQTT_USERNAME, MQTT_PASSWORD or None)

    try:
        mqtt_client.connect(MQTT_BROKER, MQTT_PORT, keepalive=60)
        mqtt_client.loop_start()
        mqtt_mock_mode = False
    except Exception as exc:
        mqtt_connected = False
        mqtt_mock_mode = True
        logger.warning(
            "Không thể kết nối MQTT Broker tại %s:%s (%s). "
            "Chuyển sang chế độ giả lập [MQTT-MOCK]; Server FastAPI vẫn tiếp tục chạy bình thường.",
            MQTT_BROKER,
            MQTT_PORT,
            exc,
        )


def stop_mqtt() -> None:
    global mqtt_connected
    if mqtt_client is not None:
        try:
            mqtt_client.loop_stop()
            mqtt_client.disconnect()
        except Exception as exc:
            logger.debug("Lỗi nhỏ khi đóng MQTT client: %s", exc)
    mqtt_connected = False


# ------------------------------------------------------------------------------
# Hàm kiểm tra an toàn (validation) và publish MQTT
# ------------------------------------------------------------------------------
def validate_and_publish_device(
    location: str,
    device: str,
    state: str,
    value: Union[int, float],
) -> Tuple[str, Dict[str, Any], bool]:
    loc = str(location).strip().lower()
    dev = str(device).strip().lower()
    st = str(state).strip().upper()

    if loc not in VALID_LOCATIONS:
        raise ValueError(
            f"Khu vực '{location}' không hợp lệ. Chỉ chấp nhận: {', '.join(sorted(VALID_LOCATIONS))}."
        )
    if dev not in VALID_DEVICES:
        raise ValueError(
            f"Thiết bị '{device}' không hợp lệ. Chỉ chấp nhận: {', '.join(sorted(VALID_DEVICES))}."
        )
    if not st:
        raise ValueError("Trạng thái thiết bị (state) không được để trống.")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Giá trị điều khiển (value) phải là số trong khoảng 0 đến 100.")
    if value < 0 or value > 100:
        raise ValueError(f"Giá trị điều khiển ({value}) vượt giới hạn an toàn 0–100.")

    numeric_value: Union[int, float] = int(value) if float(value).is_integer() else float(value)
    topic = f"home/{loc}/{dev}/set"
    payload = {"state": st, "value": numeric_value}

    update_device_cache(loc, dev, st, numeric_value)

    if (not MQTT_ENABLED) or mqtt_mock_mode:
        payload_json = json.dumps(payload, ensure_ascii=False)
        logger.info("[MQTT-MOCK] %s -> %s", topic, payload_json)
        return topic, payload, True

    if mqtt_client is None or not mqtt_connected:
        logger.warning(
            "Bỏ qua publish MQTT tới %s với payload %s vì chưa kết nối MQTT Broker.",
            topic,
            payload,
        )
        return topic, payload, False

    try:
        info = mqtt_client.publish(topic, json.dumps(payload, ensure_ascii=False), qos=1)
        published = info.rc == mqtt.MQTT_ERR_SUCCESS
        if published:
            logger.info("Đã publish MQTT [%s]: %s", topic, payload)
        else:
            logger.warning("Publish MQTT thất bại (rc=%s) cho topic %s", info.rc, topic)
        return topic, payload, published
    except Exception as exc:
        logger.warning("Lỗi khi publish MQTT tới %s: %s", topic, exc)
        return topic, payload, False


# ------------------------------------------------------------------------------
# Ghi nhật ký thao tác thiết bị vào SQLite (action_logs) & helper cho AI Tự trị
# ------------------------------------------------------------------------------
async def record_device_action(
    source: str,
    location: str,
    device: str,
    state: str,
    value: Union[int, float],
) -> Optional[int]:
    """Ghi log kèm giờ chuẩn TP.HCM và snapshot sensor_cache; lỗi DB không làm hỏng lệnh điều khiển."""
    time_info = get_hcm_time()
    env_snapshot = get_sensor_snapshot()
    try:
        return await asyncio.to_thread(
            db.log_action, time_info, source, location, device, state, value, env_snapshot
        )
    except Exception as exc:
        logger.warning("Không thể ghi action_logs (%s/%s/%s): %s", source, location, device, exc)
        return None


async def execute_autonomy_device(
    location: str,
    device: str,
    state: str,
    value: Union[int, float],
    source: str,
) -> Dict[str, Any]:
    """Thực thi lệnh điều khiển từ tầng AI Tự trị, ghi SQLite và phát đồng bộ WebSocket."""
    topic, payload, published = validate_and_publish_device(
        location=location,
        device=device,
        state=state,
        value=value,
    )
    loc = str(location).strip().lower()
    dev = str(device).strip().lower()
    action_log_id = await record_device_action(
        source, loc, dev, payload["state"], payload["value"]
    )
    await ws_manager.broadcast_device_update(
        topic=topic,
        location=loc,
        device=dev,
        state=payload["state"],
        value=payload["value"],
        mqtt_published=published,
        source=source,
    )
    return {
        "topic": topic,
        "payload": payload,
        "mqtt_published": published,
        "action_log_id": action_log_id,
    }


# ------------------------------------------------------------------------------
# Tiện ích phân tích JSON bằng Regex & thực thi/sửa lỗi nhẹ lệnh tool
# ------------------------------------------------------------------------------
DEFAULT_FALLBACK_REPLY = (
    "Tôi chưa rõ ý bạn lắm. Bạn có thể nói rõ hơn khu vực (như phòng khách, nhà bếp, phòng ngủ, cổng chính) "
    "và việc bạn muốn tôi hỗ trợ (bật/tắt đèn, quạt, mở cổng hay kiểm tra an toàn trong nhà) nhé!"
)


def extract_tool_json(raw_text: str) -> Optional[Dict[str, Any]]:
    """
    Trích xuất đối tượng JSON tool hợp lệ đầu tiên bằng Regex + raw_decode,
    tự loại bỏ markdown code fence hoặc chữ giải thích thừa xung quanh.
    """
    text = (raw_text or "").strip()
    if not text:
        return None

    # Loại bỏ markdown fence (```json ... ```) nhưng giữ phần nội dung bên trong
    cleaned = re.sub(r"```(?:json)?", "", text, flags=re.IGNORECASE).replace("```", "").strip()
    decoder = json.JSONDecoder()

    for search_text in (cleaned, text):
        for match in re.finditer(r"\{", search_text):
            try:
                obj, _ = decoder.raw_decode(search_text[match.start() :])
                if (
                    isinstance(obj, dict)
                    and obj.get("tool") in {"control_device", "get_sensor"}
                    and isinstance(obj.get("args"), dict)
                ):
                    return obj
            except json.JSONDecodeError:
                continue
    return None


def _fuzzy_match_valid(raw_value: Any, valid_set: Set[str], cutoff: float = 0.7) -> str:
    """Dùng difflib.get_close_matches sửa nhẹ tên location/device/sensor bị AI xuất lệch chính tả."""
    candidate = re.sub(r"[\s\-]+", "_", str(raw_value or "").strip().lower())
    if candidate in valid_set:
        return candidate
    if not candidate:
        return ""
    matches = difflib.get_close_matches(candidate, sorted(valid_set), n=1, cutoff=cutoff)
    if matches:
        logger.info("Tự sửa tham số AI '%s' -> '%s'", candidate, matches[0])
        return matches[0]
    return candidate


def _coerce_numeric_value(raw_val: Any, state: str) -> Union[int, float]:
    """Chuyển đổi giá trị từ AI (int/float/chuỗi) sang số an toàn."""
    if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
        return raw_val
    if isinstance(raw_val, str):
        num_match = re.search(r"-?\d+(?:\.\d+)?", raw_val)
        if num_match:
            val = float(num_match.group(0))
            return int(val) if val.is_integer() else val
    return 0 if str(state).upper() in {"OFF", "CLOSE"} else 100


async def execute_tool(
    action: Dict[str, Any],
    session_id: str,
    original_message: str,
    normalized_message: str,
    route: str = "local_iot",
) -> Dict[str, Any]:
    """Validate (kèm tự sửa nhẹ bằng difflib) và thực thi tool control_device / get_sensor."""
    tool_name = action.get("tool")
    args = action.get("args") or {}

    if tool_name == "control_device":
        loc = _fuzzy_match_valid(args.get("location", ""), VALID_LOCATIONS)
        dev = _fuzzy_match_valid(args.get("device", ""), VALID_DEVICES)
        state = str(args.get("state", "ON") or "ON").strip().upper()
        value = _coerce_numeric_value(args.get("value"), state)

        try:
            topic, payload, published = validate_and_publish_device(
                location=loc,
                device=dev,
                state=state,
                value=value,
            )
        except ValueError:
            err_reply = random.choice([
                "Tôi chưa xác định rõ thiết bị hoặc khu vực bạn muốn điều chỉnh. Bạn nói lại giúp tôi rõ phòng nào và thiết bị nào nhé!",
                "Hình như yêu cầu vừa rồi hơi thiếu thông tin khu vực hoặc thiết bị. Bạn nhắn lại cụ thể giúp tôi để tôi xử lý ngay nhé.",
            ])
            append_chat_turn(
                session_id=session_id,
                user_message=original_message,
                assistant_reply=err_reply,
                assistant_llm_content=err_reply,
                action=action,
                mqtt_published=False,
                route=route,
            )
            return {
                "reply": err_reply,
                "action": action,
                "mqtt_published": False,
                "session_id": session_id,
                "normalized_message": normalized_message,
            }

        normalized_action = {
            "tool": "control_device",
            "args": {
                "location": loc,
                "device": dev,
                "state": payload["state"],
                "value": payload["value"],
            },
        }

        action_log_id = await record_device_action(
            "ai_chat", loc, dev, payload["state"], payload["value"]
        )

        await ws_manager.broadcast_device_update(
            topic=topic,
            location=loc,
            device=dev,
            state=payload["state"],
            value=payload["value"],
            mqtt_published=published,
            source="ai_chat",
        )

        reply = format_control_reply(
            location=loc,
            device=dev,
            state=payload["state"],
            value=payload["value"],
            mqtt_published=published,
        )

        append_chat_turn(
            session_id=session_id,
            user_message=original_message,
            assistant_reply=reply,
            assistant_llm_content=json.dumps(normalized_action, ensure_ascii=False),
            action=normalized_action,
            mqtt_published=published,
            route=route,
        )
        return {
            "reply": reply,
            "action": normalized_action,
            "mqtt_published": published,
            "session_id": session_id,
            "action_log_id": action_log_id,
            "normalized_message": normalized_message,
        }

    if tool_name == "get_sensor":
        loc = _fuzzy_match_valid(args.get("location", ""), VALID_LOCATIONS)
        raw_sensor_arg = _normalize_sensor_name(args.get("sensor", ""))
        sensor = _fuzzy_match_valid(raw_sensor_arg, VALID_SENSORS)

        if loc not in VALID_LOCATIONS or sensor not in VALID_SENSORS:
            err_reply = (
                "Tôi chưa rõ bạn muốn kiểm tra khu vực hay tình trạng nào trong nhà. "
                "Bạn cứ nói cụ thể giúp tôi (ví dụ: nhà bếp có rò gas không, ngoài sân bao nhiêu độ hay nhà có ai không) nhé!"
            )
            append_chat_turn(
                session_id=session_id,
                user_message=original_message,
                assistant_reply=err_reply,
                assistant_llm_content=err_reply,
                action=action,
                mqtt_published=False,
                route=route,
            )
            return {
                "reply": err_reply,
                "action": action,
                "mqtt_published": False,
                "session_id": session_id,
                "normalized_message": normalized_message,
            }

        snapshot = get_sensor_snapshot()
        sensor_value = snapshot[loc][sensor]
        reply = format_sensor_reply(loc, sensor, sensor_value)
        normalized_action = {
            "tool": "get_sensor",
            "args": {"location": loc, "sensor": sensor},
        }
        append_chat_turn(
            session_id=session_id,
            user_message=original_message,
            assistant_reply=reply,
            assistant_llm_content=json.dumps(normalized_action, ensure_ascii=False),
            action=normalized_action,
            mqtt_published=False,
            route=route,
        )
        return {
            "reply": reply,
            "action": normalized_action,
            "mqtt_published": False,
            "session_id": session_id,
            "normalized_message": normalized_message,
        }

    return {
        "reply": DEFAULT_FALLBACK_REPLY,
        "action": None,
        "mqtt_published": False,
        "session_id": session_id,
        "normalized_message": normalized_message,
    }


def format_control_reply(
    location: str,
    device: str,
    state: str,
    value: Union[int, float],
    mqtt_published: bool,
) -> str:
    loc_vi = LOCATION_LABELS.get(location, location)
    dev_vi = DEVICE_LABELS.get(device, device)
    st = state.upper()

    if device == "door":
        action_vi = "mở" if st in {"OPEN", "ON"} else "đóng"
        action_desc = f"{action_vi} {loc_vi}"
    elif st == "OFF" or value == 0:
        action_desc = f"tắt {dev_vi} {loc_vi}"
    elif device == "fan":
        action_desc = f"bật {dev_vi} {loc_vi} mức {value}%"
    else:
        action_desc = f"bật {dev_vi} {loc_vi}" if value == 100 else f"bật {dev_vi} {loc_vi} mức {value}%"

    if mqtt_published:
        return random.choice([
            f"Tôi đã {action_desc} cho bạn rồi nhé.",
            f"Xong rồi, tôi đã {action_desc} giúp bạn.",
            f"Đã {action_desc} lên rồi đó bạn." if st in {"ON", "OPEN"} else f"Đã {action_desc} rồi đó bạn.",
        ])
    return random.choice([
        f"Tôi đã ghi nhận yêu cầu {action_desc}, nhưng hiện thiết bị chưa kết nối với hệ thống nên chưa thể bật tắt ngay được.",
        f"Tôi hiểu bạn muốn {action_desc}, tiếc là hệ thống thiết bị hiện chưa kết nối nên chưa thực hiện ngay được nhé.",
    ])


def format_sensor_reply(location: str, sensor: str, value: Any) -> str:
    loc_vi = LOCATION_LABELS.get(location, location)

    if sensor == "temp":
        return random.choice([
            f"Nhiệt độ ở {loc_vi} hiện khoảng {value}°C đó bạn.",
            f"Ngoài {loc_vi} lúc này khoảng {value}°C nhé bạn.",
        ])
    if sensor == "gas":
        is_danger, _ = autonomy._is_gas_dangerous(value)
        if not is_danger:
            return random.choice([
                f"Khu vực {loc_vi} hiện hoàn toàn an toàn, không có dấu hiệu rò rỉ khí gas đâu bạn.",
                f"Tôi vừa kiểm tra {loc_vi} rồi, hiện không phát hiện rò rỉ khí gas nào cả.",
            ])
        return (
            f"Cảnh báo! Khu vực {loc_vi} đang có dấu hiệu rò rỉ khí gas, "
            "bạn tuyệt đối không bật lửa hay công tắc điện và hãy kiểm tra van gas ngay nhé!"
        )
    if sensor == "pir":
        has_motion = bool(value) and str(value).lower() not in {"0", "false", "none", "no"}
        if has_motion:
            return random.choice([
                f"Tôi vừa phát hiện có người đang di chuyển ở khu vực {loc_vi} đó bạn.",
                f"Ở khu vực {loc_vi} hiện đang có người chuyển động nhé bạn.",
            ])
        return random.choice([
            f"Khu vực {loc_vi} hiện yên tĩnh, không có ai di chuyển đâu bạn.",
            f"Tôi kiểm tra rồi, ở {loc_vi} hiện không có chuyển động nào cả.",
        ])
    if sensor == "light":
        cds_eval = autonomy.evaluate_cds_light_state(value)
        if cds_eval["is_dark"]:
            return random.choice([
                f"Khu vực {loc_vi} hiện đang hơi tối rồi, bạn có muốn tôi bật đèn lên không?",
                f"Ánh sáng ở {loc_vi} lúc này khá yếu, bạn có cần tôi bật đèn giúp không?",
            ])
        return random.choice([
            f"Ánh sáng ở {loc_vi} hiện vẫn đủ sáng, chưa cần bật đèn đâu bạn.",
            f"Khu vực {loc_vi} đang sáng sủa bình thường nhé bạn.",
        ])
    if sensor == "vibration":
        vib_eval = autonomy.evaluate_sw420_state(value)
        if vib_eval["is_vibrating"]:
            return (
                "Cảnh báo! Ngôi nhà đang ghi nhận rung chấn bất thường, "
                "bạn hãy chú ý tránh xa cửa kính, vật dễ rơi và đảm bảo an toàn ngay nhé!"
            )
        return random.choice([
            "Ngôi nhà hiện hoàn toàn ổn định, không có rung chấn nào đâu bạn.",
            "Tôi vừa kiểm tra rồi, ngôi nhà đang rất yên ổn, không ghi nhận rung chấn nào cả.",
        ])

    return f"Mọi thứ ở {loc_vi} hiện vẫn đang hoạt động bình thường nhé bạn."


# ------------------------------------------------------------------------------
# Khởi tạo FastAPI với lifespan, CORS toàn diện & StaticFiles (/app)
# ------------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    global main_event_loop
    main_event_loop = asyncio.get_running_loop()

    db_info = db.init_db()
    logger.info("SQLite: %s (journal_mode=%s)", db_info["path"], db_info["journal_mode"])

    clock_task = start_clock_task()
    logger.info("Đồng hồ TP.HCM (UTC+07:00) đang chạy: %s", get_hcm_time()["formatted"])

    autonomy_task = autonomy.start_autonomy_task(execute_autonomy_device, ws_manager.broadcast)
    logger.info("Tầng AI Tự trị (Safety Reflex + Routine Loop 60s) đã sẵn sàng.")

    scheduler_task = ss.start_scheduler_task(execute_autonomy_device, ws_manager.broadcast)
    logger.info("Bộ lập lịch hẹn giờ & kịch bản (Scheduler Loop 5s) đã sẵn sàng.")

    start_mqtt()

    cloud_status_boot = get_cloud_health_status()
    if not OLLAMA_ENABLED:
        ai_mode_label = "Cloud-Only (Ollama disabled)"
    elif cloud_status_boot["cloud_provider"] == "local_only":
        ai_mode_label = "Local-Only (Ollama)"
    else:
        ai_mode_label = f"Hybrid (Ollama + {cloud_status_boot['cloud_provider']})"

    if not MQTT_ENABLED:
        mqtt_mode_label = "Disabled (Mock)"
    elif mqtt_connected:
        mqtt_mode_label = f"Connected ({MQTT_BROKER}:{MQTT_PORT})"
    elif mqtt_mock_mode:
        mqtt_mode_label = f"Fallback Mock ({MQTT_BROKER}:{MQTT_PORT} unreachable)"
    else:
        mqtt_mode_label = f"Connecting ({MQTT_BROKER}:{MQTT_PORT})"

    logger.info("[STARTUP] AI Mode: %s | MQTT: %s", ai_mode_label, mqtt_mode_label)
    if not OLLAMA_ENABLED and not cloud_status_boot["gemini_configured"] and not cloud_status_boot["groq_configured"]:
        logger.warning(
            "[STARTUP] Cảnh báo: OLLAMA_ENABLED=false nhưng chưa cấu hình GEMINI_API_KEY hoặc GROQ_API_KEY trong .env!"
        )
    try:
        yield
    finally:
        stop_mqtt()
        await ss.stop_scheduler_task(scheduler_task)
        await autonomy.stop_autonomy_task(autonomy_task)
        await stop_clock_task(clock_task)


app = FastAPI(
    title="AI Smart Home Backend",
    description="FastAPI Backend & MQTT Bridge hỗ trợ Web HTML thuần, Zalo Mini App, Hybrid Router, Neural TTS, AI Tự trị và cảm biến CDS / SW-420.",
    version="1.7.0",
    lifespan=lifespan,
)

# Cho phép mọi nguồn dev & triển khai:
# - Mở file HTML trực tiếp (Origin: null)
# - VS Code Live Server (http://127.0.0.1:5500, http://localhost:5500)
# - Localhost & IP mạng LAN (http://localhost:*, http://192.168.x.x:*)
# - Zalo Mini App (https://h5.zdn.vn)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[
        "Content-Type",
        "Content-Length",
        "Content-Disposition",
        "Accept-Ranges",
        "X-TTS-Engine",
        "X-TTS-Voice",
    ],
)

# Gắn thư mục tĩnh cho giao diện Web HTML thuần tại /app
app.mount(
    "/app",
    StaticFiles(directory=str(FRONTEND_DIR), html=True),
    name="frontend-web",
)


# ------------------------------------------------------------------------------
# Pydantic Schemas
# ------------------------------------------------------------------------------
class DeviceControlRequest(BaseModel):
    location: str = Field(..., description="Khu vực (gate, yard, balcony, living_room, bedroom, kitchen, bathroom)")
    device: str = Field(..., description="Thiết bị (fan, light, door)")
    state: str = Field(..., description="Trạng thái (ON, OFF, OPEN, CLOSE)")
    value: Union[int, float] = Field(100, description="Giá trị 0–100")


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, description="Câu lệnh hoặc câu hỏi của chủ nhà")
    session_id: str = Field("default", description="Mã phiên hội thoại (tùy chọn, mặc định 'default')")


class ChatResetRequest(BaseModel):
    session_id: str = Field("default", description="Mã phiên hội thoại cần xóa lịch sử (mặc định 'default')")


class TTSRequest(BaseModel):
    text: str = Field(..., min_length=1, description="Văn bản tiếng Việt cần đọc thành giọng nói")
    voice: Optional[str] = Field(DEFAULT_VOICE, description="Giọng đọc (vi-VN-NamMinhNeural hoặc vi-VN-HoaiMyNeural)")
    rate: Optional[Union[str, int, float]] = Field(DEFAULT_RATE, description="Tốc độ đọc (vd: '+5%', '+10%', '-5%')")


class AutonomyToggleRequest(BaseModel):
    auto_mode: Optional[bool] = Field(None, description="Bật/tắt AI tự động thực thi theo thói quen")
    away_mode: Optional[bool] = Field(None, description="Bật/tắt Chế độ Vắng nhà (cảnh báo đột nhập PIR)")


class SimulateSensorRequest(BaseModel):
    location: str = Field(..., description="Khu vực cảm biến (vd: kitchen, living_room, bedroom, balcony, yard)")
    sensor: str = Field(..., description="Loại cảm biến (gas, pir, temp, temperature, light, cds, vibration, sw420)")
    value: Any = Field(..., description="Giá trị mô phỏng (vd: '520 ppm', 48, '10', '1', 'HIGH', 750)")
    force: bool = Field(True, description="Bỏ qua cooldown khi test mô phỏng cảm biến")


class SceneActionItem(BaseModel):
    device: str = Field(..., description="Thiết bị (fan, light, door)")
    location: str = Field(..., description="Khu vực hợp lệ")
    action: str = Field(..., description="Trạng thái (ON, OFF, CLOSE — không cho phép tự mở khóa cửa)")
    value: Union[int, float] = Field(0, description="Giá trị 0–100")


class SceneUpsertRequest(BaseModel):
    id: str = Field(..., min_length=1, description="Mã kịch bản (vd: sleep_mode, movie_night)")
    name: str = Field(..., min_length=1, description="Tên hiển thị tiếng Việt")
    triggers: List[str] = Field(default_factory=list, description="Danh sách cụm từ kích hoạt tiếng Việt")
    actions: List[SceneActionItem] = Field(default_factory=list, description="Danh sách lệnh thiết bị")
    reply_template: str = Field(..., min_length=1, description="Câu phản hồi tự nhiên khi chạy kịch bản")


# ------------------------------------------------------------------------------
# Endpoints REST & WebSocket
# ------------------------------------------------------------------------------
@app.get("/health")
async def health_check() -> Dict[str, Any]:
    def _check_ollama() -> Tuple[bool, Optional[str]]:
        try:
            resp = requests.get(f"{OLLAMA_URL}/api/version", timeout=3)
            if resp.ok:
                return True, resp.json().get("version")
            return False, None
        except Exception:
            return False, None

    if OLLAMA_ENABLED:
        ollama_alive, ollama_version = await asyncio.to_thread(_check_ollama)
    else:
        ollama_alive, ollama_version = False, None

    cloud_status = get_cloud_health_status()
    db_stats = await asyncio.to_thread(db.get_db_stats)
    ai_mode = (
        "cloud_only"
        if not OLLAMA_ENABLED
        else ("local_only" if cloud_status["cloud_provider"] == "local_only" else "hybrid")
    )
    return {
        "status": "ok",
        "fastapi": "running",
        "ai_mode": ai_mode,
        "ollama": {
            "enabled": OLLAMA_ENABLED,
            "alive": ollama_alive,
            "url": OLLAMA_URL,
            "model": OLLAMA_MODEL,
            "fallback_model": LOCAL_FALLBACK_MODEL,
            "version": ollama_version,
        },
        "mqtt": {
            "enabled": MQTT_ENABLED,
            "mock_mode": (not MQTT_ENABLED) or mqtt_mock_mode,
            "connected": mqtt_connected,
            "broker": MQTT_BROKER,
            "port": MQTT_PORT,
        },
        "cloud_provider": cloud_status["cloud_provider"],
        "gemini_configured": cloud_status["gemini_configured"],
        "groq_configured": cloud_status["groq_configured"],
        "web_search_enabled": cloud_status["web_search_enabled"],
        "hybrid_router": cloud_status,
        "autonomy": autonomy.get_autonomy_modes(),
        "sensor_meta": get_sensor_meta_snapshot(),
        "ws_clients": len(ws_manager.active_connections),
        "active_chat_sessions": db_stats.get("chat_sessions", 0),
        "database": db_stats,
        "server_time_hcm": get_hcm_time(),
    }


@app.get("/api/sensors")
async def get_sensors() -> Dict[str, Any]:
    return {
        "status": "ok",
        "sensors": get_sensor_snapshot(),
        "sensor_meta": get_sensor_meta_snapshot(),
        "devices": get_device_snapshot(),
        "server_time_hcm": get_hcm_time(),
    }


@app.post("/api/device/control")
async def control_device_manual(req: DeviceControlRequest) -> Dict[str, Any]:
    try:
        topic, payload, published = validate_and_publish_device(
            location=req.location,
            device=req.device,
            state=req.state,
            value=req.value,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    loc = req.location.strip().lower()
    dev = req.device.strip().lower()

    action_log_id = await record_device_action(
        "manual_web", loc, dev, payload["state"], payload["value"]
    )

    await ws_manager.broadcast_device_update(
        topic=topic,
        location=loc,
        device=dev,
        state=payload["state"],
        value=payload["value"],
        mqtt_published=published,
        source="manual_control",
    )

    reply = format_control_reply(
        location=loc,
        device=dev,
        state=payload["state"],
        value=payload["value"],
        mqtt_published=published,
    )
    return {
        "status": "ok",
        "topic": topic,
        "payload": payload,
        "mqtt_published": published,
        "message": reply,
        "action_log_id": action_log_id,
    }


@app.post("/api/chat")
async def chat_with_butler(req: ChatRequest) -> Dict[str, Any]:
    session_id = _normalize_session_id(req.session_id)
    time_context = format_time_context_vi(get_hcm_time())
    sensor_snapshot = get_sensor_snapshot()

    raw_entries = await asyncio.to_thread(get_raw_session_entries, session_id)
    iot_history = await asyncio.to_thread(get_ollama_history_messages, session_id)
    natural_history = await asyncio.to_thread(get_natural_history_messages, session_id)

    try:
        return await route_chat_request(
            raw_message=req.message,
            session_id=session_id,
            ollama_url=OLLAMA_URL,
            iot_model=OLLAMA_MODEL,
            time_context_vi=time_context,
            sensor_snapshot=sensor_snapshot,
            raw_session_entries=raw_entries,
            iot_history_messages=iot_history,
            natural_history_messages=natural_history,
            extract_tool_json_fn=extract_tool_json,
            execute_tool_fn=execute_tool,
            append_chat_turn_fn=append_chat_turn,
            default_fallback_reply=DEFAULT_FALLBACK_REPLY,
            execute_autonomy_device_fn=execute_autonomy_device,
            ollama_enabled=OLLAMA_ENABLED,
        )
    except Exception as exc:
        logger.warning("Lỗi ngoài dự kiến tại /api/chat [%s]: %s", session_id, exc)
        norm = normalize_user_input(req.message)
        orig = norm["original"] or req.message
        append_chat_turn(
            session_id=session_id,
            user_message=orig,
            assistant_reply=DEFAULT_FALLBACK_REPLY,
            assistant_llm_content=DEFAULT_FALLBACK_REPLY,
            action=None,
            mqtt_published=False,
            route="local_fallback",
            web_searched=False,
            sources=[],
        )
        return {
            "reply": DEFAULT_FALLBACK_REPLY,
            "action": None,
            "mqtt_published": False,
            "session_id": session_id,
            "normalized_message": norm["normalized"] or orig,
            "route": "local_fallback",
            "web_searched": False,
            "sources": [],
        }


@app.post("/api/chat/reset")
async def reset_chat_history(req: Optional[ChatResetRequest] = Body(default=None)) -> Dict[str, Any]:
    session_id = _normalize_session_id(req.session_id if req else "default")
    cleared = await asyncio.to_thread(clear_chat_session, session_id)
    logger.info("Đã xóa lịch sử hội thoại cho session '%s' (%d tin nhắn).", session_id, cleared)
    return {
        "status": "ok",
        "session_id": session_id,
        "cleared_messages": cleared,
        "message": f"Đã xóa sạch lịch sử trò chuyện của phiên '{session_id}'.",
    }


@app.get("/api/chat/history")
async def get_chat_history(
    session_id: str = Query("default", description="Mã phiên hội thoại cần lấy lịch sử"),
) -> Dict[str, Any]:
    sid = _normalize_session_id(session_id)
    messages = await asyncio.to_thread(get_public_chat_history, sid)
    return {
        "status": "ok",
        "session_id": sid,
        "total_messages": len(messages),
        "max_messages": MAX_HISTORY_MESSAGES,
        "messages": messages,
    }


@app.get("/api/chat/sessions")
async def get_chat_sessions(
    limit: int = Query(30, ge=1, le=200, description="Số phiên trò chuyện tối đa"),
) -> Dict[str, Any]:
    sessions = await asyncio.to_thread(db.list_chat_sessions, limit)
    return {
        "status": "ok",
        "count": len(sessions),
        "sessions": sessions,
    }


@app.delete("/api/chat/sessions/{session_id}")
async def remove_chat_session(session_id: str) -> Dict[str, Any]:
    sid = _normalize_session_id(session_id)
    res = await asyncio.to_thread(db.delete_chat_session, sid)
    logger.info(
        "Đã xóa phiên trò chuyện '%s' (%d tin nhắn).",
        sid,
        res["deleted_messages"],
    )
    return {
        "status": "ok",
        "session_id": sid,
        "deleted_messages": res["deleted_messages"],
        "deleted_sessions": res["deleted_sessions"],
        "message": f"Đã xóa cuộc trò chuyện '{sid}'.",
    }


@app.get("/api/time")
async def get_current_time() -> Dict[str, Any]:
    return {
        "status": "ok",
        "timezone": "Asia/Ho_Chi_Minh",
        "utc_offset": "+07:00",
        "current_hcm_time": get_hcm_time(),
    }


def _normalize_log_location(location: Optional[str]) -> Optional[str]:
    if location is None or not location.strip():
        return None
    loc = location.strip().lower()
    if loc not in VALID_LOCATIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Khu vực '{location}' không hợp lệ. Chỉ chấp nhận: {', '.join(sorted(VALID_LOCATIONS))}.",
        )
    return loc


@app.get("/api/logs/actions")
async def get_action_logs(
    limit: int = Query(50, ge=1, le=500, description="Số bản ghi tối đa (1–500)"),
    location: Optional[str] = Query(None, description="Lọc theo khu vực (tùy chọn)"),
) -> Dict[str, Any]:
    loc = _normalize_log_location(location)
    rows = await asyncio.to_thread(db.get_recent_actions, limit, loc)
    return {"status": "ok", "count": len(rows), "limit": limit, "location": loc, "actions": rows}


@app.get("/api/logs/sensors")
async def get_sensor_logs(
    limit: int = Query(50, ge=1, le=500, description="Số bản ghi tối đa (1–500)"),
    location: Optional[str] = Query(None, description="Lọc theo khu vực (tùy chọn)"),
) -> Dict[str, Any]:
    loc = _normalize_log_location(location)
    rows = await asyncio.to_thread(db.get_recent_sensors, limit, loc)
    return {"status": "ok", "count": len(rows), "limit": limit, "location": loc, "sensors": rows}


async def _build_tts_audio_response(req: TTSRequest, route_label: str) -> Response:
    """Tổng hợp và xác thực đầy đủ MP3 bytes trước khi trả HTTP 200 (không bao giờ trả 0 byte hoặc chunk lỗi)."""
    try:
        mp3_bytes, engine_used, voice_used = await synthesize_speech_mp3_with_meta(
            text=req.text,
            voice=req.voice,
            rate=req.rate,
        )
        if not mp3_bytes or not is_valid_mp3_bytes(mp3_bytes):
            logger.error(
                "%s tạo dữ liệu MP3 không hợp lệ (%d bytes) cho văn bản: %r",
                route_label,
                len(mp3_bytes or b""),
                req.text[:80],
            )
            raise HTTPException(
                status_code=502,
                detail="Dịch vụ giọng nói trả về dữ liệu âm thanh rỗng hoặc không hợp lệ.",
            )
        return Response(
            content=mp3_bytes,
            media_type="audio/mpeg",
            headers={
                "Content-Length": str(len(mp3_bytes)),
                "Cache-Control": "no-store",
                "Content-Disposition": 'inline; filename="speech.mp3"',
                "Accept-Ranges": "none",
                "X-Content-Type-Options": "nosniff",
                "X-TTS-Engine": engine_used,
                "X-TTS-Voice": voice_used,
            },
        )
    except HTTPException:
        raise
    except asyncio.TimeoutError as exc:
        logger.warning("%s timeout cho văn bản: %r", route_label, req.text[:80])
        raise HTTPException(
            status_code=504,
            detail="Dịch vụ giọng nói phản hồi chậm, chuyển sang giọng dự phòng.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("%s lỗi: %s: %s", route_label, type(exc).__name__, exc)
        raise HTTPException(
            status_code=502,
            detail=f"Không thể tổng hợp giọng nói Neural TTS: {exc}",
        ) from exc


@app.post("/api/tts")
async def text_to_speech(req: TTSRequest) -> Response:
    return await _build_tts_audio_response(req, "Neural TTS (/api/tts)")


@app.post("/api/tts/stream")
async def text_to_speech_stream(req: TTSRequest) -> Response:
    """Trả về toàn bộ audio/mpeg đã xác thực kèm Content-Length rõ ràng (không bao giờ trả HTTP 200 với 0 byte)."""
    return await _build_tts_audio_response(req, "Neural TTS Stream (/api/tts/stream)")


@app.get("/api/autonomy/status")
async def get_autonomy_status_api() -> Dict[str, Any]:
    status_data = await asyncio.to_thread(autonomy.get_autonomy_status)
    return {"status": "ok", **status_data}


@app.post("/api/autonomy/toggle")
async def toggle_autonomy_modes(req: AutonomyToggleRequest) -> Dict[str, Any]:
    modes = autonomy.set_autonomy_modes(auto_mode=req.auto_mode, away_mode=req.away_mode)
    logger.info("Cập nhật chế độ AI Tự trị: auto_mode=%s, away_mode=%s", modes["auto_mode"], modes["away_mode"])
    return {
        "status": "ok",
        **modes,
        "message": "Đã cập nhật cấu hình chế độ AI Tự trị.",
    }


@app.post("/api/autonomy/train")
async def train_autonomy_routines() -> Dict[str, Any]:
    routines = await asyncio.to_thread(autonomy.learn_routines_from_db)
    return {
        "status": "ok",
        "routine_count": len(routines),
        "learned_routines": routines,
        "message": f"Đã phân tích lịch sử và học được {len(routines)} thói quen sinh hoạt.",
    }


@app.post("/api/autonomy/seed-demo")
async def seed_autonomy_demo() -> Dict[str, Any]:
    inserted = await asyncio.to_thread(autonomy.seed_demo_routines_data)
    return {
        "status": "ok",
        "inserted_count": inserted,
        "message": f"Đã nạp {inserted} bản ghi dữ liệu sinh hoạt mẫu (7 ngày) để kiểm thử học thói quen.",
    }


@app.post("/api/autonomy/simulate-sensor")
async def simulate_sensor_event(req: SimulateSensorRequest) -> Dict[str, Any]:
    loc = str(req.location).strip().lower()
    raw_sen = str(req.sensor).strip().lower()
    sen = _normalize_sensor_name(raw_sen)
    if loc not in VALID_LOCATIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Khu vực '{req.location}' không hợp lệ. Chỉ chấp nhận: {', '.join(sorted(VALID_LOCATIONS))}.",
        )
    if sen not in VALID_SENSORS:
        raise HTTPException(
            status_code=400,
            detail=f"Cảm biến '{req.sensor}' không hợp lệ. Chỉ chấp nhận: {', '.join(sorted(VALID_SENSORS))}.",
        )

    parsed_value = _parse_sensor_payload(str(req.value)) if not isinstance(req.value, (int, float)) else req.value
    display_value = (
        db._to_numeric(req.value)
        if sen in {"gas", "temp", "light", "pir", "vibration"} and db._to_numeric(req.value) is not None
        else parsed_value
    )

    with sensor_cache_lock:
        sensor_cache[loc][sen] = display_value

    now_info = get_hcm_time()
    _update_sensor_meta(loc, sen, req.value, now_info)
    topic = f"home/{loc}/{sen}/status"
    try:
        await asyncio.to_thread(db.log_sensor, now_info, loc, sen, req.value, 0.0)
    except Exception as exc:
        logger.warning("Không thể ghi sensor_logs khi mô phỏng (%s/%s): %s", loc, sen, exc)

    await ws_manager.broadcast_sensors(updated_topic=topic)

    alert = await autonomy.evaluate_safety_reflex(
        location=loc,
        sensor=sen,
        raw_value=req.value,
        execute_device_fn=execute_autonomy_device,
        broadcast_ws_fn=ws_manager.broadcast,
        time_info=now_info,
        force=bool(req.force),
        sensor_snapshot=get_sensor_snapshot(),
    )

    return {
        "status": "ok",
        "simulated": {"location": loc, "sensor": sen, "value": req.value, "parsed_numeric": display_value},
        "sensor_meta": get_sensor_meta_snapshot(),
        "safety_triggered": alert is not None,
        "alert": alert,
    }


@app.get("/api/scenes")
async def get_scenes_api() -> Dict[str, Any]:
    scenes = await asyncio.to_thread(db.list_scenes)
    return {"status": "ok", "count": len(scenes), "scenes": scenes}


@app.post("/api/scenes")
async def upsert_scene_api(req: SceneUpsertRequest) -> Dict[str, Any]:
    normalized_actions: List[Dict[str, Any]] = []
    for item in req.actions:
        loc = item.location.strip().lower()
        dev = item.device.strip().lower()
        act = item.action.strip().upper()
        if loc not in VALID_LOCATIONS:
            raise HTTPException(status_code=400, detail=f"Khu vực '{item.location}' không hợp lệ.")
        if dev not in VALID_DEVICES:
            raise HTTPException(status_code=400, detail=f"Thiết bị '{item.device}' không hợp lệ.")
        if dev == "door" and act in {"OPEN", "ON"}:
            raise HTTPException(
                status_code=400,
                detail="Vì lý do an toàn, kịch bản tự động không được phép chứa lệnh mở khóa cửa/cổng.",
            )
        if item.value < 0 or item.value > 100:
            raise HTTPException(status_code=400, detail="Giá trị điều khiển phải nằm trong khoảng 0–100.")
        normalized_actions.append({"device": dev, "location": loc, "action": act, "value": item.value})

    try:
        scene = await asyncio.to_thread(
            db.upsert_scene,
            req.id,
            req.name,
            req.triggers,
            normalized_actions,
            req.reply_template,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "ok", "scene": scene}


@app.delete("/api/scenes/{scene_id}")
async def delete_scene_api(scene_id: str) -> Dict[str, Any]:
    deleted = await asyncio.to_thread(db.delete_scene, scene_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy kịch bản '{scene_id}'.")
    return {"status": "ok", "scene_id": scene_id, "deleted": True}


@app.get("/api/schedules")
async def get_schedules_api(
    session_id: Optional[str] = Query(None, description="Lọc theo phiên trò chuyện (tùy chọn)"),
) -> Dict[str, Any]:
    tasks = await asyncio.to_thread(db.list_pending_tasks, session_id)
    return {"status": "ok", "count": len(tasks), "schedules": tasks}


@app.delete("/api/schedules/{task_id}")
async def delete_schedule_api(task_id: str) -> Dict[str, Any]:
    cancelled = await asyncio.to_thread(db.cancel_task_by_id_or_keyword, task_id, False)
    if not cancelled:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy lịch hẹn đang chờ '{task_id}'.")
    remaining = await asyncio.to_thread(db.list_pending_tasks)
    return {
        "status": "ok",
        "task_id": task_id,
        "cancelled": cancelled[0],
        "pending_count": len(remaining),
    }


@app.websocket("/ws/sensors")
async def websocket_sensors(websocket: WebSocket) -> None:
    await ws_manager.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
            await websocket.send_json(
                {
                    "type": "sensor_snapshot",
                    "data": get_sensor_snapshot(),
                    "sensor_meta": get_sensor_meta_snapshot(),
                    "devices": get_device_snapshot(),
                    "server_time_hcm": get_hcm_time(),
                }
            )
    except WebSocketDisconnect:
        await ws_manager.disconnect(websocket)
    except Exception:
        await ws_manager.disconnect(websocket)
