"""
Bộ định tuyến thông minh Hybrid Router cho AI Smart Home.

Luồng xử lý 3 bước:
- Bước A (Phân loại nhanh ý định): Chuẩn hóa qua text_normalizer.py, kiểm tra từ khóa
  điều khiển thiết bị / cảm biến / khu vực trong nhà hoặc câu nói nối tiếp ngắn sau
  lệnh IoT ở lượt ngay trước đó trong cùng session_id.
- Bước B (Luồng Local IoT - route="local_iot"): Gửi sang model Ollama cục bộ smart-butler.
  Nếu trả về JSON gọi tool hợp lệ (control_device / get_sensor) -> thực thi ngay.
- Bước C (Luồng Trí tuệ mở rộng - Cloud LLM + Web Search + Local Fallback):
  + Tự động tra cứu Web Search (ddgs) nếu câu hỏi cần thông tin thời gian thực.
  + Xây dựng System Prompt Quản gia AI hiểu biết rộng kèm giờ TP.HCM, tóm tắt cảm biến
    trong nhà và kết quả Web Search (nếu có) + lịch sử hội thoại session_id.
  + Ưu tiên gọi Cloud LLM (route="cloud_gemini" | "cloud_groq"); nếu chưa cấu hình key
    hoặc lỗi mạng thì lùi mượt về mô hình cục bộ qwen2.5:3b (temperature=0.7, trò chuyện
    tự do không ép JSON) với route="local_fallback".
"""

import asyncio
import logging
import os
import re
from typing import Any, Awaitable, Callable, Dict, List, Optional

import requests

from cloud_llm import (
    DEFAULT_BUTLER_SYSTEM_PROMPT,
    generate_cloud_iot_command,
    generate_cloud_reply,
    is_ollama_enabled,
    load_cloud_config,
)
import database as db
import scheduler_scenes as ss
from text_normalizer import detect_colloquial_intent, normalize_user_input, strip_accents
from web_search import needs_web_search, search_web

logger = logging.getLogger("smart-home-backend.router")

LOCAL_FALLBACK_MODEL = os.getenv("OLLAMA_FALLBACK_MODEL", "qwen2.5:3b").strip() or "qwen2.5:3b"
CLOUD_ONLY_UNAVAILABLE_REPLY = (
    "Xin lỗi bạn, hiện tại trợ lý AI trực tuyến đang chưa sẵn sàng kết nối nên tôi tạm thời chưa thể xử lý yêu cầu này. "
    "Bạn vui lòng kiểm tra lại cấu hình kết nối trên máy chủ rồi thử lại giúp tôi nhé!"
)
CJK_SAFE_FALLBACK_REPLY = (
    "Xin lỗi, tôi vừa bị lỗi diễn đạt một chút. Bạn có thể nói lại để tôi hỗ trợ tiếp không?"
)
_CHINESE_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]")
_CHINESE_RUN_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]+")


def contains_chinese(text: str) -> bool:
    """Kiểm tra chuỗi có chứa ký tự chữ Hán (CJK) hay không."""
    return bool(_CHINESE_CHAR_RE.search(text or ""))


def _strip_chinese_segments(text: str) -> str:
    """Cắt bỏ đoạn/câu chứa chữ Hán, giữ lại phần tiếng Việt hợp lệ (hoặc trả về câu an toàn)."""
    if not text:
        return CJK_SAFE_FALLBACK_REPLY

    # Tách theo dòng hoặc câu; bỏ hẳn các câu/đoạn con bị dính chữ Hán nếu phần còn lại vẫn đủ ý
    kept_lines: List[str] = []
    for line in text.splitlines():
        if not contains_chinese(line):
            cleaned_line = line.strip()
            if cleaned_line:
                kept_lines.append(cleaned_line)
            continue

        # Nếu cùng một dòng có cả câu tiếng Việt và câu tiếng Trung -> lọc từng câu
        sentences = re.split(r"(?<=[.!?])\s+", line)
        clean_sentences = [s.strip() for s in sentences if s.strip() and not contains_chinese(s)]
        if clean_sentences:
            kept_lines.append(" ".join(clean_sentences))
        else:
            # Nếu một câu trộn chữ Hán lẻ -> xóa thẳng cụm chữ Hán và dấu câu thừa
            stripped = _CHINESE_RUN_RE.sub("", line)
            stripped = re.sub(r"\(\s*\)|\[\s*\]", "", stripped)
            stripped = re.sub(r"\s{2,}", " ", stripped).strip(" ,;:-")
            if len(re.findall(r"[0-9a-zA-ZÀ-ỹ]+", stripped)) >= 4:
                kept_lines.append(stripped)

    result = "\n".join(kept_lines).strip()
    if not result or contains_chinese(result) or len(re.findall(r"[0-9a-zA-ZÀ-ỹ]+", result)) < 3:
        return CJK_SAFE_FALLBACK_REPLY
    return result


