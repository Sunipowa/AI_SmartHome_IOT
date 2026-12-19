"""
Quản lý thời gian thực TP.HCM (UTC+07:00, Asia/Ho_Chi_Minh).

- Dùng múi giờ cố định timezone(timedelta(hours=7)) thay vì zoneinfo để chạy ổn định
  trên Windows (không phụ thuộc gói tzdata). Việt Nam không áp dụng giờ mùa hè nên
  offset +07:00 luôn chính xác quanh năm.
- Biến toàn cục `current_hcm_time` được tác vụ nền asyncio cập nhật mỗi 1 giây
  (khởi chạy trong FastAPI lifespan qua start_clock_task()).
- Luôn đọc qua get_hcm_time() để nhận bản sao an toàn (thread-safe).
"""

import asyncio
import contextlib
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

logger = logging.getLogger("smart-home-backend.time")

TIMEZONE_NAME = "Asia/Ho_Chi_Minh"
UTC_OFFSET = "+07:00"
HCM_TZ = timezone(timedelta(hours=7), name=TIMEZONE_NAME)

# day_of_week: 0 = Thứ 2 ... 6 = Chủ nhật (khớp datetime.weekday())
DAY_NAMES_VI = ("Thứ 2", "Thứ 3", "Thứ 4", "Thứ 5", "Thứ 6", "Thứ 7", "Chủ nhật")

TIME_SLOT_LABELS_VI = {
    "morning": "buổi sáng",
    "afternoon": "buổi chiều",
    "evening": "buổi tối",
    "night": "ban đêm",
}


def resolve_time_slot(hour: int) -> str:
    """Khung giờ: morning 05–11h, afternoon 11–17h, evening 17–22h, night 22–05h."""
    if 5 <= hour < 11:
        return "morning"
    if 11 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 22:
        return "evening"
    return "night"


def build_hcm_time(now: Optional[datetime] = None) -> Dict[str, Any]:
    """Tạo dictionary thời gian TP.HCM đầy đủ từ một mốc thời gian (mặc định: bây giờ)."""
    current = datetime.now(HCM_TZ) if now is None else now.astimezone(HCM_TZ)
    current = current.replace(microsecond=0)
    dow = current.weekday()
    slot = resolve_time_slot(current.hour)

    return {
        "iso_time": current.isoformat(),                       # 2026-12-09T17:15:30+07:00
        "formatted": current.strftime("%d/%m/%Y %H:%M:%S"),    # 09/12/2026 17:15:30
        "date": current.strftime("%Y-%m-%d"),                  # 2026-12-09
        "time": current.strftime("%H:%M:%S"),                  # 17:15:30
        "hour": current.hour,
        "minute": current.minute,
        "second": current.second,
        "day_of_week": dow,
        "day_name": DAY_NAMES_VI[dow],
        "is_weekend": dow >= 5,
        "time_slot": slot,
        "time_slot_vi": TIME_SLOT_LABELS_VI[slot],
        "timezone": TIMEZONE_NAME,
        "utc_offset": UTC_OFFSET,
        "unix_timestamp": int(current.timestamp()),
    }


# ------------------------------------------------------------------------------
# Biến toàn cục cập nhật liên tục mỗi giây
# ------------------------------------------------------------------------------
current_hcm_time: Dict[str, Any] = build_hcm_time()
_time_lock = threading.Lock()
_last_refresh_monotonic: float = time.monotonic()
_STALE_AFTER_SECONDS = 1.5


def refresh_hcm_time() -> Dict[str, Any]:
    """Cập nhật tại chỗ (in-place) biến current_hcm_time và trả về bản sao mới nhất."""
    global _last_refresh_monotonic
    snapshot = build_hcm_time()
    with _time_lock:
        # update() tại chỗ để mọi nơi đang giữ tham chiếu current_hcm_time đều thấy giá trị mới
        current_hcm_time.update(snapshot)
        _last_refresh_monotonic = time.monotonic()
    return dict(snapshot)


def get_hcm_datetime() -> datetime:
    """Trả về đối tượng datetime hiện tại theo múi giờ TP.HCM (UTC+07:00)."""
    return datetime.now(HCM_TZ).replace(microsecond=0)


def get_hcm_time() -> Dict[str, Any]:
    """Trả về bản sao mới nhất của current_hcm_time (tự làm mới nếu tác vụ nền chưa chạy)."""
    if time.monotonic() - _last_refresh_monotonic > _STALE_AFTER_SECONDS:
        return refresh_hcm_time()
    with _time_lock:
        return dict(current_hcm_time)


def format_time_context_vi(time_info: Optional[Dict[str, Any]] = None) -> str:
    """Câu ngữ cảnh ngắn gọn về thời gian thực để chèn vào prompt gửi Ollama."""
    t = time_info or get_hcm_time()
    date_vi = t["formatted"][:10]
    hour_minute = t["time"][:5]
    return (
        f"Thời gian thực hiện tại ở TP.HCM: {t['day_name']}, ngày {date_vi}, "
        f"lúc {hour_minute} ({t['time_slot_vi']})"
    )


# ------------------------------------------------------------------------------
# Tác vụ nền asyncio (gắn vào FastAPI lifespan)
# ------------------------------------------------------------------------------
async def _clock_loop(interval: float = 1.0) -> None:
    while True:
        try:
            refresh_hcm_time()
        except Exception:  # pragma: no cover - chỉ phòng hờ, không để vòng lặp chết
            logger.exception("Lỗi khi cập nhật current_hcm_time")
        # Căn theo ranh giới giây để trường "second" tăng đều đặn từng giây
        await asyncio.sleep(interval - (time.time() % interval) + 0.01)


def start_clock_task() -> asyncio.Task:
    """Khởi chạy tác vụ cập nhật current_hcm_time mỗi 1 giây (gọi trong event loop đang chạy)."""
    refresh_hcm_time()
    return asyncio.create_task(_clock_loop(), name="hcm-clock")


async def stop_clock_task(task: Optional[asyncio.Task]) -> None:
    if task is None:
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
