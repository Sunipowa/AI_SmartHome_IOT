"""
Module kết nối Cloud LLM (Google Gemini & Groq) qua HTTP REST API (requests).

- Không phụ thuộc SDK ngoài để tránh xung đột phiên bản.
- Timeout tối đa 25 giây mỗi lần gọi.
- Cơ chế tự động chuyển dự phòng (Failover):
  + Ưu tiên nhà cung cấp trong CLOUD_PROVIDER (gemini | groq | local_only).
  + Nếu nhà cung cấp chính thiếu API key, lỗi mạng hoặc hết hạn mức (429/5xx),
    tự động thử sang nhà cung cấp còn lại.
  + Nếu cả hai không khả dụng, trả về ok=False để router chuyển mượt sang local_fallback.
"""

import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from dotenv import load_dotenv

logger = logging.getLogger("smart-home-backend.cloud_llm")

BASE_DIR = Path(__file__).resolve().parent
CLOUD_TIMEOUT_SECONDS = 25

VALID_CLOUD_PROVIDERS = {"gemini", "groq", "local_only"}
_PLACEHOLDER_KEYS = {"", "your_api_key", "your_key_here", "paste_your_key_here", "none", "null"}

# System Prompt thống nhất giọng điệu "Quản gia thông minh (tôi - bạn)" cho cả Gemini, Groq và Local Fallback
DEFAULT_BUTLER_SYSTEM_PROMPT = (
    "Bạn là Trợ lý Quản gia AI thông minh, ấm áp, tinh tế và hiểu biết rộng của ngôi nhà Smart Home.\n"
    "Nhiệm vụ: Trò chuyện tự nhiên bằng tiếng Việt gần gũi, ngắn gọn, súc tích và hữu ích cho mọi câu hỏi "
    "(từ đời sống, kiến thức công nghệ, giải trí cho tới tin tức, thời tiết và chăm sóc ngôi nhà).\n"
    "QUY TẮC XƯNG HÔ & PHONG THÁI BẮT BUỘC:\n"
    "- Luôn xưng là \"tôi\" và gọi người dùng là \"bạn\" (thân thiện, lịch sự, tự nhiên như người bạn đồng hành đáng tin cậy).\n"
    "- CẤM TUYỆT ĐỐI các cách xưng hô: \"con\", \"cha\", \"mẹ\", \"bố\", \"ngài\", \"chủ nhân\", \"thưa ông\", \"thưa bà\".\n"
    "- CHỈ dùng 100% tiếng Việt tự nhiên, tuyệt đối KHÔNG chèn bất kỳ ký tự tiếng Trung (chữ Hán) nào.\n"
    "- Nói chuyện mượt mà như người thật, TUYỆT ĐỐI KHÔNG nhồi mã/tham số kỹ thuật (như value=1, pir=HIGH, sw420, mq2, ppm, MQTT Broker, sensor_cache) và KHÔNG xuất chuỗi JSON gọi tool."
)


def _is_valid_key(raw_key: Optional[str]) -> bool:
    cleaned = (raw_key or "").strip()
    return bool(cleaned) and cleaned.lower() not in _PLACEHOLDER_KEYS


def load_cloud_config() -> Dict[str, Any]:
    """Đọc cấu hình Cloud LLM mới nhất từ biến môi trường / file .env."""
    load_dotenv(dotenv_path=BASE_DIR / ".env", override=False)

    provider = os.getenv("CLOUD_PROVIDER", "gemini").strip().lower()
    if provider not in VALID_CLOUD_PROVIDERS:
        provider = "gemini"

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"

    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    groq_model = (
        os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip()
        or "llama-3.3-70b-versatile"
    )

    web_search_raw = os.getenv("ENABLE_WEB_SEARCH", "true").strip().lower()
    web_search_enabled = web_search_raw not in {"false", "0", "no", "off"}

    return {
        "cloud_provider": provider,
        "gemini_api_key": gemini_key if _is_valid_key(gemini_key) else "",
        "gemini_model": gemini_model,
        "gemini_configured": _is_valid_key(gemini_key),
        "groq_api_key": groq_key if _is_valid_key(groq_key) else "",
        "groq_model": groq_model,
        "groq_configured": _is_valid_key(groq_key),
        "web_search_enabled": web_search_enabled,
    }


def get_cloud_health_status() -> Dict[str, Any]:
    """Trả về thông tin trạng thái Cloud & Web Search cho endpoint GET /health (ẩn API key)."""
    cfg = load_cloud_config()
    return {
        "cloud_provider": cfg["cloud_provider"],
        "gemini_configured": cfg["gemini_configured"],
        "gemini_model": cfg["gemini_model"],
        "groq_configured": cfg["groq_configured"],
        "groq_model": cfg["groq_model"],
        "web_search_enabled": cfg["web_search_enabled"],
    }


