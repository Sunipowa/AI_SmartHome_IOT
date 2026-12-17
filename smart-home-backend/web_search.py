"""
Module tìm kiếm mạng thời gian thực (Web Search) cho Smart Home Hybrid Router.

- needs_web_search(text): nhận diện nhanh câu hỏi cần dữ liệu thời gian thực / tin tức bên ngoài.
- search_web(query, max_results=4): truy vấn DuckDuckGo / Metasearch (ưu tiên ddgs,
  dự phòng duckduckgo_search) khu vực Việt Nam (vn-vi), bọc timeout cứng tối đa 8 giây.
  Nếu mất mạng hoặc bị giới hạn truy vấn sẽ trả về [] an toàn, không làm treo chatbot.
"""

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
import logging
import re
from typing import Dict, List

from text_normalizer import strip_accents

logger = logging.getLogger("smart-home-backend.web_search")

WEB_SEARCH_TIMEOUT_SECONDS = 8.0

# Các cụm từ khóa không dấu nhận diện nhu cầu tra cứu thời gian thực / bên ngoài
_REALTIME_PATTERNS = (
    # Thời tiết & môi trường bên ngoài
    r"\bthoi tiet\b",
    r"\bdu bao\b",
    r"\btroi mua\b",
    r"\bco mua khong\b",
    r"\bchi so aqi\b",
    r"\bbui min\b",
    r"\bbao so\b",
    r"\bap thap\b",
    # Tin tức & sự kiện thời sự
    r"\btin tuc\b",
    r"\bthoi su\b",
    r"\bsu kien\b",
    r"\bmoi nhat\b",
    r"\bgan day\b",
    r"\bhien nay\b",
    r"\bhom nay\b",
    r"\bsang nay\b",
    r"\bchieu nay\b",
    r"\btoi nay\b",
    r"\btuan nay\b",
    r"\bthang nay\b",
    r"\bnam nay\b",
    r"\b2025\b",
    r"\b2026\b",
    r"\b2027\b",
    # Giá cả, tài chính, tỷ giá
    r"\bgia vang\b",
    r"\bgia xang\b",
    r"\bgia dau\b",
    r"\bgia dien\b",
    r"\bgia bitcoin\b",
    r"\bgia btc\b",
    r"\bco phieu\b",
    r"\bchung khoan\b",
    r"\bvnindex\b",
    r"\bty gia\b",
    r"\bti gia\b",
    r"\busd\b",
    r"\blai suat\b",
    # Thể thao, lịch, kết quả
    r"\bbong da\b",
    r"\bket qua\b",
    r"\bty so\b",
    r"\bti so\b",
    r"\blich thi dau\b",
    r"\bbang xep hang\b",
    r"\bngoai hang anh\b",
    r"\bchampions league\b",
    r"\bworld cup\b",
    r"\bxo so\b",
    r"\bvietlott\b",
    r"\blich am\b",
    r"\bam lich\b",
    # Yêu cầu tra cứu trực tiếp
    r"\btim tren mang\b",
    r"\btra cuu\b",
    r"\btim kiem\b",
    r"\bgoogle\b",
)

_COMPILED_REALTIME_RE = re.compile("|".join(_REALTIME_PATTERNS), flags=re.IGNORECASE)

# Câu hỏi chỉ hỏi giờ/thứ đơn thuần đã có sẵn từ đồng hồ nội bộ get_hcm_time()
_LOCAL_CLOCK_ONLY_RE = re.compile(
    r"^(bay gio|hien tai)?\s*(la\s*)?(may gio|thu may|ngay may|ngay bao nhieu)(\s*roi|\s*vay|\s*nhi)?\s*\??$",
    flags=re.IGNORECASE,
)

# Chào hỏi xã giao có chứa chữ "hôm nay" (vd: "Chào quản gia, hôm nay bạn thế nào?")
_CASUAL_GREETING_RE = re.compile(
    r"\b(chao|xin chao|hello|hi)\b.*\b(ban the nao|khoe khong|sao roi)\b",
    flags=re.IGNORECASE,
)


def needs_web_search(text: str) -> bool:
    """Kiểm tra nhanh câu hỏi có cần dữ liệu thời gian thực hoặc thông tin cập nhật trên mạng không."""
    raw = (text or "").strip()
    if not raw:
        return False

    plain = re.sub(r"\s+", " ", strip_accents(raw).lower()).strip()
    if _LOCAL_CLOCK_ONLY_RE.match(plain):
        return False
    if _CASUAL_GREETING_RE.search(plain):
        return False

    return bool(_COMPILED_REALTIME_RE.search(plain))


def _load_ddgs_class():
    try:
        from ddgs import DDGS

        return DDGS
    except ImportError:
        try:
            from duckduckgo_search import DDGS  # type: ignore

            return DDGS
        except ImportError:
            return None


def _run_ddgs_query(query: str, max_results: int, per_request_timeout: int) -> List[Dict[str, str]]:
    ddgs_cls = _load_ddgs_class()
    if ddgs_cls is None:
        logger.warning("Chưa cài đặt thư viện ddgs / duckduckgo-search.")
        return []

    cleaned_results: List[Dict[str, str]] = []
    seen_urls = set()

    with ddgs_cls(timeout=per_request_timeout) as client:
        raw_items = client.text(
            query,
            region="vn-vi",
            safesearch="moderate",
            max_results=max_results,
        )

    for item in raw_items or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("href") or item.get("url") or "").strip()
        title = str(item.get("title") or "").strip()
        snippet = str(item.get("body") or item.get("snippet") or "").strip()
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        cleaned_results.append(
            {
                "title": title or url,
                "snippet": snippet,
                "url": url,
            }
        )
        if len(cleaned_results) >= max_results:
            break

    return cleaned_results


def search_web(
    query: str,
    max_results: int = 4,
    timeout_seconds: float = WEB_SEARCH_TIMEOUT_SECONDS,
) -> List[Dict[str, str]]:
    """
    Tìm kiếm thông tin trên mạng khu vực Việt Nam (vn-vi).
    Trả về danh sách [{'title': ..., 'snippet': ..., 'url': ...}], tối đa 8 giây.
    """
    clean_query = re.sub(r"\s+", " ", (query or "")).strip()
    if not clean_query:
        return []

    limit = max(1, min(int(max_results or 4), 8))
    hard_timeout = max(2.0, min(float(timeout_seconds), 8.0))
    req_timeout = max(2, int(hard_timeout) - 2)

    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ddgs-search")
    future = executor.submit(_run_ddgs_query, clean_query, limit, req_timeout)
    try:
        results = future.result(timeout=hard_timeout)
        logger.info("Web Search (%r) -> %d kết quả.", clean_query, len(results))
        return results
    except FuturesTimeoutError:
        logger.warning("Web Search quá thời gian (%.1fs) cho truy vấn: %r", hard_timeout, clean_query)
        return []
    except Exception as exc:
        logger.warning("Web Search gặp lỗi cho truy vấn %r: %s", clean_query, exc)
        return []
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
