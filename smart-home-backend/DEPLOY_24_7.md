# Hướng dẫn triển khai Smart Home AI chạy tự động 24/7

Tài liệu này hướng dẫn 2 cách đưa hệ thống `smart-home-backend` chạy ổn định 24/7 mà **không cần bật laptop hay mở thủ công từng cửa sổ terminal**, kèm giải pháp chạy ngầm tạm thời ngay trên Windows.

---

## Cách 1: Đưa lên Cloud VPS chạy 24/7 (kể cả khi tắt laptop)

Phù hợp khi bạn thuê VPS giá rẻ (Ubuntu/Debian 22.04+, 1–2 GB RAM, **không có GPU**).

### Bước 1: Chuẩn bị môi trường `.env` trên VPS
Sao chép thư mục `smart-home-backend` lên VPS (ví dụ `/opt/ai-smarthome/smart-home-backend`), tạo file `.env` và cấu hình:
```dotenv
# Trên VPS không có GPU, khuyến nghị dùng Cloud LLM miễn phí/nhanh:
CLOUD_PROVIDER=gemini
GEMINI_API_KEY=your_gemini_api_key
# hoặc dùng Groq:
# CLOUD_PROVIDER=groq
# GROQ_API_KEY=your_groq_api_key

ENABLE_WEB_SEARCH=true

# Nếu chạy kèm Mosquitto trong docker-compose (--profile mqtt), đặt MQTT_BROKER=mosquitto
MQTT_BROKER=mosquitto
MQTT_PORT=1883

# Ngưỡng cảm biến CDS & SW-420
CDS_DARK_THRESHOLD=30
CDS_DIGITAL_DARK_VALUE=1
SW420_VIBRATION_THRESHOLD=1
```

### Bước 2: Chạy bằng Docker Compose (tự khởi động lại khi VPS reboot)
- **Chỉ chạy FastAPI Backend** (nếu đã có MQTT Broker riêng):
  ```bash
  docker compose up -d --build
  ```
- **Chạy trọn gói cả FastAPI + Eclipse Mosquitto MQTT Broker:**
  ```bash
  docker compose --profile mqtt up -d --build
  ```
- Kiểm tra trạng thái & healthcheck:
  ```bash
  docker compose ps
  curl http://127.0.0.1:8000/health
  ```
  Dữ liệu SQLite `smart_home.db` được lưu bền vững trong Docker volume `smart_home_data` (`/app/data/smart_home.db`), không bị mất khi cập nhật hoặc build lại container.

### Bước 3: Gắn Cloudflare Named Tunnel để có tên miền HTTPS cố định
Khác với Quick Tunnel (`trycloudflare.com` bị đổi link mỗi lần khởi động lại), **Named Tunnel** giúp bạn có tên miền cố định mãi mãi (ví dụ `https://smarthome.yourdomain.com/app/`) và hoạt động mượt trên điện thoại 4G + Zalo Mini App:
1. Đăng nhập [Cloudflare Zero Trust](https://one.dash.cloudflare.com/) → **Networks → Tunnels → Create a tunnel → Cloudflared**.
2. Đặt tên tunnel (ví dụ `smarthome-247`) và cài `cloudflared` dưới dạng service Linux bằng lệnh token mà Cloudflare cung cấp:
   ```bash
   sudo cloudflared service install <TUNNEL_TOKEN>
   ```
3. Trong mục **Public Hostname**, trỏ subdomain của bạn về `HTTP` → `localhost:8000`.
4. Từ đó, Web HTML quản gia luôn truy cập cố định tại `https://<subdomain>/app/` và API/WebSocket luôn chạy HTTPS/WSS 24/7.

---

## Cách 2: Chạy tại nhà 24/7 trên Mini PC / Jetson Orin Nano (giữ AI cục bộ Ollama)

Phù hợp khi bạn muốn giữ **100% AI cục bộ (`smart-butler` + `qwen2.5:3b` trên Ollama)** để phản hồi cực nhanh trong mạng LAN và không phụ thuộc Internet.

### Tùy chọn A — Chạy bằng `systemd` (khuyến nghị trên Linux / Jetson Orin Nano)
1. Cài Ollama và nạp model `smart-butler` từ `smart-butler-model/Modelfile` (đảm bảo `ollama.service` đã bật `sudo systemctl enable --now ollama`).
2. Tạo venv và cài thư viện:
   ```bash
   cd /opt/ai-smarthome/smart-home-backend
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   ```
3. Cài service `systemd` từ file mẫu `deploy/smart-home.service`:
   ```bash
   sudo cp deploy/smart-home.service /etc/systemd/system/smart-home.service
   # Chỉnh User và đường dẫn trong file nếu khác /opt/ai-smarthome
   sudo nano /etc/systemd/system/smart-home.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now smart-home.service
   ```
4. Xem trạng thái và log trực tiếp:
   ```bash
   sudo systemctl status smart-home.service
   journalctl -u smart-home.service -f
   ```
   Khi mất điện hoặc khởi động lại Jetson/Mini PC, `systemd` sẽ tự bật lại FastAPI sau 5 giây (`Restart=always`).

### Tùy chọn B — Chạy bằng Docker Compose kết nối Ollama trên máy chủ
Trong file `.env`, đặt:
```dotenv
OLLAMA_URL=http://host.docker.internal:11434
```
Sau đó chạy `docker compose --profile mqtt up -d --build`. (`docker-compose.yml` đã khai báo sẵn `extra_hosts: host.docker.internal:host-gateway` để container gọi được Ollama chạy trực tiếp trên GPU của máy chủ.)

---

## Phụ lục: Chạy ngầm tự động trên Laptop Windows (không cần mở nhiều cửa sổ)

Trong thời gian phát triển trên Windows, bạn có sẵn 3 script trong thư mục `scripts/`:

- **Chạy ngầm 1 lần (Ollama + FastAPI + Cloudflare Tunnel, ghi log có xoay vòng vào `logs/`):**
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\start_background.ps1
  ```
  *(Thêm `-SkipTunnel` nếu chỉ cần chạy nội bộ `localhost:8000` không mở Cloudflare Tunnel.)*
- **Đăng ký tự động chạy mỗi khi đăng nhập Windows (Task Scheduler):**
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\install_autostart_windows.ps1
  ```
- **Gỡ tự động chạy trên Windows:**
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\uninstall_autostart_windows.ps1
  ```