async def sanitize_reply(
    text: str,
    retry_fn: Optional[Callable[[], Awaitable[str]]] = None,
) -> str:
    """
    Lớp chặn ký tự tiếng Trung (CJK Guardrail):
    - Nếu phát hiện chữ Hán, gọi lại mô hình tối đa 1 lần ở temperature=0.2 với nhắc nhở nghiêm ngặt.
    - Nếu vẫn còn sót chữ Hán -> cắt bỏ đoạn chứa chữ Hán hoặc trả về câu an toàn.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return CJK_SAFE_FALLBACK_REPLY

    if contains_chinese(cleaned):
        logger.warning("CJK Guardrail phát hiện ký tự tiếng Trung trong phản hồi: %r", cleaned[:120])
        if retry_fn is not None:
            try:
                retried = (await retry_fn() or "").strip()
                if retried and not contains_chinese(retried):
                    cleaned = retried
                elif retried:
                    cleaned = retried
            except Exception as exc:
                logger.warning("Thử viết lại loại bỏ chữ Hán thất bại: %s", exc)

    if contains_chinese(cleaned):
        cleaned = _strip_chinese_segments(cleaned)

    # Chuẩn hóa nốt nếu còn lọt cách xưng hô không đúng vai vế
    cleaned = re.sub(r"\b(chủ nhân|thưa ông|thưa bà|thưa ngài)\b", "bạn", cleaned, flags=re.IGNORECASE)
    return cleaned or CJK_SAFE_FALLBACK_REPLY

# ------------------------------------------------------------------------------
# Từ khóa phân loại nhanh ý định Smart Home IoT vs Câu hỏi mở rộng bên ngoài
# ------------------------------------------------------------------------------
_IOT_DEVICES_RE = re.compile(
    r"\b(quat|den|cua|cong|fan|light|door)\b",
    flags=re.IGNORECASE,
)

_IOT_LOCATIONS_RE = re.compile(
    r"\b(phong khach|phong ngu|phong tam|nha tam|nha ve sinh|ban cong|bep|nha bep|san|cong|"
    r"gate|yard|balcony|living_room|bedroom|kitchen|bathroom)\b",
    flags=re.IGNORECASE,
)

_IOT_SENSORS_RE = re.compile(
    r"\b(khi gas|ro ri|chuyen dong|pir|cam bien anh sang|anh sang|troi toi|toi chua|cds|ldr|"
    r"cam bien rung|dong dat|rung chan|sw-?420|vibration|cam bien|nhiet do)\b",
    flags=re.IGNORECASE,
)

_IOT_ACTIONS_RE = re.compile(
    r"\b(bat|tat|mo|dong|tang|giam|chinh|muc)\b",
    flags=re.IGNORECASE,
)

_FOLLOWUP_CUES_RE = re.compile(
    r"(\b(tang|giam|muc|tat|bat|mo|dong|len|xuong|no|nay|phan tram)\b|%|\b\d{1,3}\b)",
    flags=re.IGNORECASE,
)

# Các mẫu câu hỏi kiến thức ngoài lề / tin tức / thời tiết thành phố bên ngoài
_EXTERNAL_KNOWLEDGE_RE = re.compile(
    r"\b(giai thich|nguyen ly|la gi|tai sao|vi sao|nhu the nao|cach hoat dong|cau tao|"
    r"lich su|cong thuc|dinh luat|lap trinh|viet code|so sanh|mach cau h|tb6612|arduino|esp32|"
    r"ke chuyen|lam tho|dich sang|tieng anh)\b",
    flags=re.IGNORECASE,
)

_EXTERNAL_CITY_OR_REALTIME_RE = re.compile(
    r"\b(thoi tiet|du bao|tp\.?\s*hcm|tphcm|ho chi minh|sai gon|ha noi|da nang|viet nam|"
    r"the gioi|tin tuc|thoi su|gia vang|gia xang|ty gia|ti gia|bong da|chung khoan|bitcoin|xo so)\b",
    flags=re.IGNORECASE,
)


def is_smart_home_intent(
    original_text: str,
    normalized_text: str,
    recent_session_entries: List[Dict[str, Any]],
) -> bool:
    """
    Bước A: Kiểm tra nhanh câu nói có phải là lệnh điều khiển / tra cứu cảm biến trong nhà
    hoặc câu nối tiếp ngắn ngay sau một lệnh Smart Home trước đó hay không.
    """
    plain = re.sub(r"\s+", " ", strip_accents(normalized_text).lower()).strip()
    orig_plain = re.sub(r"\s+", " ", strip_accents(original_text).lower()).strip()
    if not plain:
        return False

    has_device = bool(_IOT_DEVICES_RE.search(plain))
    has_location = bool(_IOT_LOCATIONS_RE.search(plain))
    has_sensor = bool(_IOT_SENSORS_RE.search(plain))
    has_action = bool(_IOT_ACTIONS_RE.search(plain))

    # Nếu hỏi thời tiết / tin tức thành phố bên ngoài hoặc câu hỏi học thuật mà không ra lệnh bật/tắt thiết bị nhà
    is_external_topic = bool(
        _EXTERNAL_CITY_OR_REALTIME_RE.search(plain)
        or _EXTERNAL_CITY_OR_REALTIME_RE.search(orig_plain)
        or _EXTERNAL_KNOWLEDGE_RE.search(plain)
    )
    if is_external_topic and not (has_action and has_device and has_location):
        return False

    # Nhận diện nhanh các câu khẩu ngữ đời thường trong nhà ("nóng quá", "tối thui à", "nhà có trộm k", "nhà có rung không", "tắt hết đèn đi")
    if detect_colloquial_intent(original_text) or detect_colloquial_intent(normalized_text):
        return True

    # Lệnh điều khiển thiết bị trực tiếp (vd: "bật quạt...", "mở cổng...", "tắt đèn...")
    if has_device and (has_action or has_location):
        return True

    # Câu hỏi cảm biến gắn với khu vực trong nhà hoặc từ khóa gas/PIR/rò rỉ/ánh sáng/trời tối/rung chấn/động đất
    if has_sensor and (
        has_location
        or re.search(
            r"\b(khi gas|ro ri|pir|cam bien|anh sang|troi toi|toi chua|cds|dong dat|rung chan|sw-?420|vibration)\b",
            plain,
        )
    ):
        return True

    # Kiểm tra câu nối tiếp ngắn ngay sau một lượt điều khiển nhà trong cùng session_id
    # Ví dụ: Lượt 1 "Bật quạt bếp mức 50" -> Lượt 2 "Tăng tốc độ lên 80 đi" hoặc "Tắt nó đi"
    last_assistant = None
    for entry in reversed(recent_session_entries):
        if entry.get("role") == "assistant":
            last_assistant = entry
            break

    if last_assistant and last_assistant.get("action") is not None:
        word_count = len(plain.split())
        if word_count <= 10 and (_FOLLOWUP_CUES_RE.search(plain) or has_location or has_device):
            return True

    return False


def summarize_sensors_vi(sensor_snapshot: Dict[str, Dict[str, Any]]) -> str:
    """Tóm tắt ngắn gọn tình trạng hiện tại của ngôi nhà bằng ngôn ngữ tự nhiên (không nhồi mã cảm biến)."""
    if not sensor_snapshot:
        return "Hiện chưa có cập nhật tình trạng trong nhà."

    yard_temp = sensor_snapshot.get("yard", {}).get("temp", "--")
    kitchen_gas = sensor_snapshot.get("kitchen", {}).get("gas", 0)
    gas_note = "bình thường, an toàn" if isinstance(kitchen_gas, (int, float)) and kitchen_gas < 400 else "có dấu hiệu bất thường khí gas"
    balcony_pir = "có người" if sensor_snapshot.get("balcony", {}).get("pir") else "yên tĩnh"
    living_pir = "có người" if sensor_snapshot.get("living_room", {}).get("pir") else "yên tĩnh"
    any_vibration = any(
        bool(vals.get("vibration")) and str(vals.get("vibration")).strip().lower() not in {"0", "false", "low", "none"}
        for vals in sensor_snapshot.values()
        if isinstance(vals, dict)
    )
    vib_note = "đang ghi nhận rung chấn" if any_vibration else "ổn định"

    return (
        f"Ngoài sân khoảng {yard_temp}°C; nhà bếp {gas_note}; "
        f"phòng khách {living_pir}, ban công {balcony_pir}; kết cấu nhà {vib_note}"
    )


def build_extended_system_prompt(
    time_context_vi: str,
    sensor_snapshot: Dict[str, Dict[str, Any]],
    search_results: List[Dict[str, str]],
) -> str:
    """Xây dựng System Prompt thống nhất cho Quản gia AI (Cloud Gemini/Groq & Local Fallback)."""
    sensor_summary = summarize_sensors_vi(sensor_snapshot)
    lines = [
        DEFAULT_BUTLER_SYSTEM_PROMPT,
        f"[Ngữ cảnh hiện tại] {time_context_vi}. Tình trạng ngôi nhà: {sensor_summary}.",
    ]

    if search_results:
        lines.append(
            "\nDưới đây là kết quả tìm kiếm mạng mới nhất vừa tra cứu được. "
            "Hãy tổng hợp thông tin hữu ích nhất để trả lời cho bạn (không bịa đặt số liệu không có trong nguồn; "
            "nếu đoạn trích chỉ nêu tiêu đề tổng quát, hãy tóm tắt nội dung chính và nhắc bạn có thể bấm xem chi tiết ở các link nguồn bên dưới):"
        )
        for idx, item in enumerate(search_results, start=1):
            lines.append(
                f"[{idx}] {item.get('title', '')}\n"
                f"    Tóm tắt: {item.get('snippet', '')}\n"
                f"    Nguồn: {item.get('url', '')}"
            )

    return "\n".join(lines)


def call_local_fallback_llm(
    ollama_url: str,
    system_prompt: str,
    chat_messages: List[Dict[str, str]],
    fallback_model: str = LOCAL_FALLBACK_MODEL,
    temperature: float = 0.35,
) -> str:
    """
    Gọi mô hình cục bộ qwen2.5:3b ở chế độ trò chuyện tự do
    (temperature=0.35, top_p=0.85, repeat_penalty=1.15) để tránh trượt sang tiếng Trung.
    """
    ollama_payload_messages = [{"role": "system", "content": system_prompt}]
    for msg in chat_messages:
        content = str(msg.get("content") or "").strip()
        if not content:
            continue
        role = "assistant" if msg.get("role") == "assistant" else "user"
        ollama_payload_messages.append({"role": role, "content": content})

    resp = requests.post(
        f"{ollama_url}/api/chat",
        json={
            "model": fallback_model,
            "messages": ollama_payload_messages,
            "stream": False,
            "options": {
                "temperature": temperature,
                "top_p": 0.85,
                "repeat_penalty": 1.15,
                "num_ctx": 2048,
            },
        },
        timeout=90,
    )
    resp.raise_for_status()
    data = resp.json()
    return str(data.get("message", {}).get("content", "")).strip()


async def route_chat_request(
    raw_message: str,
    session_id: str,
    ollama_url: str,
    iot_model: str,
    time_context_vi: str,
    sensor_snapshot: Dict[str, Dict[str, Any]],
    raw_session_entries: List[Dict[str, Any]],
    iot_history_messages: List[Dict[str, str]],
    natural_history_messages: List[Dict[str, str]],
    extract_tool_json_fn: Callable[[str], Optional[Dict[str, Any]]],
    execute_tool_fn: Callable[..., Awaitable[Dict[str, Any]]],
    append_chat_turn_fn: Callable[..., None],
    default_fallback_reply: str,
    execute_autonomy_device_fn: Optional[Callable[[str, str, str, Any, str], Awaitable[Dict[str, Any]]]] = None,
    ollama_enabled: Optional[bool] = None,
) -> Dict[str, Any]:
    """Điều phối toàn bộ luồng Hybrid Router (Lịch hẹn & Kịch bản -> IoT (Local/Cloud) -> Cloud/Fallback)."""
    use_ollama = is_ollama_enabled() if ollama_enabled is None else bool(ollama_enabled)
    # --------------------------------------------------------------------------
    # Bước 0: Xem lịch hẹn, Hủy lịch hẹn, Tạo hẹn giờ mới & Kịch bản gộp (Scenes)
    # --------------------------------------------------------------------------
    norm = normalize_user_input(raw_message)
    original_message = norm["original"] or raw_message.strip()
    normalized_message = norm["normalized"] or original_message

    # 0.1. Xem danh sách lịch hẹn đang chờ
    if ss.is_list_schedules_intent(original_message) or ss.is_list_schedules_intent(normalized_message):
        pending_tasks = await asyncio.to_thread(db.list_pending_tasks)
        reply_text = ss.format_pending_schedules_reply(pending_tasks)
        append_chat_turn_fn(
            session_id=session_id,
            user_message=original_message,
            assistant_reply=reply_text,
            assistant_llm_content=reply_text,
            action=None,
            mqtt_published=False,
            route="schedule",
            web_searched=False,
            sources=[],
        )
        return {
            "reply": reply_text,
            "action": None,
            "mqtt_published": False,
            "session_id": session_id,
            "normalized_message": normalized_message,
            "route": "schedule",
            "web_searched": False,
            "sources": [],
            "schedules": pending_tasks,
        }

    # 0.2. Hủy lịch hẹn
    cancel_req = ss.parse_cancel_schedule_intent(original_message) or ss.parse_cancel_schedule_intent(normalized_message)
    if cancel_req is not None:
        cancelled = await asyncio.to_thread(
            db.cancel_task_by_id_or_keyword,
            cancel_req["keyword"],
            cancel_req["cancel_all"],
        )
        if not cancelled:
            reply_text = "Hiện không tìm thấy lịch hẹn nào phù hợp đang chờ để hủy cả."
        elif len(cancelled) == 1:
            desc = cancelled[0]["description"]
            desc_lower = desc[0].lower() + desc[1:] if desc else desc
            reply_text = f"Đã hủy lịch hẹn {desc_lower} giúp bạn rồi nhé."
        else:
            reply_text = f"Tôi đã hủy xong {len(cancelled)} lịch hẹn đang chờ cho bạn rồi nhé."

        append_chat_turn_fn(
            session_id=session_id,
            user_message=original_message,
            assistant_reply=reply_text,
            assistant_llm_content=reply_text,
            action=None,
            mqtt_published=False,
            route="schedule",
            web_searched=False,
            sources=[],
        )
        return {
            "reply": reply_text,
            "action": None,
            "mqtt_published": False,
            "session_id": session_id,
            "normalized_message": normalized_message,
            "route": "schedule",
            "web_searched": False,
            "sources": [],
            "cancelled_tasks": cancelled,
        }

    # 0.3. Tạo lịch hẹn tự nhiên (Regex GMT+7, không gọi LLM tính giờ)
    sched_info = ss.parse_vietnamese_schedule(original_message)
    if sched_info is not None:
        rem_cmd = sched_info["remaining_command"]
        parsed = ss.parse_command_to_actions_fast(rem_cmd)

        if parsed is not None:
            if parsed.get("blocked_security"):
                reply_text = (
                    "Vì lý do an toàn, tôi không hẹn giờ tự mở khóa cửa hay mở cổng được. "
                    "Bạn hãy mở thủ công khi cần nhé!"
                )
                append_chat_turn_fn(
                    session_id=session_id,
                    user_message=original_message,
                    assistant_reply=reply_text,
                    assistant_llm_content=reply_text,
                    action=None,
                    mqtt_published=False,
                    route="schedule",
                    web_searched=False,
                    sources=[],
                )
                return {
                    "reply": reply_text,
                    "action": None,
                    "mqtt_published": False,
                    "session_id": session_id,
                    "normalized_message": normalized_message,
                    "route": "schedule",
                    "web_searched": False,
                    "sources": [],
                }

            actions = parsed["actions"]
            desc = parsed["description"]
            created_task = await asyncio.to_thread(
                db.create_scheduled_task,
                desc,
                actions,
                sched_info["execute_at_iso"],
                session_id,
            )
            desc_lower = desc[0].lower() + desc[1:] if desc else desc
            reply_text = f"Được rồi, tôi đã hẹn {sched_info['human_time']} sẽ {desc_lower} cho bạn nhé."
            sched_action = {
                "tool": "schedule_task",
                "args": {
                    "task_id": created_task["id"],
                    "description": desc,
                    "execute_at": created_task["execute_at"],
                },
            }
            append_chat_turn_fn(
                session_id=session_id,
                user_message=original_message,
                assistant_reply=reply_text,
                assistant_llm_content=reply_text,
                action=sched_action,
                mqtt_published=False,
                route="schedule",
                web_searched=False,
                sources=[],
            )
            return {
                "reply": reply_text,
                "action": sched_action,
                "schedule": created_task,
                "mqtt_published": False,
                "session_id": session_id,
                "normalized_message": normalized_message,
                "route": "schedule",
                "web_searched": False,
                "sources": [],
            }

    # 0.4. Kịch bản gộp (Scenes) — chạy ngay lô lệnh cách nhau 0.25s chống sụt áp
    matched_scene = ss.match_scene(original_message) or ss.match_scene(normalized_message)
    if matched_scene is not None and execute_autonomy_device_fn is not None:
        batch_res = await ss.execute_actions_batch(
            actions=matched_scene.get("actions") or [],
            execute_device_fn=execute_autonomy_device_fn,
            source="scene",
            scene_id=matched_scene["id"],
        )
        reply_text = matched_scene["reply_template"]
        scene_action = {
            "tool": "run_scene",
            "args": {
                "scene_id": matched_scene["id"],
                "name": matched_scene["name"],
                "executed_count": batch_res["executed_count"],
            },
        }
        append_chat_turn_fn(
            session_id=session_id,
            user_message=original_message,
            assistant_reply=reply_text,
            assistant_llm_content=reply_text,
            action=scene_action,
            mqtt_published=bool(batch_res["any_mqtt_published"]),
            route="scene",
            web_searched=False,
            sources=[],
        )
        return {
            "reply": reply_text,
            "action": scene_action,
            "scene": {
                "id": matched_scene["id"],
                "name": matched_scene["name"],
                "executed_count": batch_res["executed_count"],
            },
            "mqtt_published": bool(batch_res["any_mqtt_published"]),
            "session_id": session_id,
            "normalized_message": normalized_message,
            "route": "scene",
            "web_searched": False,
            "sources": [],
        }

    # --------------------------------------------------------------------------
    # Bước A: Phân loại nhanh ý định Smart Home IoT
    # --------------------------------------------------------------------------

    iot_candidate = is_smart_home_intent(
        original_text=original_message,
        normalized_text=normalized_message,
        recent_session_entries=raw_session_entries,
    )
    logger.info(
        "HybridRouter [%s] gốc=%r | chuẩn_hóa=%r | iot_candidate=%s",
        session_id,
        original_message,
        normalized_message,
        iot_candidate,
    )

    # --------------------------------------------------------------------------
    # Bước B: Luồng IoT — ưu tiên Ollama cục bộ (nếu OLLAMA_ENABLED=true),
    # hoặc gọi trực tiếp Cloud LLM chuyên biệt IoT nếu OLLAMA_ENABLED=false
    # --------------------------------------------------------------------------
    if iot_candidate:
        colloquial_hint = detect_colloquial_intent(original_message) or detect_colloquial_intent(normalized_message)
        iot_user_text = (
            f"{normalized_message} (ý định gợi ý: {colloquial_hint})"
            if colloquial_hint and colloquial_hint != normalized_message
            else normalized_message
        )
        iot_payload_messages = iot_history_messages + [
            {"role": "user", "content": f"[{time_context_vi}]\n{iot_user_text}"}
        ]

        if use_ollama:
            def _call_iot_butler() -> str:
                resp = requests.post(
                    f"{ollama_url}/api/chat",
                    json={
                        "model": iot_model,
                        "messages": iot_payload_messages,
                        "stream": False,
                    },
                    timeout=90,
                )
                resp.raise_for_status()
                return str(resp.json().get("message", {}).get("content", "")).strip()

            try:
                iot_output = await asyncio.to_thread(_call_iot_butler)
                action = extract_tool_json_fn(iot_output)
                if action is not None:
                    tool_result = await execute_tool_fn(
                        action,
                        session_id,
                        original_message,
                        normalized_message,
                        route="local_iot",
                    )
                    tool_result["route"] = "local_iot"
                    tool_result["web_searched"] = False
                    tool_result["sources"] = []
                    return tool_result
                logger.info(
                    "smart-butler không xuất tool JSON cho câu %r -> chuyển tiếp sang Bước C.",
                    original_message,
                )
            except Exception as exc:
                logger.warning("Lỗi gọi smart-butler ở Bước B (%s) -> chuyển sang Bước C.", exc)
        else:
            # Chế độ Cloud-Only (OLLAMA_ENABLED=false): tuyệt đối không gọi Ollama
            try:
                cloud_iot_res = await asyncio.to_thread(
                    generate_cloud_iot_command,
                    iot_payload_messages,
                    time_context_vi,
                )
                if cloud_iot_res.get("ok") and cloud_iot_res.get("reply"):
                    cloud_iot_route = f"{cloud_iot_res.get('route') or 'cloud'}_iot"
                    action = extract_tool_json_fn(str(cloud_iot_res["reply"]))
                    if action is not None:
                        tool_result = await execute_tool_fn(
                            action,
                            session_id,
                            original_message,
                            normalized_message,
                            route=cloud_iot_route,
                        )
                        tool_result["route"] = cloud_iot_route
                        tool_result["web_searched"] = False
                        tool_result["sources"] = []
                        return tool_result
                    logger.info(
                        "Cloud IoT (%s) không xuất tool JSON cho câu %r -> chuyển tiếp sang Bước C.",
                        cloud_iot_route,
                        original_message,
                    )
                elif cloud_iot_res.get("missing_keys"):
                    logger.warning(
                        "[CLOUD-ONLY] OLLAMA_ENABLED=false nhưng chưa cấu hình GEMINI_API_KEY lẫn GROQ_API_KEY."
                    )
                    append_chat_turn_fn(
                        session_id=session_id,
                        user_message=original_message,
                        assistant_reply=CLOUD_ONLY_UNAVAILABLE_REPLY,
                        assistant_llm_content=CLOUD_ONLY_UNAVAILABLE_REPLY,
                        action=None,
                        mqtt_published=False,
                        route="cloud_unavailable",
                        web_searched=False,
                        sources=[],
                    )
                    return {
                        "reply": CLOUD_ONLY_UNAVAILABLE_REPLY,
                        "action": None,
                        "mqtt_published": False,
                        "session_id": session_id,
                        "normalized_message": normalized_message,
                        "route": "cloud_unavailable",
                        "web_searched": False,
                        "sources": [],
                    }
            except Exception as exc:
                logger.warning("Lỗi gọi Cloud IoT ở Bước B (%s) -> chuyển sang Bước C.", exc)

    # --------------------------------------------------------------------------
    # Bước C: Luồng Trí tuệ mở rộng (Web Search + Cloud LLM + Local Fallback)
    # --------------------------------------------------------------------------
    cloud_cfg = load_cloud_config()
    should_search = cloud_cfg["web_search_enabled"] and (
        needs_web_search(original_message) or needs_web_search(normalized_message)
    )

    sources: List[Dict[str, str]] = []
    web_searched = False
    if should_search:
        web_searched = True
        sources = await asyncio.to_thread(search_web, original_message, 4)

    system_prompt = build_extended_system_prompt(
        time_context_vi=time_context_vi,
        sensor_snapshot=sensor_snapshot,
        search_results=sources,
    )
    extended_messages = natural_history_messages + [
        {"role": "user", "content": original_message}
    ]

    # Thử gọi Cloud LLM (Gemini / Groq kèm Failover)
    cloud_res = await asyncio.to_thread(
        generate_cloud_reply,
        system_prompt,
        extended_messages,
        0.7,
        not use_ollama,
    )

    if cloud_res.get("ok") and cloud_res.get("reply"):
        raw_cloud_reply = str(cloud_res["reply"]).strip()
        route_label = str(cloud_res["route"])

        async def _retry_cloud_no_cjk() -> str:
            retry_msgs = extended_messages + [
                {"role": "assistant", "content": raw_cloud_reply},
                {
                    "role": "user",
                    "content": "Chỉ trả lời bằng tiếng Việt, viết lại câu trả lời trên không dùng chữ tiếng Trung, xưng tôi và gọi bạn.",
                },
            ]
            res2 = await asyncio.to_thread(
                generate_cloud_reply,
                system_prompt,
                retry_msgs,
                0.2,
                not use_ollama,
            )
            return str(res2.get("reply") or "")

        reply_text = await sanitize_reply(raw_cloud_reply, retry_fn=_retry_cloud_no_cjk)
        append_chat_turn_fn(
            session_id=session_id,
            user_message=original_message,
            assistant_reply=reply_text,
            assistant_llm_content=reply_text,
            action=None,
            mqtt_published=False,
            route=route_label,
            web_searched=web_searched,
            sources=sources,
        )
        return {
            "reply": reply_text,
            "action": None,
            "mqtt_published": False,
            "session_id": session_id,
            "normalized_message": normalized_message,
            "route": route_label,
            "web_searched": web_searched,
            "sources": sources,
        }

    # Nếu OLLAMA_ENABLED=false -> tuyệt đối KHÔNG gọi Ollama fallback; báo lịch sự & cảnh báo terminal
    if not use_ollama:
        logger.warning(
            "[CLOUD-ONLY] Không thể xử lý câu hỏi vì OLLAMA_ENABLED=false và Cloud LLM không khả dụng (%s). "
            "Hãy kiểm tra GEMINI_API_KEY hoặc GROQ_API_KEY trong file .env.",
            cloud_res.get("reason") or "Chưa cấu hình API key",
        )
        append_chat_turn_fn(
            session_id=session_id,
            user_message=original_message,
            assistant_reply=CLOUD_ONLY_UNAVAILABLE_REPLY,
            assistant_llm_content=CLOUD_ONLY_UNAVAILABLE_REPLY,
            action=None,
            mqtt_published=False,
            route="cloud_unavailable",
            web_searched=web_searched,
            sources=sources,
        )
        return {
            "reply": CLOUD_ONLY_UNAVAILABLE_REPLY,
            "action": None,
            "mqtt_published": False,
            "session_id": session_id,
            "normalized_message": normalized_message,
            "route": "cloud_unavailable",
            "web_searched": web_searched,
            "sources": sources,
        }

    # Chuyển mượt về mô hình cục bộ qwen2.5:3b (temperature=0.35, top_p=0.85, repeat_penalty=1.15)
    try:
        raw_fallback = await asyncio.to_thread(
            call_local_fallback_llm,
            ollama_url,
            system_prompt,
            extended_messages,
            LOCAL_FALLBACK_MODEL,
            0.35,
        )
        if not raw_fallback:
            raise ValueError("qwen2.5:3b trả về chuỗi rỗng.")

        async def _retry_local_no_cjk() -> str:
            retry_msgs = extended_messages + [
                {"role": "assistant", "content": raw_fallback},
                {
                    "role": "user",
                    "content": "Chỉ trả lời bằng tiếng Việt, viết lại câu trả lời không dùng chữ tiếng Trung, xưng tôi và gọi bạn.",
                },
            ]
            return await asyncio.to_thread(
                call_local_fallback_llm,
                ollama_url,
                system_prompt,
                retry_msgs,
                LOCAL_FALLBACK_MODEL,
                0.2,
            )

        fallback_reply = await sanitize_reply(raw_fallback, retry_fn=_retry_local_no_cjk)
    except Exception as exc:
        logger.warning("Local fallback (%s) gặp lỗi: %s", LOCAL_FALLBACK_MODEL, exc)
        fallback_reply = default_fallback_reply

    append_chat_turn_fn(
        session_id=session_id,
        user_message=original_message,
        assistant_reply=fallback_reply,
        assistant_llm_content=fallback_reply,
        action=None,
        mqtt_published=False,
        route="local_fallback",
        web_searched=web_searched,
        sources=sources,
    )
    return {
        "reply": fallback_reply,
        "action": None,
        "mqtt_published": False,
        "session_id": session_id,
        "normalized_message": normalized_message,
        "route": "local_fallback",
        "web_searched": web_searched,
        "sources": sources,
    }
