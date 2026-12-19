# Tài Liệu Bàn Giao API Cho Frontend (Web HTML / JS & Zalo Mini App)

Tài liệu này mô tả đầy đủ các REST API và WebSocket của `smart-home-backend` để thành viên phụ trách Frontend HTML/CSS/JS (và Zalo Mini App nếu dùng song song) tích hợp nhanh chóng.

---

## 1. Địa chỉ Base URL & Hosting tĩnh

| Môi trường | Base URL (HTTP) | WebSocket URL |
| --- | --- | --- |
| **Chạy cùng máy (Local)** | `http://localhost:8000` | `ws://localhost:8000/ws/sensors` |
| **Gọi từ máy khác chung Wi-Fi (LAN)** | `http://<IP_LAN_CUA_SERVER>:8000` | `ws://<IP_LAN_CUA_SERVER>:8000/ws/sensors` |

> **Cách thay IP mạng LAN trong JS:**
> Khai báo một biến dùng chung ở đầu file `app.js`:
> ```js
> // Đổi localhost thành IPv4 của máy chạy Backend khi test từ laptop/điện thoại khác cùng Wi-Fi
> const API_HOST = "localhost:8000"; // Ví dụ mạng LAN: "192.168.1.15:8000"
> const API_BASE = `http://${API_HOST}`;
> const WS_URL   = `ws://${API_HOST}/ws/sensors`;
> ```
>
> **CORS đã mở sẵn:** Bạn có thể mở trực tiếp file `index.html` bằng trình duyệt (`file://`), chạy qua **VS Code Live Server (`127.0.0.1:5500`)**, `localhost`, IP mạng LAN, hoặc **Zalo Mini App (`https://h5.zdn.vn`)** đều gọi API bình thường.
>
> **Chạy chung cổng 8000 (không cần Live Server):** Khi code xong giao diện, chỉ cần chép toàn bộ file `index.html`, `style.css`, `app.js` vào thư mục `smart-home-backend/frontend-web/` rồi mở trình duyệt tại `http://<IP_LAN>:8000/app/`.

---

## 2. Danh sách mã hợp lệ (`location`, `device`, `sensor`, `state`, `value`)

Backend kiểm tra an toàn chặt chẽ trước khi gửi lệnh xuống MQTT. Frontend **bắt buộc dùng đúng chính xác các chuỗi sau** khi gắn vào nút bấm / thanh trượt:

### 2.1. Khu vực (`location`)
| Giá trị `location` | Tên tiếng Việt | Thiết bị / Cảm biến tại khu vực |
| --- | --- | --- |
| `gate` | Cổng | Thiết bị: `door` (động cơ bước, RFID) |
| `yard` | Sân | Cảm biến: `temp` |
| `balcony` | Ban công | Cảm biến: `light`, `pir` |
| `living_room` | Phòng khách | Thiết bị: `light` · Cảm biến: `pir` |
| `bedroom` | Phòng ngủ | Cảm biến: `pir` |
| `kitchen` | Bếp | Thiết bị: `fan` (PWM 0–100), `light` · Cảm biến: `gas` (MQ2) |
| `bathroom` | Phòng tắm | Thiết bị: `fan` (quạt thông gió) |

### 2.2. Thiết bị (`device`)
| Giá trị `device` | Ý nghĩa | `state` gợi ý | `value` hợp lệ |
| --- | --- | --- | --- |
| `fan` | Quạt / quạt thông gió | `"ON"`, `"OFF"` | Số từ `0` đến `100` (tốc độ PWM %) |
| `light` | Đèn LED | `"ON"`, `"OFF"` | `0` (tắt) đến `100` (bật/độ sáng) |
| `door` | Cổng / cửa | `"OPEN"`, `"CLOSE"` | `100` (mở) hoặc `0` (đóng) |

> **Lưu ý an toàn:** `value` phải nằm trong khoảng **`0` đến `100`**. Nếu gửi nhỏ hơn `0` hoặc lớn hơn `100`, hoặc sai tên `location`/`device`, API sẽ trả lỗi **HTTP 400**.

### 2.3. Cảm biến (`sensor`)
| Giá trị `sensor` | Ý nghĩa | Kiểu dữ liệu mẫu & Ngưỡng cảnh báo |
| --- | --- | --- |
| `temp` | Nhiệt độ (°C) | Số thực (vd: `28.0`, `31.5`; cảnh báo khẩn cấp khi `>= 45°C`) |
| `gas` | Khí gas MQ2 (ppm) | Số nguyên (vd: `0` = an toàn, `>= 400 ppm` = tự bật quạt bếp 100% & cảnh báo) |
| `light` | Cảm biến ánh sáng CDS / LDR (tín hiệu số DO hoặc analog AO / %) | Analog/`%` (`<= CDS_DARK_THRESHOLD`, mặc định `30` là trời tối/thiếu sáng) hoặc số `0`/`1`/`HIGH`/`LOW` (so với `CDS_DIGITAL_DARK_VALUE`, mặc định `1` = tối). MQTT topic: `home/+/light/status` |
| `pir` | Cảm biến chuyển động PIR | `0` (không có người) hoặc `1` (có chuyển động; cảnh báo khi bật Chế độ Vắng nhà) |
| `vibration` | Cảm biến rung cảnh báo động đất SW-420 | Tín hiệu số `0` (`Ổn định`) hoặc `1`/`HIGH`/`VIBRATION`, hoặc analog `>= 700` (`CẢNH BÁO RUNG CHẤN!`, Cooldown `45s`). MQTT topic: `home/+/vibration/status` |

