# Quản Gia AI — Hệ Thống Smart Home IoT

Hệ thống nhà thông minh tích hợp trợ lý **Quản gia AI** tiếng Việt giao tiếp hai chiều (văn bản & giọng nói), kết hợp AI cục bộ điều khiển thiết bị IoT với trí tuệ mở rộng trên Cloud và tầng AI Tự trị giám sát an toàn 24/7.

---

## 1. Kiến trúc hệ thống

- **Hybrid Router (Bộ định tuyến AI lai):**
  - **Local IoT (`Ollama` — `smart-butler`):** Xử lý nhanh, riêng tư các lệnh điều khiển thiết bị (`fan`, `light`, `door`) và kiểm tra cảm biến trong nhà; tích hợp `rapidfuzz` và bộ tiền xử lý sửa lỗi chính tả, gõ không dấu, viết tắt và khẩu ngữ tiếng Việt tự nhiên.
  - **Cloud LLM (`Google Gemini` / `Groq`) + `Web Search`:** Xử lý mượt mọi câu hỏi ngoài lề (kiến thức kỹ thuật, đời sống, tin tức, thời tiết thời gian thực), tự động chuyển dự phòng sang mô hình cục bộ `qwen2.5:3b` khi thiếu key hoặc mất mạng.
- **Kịch bản gộp (Scenes) & Hẹn giờ tự nhiên tiếng Việt (`scheduler_scenes.py`):**
  - Kích hoạt nhanh 4 kịch bản mặc định (`Đi ngủ`, `Ra ngoài`, `Về nhà`, `Thư giãn`) hoặc tùy biến qua API `/api/scenes` (có độ trễ `0.25s` giữa các thiết bị để chống sụt áp và khóa an toàn tuyệt đối không tự mở khóa cửa/cổng).
  - Hiểu tự nhiên các mốc thời gian tiếng Việt theo giờ TP.HCM (`"10 giây nữa"`, `"nửa tiếng nữa"`, `"lúc 22h30"`, `"6 giờ sáng"`), vòng lặp nền quét mỗi `5s`, tự thực thi, ghi log và thông báo lại vào khung chat qua WebSocket `schedule_executed`.
- **Lưu trữ & Học thói quen (`SQLite` — `smart_home.db`):**
  - Lưu vĩnh viễn lịch sử nhiều cuộc trò chuyện (`chat_sessions`, `chat_messages`), nhật ký điều khiển (`action_logs`), nhật ký môi trường (`sensor_logs`), thói quen sinh hoạt tự học (`learned_routines`), kịch bản (`scenes`) và lịch hẹn (`scheduled_tasks`) theo giờ chuẩn TP.HCM (`UTC+07:00`).
- **Giọng nói tự nhiên hai chiều (2 tầng dự phòng):**
  - Đầu vào nhận diện tiếng Việt bằng Web Speech API (STT).
  - Đầu ra tổng hợp giọng nói tiếng Việt qua `POST /api/tts/stream` và `POST /api/tts`: ưu tiên **Edge Neural TTS** (`edge-tts` — giọng `NamMinhNeural` / `HoaiMyNeural`), tự động chuyển dự phòng sang **`gTTS`** khi Edge gặp lỗi mạng/kết nối và cuối cùng là giọng trình duyệt `window.speechSynthesis`. Frontend dùng 1 thẻ `<audio id="butlerAudio">` cố định, mở khóa Autoplay đồng bộ theo thao tác người dùng, kèm nút **Test loa** và **Nghe lại** trên từng tin nhắn.
- **Giám sát cảm biến thời gian thực & Chủ động báo cáo khẩn cấp:**
  - Hỗ trợ **Gas MQ2** (tự bật quạt bếp 100% khi `>= 400 ppm`), **Nhiệt độ** (`>= 45°C`), **Chuyển động PIR** (cảnh báo đột nhập khi bật Chế độ Vắng nhà), **Ánh sáng CDS** (tự bật đèn hoặc cảnh báo thiếu sáng), và **Rung chấn / Động đất SW-420** (tự chèn báo cáo khẩn cấp, nháy đỏ UI và phát giọng nói cảnh báo bằng văn phong tiếng Việt tự nhiên, không chèn thông số kỹ thuật gây nhiễu).
