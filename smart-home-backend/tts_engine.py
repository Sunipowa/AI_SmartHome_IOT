"""
Bộ tổng hợp giọng nói tự nhiên Neural TTS (Edge TTS) cho Smart Home.

- Không chiếm dụng GPU cục bộ.
- Hỗ trợ 2 giọng tiếng Việt tự nhiên:
  + vi-VN-NamMinhNeural (mặc định — giọng nam trầm ấm kiểu quản gia)
  + vi-VN-HoaiMyNeural  (giọng nữ tự nhiên, nhẹ nhàng)
- Timeout cứng 12 giây; trả về dữ liệu MP3 (audio/mpeg).
"""

import asyncio
import logging
import re
import socket
from typing import AsyncGenerator, Dict, Set, Union

import aiohttp
import edge_tts

logger = logging.getLogger("smart-home-backend.tts")

DEFAULT_VOICE = "vi-VN-NamMinhNeural"
SUPPORTED_VOICES: Set[str] = {
    "vi-VN-NamMinhNeural",
    "vi-VN-HoaiMyNeural",
}
DEFAULT_RATE = "+5%"
TTS_TIMEOUT_SECONDS = 12.0

_VOICE_ALIASES: Dict[str, str] = {
    "nam": "vi-VN-NamMinhNeural",
    "namminh": "vi-VN-NamMinhNeural",
    "vi-vn-namminhneural": "vi-VN-NamMinhNeural",
    "nu": "vi-VN-HoaiMyNeural",
    "hoaimy": "vi-VN-HoaiMyNeural",
    "vi-vn-hoaimyneural": "vi-VN-HoaiMyNeural",
}

_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]+")
_RATE_RE = re.compile(r"^[+-]\d{1,2}%$")


def normalize_voice(voice: str | None) -> str:
    cleaned = (voice or "").strip()
    if not cleaned:
        return DEFAULT_VOICE
    if cleaned in SUPPORTED_VOICES:
        return cleaned
    alias = _VOICE_ALIASES.get(cleaned.lower())
    return alias if alias else DEFAULT_VOICE


def normalize_rate(rate: Union[str, int, float, None]) -> str:
    """Chuẩn hóa tốc độ đọc về định dạng Edge TTS ('+5%', '-10%', '+0%')."""
    if rate is None:
        return DEFAULT_RATE
    if isinstance(rate, (int, float)) and not isinstance(rate, bool):
        # Cho phép truyền hệ số (vd 1.05 -> '+5%', 0.9 -> '-10%')
        pct = round((float(rate) - 1.0) * 100) if 0.5 <= float(rate) <= 2.0 else round(float(rate))
        pct = max(-30, min(50, pct))
        return f"+{pct}%" if pct >= 0 else f"{pct}%"

    text = str(rate).strip()
    if _RATE_RE.match(text):
        return text
    try:
        val = float(text.rstrip("%"))
        return normalize_rate(val)
    except ValueError:
        return DEFAULT_RATE