---

## 3. Chi tiết các REST API

### 3.1. `GET /health` — Kiểm tra trạng thái hệ thống
Dùng để hiển thị đèn trạng thái (Online/Offline) cho Backend, AI Ollama và MQTT trên giao diện.

- **Method & Path:** `GET /health`
- **Request Body:** Không có
- **Response (`200 OK`):**
```json
{
  "status": "ok",
  "fastapi": "running",
  "ollama": {
    "alive": true,
    "url": "http://localhost:11434",
    "model": "smart-butler",
    "fallback_model": "qwen2.5:3b",
    "version": "0.40.21"
  },
  "mqtt": {
    "connected": false,
    "broker": "localhost",
    "port": 1883
  },
  "cloud_provider": "gemini",
  "gemini_configured": false,
  "groq_configured": false,
  "web_search_enabled": true,
  "ws_clients": 1,
  "active_chat_sessions": 2,
  "database": {
    "ok": true,
    "file": "smart_home.db",
    "action_logs": 12,
    "sensor_logs": 40
  },
  "server_time_hcm": {
    "iso_time": "2026-12-09T17:20:05+07:00",
    "formatted": "09/12/2026 17:20:05",
    "...": "(cấu trúc đầy đủ xem mục 3.7)"
  }
}
```

---

### 3.2. `GET /api/sensors` — Lấy toàn bộ dữ liệu cảm biến & trạng thái thiết bị hiện tại
Gọi một lần khi mới tải trang để vẽ dashboard ban đầu (sau đó nhận cập nhật tự động qua WebSocket `/ws/sensors`).

- **Method & Path:** `GET /api/sensors`
- **Request Body:** Không có
- **Response (`200 OK`):**
```json
{
  "status": "ok",
  "sensors": {
    "balcony":     { "temp": 28.0, "gas": 0, "light": 0, "pir": 0, "vibration": 0 },
    "bathroom":    { "temp": 28.0, "gas": 0, "light": 0, "pir": 0, "vibration": 0 },
    "bedroom":     { "temp": 28.0, "gas": 0, "light": 0, "pir": 0, "vibration": 0 },
    "gate":        { "temp": 28.0, "gas": 0, "light": 0, "pir": 0, "vibration": 0 },
    "kitchen":     { "temp": 28.0, "gas": 0, "light": 0, "pir": 0, "vibration": 0 },
    "living_room": { "temp": 28.0, "gas": 0, "light": 0, "pir": 0, "vibration": 0 },
    "yard":        { "temp": 28.0, "gas": 0, "light": 0, "pir": 0, "vibration": 0 }
  },
  "sensor_meta": {
    "cds_light": {
      "has_data": true,
      "location": "living_room",
      "location_vi": "Phòng khách",
      "value": "10",
      "display_value": "10%",
      "is_dark": true,
      "status_vi": "Trời tối - Thiếu sáng",
      "updated_at_hcm": "2026-12-17T11:40:00+07:00",
      "updated_time": "11:40:00"
    },
    "sw420_vibration": {
      "has_data": true,
      "location": "living_room",
      "location_vi": "Phòng khách",
      "value": "1",
      "display_value": "Rung chấn (DO=1)",
      "is_vibrating": true,
      "status_vi": "CẢNH BÁO RUNG CHẤN!",
      "updated_at_hcm": "2026-12-17T11:40:05+07:00",
      "updated_time": "11:40:05"
    },
    "thresholds": {
      "cds_dark_threshold": 30.0,
      "cds_digital_dark_value": 1,
      "sw420_vibration_threshold": 1.0,
      "sw420_analog_threshold": 700.0
    }
  },
  "devices": {
    "gate":        { "door":  { "state": "CLOSE", "value": 0 } },
    "living_room": { "light": { "state": "OFF",   "value": 0 } },
    "kitchen":     { "fan":   { "state": "OFF",   "value": 0 }, "light": { "state": "OFF", "value": 0 } },
    "bathroom":    { "fan":   { "state": "OFF",   "value": 0 } }
  }
}
```

---

### 3.3. `POST /api/device/control` — Điều khiển thiết bị thủ công từ nút bấm / thanh trượt
Gửi lệnh trực tiếp tới MQTT topic `home/{location}/{device}/set` và đồng bộ trạng thái tới mọi client đang kết nối WebSocket.