- **Giao diện Web HTML thuần (`frontend-web`):**
  - Không cần cài Node.js, chạy chung cổng `8000` tại `/app/`, tone màu **Vàng Cam** (Warm Amber/Orange) hiện đại kèm logo chính thức `logo.png`, bảng **Lịch hẹn** thời gian thực, hỗ trợ Dark/Light Mode, điện thoại, mạng LAN và Cloudflare Tunnel HTTPS.

---

## 2. Yêu cầu hệ thống

- **Git**
- **Python 3.10+**
- **Ollama** (khuyến nghị máy có GPU từ 4GB VRAM để chạy `smart-butler` / `qwen2.5:3b` mượt; nếu máy **không có GPU** hoặc chạy trên VPS nhẹ, bạn vẫn có thể chạy bình thường bằng cách cấu hình `CLOUD_PROVIDER=gemini` hoặc `groq` trong `.env`).

---

## 3. Hướng dẫn cài đặt và khởi chạy từng bước

### Bước 1: Clone repository về máy
```bash
git clone <URL_REPO_GITHUB_CUA_NHOM>
cd AI_SmartHome
```

### Bước 2: Tạo môi trường ảo `.venv` và cài thư viện Python

**Windows (PowerShell):**
```powershell
cd smart-home-backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -r requirements.txt
```

**Linux / macOS:**
```bash
cd smart-home-backend
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

### Bước 3: Cài Ollama và đóng gói mô hình Quản gia `smart-butler`
1. Cài đặt Ollama từ [https://ollama.com/download](https://ollama.com/download) (hoặc trên Linux: `curl -fsSL https://ollama.com/install.sh | sh`).
2. Từ thư mục gốc dự án (`AI_SmartHome`), tải mô hình nền và tạo mô hình `smart-butler`:

**Windows (PowerShell) & Linux / macOS:**
```bash
ollama pull qwen2.5:3b
ollama create smart-butler -f smart-butler-model/Modelfile
```

*(Nếu máy không cài Ollama cục bộ, bạn có thể bỏ qua Bước 3 và điền API Key Gemini hoặc Groq ở Bước 4.)*

### Bước 4: Tạo file `.env` từ file mẫu `.env.example`

**Windows (PowerShell):**
```powershell
Copy-Item smart-home-backend\.env.example smart-home-backend\.env
```

**Linux / macOS:**
```bash
cp smart-home-backend/.env.example smart-home-backend/.env
```

