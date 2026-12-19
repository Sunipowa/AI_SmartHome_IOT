"""
Bộ tổng hợp giọng nói tự nhiên Neural TTS (Edge TTS + dự phòng Google TTS) cho Smart Home.

- Không chiếm dụng GPU cục bộ.
- Hỗ trợ 2 giọng tiếng Việt tự nhiên:
  + vi-VN-NamMinhNeural (mặc định — giọng nam trầm ấm kiểu quản gia)
  + vi-VN-HoaiMyNeural  (giọng nữ tự nhiên, nhẹ nhàng)
- Làm sạch toàn diện văn bản tiếng Việt (bỏ Markdown, code, URL, HTML, emoji, ký tự điều khiển),
  tự tách đoạn theo câu/độ dài cho văn bản dài, xác thực MP3 hợp lệ, và tự động dự phòng sang
  Google TTS (gTTS) khi Microsoft Edge TTS bị giới hạn IP / ConnectionClosedBeforeAudio / timeout.
"""

import asyncio
import io
import logging
import re
from typing import AsyncGenerator, Dict, List, Optional, Set, Tuple, Union

import edge_tts

try:
    from gtts import gTTS as _GoogleTTS
    HAS_GTTS = True
except ImportError:
    _GoogleTTS = None
    HAS_GTTS = False

logger = logging.getLogger("smart-home-backend.tts")

DEFAULT_VOICE = "vi-VN-NamMinhNeural"
ALTERNATE_VOICE = "vi-VN-HoaiMyNeural"
SUPPORTED_VOICES: Set[str] = {
    "vi-VN-NamMinhNeural",
    "vi-VN-HoaiMyNeural",
}
DEFAULT_RATE = "+5%"
TTS_TIMEOUT_SECONDS = 15.0
EDGE_FAST_BUDGET_SECONDS = 4.2
FIRST_CHUNK_TIMEOUT_SECONDS = 6.0
HEDGE_DELAY_SECONDS = 2.0
GTTS_TIMEOUT_SECONDS = 10.0

# Chia nhỏ câu dài để Edge TTS phản hồi nhanh, ổn định và không bị ngắt kết nối giữa chừng
MAX_CHUNK_CHARS = 240
MAX_TOTAL_CHARS = 2400
MIN_VALID_MP3_BYTES = 128

_VOICE_ALIASES: Dict[str, str] = {
    "nam": "vi-VN-NamMinhNeural",
    "namminh": "vi-VN-NamMinhNeural",
    "vi-vn-namminhneural": "vi-VN-NamMinhNeural",
    "nu": "vi-VN-HoaiMyNeural",
    "hoaimy": "vi-VN-HoaiMyNeural",
    "vi-vn-hoaimyneural": "vi-VN-HoaiMyNeural",
}

_CONTROL_CHARS_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\u20e3]+"
)
_EMOJI_RE = re.compile(
    r"[\U0001F000-\U0001FAFF\U0001FB00-\U0001FBFF\U000E0020-\U000E007F"
    r"\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]+"
)
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_RATE_RE = re.compile(r"^[+-]\d{1,2}%$")
_HAS_WORD_CHAR_RE = re.compile(r"[^\W_]", re.UNICODE)