def clean_text_for_tts(raw_text: str) -> str:
    """
    Làm sạch và chuẩn hóa văn bản tiếng Việt trước khi đọc Neural TTS:
    - Bỏ code block, JSON, link URL, ký tự markdown, emoji.
    - Chuyển ký hiệu (°C, %, ppm, TP.HCM...) sang cách đọc tiếng Việt tự nhiên.
    """
    if not raw_text:
        return ""

    text = str(raw_text)

    # 1. Loại bỏ block code / JSON tool thô / link URL
    text = re.sub(r"```[\s\S]*?```", " ", text)
    text = re.sub(r"\{[^{}]*\"tool\"[^{}]*\}", " ", text)
    text = re.sub(r"\[([^\]]+)\]\(https?://[^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", " ", text)

    # 2. Chuyển đổi đơn vị & viết tắt sang văn nói tự nhiên
    text = re.sub(r"\bTP\.?\s*HCM\b", "Thành phố Hồ Chí Minh", text, flags=re.IGNORECASE)
    text = re.sub(r"(\d)\s*(?:°\s*C|℃)\b", r"\1 độ C", text, flags=re.IGNORECASE)
    text = re.sub(r"(?:°\s*C|℃)", " độ C ", text, flags=re.IGNORECASE)
    text = re.sub(r"(\d)\s*°\s*F\b", r"\1 độ F", text, flags=re.IGNORECASE)
    text = re.sub(r"(\d)\s*%", r"\1 phần trăm", text)
    text = text.replace("%", " phần trăm ")
    text = re.sub(r"\bppm\b", "pê pê mờ", text, flags=re.IGNORECASE)
    text = re.sub(r"\blux\b", "lắc", text, flags=re.IGNORECASE)
    text = re.sub(r"\bmqtt(?:\s+broker)?\b", "hệ thống thiết bị", text, flags=re.IGNORECASE)

    # 3. Loại bỏ ký tự markdown & dấu ngoặc kỹ thuật
    text = _EMOJI_RE.sub(" ", text)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"[*_#~>|\\\[\]{}]", " ", text)

    # 4. Gom khoảng trắng và dấu câu thừa
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


async def synthesize_speech_mp3(
    text: str,
    voice: str = DEFAULT_VOICE,
    rate: Union[str, int, float, None] = DEFAULT_RATE,
    timeout_seconds: float = TTS_TIMEOUT_SECONDS,
) -> bytes:
    """Sinh audio MP3 (bytes) từ văn bản tiếng Việt bằng edge-tts trong giới hạn timeout."""
    cleaned = clean_text_for_tts(text)
    if not cleaned:
        raise ValueError("Nội dung văn bản đọc sau khi làm sạch đang rỗng.")

    chosen_voice = normalize_voice(voice)
    chosen_rate = normalize_rate(rate)

    async def _stream_audio() -> bytes:
        connector = aiohttp.TCPConnector(family=socket.AF_INET)
        try:
            communicate = edge_tts.Communicate(
                text=cleaned,
                voice=chosen_voice,
                rate=chosen_rate,
                connector=connector,
                connect_timeout=8,
                receive_timeout=10,
            )
            chunks = bytearray()
            async for chunk in communicate.stream():
                if chunk.get("type") == "audio":
                    data = chunk.get("data")
                    if data:
                        chunks.extend(data)
            return bytes(chunks)
        finally:
            await connector.close()

    audio_bytes = await asyncio.wait_for(_stream_audio(), timeout=timeout_seconds)
    if not audio_bytes:
        raise RuntimeError("Edge TTS không trả về dữ liệu âm thanh.")

    logger.debug(
        "Neural TTS OK: voice=%s rate=%s len=%d bytes",
        chosen_voice,
        chosen_rate,
        len(audio_bytes),
    )
    return audio_bytes


async def stream_speech_mp3(
    text: str,
    voice: str = DEFAULT_VOICE,
    rate: Union[str, int, float, None] = DEFAULT_RATE,
) -> AsyncGenerator[bytes, None]:
    """Stream từng chunk MP3 trực tiếp từ edge-tts để phát nhanh hơn (giảm độ trễ câu đầu)."""
    cleaned = clean_text_for_tts(text)
    if not cleaned:
        raise ValueError("Nội dung văn bản đọc sau khi làm sạch đang rỗng.")

    chosen_voice = normalize_voice(voice)
    chosen_rate = normalize_rate(rate)
    connector = aiohttp.TCPConnector(family=socket.AF_INET)
    try:
        communicate = edge_tts.Communicate(
            text=cleaned,
            voice=chosen_voice,
            rate=chosen_rate,
            connector=connector,
            connect_timeout=8,
            receive_timeout=10,
        )
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio":
                data = chunk.get("data")
                if data:
                    yield data
    finally:
        await connector.close()
