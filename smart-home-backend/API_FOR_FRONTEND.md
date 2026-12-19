# Hướng Dẫn Tích Hợp Nhanh — Quản Gia AI Smart Home

Tài liệu gọn để nhúng Trợ lý AI vào trang web HTML thuần của nhóm mà không cần đọc code Backend.

## 1. Nhúng 1 dòng vào trang HTML chính

Dán thẻ `<script>` ngay trước `</body>` của trang web chính:

```html
<!-- Chạy chung máy localhost:8000 -->
<script src="http://localhost:8000/app/butler-widget.js" defer></script>

<!-- Hoặc trỏ sang IP LAN / link HTTPS Tunnel (tùy chọn data-server & data-title) -->
<script
  src="https://your-tunnel.trycloudflare.com/app/butler-widget.js"
  data-server="https://your-tunnel.trycloudflare.com"
  data-title="Quản gia AI"
  defer
></script>
```

Widget tự tạo nút nổi góc dưới bên phải, giữ kết nối WebSocket chạy ngầm và hỗ trợ phóng to / thu gọn. Truy cập giao diện độc lập tại `http://localhost:8000/app/`.

## 2. Chạy nhanh Backend (không cần cài Ollama hay Mosquitto)

Chép file `.env` gửi riêng (hoặc copy từ `.env.example`), đặt `OLLAMA_ENABLED=false`, `MQTT_ENABLED=false`, điền 1 API Key miễn phí (`GROQ_API_KEY` hoặc `GEMINI_API_KEY`), rồi chạy 4 lệnh PowerShell:

```powershell
cd smart-home-backend
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\uvicorn.exe main:app --host 0.0.0.0 --port 8000
```

## 3. 4 Endpoint chính (khi web chính cần gọi trực tiếp)

| Method & Path | Mô tả nhanh |
| --- | --- |
| `GET /api/scenes` | Lấy danh sách kịch bản gộp (`sleep_mode`, `away_mode`, `home_mode`, `relax_mode`...) |
| `GET /api/schedules` | Lấy danh sách lịch hẹn tự nhiên đang chờ (`status="pending"`) |
| `DELETE /api/schedules/{id}` | Hủy nhanh 1 lịch hẹn đang chờ theo `task_id` |
| `WS /ws/sensors` | Nhận realtime cảm biến (`sensor_update`), thiết bị (`device_update`), cảnh báo (`emergency_report`), hẹn giờ xong (`schedule_executed`) |

## 4. Lưu ý Micro / TTS & Bắt sự kiện trên trang chính

- **Quyền Micro & Loa (TTS):** Trên `http://localhost:8000` chạy trực tiếp. Khi mở từ điện thoại hoặc máy khác qua LAN/4G, trình duyệt bắt buộc trang web chạy **HTTPS** (dùng Cloudflare Tunnel) thì Micro và Autoplay mới hoạt động ổn định.
- **Lắng nghe sự kiện từ Widget (`butler:event`):**

```html
<script>
  window.addEventListener("butler:event", (e) => {
    const { type, level, message } = e.detail; // type: ALERT | CLOSE | TOGGLE_EXPAND
    if (type === "ALERT" && level === "urgent") {
      console.warn("Cảnh báo khẩn cấp từ Quản gia AI:", message);
    }
  });
</script>
```