- **Method & Path:** `POST /api/device/control`
- **Headers:** `Content-Type: application/json`
- **Request Body:**
```json
{
  "location": "kitchen",
  "device": "fan",
  "state": "ON",
  "value": 60
}
```
- **Response thành công (`200 OK`):**
```json
{
  "status": "ok",
  "topic": "home/kitchen/fan/set",
  "payload": {
    "state": "ON",
    "value": 60
  },
  "mqtt_published": true,
  "message": "Đã gửi lệnh bật quạt ở bếp mức 60% thành công."
}
```
*(Nếu MQTT Broker chưa bật, `mqtt_published` sẽ là `false` nhưng server vẫn trả `200 OK` kèm thông báo cụ thể.)*

- **Response lỗi validate (`400 Bad Request`):**
```json
{
  "detail": "Giá trị điều khiển (150) vượt giới hạn an toàn 0–100."
}
```

- **Ví dụ `fetch()` trong JS:**
```js
async function controlDevice(location, device, state, value) {
  const res = await fetch(`${API_BASE}/api/device/control`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ location, device, state, value }),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || "Lỗi điều khiển thiết bị");
  return data;
}
```

---

### 3.4. `POST /api/chat` — Chat tiếng Việt nhiều lượt qua bộ định tuyến Hybrid Router
Gửi câu nói tự nhiên của người dùng tới Backend. Hệ thống **Hybrid Router** tự động định tuyến thông minh theo 3 bước:
- **`route = "local_iot"`:** Câu lệnh điều khiển thiết bị / đọc cảm biến trong nhà → xử lý cực nhanh & riêng tư bằng model Ollama cục bộ `smart-butler`.
- **`route = "cloud_gemini"` hoặc `"cloud_groq"`:** Câu hỏi kiến thức ngoài lề / trò chuyện mở rộng → gọi Cloud LLM (tự động Failover giữa Gemini và Groq), kèm tìm kiếm mạng thời gian thực (`web_searched = true` + `sources`) khi cần.
- **`route = "local_fallback"`:** Tự động kích hoạt khi chưa cấu hình API Key Cloud hoặc mất mạng → gọi model cục bộ `qwen2.5:3b` ở chế độ trò chuyện tự do (`temperature=0.7`), đảm bảo không bao giờ lỗi `HTTP 500`.

Backend vẫn tự động lưu **tối đa 8 lượt hội thoại gần nhất (16 tin nhắn)** theo `session_id` để giữ mạch hội thoại liền mạch giữa câu lệnh trong nhà và câu hỏi ngoài lề.

- **Method & Path:** `POST /api/chat`
- **Headers:** `Content-Type: application/json`
- **Request Body:**
```json
{
  "message": "Bật quạt bếp mức 60 giúp tôi",
  "session_id": "web_user_01"
}
```
> **Trường `session_id` (tùy chọn — tương thích ngược):**
> - Nếu Frontend chỉ gửi `{"message": "..."}` (không truyền `session_id`), Backend tự dùng `session_id = "default"` nên code cũ không bị lỗi.
> - Để tách riêng cuộc trò chuyện cho từng thiết bị/người dùng (Web HTML vs Zalo Mini App), Frontend nên sinh một mã `session_id` lưu trong `localStorage` và gửi kèm trong mọi request `/api/chat`, `/api/chat/history`, `/api/chat/reset`.

- **Response khi điều khiển thiết bị — Luồng Local IoT (`200 OK`):**
```json
{
  "reply": "Đã gửi lệnh bật quạt ở bếp mức 60% thành công.",
  "action": {
    "tool": "control_device",
    "args": {
      "location": "kitchen",
      "device": "fan",
      "state": "ON",
      "value": 60
    }
  },
  "mqtt_published": true,
  "session_id": "web_user_01",
  "normalized_message": "bật quạt bếp mức 60 giúp tôi",
  "route": "local_iot",
  "web_searched": false,
  "sources": []
}
```
- **Response khi hỏi cảm biến — Luồng Local IoT (`200 OK`):**
```json
{
  "reply": "Cảm biến khí gas ở bếp hiện ở mức an toàn (0), không phát hiện rò rỉ khí gas.",
  "action": {
    "tool": "get_sensor",
    "args": {
      "location": "kitchen",
      "sensor": "gas"
    }
  },
  "mqtt_published": false,
  "session_id": "web_user_01",
  "normalized_message": "bếp có bị rò rỉ khí gas không?",
  "route": "local_iot",
  "web_searched": false,
  "sources": []
}
```
- **Response khi hỏi thông tin thời gian thực — Luồng Cloud LLM / Local Fallback + Web Search (`200 OK`):**
```json
{
  "reply": "Theo dự báo mới nhất hôm nay tại TP.HCM, trời có nắng gián đoạn...",
  "action": null,
  "mqtt_published": false,
  "session_id": "web_user_01",
  "normalized_message": "thời tiết tp.hcm hôm nay thế nào?",
  "route": "cloud_gemini",
  "web_searched": true,
  "sources": [
    {
      "title": "Thời tiết Hồ Chí Minh hôm nay & ngày mai",
      "snippet": "Dự báo thời tiết Hồ Chí Minh hôm nay...",
      "url": "https://thoitiethcm.edu.vn/ho-chi-minh/"
    }
  ]
}
```
| Trường mới | Kiểu | Ý nghĩa |
| --- | --- | --- |
| `route` | `string` | `"local_iot"`, `"cloud_gemini"`, `"cloud_groq"`, hoặc `"local_fallback"` |
| `web_searched` | `boolean` | `true` nếu câu trả lời có kết hợp tra cứu Web Search thời gian thực |
| `sources` | `array` | Danh sách `[{ "title", "snippet", "url" }]` để hiển thị link nguồn tham khảo |
- **Lưu ý UX:** Lần gọi đầu tiên sau khi khởi động server, AI có thể mất vài giây đến vài chục giây để nạp model vào GPU (timeout Backend đặt là 90 giây). Frontend nên hiện trạng thái *"Quản gia đang xử lý..."* trong lúc chờ `fetch`.