def normalize_voice(voice: Optional[str]) -> str:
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
    if not text:
        return DEFAULT_RATE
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
    - Bỏ ký tự điều khiển, zero-width, code block, JSON tool, link URL, thẻ HTML,
      ký tự Markdown (**, #, backticks, list bullets...) và emoji.
    - Chuyển ký hiệu (°C, %, ppm, TP.HCM...) sang cách đọc tiếng Việt tự nhiên.
    - Trả về chuỗi rỗng nếu sau khi làm sạch không còn ký tự đọc được.
    """
    if not raw_text:
        return ""

    text = str(raw_text)

    # 1. Loại bỏ ký tự điều khiển & ký tự vô hình (ngăn lỗi XML/SSML ở Edge TTS)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL_CHARS_RE.sub(" ", text)

    # 2. Loại bỏ block code / JSON tool thô / ảnh & link Markdown / URL / thẻ HTML
    text = re.sub(r"```[\s\S]*?```", " ", text)
    text = text.replace("```", " ")
    text = re.sub(r"\{[^{}]*\"tool\"[^{}]*\}", " ", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^\]]+)\]\((?:https?://|/)[^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\bwww\.\S+", " ", text, flags=re.IGNORECASE)
    text = _HTML_TAG_RE.sub(" ", text)

    # 3. Chuẩn hóa dòng Markdown (tiêu đề, gạch đầu dòng, đường kẻ ngang)
    text = re.sub(r"(?m)^\s*[-_=*]{3,}\s*$", " ", text)
    text = re.sub(r"(?m)^\s*#{1,6}\s+", "", text)
    text = re.sub(r"(?m)^\s*>\s*", "", text)
    text = re.sub(r"(?m)^\s*[-*+•●▪▫◦◆◇►▶✓✔✗✘★☆]+\s+", "", text)

    # 4. Chuyển đổi đơn vị & viết tắt sang văn nói tự nhiên
    text = re.sub(r"\bTP\.?\s*HCM\b", "Thành phố Hồ Chí Minh", text, flags=re.IGNORECASE)
    text = re.sub(r"(\d)\s*(?:°\s*C|℃)\b", r"\1 độ C", text, flags=re.IGNORECASE)
    text = re.sub(r"(?:°\s*C|℃)", " độ C ", text, flags=re.IGNORECASE)
    text = re.sub(r"(\d)\s*°\s*F\b", r"\1 độ F", text, flags=re.IGNORECASE)
    text = re.sub(r"(\d)\s*%", r"\1 phần trăm", text)
    text = text.replace("%", " phần trăm ")
    text = re.sub(r"\bppm\b", "pê pê mờ", text, flags=re.IGNORECASE)
    text = re.sub(r"\blux\b", "lắc", text, flags=re.IGNORECASE)
    text = re.sub(r"\bmqtt(?:\s+broker)?\b", "hệ thống thiết bị", text, flags=re.IGNORECASE)

    # 5. Chuyển xuống dòng thành ngắt câu nhẹ để đọc tự nhiên & tách đoạn tốt
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    joined_parts: List[str] = []
    for ln in lines:
        if ln[-1] not in ".!?…,;:":
            joined_parts.append(f"{ln}.")
        else:
            joined_parts.append(ln)
    text = " ".join(joined_parts)

    # 6. Loại bỏ emoji, inline backticks và ký tự Markdown / kỹ thuật còn sót
    text = _EMOJI_RE.sub(" ", text)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"[*_#~>|\\\[\]{}`•●▪▫◦◆◇►▶✓✔✗✘★☆]", " ", text)
    text = re.sub(r"[-–—]{2,}", " ", text)
    text = re.sub(r"={2,}", " ", text)

    # 7. Gom khoảng trắng và dấu câu thừa
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    text = re.sub(r"([.!?])\1+", r"\1", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"^[\s,.;:!?\-–—]+", "", text).strip()
    text = re.sub(r"[\-–—]+$", "", text).strip()

    # 8. Đảm bảo có ít nhất 1 ký tự chữ/số đọc được (tránh gửi chuỗi chỉ có dấu câu gây treo Edge TTS)
    if not text or not _HAS_WORD_CHAR_RE.search(text):
        return ""

    return text


def _split_long_segment(segment: str, max_chars: int) -> List[str]:
    """Tách đoạn quá dài theo dấu phẩy/hai chấm hoặc ranh giới từ, không cắt giữa từ."""
    seg = segment.strip()
    if not seg:
        return []
    if len(seg) <= max_chars:
        return [seg]

    # Ưu tiên tách theo dấu phẩy / dấu hai chấm
    clauses = [c.strip() for c in re.split(r"(?<=[,:])\s+", seg) if c.strip()]
    if len(clauses) > 1:
        packed: List[str] = []
        current = ""
        for clause in clauses:
            if len(clause) > max_chars:
                if current:
                    packed.append(current)
                    current = ""
                packed.extend(_split_by_words(clause, max_chars))
            elif not current:
                current = clause
            elif len(current) + 1 + len(clause) <= max_chars:
                current = f"{current} {clause}"
            else:
                packed.append(current)
                current = clause
        if current:
            packed.append(current)
        return packed

    return _split_by_words(seg, max_chars)


def _split_by_words(text: str, max_chars: int) -> List[str]:
    words = text.split()
    chunks: List[str] = []
    current = ""
    for word in words:
        if len(word) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            for i in range(0, len(word), max_chars):
                part = word[i : i + max_chars].strip()
                if part:
                    chunks.append(part)
        elif not current:
            current = word
        elif len(current) + 1 + len(word) <= max_chars:
            current = f"{current} {word}"
        else:
            chunks.append(current)
            current = word
    if current:
        chunks.append(current)
    return chunks


def split_text_for_tts(
    cleaned_text: str,
    max_chars: int = MAX_CHUNK_CHARS,
    max_total_chars: int = MAX_TOTAL_CHARS,
) -> List[str]:
    """
    Tách văn bản đã làm sạch thành các đoạn ngắn hợp lệ theo ranh giới câu/độ dài.
    Đảm bảo không bao giờ trả về đoạn rỗng hoặc đoạn chỉ chứa dấu câu.
    """
    text = (cleaned_text or "").strip()
    if not text or not _HAS_WORD_CHAR_RE.search(text):
        return []

    if max_total_chars > 0 and len(text) > max_total_chars:
        truncated = text[:max_total_chars]
        # Cắt đẹp tại dấu kết câu hoặc khoảng trắng gần nhất
        last_sent = max(truncated.rfind("."), truncated.rfind("!"), truncated.rfind("?"))
        if last_sent >= int(max_total_chars * 0.6):
            text = truncated[: last_sent + 1].strip()
        else:
            last_space = truncated.rfind(" ")
            text = (truncated[:last_space] if last_space > 0 else truncated).strip()

    if len(text) <= max_chars:
        return [text]

    sentences = [s.strip() for s in re.split(r"(?<=[.!?…;])\s+", text) if s.strip()]
    chunks: List[str] = []
    current = ""

    for sent in sentences:
        if not _HAS_WORD_CHAR_RE.search(sent):
            continue
        if len(sent) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(_split_long_segment(sent, max_chars))
        elif not current:
            current = sent
        elif len(current) + 1 + len(sent) <= max_chars:
            current = f"{current} {sent}"
        else:
            chunks.append(current)
            current = sent

    if current:
        chunks.append(current)

    return [c for c in chunks if c and _HAS_WORD_CHAR_RE.search(c)]


def _strip_id3v2_header(mp3_bytes: bytes) -> bytes:
    """Loại bỏ header ID3v2 ở các đoạn nối tiếp để file MP3 ghép liền mạch."""
    if len(mp3_bytes) >= 10 and mp3_bytes[:3] == b"ID3":
        size = (
            ((mp3_bytes[6] & 0x7F) << 21)
            | ((mp3_bytes[7] & 0x7F) << 14)
            | ((mp3_bytes[8] & 0x7F) << 7)
            | (mp3_bytes[9] & 0x7F)
        )
        offset = 10 + size
        if offset < len(mp3_bytes):
            return mp3_bytes[offset:]
    return mp3_bytes


def is_valid_mp3_bytes(data: Union[bytes, bytearray, None]) -> bool:
    """Kiểm tra dữ liệu MP3 hợp lệ (đủ kích thước và có ID3 hoặc MPEG frame sync)."""
    if not data or len(data) < MIN_VALID_MP3_BYTES:
        return False
    head = bytes(data[:32])
    if head.startswith(b"ID3"):
        return True
    for idx in range(len(head) - 1):
        if head[idx] == 0xFF and (head[idx + 1] & 0xE0) == 0xE0:
            return True
    return False


def _concat_mp3_chunks(parts: List[bytes]) -> bytes:
    if not parts:
        return b""
    if len(parts) == 1:
        return parts[0]
    merged = bytearray(parts[0])
    for part in parts[1:]:
        if part:
            merged.extend(_strip_id3v2_header(part))
    return bytes(merged)


def _build_voice_attempt_plan(chosen_voice: str) -> List[str]:
    """Ưu tiên giọng chính; nếu lỗi hoặc kẹt CDN mới chuyển giọng dự phòng."""
    alt_voice = ALTERNATE_VOICE if chosen_voice == DEFAULT_VOICE else DEFAULT_VOICE
    return [chosen_voice, alt_voice]


def _synthesize_gtts_sync(chunks: List[str]) -> bytes:
    """Tầng dự phòng Google TTS (gTTS tiếng Việt) cực ổn định khi Microsoft Edge TTS ngắt kết nối."""
    if not HAS_GTTS or _GoogleTTS is None:
        raise RuntimeError("Thư viện gTTS chưa được cài đặt.")
    parts: List[bytes] = []
    for chunk_text in chunks:
        buf = io.BytesIO()
        tts = _GoogleTTS(text=chunk_text, lang="vi", slow=False)
        tts.write_to_fp(buf)
        data = buf.getvalue()
        if not is_valid_mp3_bytes(data):
            raise RuntimeError("gTTS trả về dữ liệu âm thanh rỗng hoặc không hợp lệ.")
        parts.append(data)
    merged = _concat_mp3_chunks(parts)
    if not is_valid_mp3_bytes(merged):
        raise RuntimeError("gTTS trả về âm thanh ghép không hợp lệ.")
    return merged


async def _fetch_mp3_once(cleaned_chunk: str, target_voice: str, chosen_rate: str) -> Tuple[str, bytes]:
    communicate = edge_tts.Communicate(
        text=cleaned_chunk,
        voice=target_voice,
        rate=chosen_rate,
        connect_timeout=3,
        receive_timeout=5,
    )
    chunks = bytearray()
    async for chunk in communicate.stream():
        if chunk.get("type") == "audio":
            data = chunk.get("data")
            if data:
                chunks.extend(data)
    audio = bytes(chunks)
    if not is_valid_mp3_bytes(audio):
        raise RuntimeError("Edge TTS không trả về dữ liệu MP3 hợp lệ.")
    return target_voice, audio


async def _synthesize_edge_chunk(
    cleaned_chunk: str,
    attempt_voices: List[str],
    chosen_rate: str,
    budget_seconds: float,
) -> Tuple[str, bytes]:
    """Tổng hợp 1 đoạn qua Microsoft Edge TTS với Hedged Retry và dọn task sạch sẽ."""
    pending: Set[asyncio.Task] = set()
    task_voices: Dict[asyncio.Task, str] = {}
    last_exc: Optional[Exception] = None
    loop = asyncio.get_running_loop()
    edge_deadline = loop.time() + max(2.5, budget_seconds)

    async def _cancel_and_drain() -> None:
        to_cancel = [t for t in list(pending) if not t.done()]
        for t in to_cancel:
            t.cancel()
        if to_cancel:
            await asyncio.gather(*to_cancel, return_exceptions=True)
        pending.clear()

    try:
        for idx, target_voice in enumerate(attempt_voices):
            task = asyncio.create_task(_fetch_mp3_once(cleaned_chunk, target_voice, chosen_rate))
            pending.add(task)
            task_voices[task] = target_voice
            is_last = idx == len(attempt_voices) - 1
            remaining_edge = max(0.3, edge_deadline - loop.time())
            wait_step = remaining_edge if is_last else min(HEDGE_DELAY_SECONDS, remaining_edge)

            while pending:
                done, pending = await asyncio.wait(
                    pending,
                    timeout=wait_step,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not done:
                    break

                for finished in done:
                    failed_voice = task_voices.get(finished, target_voice)
                    try:
                        used_voice, audio_bytes = finished.result()
                        if is_valid_mp3_bytes(audio_bytes):
                            await _cancel_and_drain()
                            return used_voice, audio_bytes
                        last_exc = RuntimeError(
                            f"Edge TTS (voice={used_voice}) trả về MP3 không hợp lệ ({len(audio_bytes)} bytes)."
                        )
                    except Exception as exc:
                        last_exc = exc
                        logger.warning(
                            "Edge Neural TTS (voice=%s) thất bại: %s: %s",
                            failed_voice,
                            type(exc).__name__,
                            exc,
                        )

                if not pending:
                    break
                remaining_after = edge_deadline - loop.time()
                if remaining_after <= 0.25:
                    break
                wait_step = remaining_after if is_last else min(HEDGE_DELAY_SECONDS, remaining_after)
    finally:
        await _cancel_and_drain()

    if last_exc is not None:
        raise last_exc
    raise asyncio.TimeoutError(
        f"Edge Neural TTS quá thời gian chờ ({budget_seconds:.1f}s) cho đoạn {len(cleaned_chunk)} ký tự."
    )


async def synthesize_speech_mp3_with_meta(
    text: str,
    voice: Optional[str] = DEFAULT_VOICE,
    rate: Union[str, int, float, None] = DEFAULT_RATE,
    timeout_seconds: float = TTS_TIMEOUT_SECONDS,
) -> Tuple[bytes, str, str]:
    """
    Sinh audio MP3 (bytes) tiếng Việt kèm metadata `(mp3_bytes, engine_used, voice_used)`:
    - Làm sạch văn bản và tự tách đoạn theo câu/độ dài cho văn bản dài.
    - Tầng 1: Microsoft Edge Neural TTS (Hedged Retry, cùng giọng xuyên suốt các đoạn).
    - Tầng 2: Tự động chuyển mượt sang Google TTS (gTTS tiếng Việt) nếu Edge bị giới hạn IP/ngắt kết nối.
    """
    cleaned = clean_text_for_tts(text)
    chunks = split_text_for_tts(cleaned)
    if not chunks:
        raise ValueError("Nội dung văn bản đọc sau khi làm sạch đang rỗng.")

    chosen_voice = normalize_voice(voice)
    chosen_rate = normalize_rate(rate)
    attempt_voices = _build_voice_attempt_plan(chosen_voice)

    last_exc: Optional[Exception] = None
    edge_parts: List[bytes] = []
    locked_voice: Optional[str] = None
    loop = asyncio.get_running_loop()
    edge_total_budget = min(max(timeout_seconds - 4.0, EDGE_FAST_BUDGET_SECONDS), 10.0)
    edge_overall_deadline = loop.time() + edge_total_budget

    # Tầng 1: Microsoft Edge Neural TTS
    try:
        for chunk_idx, chunk_text in enumerate(chunks):
            remaining = edge_overall_deadline - loop.time()
            if remaining < 1.2:
                raise asyncio.TimeoutError("Hết ngân sách thời gian Edge TTS cho văn bản nhiều đoạn.")
            # Khi đoạn đầu đã chọn được giọng, ưu tiên giữ nguyên giọng đó cho các đoạn sau
            chunk_voices = (
                [locked_voice, ALTERNATE_VOICE if locked_voice == DEFAULT_VOICE else DEFAULT_VOICE]
                if locked_voice
                else attempt_voices
            )
            per_chunk_budget = min(EDGE_FAST_BUDGET_SECONDS, remaining)
            used_voice, part_bytes = await _synthesize_edge_chunk(
                cleaned_chunk=chunk_text,
                attempt_voices=chunk_voices,
                chosen_rate=chosen_rate,
                budget_seconds=per_chunk_budget,
            )
            if locked_voice is None:
                locked_voice = used_voice
                if used_voice != chosen_voice:
                    logger.info(
                        "Neural TTS failover sang giọng '%s' thành công (đoạn %d/%d, %d bytes).",
                        used_voice,
                        chunk_idx + 1,
                        len(chunks),
                        len(part_bytes),
                    )
            edge_parts.append(part_bytes)

        merged_edge = _concat_mp3_chunks(edge_parts)
        if is_valid_mp3_bytes(merged_edge):
            return merged_edge, "edge-tts", (locked_voice or chosen_voice)
        last_exc = RuntimeError(f"Dữ liệu MP3 từ Edge TTS không hợp lệ ({len(merged_edge)} bytes).")
    except Exception as exc:
        last_exc = exc
        logger.warning(
            "Edge Neural TTS không hoàn tất (%s: %s) — chuyển sang dự phòng Google TTS.",
            type(exc).__name__,
            exc,
        )

    # Tầng 2: Tự động dự phòng sang Google TTS (gTTS tiếng Việt) khi Microsoft Edge TTS chặn IP / timeout
    if HAS_GTTS:
        try:
            gtts_bytes = await asyncio.wait_for(
                asyncio.to_thread(_synthesize_gtts_sync, chunks),
                timeout=max(GTTS_TIMEOUT_SECONDS, min(timeout_seconds, 14.0)),
            )
            if is_valid_mp3_bytes(gtts_bytes):
                logger.info(
                    "Đã tự động chuyển sang giọng dự phòng Google TTS (gTTS) thành công (%d bytes, %d đoạn).",
                    len(gtts_bytes),
                    len(chunks),
                )
                return gtts_bytes, "gtts", "vi-gtts"
            last_exc = RuntimeError("Google TTS trả về dữ liệu MP3 không hợp lệ.")
        except Exception as gtts_exc:
            logger.warning("Google TTS (gTTS) dự phòng cũng lỗi: %s: %s", type(gtts_exc).__name__, gtts_exc)
            last_exc = gtts_exc

    if isinstance(last_exc, asyncio.TimeoutError):
        raise last_exc
    if last_exc is None:
        raise asyncio.TimeoutError("Dịch vụ TTS quá thời gian chờ.")
    raise RuntimeError(f"Tổng hợp giọng nói thất bại: {last_exc}")


async def synthesize_speech_mp3(
    text: str,
    voice: Optional[str] = DEFAULT_VOICE,
    rate: Union[str, int, float, None] = DEFAULT_RATE,
    timeout_seconds: float = TTS_TIMEOUT_SECONDS,
) -> bytes:
    """Sinh audio MP3 (bytes) tiếng Việt đã xác thực hợp lệ (Edge TTS -> gTTS fallback)."""
    audio_bytes, _, _ = await synthesize_speech_mp3_with_meta(
        text=text,
        voice=voice,
        rate=rate,
        timeout_seconds=timeout_seconds,
    )
    return audio_bytes


async def open_speech_stream(
    text: str,
    voice: Optional[str] = DEFAULT_VOICE,
    rate: Union[str, int, float, None] = DEFAULT_RATE,
    first_chunk_timeout: float = FIRST_CHUNK_TIMEOUT_SECONDS,
) -> Tuple[bytes, AsyncGenerator[bytes, None]]:
    """
    Sinh toàn bộ audio MP3 đã xác thực (đảm bảo có âm thanh hợp lệ trước khi trả HTTP 200)
    rồi stream từng khối 8KB xuống trình duyệt.
    """
    audio_bytes = await synthesize_speech_mp3(
        text=text,
        voice=voice,
        rate=rate,
        timeout_seconds=max(TTS_TIMEOUT_SECONDS, first_chunk_timeout + 4.0),
    )

    chunk_size = 8192
    first_chunk = audio_bytes[:chunk_size]

    async def _chunked_generator() -> AsyncGenerator[bytes, None]:
        for offset in range(0, len(audio_bytes), chunk_size):
            yield audio_bytes[offset : offset + chunk_size]

    return first_chunk, _chunked_generator()


async def stream_speech_mp3(
    text: str,
    voice: Optional[str] = DEFAULT_VOICE,
    rate: Union[str, int, float, None] = DEFAULT_RATE,
) -> AsyncGenerator[bytes, None]:
    """Wrapper tương thích ngược cho stream MP3 đã xác thực đầy đủ."""
    _, gen = await open_speech_stream(text=text, voice=voice, rate=rate)
    async for chunk in gen:
        yield chunk
