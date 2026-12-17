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

from cloud_llm import generate_cloud_reply, load_cloud_config
from text_normalizer import normalize_user_input, strip_accents
from web_search import needs_web_search, search_web

logger = logging.getLogger("smart-home-backend.router")

LOCAL_FALLBACK_MODEL = os.getenv("OLLAMA_FALLBACK_MODEL", "qwen2.5:3b").strip() or "qwen2.5:3b"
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
    """Tóm tắt ngắn gọn 1 dòng trạng thái cảm biến hiện tại trong nhà cho System Prompt."""
    if not sensor_snapshot:
        return "Chưa có dữ liệu cảm biến."

    yard_temp = sensor_snapshot.get("yard", {}).get("temp", "--")
    kitchen_gas = sensor_snapshot.get("kitchen", {}).get("gas", 0)
    gas_note = "an toàn" if isinstance(kitchen_gas, (int, float)) and kitchen_gas < 300 else "cảnh báo"
    balcony_light = sensor_snapshot.get("balcony", {}).get("light", 0)
    living_light = sensor_snapshot.get("living_room", {}).get("light", 0)
    balcony_pir = "có người" if sensor_snapshot.get("balcony", {}).get("pir") else "yên tĩnh"
    living_pir = "có người" if sensor_snapshot.get("living_room", {}).get("pir") else "yên tĩnh"
    any_vibration = any(
        bool(vals.get("vibration")) and str(vals.get("vibration")).strip().lower() not in {"0", "false", "low", "none"}
        for vals in sensor_snapshot.values()
        if isinstance(vals, dict)
    )
    vib_note = "CẢNH BÁO RUNG CHẤN" if any_vibration else "ổn định"

    return (
        f"Sân: {yard_temp}°C | Bếp: khí gas={kitchen_gas} ({gas_note}) | "
        f"Ánh sáng (CDS): phòng khách={living_light}, ban công={balcony_light} | "
        f"Rung chấn (SW-420): {vib_note} | "
        f"Chuyển động: phòng khách={living_pir}, ban công={balcony_pir}"
    )


def build_extended_system_prompt(
    time_context_vi: str,
    sensor_snapshot: Dict[str, Dict[str, Any]],
    search_results: List[Dict[str, str]],
) -> str:
    """Xây dựng System Prompt cho Quản gia AI mở rộng (Cloud LLM & Local Fallback)."""
    sensor_summary = summarize_sensors_vi(sensor_snapshot)
    lines = [
        "Bạn là Trợ lý Quản gia AI thông minh, lịch thiệp, thân thiện và hiểu biết rộng của ngôi nhà Smart Home.",
        "Nhiệm vụ: Trò chuyện tự nhiên bằng tiếng Việt, giải đáp rõ ràng, chính xác và ngắn gọn mọi câu hỏi của người dùng (từ kiến thức điện tử, IoT, khoa học, đời sống, gợi ý phim/giải trí cho tới tin tức, thời tiết).",
        "QUY TẮC XƯNG HÔ & NGÔN NGỮ BẮT BUỘC:",
        "- Luôn tự xưng là \"tôi\" và gọi người dùng là \"bạn\" (phong thái thân thiện, lịch sự, ngang hàng như người bạn đồng hành công nghệ).",
        "- CẤM TUYỆT ĐỐI các từ xưng hô: \"con\", \"cha\", \"mẹ\", \"bố\", \"ngài\", \"chủ nhân\", \"thưa ông\", \"thưa bà\".",
        "- CHỈ dùng 100% tiếng Việt tự nhiên, tuyệt đối KHÔNG chèn bất kỳ ký tự tiếng Trung (chữ Hán) nào.",
        "- Trong chế độ trò chuyện mở rộng này, hãy trả lời bằng văn bản tiếng Việt tự nhiên (không dùng thuật ngữ nội bộ hệ thống như MQTT Broker hay sensor_cache) và TUYỆT ĐỐI KHÔNG xuất chuỗi JSON gọi tool.",
        f"[Ngữ cảnh thực tế] {time_context_vi}. Cảm biến tại nhà: {sensor_summary}.",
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
    execute_tool_fn: Callable[[Dict[str, Any], str, str, str], Awaitable[Dict[str, Any]]],
    append_chat_turn_fn: Callable[..., None],
    default_fallback_reply: str,
) -> Dict[str, Any]:
    """Điều phối toàn bộ luồng Hybrid Router 3 bước cho POST /api/chat."""
    # --------------------------------------------------------------------------
    # Bước A: Chuẩn hóa câu đầu vào & phân loại nhanh ý định
    # --------------------------------------------------------------------------
    norm = normalize_user_input(raw_message)
    original_message = norm["original"] or raw_message.strip()
    normalized_message = norm["normalized"] or original_message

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
    # Bước B: Luồng Local IoT (smart-butler) — tốc độ & riêng tư
    # --------------------------------------------------------------------------
    if iot_candidate:
        ollama_iot_messages = iot_history_messages + [
            {"role": "user", "content": f"[{time_context_vi}]\n{normalized_message}"}
        ]

        def _call_iot_butler() -> str:
            resp = requests.post(
                f"{ollama_url}/api/chat",
                json={
                    "model": iot_model,
                    "messages": ollama_iot_messages,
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
            res2 = await asyncio.to_thread(generate_cloud_reply, system_prompt, retry_msgs, 0.2)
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