---

### 3.5. `GET /api/chat/history` — Lấy lại toàn bộ lịch sử phiên chat từ SQLite (`smart_home.db`)
Gọi ngay khi người dùng mở trang web, bấm F5 reload hoặc chọn một cuộc trò chuyện cũ ở Sidebar để vẽ lại toàn bộ tin nhắn (bao gồm cả tin báo cáo khẩn cấp `msg_type = "emergency_alert"` kèm chỉ số `metrics`).

- **Method & Path:** `GET /api/chat/history?session_id=web_user_01`
  *(Nếu bỏ trống `session_id`, mặc định là `default`.)*
- **Request Body:** Không có
- **Response (`200 OK`):**
```json
{
  "status": "ok",
  "session_id": "web_user_01",
  "total_messages": 2,
  "max_messages": 150,
  "messages": [
    {
      "id": 10,
      "session_id": "web_user_01",
      "role": "user",
      "msg_type": "normal",
      "content": "Bật quạt bếp mức 50 giúp tôi",
      "action": null,
      "metrics": null,
      "route": null,
      "web_searched": false,
      "sources": [],
      "mqtt_published": false,
      "timestamp_hcm": "2026-12-12T14:50:01+07:00"
    },
    {
      "id": 11,
      "session_id": "web_user_01",
      "role": "assistant",
      "msg_type": "emergency_alert",
      "content": "Cảnh báo khẩn cấp lúc 14:50: Cảm biến khí gas tại Bếp đo được 550 ppm...",
      "action": {
        "tool": "control_device",
        "args": { "location": "kitchen", "device": "fan", "state": "ON", "value": 100 }
      },
      "metrics": {
        "alert_type": "gas_leak",
        "location_vi": "Bếp",
        "sensor_vi": "Khí gas",
        "value": "550 ppm",
        "threshold": "400 ppm",
        "formatted_time": "12/12/2026 14:50:05"
      },
      "route": "autonomy_safety",
      "web_searched": false,
      "sources": [],
      "mqtt_published": false,
      "timestamp_hcm": "2026-12-12T14:50:05+07:00"
    }
  ]
}
```

---

### 3.6. Quản lý nhiều cuộc trò chuyện (`GET /api/chat/sessions`, `DELETE /api/chat/sessions/{session_id}`, `POST /api/chat/reset`)

#### (a) `GET /api/chat/sessions` — Danh sách toàn bộ cuộc trò chuyện đã lưu
Sắp xếp theo thời gian cập nhật gần nhất (`updated_at_hcm` giảm dần).
- **Method & Path:** `GET /api/chat/sessions?limit=30`
- **Response (`200 OK`):**
```json
{
  "status": "ok",
  "count": 1,
  "sessions": [
    {
      "session_id": "chat_1797061800000",
      "title": "Kiểm tra khí gas ở bếp",
      "created_at_hcm": "2026-12-12T14:50:00+07:00",
      "updated_at_hcm": "2026-12-12T14:50:05+07:00",
      "message_count": 3
    }
  ]
}
```

#### (b) `DELETE /api/chat/sessions/{session_id}` — Xóa hẳn một cuộc trò chuyện
Xóa phiên chat và toàn bộ tin nhắn của phiên đó khỏi `smart_home.db`.
- **Method & Path:** `DELETE /api/chat/sessions/chat_1797061800000`
- **Response (`200 OK`):**
```json
{
  "status": "ok",
  "session_id": "chat_1797061800000",
  "deleted_messages": 3,
  "deleted_sessions": 1,
  "message": "Đã xóa cuộc trò chuyện 'chat_1797061800000'."
}
```

#### (c) `POST /api/chat/reset` — Xóa lịch sử hội thoại theo body JSON
- **Method & Path:** `POST /api/chat/reset`
- **Request Body:** `{ "session_id": "web_user_01" }` (bỏ trống mặc định `"default"`).

#### Gợi ý lưu trạng thái khung chat & gắn nút "Cuộc trò chuyện mới" trên Web HTML/JS
```js
// 1. Tạo hoặc lấy lại session_id cố định cho trình duyệt hiện tại
function getSessionId() {
  let sid = localStorage.getItem("smart_home_session_id");
  if (!sid) {
    sid = "web_" + Math.random().toString(36).slice(2, 10);
    localStorage.setItem("smart_home_session_id", sid);
  }
  return sid;
}

// 2. Khi vừa mở / F5 trang web -> tải lại lịch sử chat
async function loadChatHistory() {
  const sid = getSessionId();
  const res = await fetch(`${API_BASE}/api/chat/history?session_id=${encodeURIComponent(sid)}`);
  const data = await res.json();
  clearChatUI();
  data.messages.forEach((m) => appendMessageBubble(m.role, m.content));
}

// 3. Gửi tin nhắn mới (giữ nguyên ngữ cảnh nhiều lượt)
async function sendChatMessage(text) {
  const res = await fetch(`${API_BASE}/api/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message: text, session_id: getSessionId() }),
  });
  return await res.json();
}