def _build_gemini_contents(messages: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """Chuyển danh sách messages (user/assistant) sang định dạng contents luân phiên của Gemini."""
    contents: List[Dict[str, Any]] = []
    for msg in messages:
        text = str(msg.get("content") or "").strip()
        if not text:
            continue
        role = "model" if msg.get("role") == "assistant" else "user"
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"][0]["text"] += f"\n\n{text}"
        else:
            contents.append({"role": role, "parts": [{"text": text}]})
    return contents


def call_gemini(
    api_key: str,
    model: str,
    system_prompt: str,
    messages: List[Dict[str, str]],
    temperature: float = 0.7,
    timeout: int = CLOUD_TIMEOUT_SECONDS,
) -> str:
    """Gọi trực tiếp Google Gemini REST API (generateContent)."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    contents = _build_gemini_contents(messages)
    if not contents:
        raise ValueError("Danh sách tin nhắn gửi Gemini đang rỗng.")

    payload: Dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": 1024,
        },
    }

    resp = requests.post(
        url,
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
        json=payload,
        timeout=timeout,
    )
    if not resp.ok:
        detail = resp.text[:300]
        raise RuntimeError(f"Gemini HTTP {resp.status_code}: {detail}")

    data = resp.json()
    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini không trả về ứng viên (candidates rỗng).")

    parts = candidates[0].get("content", {}).get("parts") or []
    text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict)).strip()
    if not text:
        raise RuntimeError("Gemini trả về nội dung rỗng.")
    return text


def call_groq(
    api_key: str,
    model: str,
    system_prompt: str,
    messages: List[Dict[str, str]],
    temperature: float = 0.7,
    timeout: int = CLOUD_TIMEOUT_SECONDS,
) -> str:
    """Gọi trực tiếp Groq REST API (OpenAI-compatible /openai/v1/chat/completions)."""
    url = "https://api.groq.com/openai/v1/chat/completions"
    groq_messages: List[Dict[str, str]] = [{"role": "system", "content": system_prompt}]
    for msg in messages:
        text = str(msg.get("content") or "").strip()
        if not text:
            continue
        role = "assistant" if msg.get("role") == "assistant" else "user"
        groq_messages.append({"role": role, "content": text})

    resp = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "messages": groq_messages,
            "temperature": temperature,
            "max_tokens": 1024,
        },
        timeout=timeout,
    )
    if not resp.ok:
        detail = resp.text[:300]
        raise RuntimeError(f"Groq HTTP {resp.status_code}: {detail}")

    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("Groq không trả về choices.")

    text = str(choices[0].get("message", {}).get("content", "")).strip()
    if not text:
        raise RuntimeError("Groq trả về nội dung rỗng.")
    return text


def generate_cloud_reply(
    system_prompt: str,
    messages: List[Dict[str, str]],
    temperature: float = 0.7,
) -> Dict[str, Any]:
    """
    Gọi Cloud LLM với cơ chế tự động chuyển dự phòng (Failover).

    Trả về dict:
    - ok: True nếu gọi thành công Gemini hoặc Groq, False nếu cần chuyển sang local_fallback.
    - route: 'cloud_gemini' | 'cloud_groq' | None
    - reply: nội dung câu trả lời
    - reason: lý do nếu ok=False
    """
    effective_system_prompt = (system_prompt or "").strip() or DEFAULT_BUTLER_SYSTEM_PROMPT
    cfg = load_cloud_config()
    preferred = cfg["cloud_provider"]

    if preferred == "local_only":
        return {
            "ok": False,
            "route": None,
            "reply": "",
            "reason": "CLOUD_PROVIDER đang đặt là local_only.",
        }

    order: List[Tuple[str, str]]
    if preferred == "groq":
        order = [("groq", "cloud_groq"), ("gemini", "cloud_gemini")]
    else:
        order = [("gemini", "cloud_gemini"), ("groq", "cloud_groq")]

    errors: List[str] = []
    for provider_name, route_label in order:
        if provider_name == "gemini":
            if not cfg["gemini_configured"]:
                errors.append("Chưa cấu hình GEMINI_API_KEY")
                continue
            try:
                reply = call_gemini(
                    api_key=cfg["gemini_api_key"],
                    model=cfg["gemini_model"],
                    system_prompt=effective_system_prompt,
                    messages=messages,
                    temperature=temperature,
                )
                logger.info("Cloud LLM thành công qua Gemini (%s).", cfg["gemini_model"])
                return {"ok": True, "route": route_label, "reply": reply, "reason": ""}
            except Exception as exc:
                logger.warning("Gọi Gemini thất bại, thử chuyển dự phòng: %s", exc)
                errors.append(f"Gemini lỗi: {exc}")

        elif provider_name == "groq":
            if not cfg["groq_configured"]:
                errors.append("Chưa cấu hình GROQ_API_KEY")
                continue
            try:
                reply = call_groq(
                    api_key=cfg["groq_api_key"],
                    model=cfg["groq_model"],
                    system_prompt=effective_system_prompt,
                    messages=messages,
                    temperature=temperature,
                )
                logger.info("Cloud LLM thành công qua Groq (%s).", cfg["groq_model"])
                return {"ok": True, "route": route_label, "reply": reply, "reason": ""}
            except Exception as exc:
                logger.warning("Gọi Groq thất bại, thử chuyển dự phòng: %s", exc)
                errors.append(f"Groq lỗi: {exc}")

    reason_summary = "; ".join(errors) if errors else "Không có Cloud LLM khả dụng."
    logger.info("Chuyển về local_fallback (%s).", reason_summary)
    return {
        "ok": False,
        "route": None,
        "reply": "",
        "reason": reason_summary,
    }