Mở file `smart-home-backend/.env` và điền các thông số cần thiết:
- **Nếu có mạch phần cứng IoT:** điền `MQTT_BROKER`, `MQTT_PORT` (mặc định `1883`), `MQTT_USERNAME`, `MQTT_PASSWORD`. *(Nếu chưa nối mạch thật, giữ nguyên `localhost` — server vẫn chạy bình thường không bị crash.)*
- **Để trò chuyện mở rộng thông minh hơn:** điền `GEMINI_API_KEY` (lấy miễn phí tại [Google AI Studio](https://aistudio.google.com/app/apikey)) hoặc `GROQ_API_KEY` (lấy miễn phí tại [Groq Console](https://console.groq.com/keys)).

### Bước 5: Khởi chạy Backend và mở giao diện Web

**Windows (PowerShell):**
```powershell
cd smart-home-backend
.\.venv\Scripts\uvicorn.exe main:app --host 0.0.0.0 --port 8000
```

**Linux / macOS:**
```bash
cd smart-home-backend
./.venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000
```

Mở trình duyệt và truy cập giao diện Quản gia AI tại:
- **Trên máy hiện tại:** `http://localhost:8000/app/`
- **Trên điện thoại / máy khác chung Wi-Fi:** `http://<IP_LAN_MAY_CHAY_SERVER>:8000/app/`

---

## 4. Kiểm thử nhanh (không cần phần cứng thật)

Khi server đang chạy ở cổng `8000`, hãy mở sẵn `http://localhost:8000/app/` rồi chạy các lệnh sau ở một cửa sổ terminal khác để xem hệ thống tự cập nhật cảm biến, chèn báo cáo khẩn cấp vào khung chat và đọc cảnh báo theo thời gian thực:

### 4.1. Mô phỏng cảnh báo rò rỉ khí gas MQ2 (`550 ppm`)
**Windows (PowerShell):**
```powershell
Invoke-RestMethod -Method Post -Uri "http://localhost:8000/api/autonomy/simulate-sensor" -ContentType "application/json" -Body '{"location":"kitchen","sensor":"gas","value":"550 ppm","force":true}'
```
**Linux / macOS (`curl`):**
```bash
curl -X POST http://localhost:8000/api/autonomy/simulate-sensor \
  -H "Content-Type: application/json" \
  -d '{"location":"kitchen","sensor":"gas","value":"550 ppm","force":true}'
```

### 4.2. Mô phỏng cảnh báo động đất / rung chấn SW-420
**Windows (PowerShell):**
```powershell
Invoke-RestMethod -Method Post -Uri "http://localhost:8000/api/autonomy/simulate-sensor" -ContentType "application/json" -Body '{"location":"living_room","sensor":"vibration","value":"1","force":true}'
```
**Linux / macOS (`curl`):**
```bash
curl -X POST http://localhost:8000/api/autonomy/simulate-sensor \
  -H "Content-Type: application/json" \
  -d '{"location":"living_room","sensor":"vibration","value":"1","force":true}'
```

### 4.3. Mô phỏng cảm biến ánh sáng CDS trời tối (`10%`)
**Windows (PowerShell):**
```powershell
Invoke-RestMethod -Method Post -Uri "http://localhost:8000/api/autonomy/simulate-sensor" -ContentType "application/json" -Body '{"location":"living_room","sensor":"light","value":"10","force":true}'
```
**Linux / macOS (`curl`):**
```bash
curl -X POST http://localhost:8000/api/autonomy/simulate-sensor \
  -H "Content-Type: application/json" \
  -d '{"location":"living_room","sensor":"light","value":"10","force":true}'
```

### 4.4. Nạp dữ liệu mẫu 7 ngày và kích hoạt học thói quen sinh hoạt
**Windows (PowerShell):**
```powershell
Invoke-RestMethod -Method Post -Uri "http://localhost:8000/api/autonomy/seed-demo"
Invoke-RestMethod -Method Post -Uri "http://localhost:8000/api/autonomy/train"
```
**Linux / macOS (`curl`):**
```bash
curl -X POST http://localhost:8000/api/autonomy/seed-demo
curl -X POST http://localhost:8000/api/autonomy/train
```
*(Bạn cũng có thể bấm trực tiếp nút **"⚡ Học thói quen ngay"** ở thanh bên trái trên giao diện `http://localhost:8000/app/`.)*

### 4.5. Kiểm thử Kịch bản gộp (Scenes), Hẹn giờ tự nhiên & Loa đọc TTS
- Nhập trực tiếp vào khung chat trên `http://localhost:8000/app/`:
  - Kịch bản gộp: `"Tôi đi ngủ đây"`, `"Tôi ra ngoài nhé"`, `"Về nhà rồi"`.
  - Hẹn giờ tự nhiên: `"10 giây nữa tắt đèn phòng khách"`, `"22h30 tắt quạt bếp"`, `"Hủy hẹn giờ tắt đèn"`.
- Kiểm thử âm thanh giọng đọc: bấm nút **Test loa** ở thanh tiêu đề hoặc Sidebar, hoặc nút **Nghe lại** ngay dưới mỗi câu trả lời của Quản gia AI.

---

## 5. Triển khai chạy tự động 24/7

Dự án đã đóng gói sẵn bộ triển khai 24/7 không cần mở terminal thủ công (hỗ trợ cả Cloud VPS, Mini PC / Jetson Orin Nano bằng Docker hoặc `systemd`, và bộ script chạy ngầm trên Windows):

- Xem hướng dẫn chi tiết tại: [`smart-home-backend/DEPLOY_24_7.md`](smart-home-backend/DEPLOY_24_7.md)
- Chạy nhanh bằng Docker Compose: [`smart-home-backend/docker-compose.yml`](smart-home-backend/docker-compose.yml)
  ```bash
  cd smart-home-backend
  docker compose up -d --build
  # Hoặc bật kèm Eclipse Mosquitto MQTT Broker nội bộ:
  docker compose --profile mqtt up -d --build
  ```

---

## 6. Cấu trúc thư mục chính của dự án

| Đường dẫn | Mô tả |
| --- | --- |
| `README.md` | Hướng dẫn cài đặt, kiểm thử nhanh và tổng quan kiến trúc dự án |
| `.gitignore` | Danh sách tệp nhạy cảm (`.env`), dữ liệu cục bộ (`*.db`), `.venv/` và log bị chặn khi đẩy lên Git |
| `smart-butler-model/Modelfile` | File cấu hình đóng gói mô hình AI Quản gia cục bộ `smart-butler` trên Ollama |
| `smart-butler-model/dataset.jsonl` | Tập dữ liệu mẫu tiếng Việt tham khảo cho các kịch bản điều khiển Smart Home |
| `smart-home-backend/main.py` | Máy chủ FastAPI chính, cầu nối MQTT, REST API và WebSocket `/ws/sensors` |
| `smart-home-backend/router.py` | Bộ định tuyến Hybrid Router (Local IoT, Cloud Gemini/Groq, Web Search, CJK Guardrail) |
| `smart-home-backend/autonomy.py` | Tầng AI Tự trị: phản xạ an toàn khẩn cấp (Gas, Nhiệt độ, PIR, SW-420, CDS) và học thói quen |
| `smart-home-backend/scheduler_scenes.py` | Bộ xử lý Kịch bản gộp (Scenes) và Hẹn giờ tự nhiên tiếng Việt (vòng lặp nền 5s, chống sụt áp `0.25s`) |
| `smart-home-backend/database.py` | Tầng cơ sở dữ liệu SQLite (lịch sử chat đa phiên, nhật ký thao tác, cảm biến, thói quen, kịch bản, lịch hẹn) |
| `smart-home-backend/tts_engine.py` | Bộ tổng hợp giọng nói tiếng Việt 2 tầng (`edge-tts` Neural + tự động dự phòng `gTTS`) |
| `smart-home-backend/text_normalizer.py` | Tiền xử lý tiếng Việt (`rapidfuzz`): sửa lỗi chính tả, không dấu, viết tắt và khẩu ngữ |
| `smart-home-backend/cloud_llm.py` | Kết nối HTTP REST tới Google Gemini & Groq Cloud kèm cơ chế tự chuyển dự phòng |
| `smart-home-backend/web_search.py` | Tìm kiếm thông tin thời gian thực qua `ddgs` |
| `smart-home-backend/time_manager.py` | Đồng hồ thời gian thực TP.HCM (`Asia/Ho_Chi_Minh`, `UTC+07:00`) |
| `smart-home-backend/frontend-web/` | Giao diện Web HTML/CSS/JS thuần (`index.html`, `style.css`, `app.js`, `logo.png`) tông Vàng Cam phục vụ tại `/app/` |
| `smart-home-backend/.env.example` | File biến môi trường mẫu an toàn (không chứa API key hay mật khẩu thật) |
| `smart-home-backend/API_FOR_FRONTEND.md` | Tài liệu bàn giao chi tiết các API và gói tin WebSocket cho Frontend |
| `smart-home-backend/Dockerfile` & `docker-compose.yml` | Bộ đóng gói Docker chạy 24/7 (tùy chọn kèm MQTT Broker Mosquitto) |
| `smart-home-backend/deploy/` | File cấu hình `smart-home.service` (`systemd`) và `mosquitto.conf` cho Linux/Jetson |
| `smart-home-backend/scripts/` | Bộ script chạy ngầm & tự động khởi chạy khi đăng nhập trên Windows |
| `smart-home-backend/DEPLOY_24_7.md` | Hướng dẫn triển khai chạy tự động 24/7 trên VPS, Jetson và Windows |