// 4. Gắn vào nút "Cuộc trò chuyện mới"
async function startNewConversation() {
  const sid = getSessionId();
  await fetch(`${API_BASE}/api/chat/reset`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sid }),
  });
  clearChatUI();
}
```

---

### 3.7. `GET /api/time` — Thời gian thực TP.HCM (GMT+7)
Server tự cập nhật biến `current_hcm_time` **mỗi 1 giây** theo múi giờ cố định `UTC+07:00` (`Asia/Ho_Chi_Minh`). Frontend dùng để hiển thị đồng hồ chuẩn theo máy chủ (không phụ thuộc giờ trên điện thoại người dùng). Quản gia AI cũng nhận ngữ cảnh này mỗi lượt chat nên trả lời đúng khi chủ nhà hỏi *"Bây giờ là mấy giờ?"*.

- **Method & Path:** `GET /api/time`
- **Response (`200 OK`):**
```json
{
  "status": "ok",
  "timezone": "Asia/Ho_Chi_Minh",
  "utc_offset": "+07:00",
  "current_hcm_time": {
    "iso_time": "2026-12-09T17:20:05+07:00",
    "formatted": "09/12/2026 17:20:05",
    "date": "2026-12-09",
    "time": "17:20:05",
    "hour": 17,
    "minute": 20,
    "second": 5,
    "day_of_week": 2,
    "day_name": "Thứ 4",
    "is_weekend": false,
    "time_slot": "evening",
    "time_slot_vi": "buổi tối",
    "timezone": "Asia/Ho_Chi_Minh",
    "utc_offset": "+07:00",
    "unix_timestamp": 1796811605
  }
}
```
| Trường | Ý nghĩa |
| --- | --- |
| `day_of_week` | `0` = Thứ 2 … `5` = Thứ 7, `6` = Chủ nhật |
| `is_weekend` | `true` nếu là Thứ 7 hoặc Chủ nhật |
| `time_slot` | `morning` (05–11h), `afternoon` (11–17h), `evening` (17–22h), `night` (22–05h) |

> Cùng cấu trúc này còn được đính kèm trong trường `server_time_hcm` của `GET /health` và của mọi gói tin WebSocket `/ws/sensors`.

---

### 3.8. `GET /api/logs/actions` — Lịch sử thao tác thiết bị của chủ nhà
Mọi lệnh điều khiển **hợp lệ** đều được tự động lưu vào SQLite (`smart-home-backend/smart_home.db`, bảng `action_logs`), kèm giờ chuẩn TP.HCM và **ảnh chụp toàn bộ cảm biến tại đúng thời điểm thao tác** (`env_snapshot_json`) để làm dữ liệu học thói quen sau này.

| `source` | Nguồn phát sinh |
| --- | --- |
| `ai_chat` | Quản gia AI thực thi qua `POST /api/chat` |
| `manual_web` | Người dùng bấm nút qua `POST /api/device/control` |
| `mqtt_sync` | Dành sẵn cho đồng bộ trạng thái từ phần cứng (chưa phát sinh) |

- **Method & Path:** `GET /api/logs/actions?limit=5&location=kitchen`
  - `limit` *(tùy chọn)*: 1–500, mặc định `50`.
  - `location` *(tùy chọn)*: một trong các mã ở mục 2.1 (sai mã trả `400`).
- **Response (`200 OK`)** — mới nhất đứng đầu:
```json
{
  "status": "ok",
  "count": 1,
  "limit": 5,
  "location": "kitchen",
  "actions": [
    {
      "id": 1,
      "timestamp_hcm": "2026-12-09T17:20:10+07:00",
      "date_hcm": "2026-12-09",
      "hour": 17,
      "minute": 20,
      "day_of_week": 2,
      "is_weekend": false,
      "time_slot": "evening",
      "source": "manual_web",
      "location": "kitchen",
      "device": "fan",
      "state": "ON",
      "value": 65,
      "env_snapshot_json": {
        "kitchen": { "temp": 28.0, "gas": 0, "light": 0, "pir": 0 },
        "yard":    { "temp": 28.0, "gas": 0, "light": 0, "pir": 0 }
      }
    }
  ]
}
```
> `env_snapshot_json` được Backend parse sẵn thành object JSON (Frontend không cần `JSON.parse`).
>
> Hai API điều khiển cũng trả thêm trường `action_log_id` (id bản ghi vừa lưu) trong response của `POST /api/device/control` và `POST /api/chat` (khi có lệnh `control_device`).

---

### 3.9. `GET /api/logs/sensors` — Lịch sử môi trường từ cảm biến MQTT
Mỗi tin nhắn MQTT `home/{location}/{sensor}/status` hợp lệ được lưu vào bảng `sensor_logs`. **Chống ghi trùng:** nếu cùng một cảm biến gửi lại đúng giá trị cũ trong vòng 60 giây thì bỏ qua (giá trị thay đổi thì ghi ngay).

- **Method & Path:** `GET /api/logs/sensors?limit=20&location=kitchen` (tham số giống mục 3.8)
- **Response (`200 OK`):**
```json
{
  "status": "ok",
  "count": 1,
  "limit": 20,
  "location": "kitchen",
  "sensors": [
    {
      "id": 1,
      "timestamp_hcm": "2026-12-09T17:25:00+07:00",
      "hour": 17,
      "day_of_week": 2,
      "location": "kitchen",
      "sensor": "gas",
      "raw_value": "420",
      "numeric_value": 420
    }
  ]
}
```
> `raw_value` là nội dung gốc nhận từ MQTT; `numeric_value` là số được trích xuất tự động (`null` nếu payload không chứa số).

---

### 3.10. `POST /api/tts` — Tổng hợp giọng nói tự nhiên Neural TTS (MP3)
Sinh âm thanh tiếng Việt mượt mà (không dùng GPU cục bộ) với 2 giọng đọc:
- `vi-VN-NamMinhNeural` *(mặc định — giọng nam quản gia trầm ấm)*
- `vi-VN-HoaiMyNeural` *(giọng nữ nhẹ nhàng)*

- **Method & Path:** `POST /api/tts`
- **Headers:** `Content-Type: application/json`
- **Request Body:**
```json
{
  "text": "Chào chủ nhân, nhiệt độ ngoài sân hiện là 31°C, bếp an toàn 100%.",
  "voice": "vi-VN-NamMinhNeural",
  "rate": "+5%"
}
```
- **Response (`200 OK`):** Dữ liệu nhị phân `audio/mpeg` (MP3) đã kiểm chứng hợp lệ kèm header `Content-Length`, `X-TTS-Engine` (`edge-tts` hoặc `gtts`) và `X-TTS-Voice` (được mở qua CORS `expose_headers`). Backend ưu tiên **Edge Neural TTS** và tự động chuyển dự phòng sang **`gTTS`** khi Edge gặp lỗi kết nối/timeout; nếu cả hai tầng đều lỗi sẽ trả `HTTP 502/504` để Frontend tự chuyển sang `window.speechSynthesis`. *(Endpoint `POST /api/tts/stream` dùng chung schema và cơ chế này.)*

---

### 3.11. Nhóm API Tầng AI Tự trị (`/api/autonomy/*`)

#### (a) `GET /api/autonomy/status` — Trạng thái & danh sách thói quen đã học
```json
{
  "status": "ok",
  "auto_mode": true,
  "away_mode": false,
  "routine_count": 3,
  "learned_routines": [
    {
      "id": 1,
      "is_weekend": false,
      "hour": 18,
      "location": "living_room",
      "device": "light",
      "state": "ON",
      "value": 100,
      "confidence": 1.0,
      "sample_count": 5,
      "enabled": true,
      "last_triggered_date": null
    }
  ]
}
```

#### (b) `POST /api/autonomy/toggle` — Bật/tắt chế độ Tự động hoặc Vắng nhà
```json
{
  "auto_mode": true,
  "away_mode": false
}
```

#### (c) `POST /api/autonomy/train` — Kích hoạt học lại thói quen từ `smart_home.db`
Gom nhóm `action_logs` theo `(is_weekend, hour, location, device)`, giữ lại quy tắc lặp lại tối thiểu 3 lần và độ nhất quán >= 70%.

#### (d) `POST /api/autonomy/seed-demo` — Nạp 7 ngày dữ liệu mẫu vào `action_logs`
Tiện ích trình diễn/kiểm thử học thói quen (12h bật quạt bếp 60%, 18h bật đèn phòng khách, 23h tắt đèn phòng khách...).

#### (e) `POST /api/autonomy/simulate-sensor` — Mô phỏng cảm biến khẩn cấp
```json
{
  "location": "living_room",
  "sensor": "vibration",
  "value": "1",
  "force": true
}
```
Hỗ trợ mô phỏng đầy đủ các cảm biến: `gas`, `temp`/`temperature`, `pir`, `light`/`cds` và `vibration`/`sw420`.
- `kitchen` + `gas >= 400 ppm`: tự bật quạt bếp 100%, lưu báo cáo vào lịch sử chat và đẩy `emergency_report`.
- `vibration` = `1`/`HIGH`/`VIBRATION` hoặc analog `>= 700`: lập tức lập báo cáo động đất / rung chấn (`message_type="emergency_report"`, `route="emergency_auto"`, tổng hợp nhanh gas/nhiệt độ/ánh sáng & lời khuyên an toàn), lưu vào `chat_messages` (không ghi đè tiêu đề phiên) và phát `emergency_report` qua WebSocket (Cooldown `45s`).
- `light` <= `CDS_DARK_THRESHOLD` (hoặc `DO == CDS_DIGITAL_DARK_VALUE`): nếu `auto_mode=true` sẽ tự bật đèn và lưu `autonomy_action`; nếu `auto_mode=false` sẽ gửi thông báo nhẹ `sensor_alert` vào khung chat (Cooldown `300s`).

*(Ngoài `POST /api/tts`, backend cũng cung cấp `POST /api/tts/stream` dùng chung schema JSON và cơ chế dự phòng `edge-tts` -> `gTTS`.)*

---

### 3.12. Nhóm API Kịch bản gộp (`/api/scenes`) & Hẹn giờ tự nhiên (`/api/schedules`)

#### (a) `GET /api/scenes` — Danh sách kịch bản gộp (Scenes)
Trả về các kịch bản đã lưu trong SQLite (mặc định có sẵn 4 kịch bản: `sleep_mode`, `away_mode`, `home_mode`, `relax_mode`).
```json
{
  "status": "ok",
  "count": 4,
  "scenes": [
    {
      "id": "sleep_mode",
      "name": "Đi ngủ",
      "triggers": ["đi ngủ", "tôi đi ngủ", "chúc ngủ ngon"],
      "actions": [
        { "device": "light", "location": "living_room", "action": "OFF", "value": 0 },
        { "device": "light", "location": "kitchen", "action": "OFF", "value": 0 }
      ],
      "reply_template": "Chúc bạn ngủ ngon nhé! Tôi đã tắt đèn và chuẩn bị chế độ nghỉ ngơi cho bạn rồi."
    }
  ]
}
```

#### (b) `POST /api/scenes` — Tạo mới hoặc cập nhật kịch bản
- Tự động chặn lệnh mở khóa cửa/cổng (`device == "door"` và `action` là `OPEN`/`ON`) với lỗi `HTTP 400` vì lý do an toàn.
```json
{
  "id": "movie_night",
  "name": "Xem phim",
  "triggers": ["xem phim", "chế độ xem phim"],
  "actions": [
    { "device": "light", "location": "living_room", "action": "OFF", "value": 0 },
    { "device": "fan", "location": "living_room", "action": "ON", "value": 40 }
  ],
  "reply_template": "Tôi đã bật chế độ xem phim cho bạn rồi nhé."
}
```

#### (c) `DELETE /api/scenes/{scene_id}` — Xóa một kịch bản

#### (d) `GET /api/schedules?session_id=...` — Danh sách lịch hẹn đang chờ (`pending`)
```json
{
  "status": "ok",
  "count": 1,
  "schedules": [
    {
      "id": "task_1797619000_abcd",
      "description": "Tắt đèn phòng khách",
      "actions": [
        { "device": "light", "location": "living_room", "action": "OFF", "value": 0 }
      ],
      "execute_at": "2026-12-19T22:30:00+07:00",
      "status": "pending",
      "session_id": "default"
    }
  ]
}
```

#### (e) `DELETE /api/schedules/{task_id}` — Hủy lịch hẹn đang chờ
Trả về `status: "ok"`, thông tin lịch vừa hủy (`cancelled`) và số lịch còn lại (`pending_count`).

---

## 4. WebSocket Realtime (`WS /ws/sensors`)

WebSocket hỗ trợ **nhiều client mở cùng lúc** (ví dụ: trình duyệt Web HTML và Zalo Mini App chạy song song). Mọi thay đổi từ cảm biến MQTT hoặc lệnh điều khiển thiết bị từ một bên đều được phát đồng bộ (broadcast) tức thì tới tất cả các client còn lại.

### Các loại gói tin JSON nhận được từ server

> **Mới (v1.3.0):** Mọi gói tin WebSocket bên dưới đều kèm thêm trường `server_time_hcm` (cấu trúc như mục 3.7) cho biết giờ TP.HCM tại thời điểm server gửi.

#### (1) `sensor_snapshot` — Gửi ngay lập tức khi vừa kết nối
```json
{
  "type": "sensor_snapshot",
  "data": {
    "kitchen": { "temp": 28.0, "gas": 0, "light": 0, "pir": 0 }
  },
  "devices": {
    "kitchen": { "fan": { "state": "OFF", "value": 0 } }
  }
}
```

#### (2) `sensor_update` — Gửi mỗi khi MQTT có tin mới từ `home/{location}/{sensor}/status`
```json
{
  "type": "sensor_update",
  "topic": "home/kitchen/gas/status",
  "data": {
    "kitchen": { "temp": 28.0, "gas": 420, "light": 0, "pir": 0 }
  },
  "devices": { "...": "..." }
}
```

#### (3) `device_update` — Gửi mỗi khi có lệnh điều khiển từ `/api/device/control` hoặc `/api/chat`
```json
{
  "type": "device_update",
  "source": "ai_chat",
  "topic": "home/kitchen/fan/set",
  "action": {
    "location": "kitchen",
    "device": "fan",
    "state": "ON",
    "value": 60
  },
  "mqtt_published": true,
  "devices": {
    "kitchen": { "fan": { "state": "ON", "value": 60 } }
  },
  "data": { "...": "..." }
}
```
*(Trường `source` nhận giá trị `"manual_control"`, `"ai_chat"`, `"autonomy_safety"` hoặc `"autonomy_routine"`.)*

#### (4) `emergency_report` — Báo cáo khẩn cấp chủ động (Động đất SW-420 / Rò rỉ gas >= 400 ppm / Nhiệt độ >= 45°C / Đột nhập khi Vắng nhà)
Khi phát hiện sự cố, Backend tự lưu báo cáo vào bảng `chat_messages` của phiên đang hoạt động gần nhất (**không ghi đè tiêu đề phiên**) và phát đồng thời gói tin này xuống mọi trình duyệt:
- Với **động đất / rung chấn SW-420**: `alert_type = "earthquake"`, `msg_type = "emergency_report"`, `route = "emergency_auto"`, trường `metrics` kèm `other_sensors` và `other_sensors_text` tổng hợp nhanh gas, nhiệt độ, ánh sáng.
- Với **khí gas / nhiệt độ / đột nhập PIR**: `alert_type` là `"gas_leak"`, `"high_temp"` hoặc `"intrusion"`, `msg_type = "emergency_alert"`.
```json
{
  "type": "emergency_report",
  "session_id": "chat_1797061800000",
  "message_id": 15,
  "msg_type": "emergency_report",
  "message_type": "emergency_report",
  "route": "emergency_auto",
  "alert_type": "earthquake",
  "severity": "critical",
  "location": "living_room",
  "sensor": "vibration",
  "value": "1",
  "content": "Cảnh báo khẩn cấp động đất / rung chấn lúc 11:40:05 (giờ TP.HCM): Cảm biến rung SW-420 tại Phòng khách phát hiện rung chấn mạnh (Rung chấn (DO=1))...",
  "metrics": {
    "alert_type": "earthquake",
    "location": "living_room",
    "location_vi": "Phòng khách",
    "sensor": "vibration",
    "sensor_vi": "Rung chấn - Động đất (SW-420)",
    "value": "Rung chấn (DO=1)",
    "threshold": "Tín hiệu số 1/HIGH hoặc analog >= 700",
    "other_sensors_text": "Khí gas bếp: 0 ppm (An toàn) | Nhiệt độ sân: 28 °C | Ánh sáng: 10% (Trời tối - Thiếu sáng)",
    "timestamp_hcm": "2026-12-17T11:40:05+07:00",
    "formatted_time": "17/12/2026 11:40:05"
  },
  "action": null,
  "mqtt_published": false,
  "timestamp_hcm": "2026-12-17T11:40:05+07:00"
}
```

#### (5) `autonomy_action`, `sensor_alert` & `autonomy_suggestion` — Tự động & Thông báo cảm biến
- `autonomy_action`: phát khi AI tự bật/tắt `light` hoặc `fan` theo thói quen hoặc khi cảm biến ánh sáng CDS báo trời tối (`auto_mode=true`).
- `sensor_alert`: phát khi cảm biến ánh sáng CDS ghi nhận trời tối/thiếu sáng trong khi `auto_mode=false` (kèm `metrics` và `suggested_action` để người dùng bấm bật đèn ngay).
- `autonomy_suggestion`: phát khi đến giờ thói quen mở/đóng `gate`/`door` (không tự mở, kèm `suggested_action` để chủ nhà bấm xác nhận).

#### (6) `schedule_executed` — Thông báo khi lịch hẹn tự nhiên đến giờ thực thi
Vòng lặp nền `scheduler_scenes.py` quét mỗi `5s` theo giờ TP.HCM (`UTC+07:00`). Khi lịch hẹn đến hạn, backend thực thi lần lượt từng thiết bị (cách nhau `0.25s`), lưu thông báo tự nhiên vào `chat_messages` và phát gói tin này để Frontend hiển thị vào khung chat, cập nhật danh sách **Lịch hẹn** và đọc giọng nói TTS:
```json
{
  "type": "schedule_executed",
  "task_id": "task_1797619000_abcd",
  "session_id": "default",
  "message_id": 42,
  "description": "Tắt đèn phòng khách",
  "content": "Đến giờ rồi, tôi vừa tắt đèn phòng khách cho bạn xong nhé.",
  "actions": [
    { "device": "light", "location": "living_room", "action": "OFF", "value": 0 }
  ],
  "timestamp_hcm": "2026-12-19T22:30:02+07:00"
}
```

### Ví dụ kết nối WebSocket trong HTML/JS
```js
function connectWebSocket() {
  const ws = new WebSocket(WS_URL);

  ws.onopen = () => console.log("Đã kết nối WebSocket Smart Home");

  ws.onmessage = (event) => {
    const msg = JSON.parse(event.data);

    if (msg.type === "sensor_snapshot" || msg.type === "sensor_update") {
      renderSensors(msg.data);
      if (msg.devices) renderDevices(msg.devices);
    }

    if (msg.type === "device_update") {
      renderDevices(msg.devices);
    }
  };

  ws.onclose = () => {
    console.warn("Mất kết nối WebSocket, thử nối lại sau 3 giây...");
    setTimeout(connectWebSocket, 3000);
  };
}
```
