/* ==========================================================================
   Smart Home AI Butler — Frontend Logic (Pure Vanilla JS)
   Kết nối đầy đủ tới FastAPI Backend (/health, /api/sensors, /api/device/control,
   /api/chat, /api/chat/history, /api/chat/reset, WS /ws/sensors)
   ========================================================================== */

(() => {
  "use strict";

  // --------------------------------------------------------------------------
  // 1. Tự động nhận diện Base URL & WebSocket URL
  //    - Chạy qua http://localhost:8000/app/, IP LAN, hoặc HTTPS Cloudflare -> dùng window.location.origin
  //    - Mở trực tiếp file HTML (file://) -> mặc định http://localhost:8000
  // --------------------------------------------------------------------------
  const isFileProtocol =
    window.location.protocol === "file:" ||
    !window.location.origin ||
    window.location.origin === "null";

  const API_BASE = isFileProtocol ? "http://localhost:8000" : window.location.origin;
  const WS_BASE = API_BASE.replace(/^https:/i, "wss:").replace(/^http:/i, "ws:");
  const WS_URL = `${WS_BASE}/ws/sensors`;
  const isEmbedMode = new URLSearchParams(window.location.search).get("embed") === "true";

  function postToParent(payload) {
    if (!window.parent || window.parent === window) return;
    try {
      window.parent.postMessage({ source: "smart-butler", ...payload }, "*");
    } catch (err) {
      console.error("[EMBED POSTMESSAGE ERROR]", err);
    }
  }

  // Quản lý session_id & tùy chọn giọng nói trong localStorage
  const SESSION_STORAGE_KEY = "smart_home_session_id";
  const THEME_STORAGE_KEY = "smart_home_theme";
  const AUTO_SEND_VOICE_KEY = "smart_home_auto_send_voice";
  const AUTO_SPEAK_KEY = "smart_home_auto_speak";
  const VOICE_MODEL_KEY = "smart_home_voice_model";
  const SPEECH_RATE_KEY = "smart_home_speech_rate";

  function readBoolStorage(key, defaultValue = true) {
    try {
      const raw = localStorage.getItem(key);
      if (raw === "true") return true;
      if (raw === "false") return false;
      localStorage.setItem(key, String(Boolean(defaultValue)));
      return Boolean(defaultValue);
    } catch (err) {
      console.error("[TTS ERROR]", err);
      return Boolean(defaultValue);
    }
  }

  function readVoiceModelStorage() {
    const saved = localStorage.getItem(VOICE_MODEL_KEY);
    if (saved && ["vi-VN-NamMinhNeural", "vi-VN-HoaiMyNeural", "browser"].includes(saved)) {
      return saved;
    }
    localStorage.setItem(VOICE_MODEL_KEY, "vi-VN-NamMinhNeural");
    return "vi-VN-NamMinhNeural";
  }

  function readSpeechRateStorage() {
    const raw = parseFloat(localStorage.getItem(SPEECH_RATE_KEY) || "1.05");
    if (!Number.isNaN(raw) && raw >= 0.9 && raw <= 1.25) {
      return Number(raw.toFixed(2));
    }
    localStorage.setItem(SPEECH_RATE_KEY, "1.05");
    return 1.05;
  }

  function getSessionId() {
    const saved = localStorage.getItem(SESSION_STORAGE_KEY);
    if (saved && saved.trim()) return saved.trim();
    localStorage.setItem(SESSION_STORAGE_KEY, "default");
    return "default";
  }

  const LOCATION_VI = {
    gate: "Cổng",
    yard: "Sân",
    balcony: "Ban công",
    living_room: "Phòng khách",
    bedroom: "Phòng ngủ",
    kitchen: "Bếp",
    bathroom: "Phòng tắm",
  };

  const DEVICE_VI = {
    fan: "Quạt",
    light: "Đèn",
    door: "Cổng / Cửa",
  };

  const SENSOR_VI = {
    temp: "Nhiệt độ",
    gas: "Khí gas",
    light: "Ánh sáng (CDS)",
    pir: "Chuyển động",
    vibration: "Rung chấn - Động đất (SW-420)",
  };

  const ROUTE_META = {
    local_iot: { label: "🏠 Local IoT", cls: "route-local-iot" },
    cloud_gemini_iot: { label: "🏠 Gemini IoT", cls: "route-gemini" },
    cloud_groq_iot: { label: "🏠 Groq IoT", cls: "route-groq" },
    cloud_gemini: { label: "☀ Gemini AI", cls: "route-gemini" },
    cloud_groq: { label: "⚡ Groq AI", cls: "route-groq" },
    local_fallback: { label: "💻 Local Fallback", cls: "route-fallback" },
    emergency_auto: { label: "🚨 Khẩn cấp tự động", cls: "route-emergency" },
    autonomy_safety: { label: "🛡 Phản xạ an toàn", cls: "route-emergency" },
    autonomy_routine: { label: "🤖 AI Tự động", cls: "route-autonomy" },
    autonomy_sensor: { label: "📡 Thông báo cảm biến", cls: "route-local-iot" },
    scene: { label: "🏠 Kịch bản", cls: "route-gemini" },
    schedule: { label: "⏰ Hẹn giờ", cls: "route-gemini" },
  };

  // --------------------------------------------------------------------------
  // 2. DOM Elements
  // --------------------------------------------------------------------------
  const els = {
    sidebar: document.getElementById("sidebar"),
    sidebarOverlay: document.getElementById("sidebarOverlay"),
    openSidebarBtn: document.getElementById("openSidebarBtn"),
    closeSidebarBtn: document.getElementById("closeSidebarBtn"),
    newChatBtn: document.getElementById("newChatBtn"),
    refreshHealthBtn: document.getElementById("refreshHealthBtn"),

    themeToggleBtn: document.getElementById("themeToggleBtn"),
    themeIcon: document.getElementById("themeIcon"),
    themeLabel: document.getElementById("themeLabel"),
    topbarThemeBtn: document.getElementById("topbarThemeBtn"),
    topbarThemeIcon: document.getElementById("topbarThemeIcon"),
    topbarSpeakBtn: document.getElementById("topbarSpeakBtn"),
    topbarSpeakIcon: document.getElementById("topbarSpeakIcon"),
    topbarSpeakLabel: document.getElementById("topbarSpeakLabel"),
    testSpeakerBtn: document.getElementById("testSpeakerBtn"),
    sidebarTestSpeakerBtn: document.getElementById("sidebarTestSpeakerBtn"),
    autoplayBlockedBanner: document.getElementById("autoplayBlockedBanner"),
    autoplayBlockedText: document.getElementById("autoplayBlockedText"),
    butlerAudio: document.getElementById("butlerAudio"),
    toggleAutoSendVoice: document.getElementById("toggleAutoSendVoice"),
    toggleAutoSpeak: document.getElementById("toggleAutoSpeak"),
    selectVoiceModel: document.getElementById("selectVoiceModel"),
    rangeSpeechRate: document.getElementById("rangeSpeechRate"),
    rangeSpeechRateVal: document.getElementById("rangeSpeechRateVal"),
    toggleAutoMode: document.getElementById("toggleAutoMode"),
    toggleAwayMode: document.getElementById("toggleAwayMode"),
    btnTrainRoutines: document.getElementById("btnTrainRoutines"),
    routinesList: document.getElementById("routinesList"),
    sessionsList: document.getElementById("sessionsList"),
    refreshSessionsBtn: document.getElementById("refreshSessionsBtn"),
    schedulesCount: document.getElementById("schedulesCount"),
    schedulesList: document.getElementById("schedulesList"),
    refreshSchedulesBtn: document.getElementById("refreshSchedulesBtn"),
    emergencyBanner: document.getElementById("emergencyBanner"),
    emergencyText: document.getElementById("emergencyText"),
    dismissEmergencyBtn: document.getElementById("dismissEmergencyBtn"),
    listeningBanner: document.getElementById("listeningBanner"),
    listeningText: document.getElementById("listeningText"),
    micBtn: document.getElementById("micBtn"),
    sessionBadge: document.getElementById("sessionBadge"),
    modelPill: document.getElementById("modelPill"),

    dotFastapi: document.getElementById("dotFastapi"),
    textFastapi: document.getElementById("textFastapi"),
    dotOllama: document.getElementById("dotOllama"),
    textOllama: document.getElementById("textOllama"),
    dotMqtt: document.getElementById("dotMqtt"),
    textMqtt: document.getElementById("textMqtt"),
    dotWs: document.getElementById("dotWs"),
    textWs: document.getElementById("textWs"),

    sensorYardTemp: document.getElementById("sensorYardTemp"),
    sensorKitchenGas: document.getElementById("sensorKitchenGas"),
    sensorBalconyLight: document.getElementById("sensorBalconyLight"),
    sensorBalconyPir: document.getElementById("sensorBalconyPir"),
    sensorLivingPir: document.getElementById("sensorLivingPir"),
    sensorBedroomPir: document.getElementById("sensorBedroomPir"),

    cdsLightCard: document.querySelector('[data-sensor-card="cds-light"]'),
    cdsLightIcon: document.getElementById("cdsLightIcon"),
    cdsLightValue: document.getElementById("cdsLightValue"),
    cdsLightStatus: document.getElementById("cdsLightStatus"),
    cdsLightUpdated: document.getElementById("cdsLightUpdated"),

    sw420Card: document.querySelector('[data-sensor-card="sw420-vibration"]'),
    sw420Icon: document.getElementById("sw420Icon"),
    sw420Status: document.getElementById("sw420Status"),
    sw420Updated: document.getElementById("sw420Updated"),

    toggleKitchenFan: document.getElementById("toggleKitchenFan"),
    rangeKitchenFan: document.getElementById("rangeKitchenFan"),
    rangeKitchenFanVal: document.getElementById("rangeKitchenFanVal"),
    kitchenFanMeta: document.getElementById("kitchenFanMeta"),

    toggleLivingLight: document.getElementById("toggleLivingLight"),
    livingLightMeta: document.getElementById("livingLightMeta"),

    toggleKitchenLight: document.getElementById("toggleKitchenLight"),
    kitchenLightMeta: document.getElementById("kitchenLightMeta"),

    toggleBathroomFan: document.getElementById("toggleBathroomFan"),
    bathroomFanMeta: document.getElementById("bathroomFanMeta"),

    gateDoorMeta: document.getElementById("gateDoorMeta"),
    btnOpenGate: document.getElementById("btnOpenGate"),
    btnCloseGate: document.getElementById("btnCloseGate"),

    chatViewport: document.getElementById("chatViewport"),
    welcomeView: document.getElementById("welcomeView"),
    messagesContainer: document.getElementById("messagesContainer"),
    chatForm: document.getElementById("chatForm"),
    chatInput: document.getElementById("chatInput"),
    sendBtn: document.getElementById("sendBtn"),
    toastContainer: document.getElementById("toastContainer"),

    embedExpandBtn: document.getElementById("embedExpandBtn"),
    embedCloseBtn: document.getElementById("embedCloseBtn"),
    embedSessionSelect: document.getElementById("embedSessionSelect"),
    embedNewChatBtn: document.getElementById("embedNewChatBtn"),
    embedSchedulesBtn: document.getElementById("embedSchedulesBtn"),
    embedSchedulesCount: document.getElementById("embedSchedulesCount"),
    embedSchedulesDrawer: document.getElementById("embedSchedulesDrawer"),
    embedSchedulesList: document.getElementById("embedSchedulesList"),
  };

  let isSending = false;
  let wsInstance = null;
  let wsReconnectTimer = null;
  let lastKitchenFanSpeed = 60;
  const renderedMessageIds = new Set();

  // Trạng thái Voice (STT & Neural/Browser TTS)
  const TEST_SPEAKER_TEXT = "Xin chào, loa quản gia AI đã hoạt động bình thường.";
  const SILENT_WAV_DATA_URI =
    "data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA";
  const TTS_FETCH_TIMEOUT_MS = 20000;
  const TTS_MAX_QUEUE_LENGTH = 10;

  let autoSendVoice = readBoolStorage(AUTO_SEND_VOICE_KEY, true);
  let autoSpeakReply = readBoolStorage(AUTO_SPEAK_KEY, true);
  let selectedVoiceModel = readVoiceModelStorage();
  let speechRate = readSpeechRateStorage();
  let recognition = null;
  let isListening = false;
  let speechBaseText = "";
  let latestRecognizedText = "";
  let hadRecognitionError = false;

  let activeSpeakBtn = null;
  let activeAudio = null;
  let audioCtx = null;
  let audioUnlocked = false;
  let isUnlockingAudio = false;
  let lastUnlockAttemptTs = 0;
  let globalUnlockListenersAttached = false;
  let activeAudioUrl = null;
  let activeTtsController = null;
  let activePlaybackCancel = null;
  let isSpeaking = false;
  const ttsQueue = [];
  let ttsPlaybackSeq = 0;
  let ttsRunSeq = 0;
  let activeRunId = 0;
  let lastBlockedTtsItem = null;
  let cachedViVoice = null;

  // Luôn tái sử dụng duy nhất phần tử <audio id="butlerAudio"> cố định trong DOM
  function getSharedAudioElement() {
    if (!els.butlerAudio) {
      els.butlerAudio = document.getElementById("butlerAudio");
    }
    if (!els.butlerAudio) {
      const fallbackEl = document.createElement("audio");
      fallbackEl.id = "butlerAudio";
      fallbackEl.setAttribute("playsinline", "");
      fallbackEl.preload = "auto";
      document.body.appendChild(fallbackEl);
      els.butlerAudio = fallbackEl;
    }
    return els.butlerAudio;
  }

  function handleGlobalUnlockGesture(event) {
    if (
      event &&
      event.type === "keydown" &&
      ["Shift", "Control", "Alt", "Meta", "CapsLock"].includes(event.key)
    ) {
      return;
    }
    unlockAudioPlayback(false);
  }

  function attachGlobalUnlockListeners() {
    if (globalUnlockListenersAttached) return;
    globalUnlockListenersAttached = true;
    document.addEventListener("pointerdown", handleGlobalUnlockGesture, true);
    document.addEventListener("keydown", handleGlobalUnlockGesture, true);
  }

  function detachGlobalUnlockListeners() {
    if (!globalUnlockListenersAttached) return;
    globalUnlockListenersAttached = false;
    document.removeEventListener("pointerdown", handleGlobalUnlockGesture, true);
    document.removeEventListener("keydown", handleGlobalUnlockGesture, true);
  }

  // Mở khóa Autoplay đồng bộ ngay trong user gesture thực (Send/Enter/Click/Mic/Pointer)
  function unlockAudioPlayback(force = false) {
    // 1. Tạo hoặc đánh thức AudioContext đồng bộ nếu đang suspended
    try {
      const AudioCtxCtor = window.AudioContext || window.webkitAudioContext;
      if (AudioCtxCtor) {
        if (!audioCtx) {
          audioCtx = new AudioCtxCtor();
        }
        if (audioCtx.state === "suspended") {
          const resumePromise = audioCtx.resume();
          if (resumePromise && typeof resumePromise.catch === "function") {
            resumePromise.catch((err) => {
              console.error("[TTS ERROR]", err);
            });
          }
        }
        if (audioCtx.state === "running" && !audioUnlocked) {
          const buffer = audioCtx.createBuffer(1, 1, 22050);
          const srcNode = audioCtx.createBufferSource();
          srcNode.buffer = buffer;
          srcNode.connect(audioCtx.destination);
          srcNode.start(0);
        }
      }
    } catch (err) {
      console.error("[TTS ERROR]", err);
    }

    // 2. Chạy play + pause file WAV câm đồng bộ trên #butlerAudio
    if (isSpeaking) return;
    if (isUnlockingAudio) return;
    const now = Date.now();
    if (!force && audioUnlocked) return;
    if (force && now - lastUnlockAttemptTs < 250) return;

    const audio = getSharedAudioElement();
    if (!audio) return;

    isUnlockingAudio = true;
    lastUnlockAttemptTs = now;
    try {
      audio.onended = null;
      audio.onerror = null;
      audio.onloadedmetadata = null;
      audio.muted = false;
      audio.volume = 1;
      audio.src = SILENT_WAV_DATA_URI;

      const playPromise = audio.play();
      if (playPromise && typeof playPromise.then === "function") {
        playPromise
          .then(() => {
            isUnlockingAudio = false;
            audioUnlocked = true;
            if (audio.src === SILENT_WAV_DATA_URI) {
              audio.pause();
              try {
                audio.currentTime = 0;
              } catch (_) {
                // noop
              }
            }
            if (!audioCtx || audioCtx.state === "running") {
              detachGlobalUnlockListeners();
            }
          })
          .catch((err) => {
            isUnlockingAudio = false;
            if (err && err.name === "AbortError") {
              return;
            }
            audioUnlocked = false;
            console.error("[TTS ERROR]", err);
          });
      } else {
        audio.pause();
        try {
          audio.currentTime = 0;
        } catch (_) {
          // noop
        }
        isUnlockingAudio = false;
        audioUnlocked = true;
        detachGlobalUnlockListeners();
      }
    } catch (err) {
      isUnlockingAudio = false;
      audioUnlocked = false;
      console.error("[TTS ERROR]", err);
    }
  }

  // --------------------------------------------------------------------------
  // 3. Tiện ích giao diện (Toast, Theme, Sidebar, Cuộn trang)
  // --------------------------------------------------------------------------
  function showToast(message, type = "success") {
    const toast = document.createElement("div");
    toast.className = `toast toast-${type}`;
    toast.textContent = message;
    els.toastContainer.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = "0";
      toast.style.transition = "opacity 0.25s ease";
      setTimeout(() => toast.remove(), 260);
    }, 3400);
  }

  function applyTheme(theme) {
    const normalized = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", normalized);
    localStorage.setItem(THEME_STORAGE_KEY, normalized);

    const icon = normalized === "dark" ? "☀️" : "🌙";
    const label = normalized === "dark" ? "Chế độ sáng" : "Chế độ tối";
    els.themeIcon.textContent = icon;
    els.themeLabel.textContent = label;
    els.topbarThemeIcon.textContent = icon;
  }

  function toggleTheme() {
    const current = document.documentElement.getAttribute("data-theme") || "dark";
    applyTheme(current === "dark" ? "light" : "dark");
  }

  function isMobileViewport() {
    return window.innerWidth <= 860;
  }

  function openMobileSidebar() {
    els.sidebar.classList.add("mobile-open");
    els.sidebarOverlay.classList.add("active");
  }

  function closeMobileSidebar() {
    els.sidebar.classList.remove("mobile-open");
    els.sidebarOverlay.classList.remove("active");
  }

  function toggleSidebar() {
    if (isMobileViewport()) {
      if (els.sidebar.classList.contains("mobile-open")) {
        closeMobileSidebar();
      } else {
        openMobileSidebar();
      }
    } else {
      els.sidebar.classList.toggle("collapsed");
    }
  }

  function scrollToBottom() {
    requestAnimationFrame(() => {
      els.chatViewport.scrollTop = els.chatViewport.scrollHeight;
    });
  }

  function autoResizeTextarea() {
    els.chatInput.style.height = "auto";
    els.chatInput.style.height = `${Math.min(els.chatInput.scrollHeight, 160)}px`;
    updateSendButtonState();
  }

  function updateSendButtonState() {
    const hasText = els.chatInput.value.trim().length > 0;
    els.sendBtn.disabled = isSending || !hasText;
  }

  function setStatusDot(dotEl, textEl, ok, label) {
    dotEl.className = `status-dot ${ok ? "status-ok" : "status-err"}`;
    textEl.textContent = label;
  }

  // --------------------------------------------------------------------------
  // 4. Trạng thái hệ thống (GET /health)
  // --------------------------------------------------------------------------
  async function fetchHealth() {
    try {
      const res = await fetch(`${API_BASE}/health`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();

      setStatusDot(els.dotFastapi, els.textFastapi, data.status === "ok", "Đang chạy");

      const ollamaAlive = Boolean(data.ollama && data.ollama.alive);
      setStatusDot(
        els.dotOllama,
        els.textOllama,
        ollamaAlive,
        ollamaAlive ? `Sẵn sàng (${data.ollama.version || "OK"})` : "Chưa chạy"
      );

      if (data.ollama && data.ollama.model) {
        els.modelPill.textContent = data.ollama.model;
      }

      const mqttConnected = Boolean(data.mqtt && data.mqtt.connected);
      setStatusDot(
        els.dotMqtt,
        els.textMqtt,
        mqttConnected,
        mqttConnected ? "Đã kết nối" : "Chưa kết nối"
      );

      if (data.sensor_meta) {
        renderSpecialSensors(data.sensor_meta);
      }
    } catch {
      setStatusDot(els.dotFastapi, els.textFastapi, false, "Mất kết nối");
      setStatusDot(els.dotOllama, els.textOllama, false, "Không rõ");
      setStatusDot(els.dotMqtt, els.textMqtt, false, "Không rõ");
    }
  }

  // --------------------------------------------------------------------------
  // 5. Cảm biến & Trạng thái thiết bị (GET /api/sensors + WS /ws/sensors)
  // --------------------------------------------------------------------------
  function renderSensors(sensors) {
    if (!sensors) return;

    // Nhiệt độ sân
    const yardTemp = sensors.yard?.temp;
    els.sensorYardTemp.textContent = yardTemp !== undefined && yardTemp !== null ? `${yardTemp}°C` : "-- °C";

    // Khí gas bếp (cảnh báo nếu >= 300)
    const gasVal = sensors.kitchen?.gas;
    const gasCard = document.querySelector('[data-sensor-card="kitchen-gas"]');
    if (typeof gasVal === "number") {
      const isDanger = gasVal >= 300;
      els.sensorKitchenGas.textContent = isDanger ? `⚠ ${gasVal} ppm` : `An toàn (${gasVal})`;
      gasCard?.classList.toggle("sensor-alert", isDanger);
    } else {
      els.sensorKitchenGas.textContent = gasVal ?? "--";
      gasCard?.classList.remove("sensor-alert");
    }

    // Ánh sáng ban công
    const lightVal = sensors.balcony?.light;
    els.sensorBalconyLight.textContent = lightVal !== undefined && lightVal !== null ? `${lightVal} lux` : "--";

    // Cảm biến chuyển động PIR
    const formatPir = (val, selector) => {
      const active = Boolean(val) && String(val).toLowerCase() !== "0" && String(val).toLowerCase() !== "false";
      const card = document.querySelector(`[data-sensor-card="${selector}"]`);
      card?.classList.toggle("sensor-active", active);
      return active ? "Có người" : "Không có";
    };

    els.sensorBalconyPir.textContent = formatPir(sensors.balcony?.pir, "balcony-pir");
    els.sensorLivingPir.textContent = formatPir(sensors.living_room?.pir, "living-pir");
    els.sensorBedroomPir.textContent = formatPir(sensors.bedroom?.pir, "bedroom-pir");
  }

  function renderSpecialSensors(sensorMeta) {
    if (!sensorMeta || typeof sensorMeta !== "object") return;

    // 1. Thẻ Cảm biến Ánh sáng (CDS)
    const cds = sensorMeta.cds_light;
    if (cds && els.cdsLightCard) {
      els.cdsLightCard.classList.remove("sensor-cds-bright", "sensor-cds-dark", "sensor-cds-unknown");
      if (!cds.has_data) {
        els.cdsLightCard.classList.add("sensor-cds-unknown");
        if (els.cdsLightIcon) els.cdsLightIcon.textContent = "🌗";
        if (els.cdsLightStatus) els.cdsLightStatus.textContent = "Chưa có dữ liệu";
        if (els.cdsLightValue) els.cdsLightValue.textContent = "--";
        if (els.cdsLightUpdated) els.cdsLightUpdated.textContent = "Cập nhật: Chưa có";
      } else {
        const isDark = Boolean(cds.is_dark);
        els.cdsLightCard.classList.add(isDark ? "sensor-cds-dark" : "sensor-cds-bright");
        if (els.cdsLightIcon) els.cdsLightIcon.textContent = isDark ? "🌙" : "☀️";
        if (els.cdsLightStatus) {
          els.cdsLightStatus.textContent = cds.status_vi || (isDark ? "Trời tối - Thiếu sáng" : "Đủ sáng");
        }
        if (els.cdsLightValue) {
          els.cdsLightValue.textContent = cds.display_value || (cds.value !== undefined ? String(cds.value) : "--");
        }
        if (els.cdsLightUpdated) {
          const locSuffix = cds.location_vi ? ` · ${cds.location_vi}` : "";
          const timeStr = cds.updated_time || formatShortHcmTime(cds.updated_at_hcm) || "Vừa xong";
          els.cdsLightUpdated.textContent = `Cập nhật: ${timeStr}${locSuffix}`;
        }
      }
    }

    // 2. Thẻ Cảm biến Rung - Động đất (SW-420)
    const sw = sensorMeta.sw420_vibration;
    if (sw && els.sw420Card) {
      const isAlert = Boolean(sw.is_vibrating);
      els.sw420Card.classList.toggle("sensor-sw420-alert", isAlert);
      els.sw420Card.classList.toggle("sensor-sw420-ok", !isAlert);
      if (els.sw420Icon) els.sw420Icon.textContent = isAlert ? "🚨" : "〰️";
      if (els.sw420Status) {
        els.sw420Status.textContent = sw.status_vi || (isAlert ? "CẢNH BÁO RUNG CHẤN!" : "Ổn định");
      }
      if (els.sw420Updated) {
        if (!sw.has_data) {
          els.sw420Updated.textContent = "Cập nhật: Chưa có";
        } else {
          const locSuffix = sw.location_vi ? ` · ${sw.location_vi}` : "";
          const timeStr = sw.updated_time || formatShortHcmTime(sw.updated_at_hcm) || "Vừa xong";
          els.sw420Updated.textContent = `Cập nhật: ${timeStr}${locSuffix}`;
        }
      }
    }
  }

  function renderDevices(devices) {
    if (!devices) return;

    // Quạt bếp
    const kFan = devices.kitchen?.fan;
    if (kFan) {
      const val = Number(kFan.value ?? 0);
      const isOn = String(kFan.state).toUpperCase() === "ON" && val > 0;
      if (val > 0) lastKitchenFanSpeed = val;
      els.toggleKitchenFan.checked = isOn;
      els.rangeKitchenFan.value = String(isOn ? val : 0);
      els.rangeKitchenFanVal.textContent = `${isOn ? val : 0}%`;
      els.kitchenFanMeta.textContent = isOn ? `Đang bật · ${val}%` : "Đang tắt · 0%";
    }

    // Đèn phòng khách
    const lLight = devices.living_room?.light;
    if (lLight) {
      const isOn = String(lLight.state).toUpperCase() === "ON" && Number(lLight.value ?? 100) > 0;
      els.toggleLivingLight.checked = isOn;
      els.livingLightMeta.textContent = isOn ? "Đang bật" : "Đang tắt";
    }

    // Đèn bếp
    const kLight = devices.kitchen?.light;
    if (kLight) {
      const isOn = String(kLight.state).toUpperCase() === "ON" && Number(kLight.value ?? 100) > 0;
      els.toggleKitchenLight.checked = isOn;
      els.kitchenLightMeta.textContent = isOn ? "Đang bật" : "Đang tắt";
    }

    // Quạt phòng tắm
    const bFan = devices.bathroom?.fan;
    if (bFan) {
      const isOn = String(bFan.state).toUpperCase() === "ON" && Number(bFan.value ?? 100) > 0;
      els.toggleBathroomFan.checked = isOn;
      els.bathroomFanMeta.textContent = isOn ? "Đang bật" : "Đang tắt";
    }

    // Cổng chính
    const gateDoor = devices.gate?.door;
    if (gateDoor) {
      const isOpen = String(gateDoor.state).toUpperCase() === "OPEN" || String(gateDoor.state).toUpperCase() === "ON";
      els.gateDoorMeta.textContent = isOpen ? "Đang mở" : "Đang đóng";
    }
  }

  async function fetchSensors() {
    try {
      const res = await fetch(`${API_BASE}/api/sensors`);
      if (!res.ok) return;
      const data = await res.json();
      renderSensors(data.sensors);
      if (data.sensor_meta) renderSpecialSensors(data.sensor_meta);
      renderDevices(data.devices);
    } catch {
      // Bỏ qua lỗi lần đầu nếu server chưa sẵn sàng
    }
  }

  // Kết nối WebSocket /ws/sensors + tự kết nối lại sau 3 giây khi mất mạng
  function connectWebSocket() {
    if (wsReconnectTimer) {
      clearTimeout(wsReconnectTimer);
      wsReconnectTimer = null;
    }

    try {
      wsInstance = new WebSocket(WS_URL);
    } catch {
      setStatusDot(els.dotWs, els.textWs, false, "Lỗi kết nối");
      wsReconnectTimer = setTimeout(connectWebSocket, 3000);
      return;
    }

    wsInstance.onopen = () => {
      setStatusDot(els.dotWs, els.textWs, true, "Realtime");
    };

    wsInstance.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        if (msg.data) renderSensors(msg.data);
        if (msg.sensor_meta) renderSpecialSensors(msg.sensor_meta);
        if (msg.devices) renderDevices(msg.devices);

        if (msg.type === "emergency_report") {
          handleEmergencyReport(msg);
        } else if (msg.type === "autonomy_alert") {
          handleAutonomyAlert(msg);
        } else if (msg.type === "autonomy_action") {
          handleAutonomyAction(msg);
        } else if (msg.type === "sensor_alert") {
          handleSensorAlert(msg);
        } else if (msg.type === "schedule_executed") {
          handleScheduleExecuted(msg);
        } else if (msg.type === "autonomy_suggestion") {
          handleAutonomySuggestion(msg);
        }
      } catch {
        // Bỏ qua gói tin không đúng JSON
      }
    };

    wsInstance.onclose = () => {
      setStatusDot(els.dotWs, els.textWs, false, "Đang nối lại...");
      wsReconnectTimer = setTimeout(connectWebSocket, 3000);
    };

    wsInstance.onerror = () => {
      try {
        wsInstance.close();
      } catch {
        // noop
      }
    };
  }

  // --------------------------------------------------------------------------
  // 6. Điều khiển thủ công (POST /api/device/control)
  // --------------------------------------------------------------------------
  async function sendManualControl(location, device, state, value) {
    try {
      const res = await fetch(`${API_BASE}/api/device/control`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ location, device, state, value }),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || `HTTP ${res.status}`);
      }
      showToast(data.message || "Đã thực thi lệnh điều khiển.", data.mqtt_published ? "success" : "warn");
    } catch (err) {
      showToast(`Lỗi điều khiển: ${err.message}`, "error");
      fetchSensors();
    }
  }

  function bindManualControls() {
    // Quạt bếp — công tắc bật/tắt
    els.toggleKitchenFan.addEventListener("change", () => {
      const turnOn = els.toggleKitchenFan.checked;
      const speed = turnOn ? Math.max(20, lastKitchenFanSpeed || 60) : 0;
      els.rangeKitchenFan.value = String(speed);
      els.rangeKitchenFanVal.textContent = `${speed}%`;
      els.kitchenFanMeta.textContent = turnOn ? `Đang bật · ${speed}%` : "Đang tắt · 0%";
      sendManualControl("kitchen", "fan", turnOn ? "ON" : "OFF", speed);
    });

    // Quạt bếp — kéo thanh trượt hiển thị số % ngay
    els.rangeKitchenFan.addEventListener("input", () => {
      const val = Number(els.rangeKitchenFan.value);
      els.rangeKitchenFanVal.textContent = `${val}%`;
    });

    // Quạt bếp — thả thanh trượt mới gửi API
    els.rangeKitchenFan.addEventListener("change", () => {
      const val = Number(els.rangeKitchenFan.value);
      const isOn = val > 0;
      if (val > 0) lastKitchenFanSpeed = val;
      els.toggleKitchenFan.checked = isOn;
      els.kitchenFanMeta.textContent = isOn ? `Đang bật · ${val}%` : "Đang tắt · 0%";
      sendManualControl("kitchen", "fan", isOn ? "ON" : "OFF", val);
    });

    // Đèn phòng khách
    els.toggleLivingLight.addEventListener("change", () => {
      const isOn = els.toggleLivingLight.checked;
      els.livingLightMeta.textContent = isOn ? "Đang bật" : "Đang tắt";
      sendManualControl("living_room", "light", isOn ? "ON" : "OFF", isOn ? 100 : 0);
    });

    // Đèn bếp
    els.toggleKitchenLight.addEventListener("change", () => {
      const isOn = els.toggleKitchenLight.checked;
      els.kitchenLightMeta.textContent = isOn ? "Đang bật" : "Đang tắt";
      sendManualControl("kitchen", "light", isOn ? "ON" : "OFF", isOn ? 100 : 0);
    });

    // Quạt thông gió phòng tắm
    els.toggleBathroomFan.addEventListener("change", () => {
      const isOn = els.toggleBathroomFan.checked;
      els.bathroomFanMeta.textContent = isOn ? "Đang bật" : "Đang tắt";
      sendManualControl("bathroom", "fan", isOn ? "ON" : "OFF", isOn ? 100 : 0);
    });

    // Cổng chính — Mở cổng (có hộp thoại xác nhận an toàn)
    els.btnOpenGate.addEventListener("click", () => {
      const confirmed = window.confirm(
        "Xác nhận an toàn: Bạn có chắc chắn muốn MỞ CỔNG CHÍNH ngay bây giờ không?"
      );
      if (!confirmed) return;
      els.gateDoorMeta.textContent = "Đang mở";
      sendManualControl("gate", "door", "OPEN", 100);
    });

    // Cổng chính — Đóng cổng
    els.btnCloseGate.addEventListener("click", () => {
      els.gateDoorMeta.textContent = "Đang đóng";
      sendManualControl("gate", "door", "CLOSE", 0);
    });
  }

  // --------------------------------------------------------------------------
  // 6.2. Tầng AI Tự trị (Autonomy Status, Toggle, Train & Thông báo WebSocket)
  // --------------------------------------------------------------------------
  function renderRoutinesList(routines) {
    if (!els.routinesList) return;
    els.routinesList.innerHTML = "";
    if (!Array.isArray(routines) || routines.length === 0) {
      const empty = document.createElement("span");
      empty.className = "control-meta";
      empty.textContent = "Chưa có thói quen nào được học.";
      els.routinesList.appendChild(empty);
      return;
    }

    routines.forEach((r) => {
      const item = document.createElement("div");
      item.className = "routine-item";

      const locVi = LOCATION_VI[r.location] || r.location;
      const devVi = DEVICE_VI[r.device] || r.device;
      const stRaw = String(r.state || "").toUpperCase();
      let verb = stRaw;
      if (r.device === "door") verb = stRaw === "OPEN" || stRaw === "ON" ? "Mở" : "Đóng";
      else verb = stRaw === "OFF" ? "Tắt" : "Bật";

      const valSuffix =
        r.device === "fan" && stRaw === "ON" && r.value !== null && r.value !== undefined
          ? ` ${r.value}%`
          : "";
      const dayLabel = r.is_weekend ? "Cuối tuần" : "Ngày thường";
      const pct = Math.round(Number(r.confidence || 0) * 100);

      const top = document.createElement("div");
      top.className = "routine-item-top";
      const title = document.createElement("span");
      title.textContent = `${String(r.hour).padStart(2, "0")}h · ${verb} ${devVi}${valSuffix} ${locVi}`;
      const conf = document.createElement("span");
      conf.className = "routine-conf";
      conf.textContent = `${pct}%`;
      top.appendChild(title);
      top.appendChild(conf);

      const sub = document.createElement("div");
      sub.className = "routine-item-sub";
      sub.textContent = `${dayLabel} · ${r.sample_count} lần lặp`;

      item.appendChild(top);
      item.appendChild(sub);
      els.routinesList.appendChild(item);
    });
  }

  async function fetchAutonomyStatus() {
    try {
      const res = await fetch(`${API_BASE}/api/autonomy/status`);
      if (!res.ok) return;
      const data = await res.json();
      if (els.toggleAutoMode) els.toggleAutoMode.checked = Boolean(data.auto_mode);
      if (els.toggleAwayMode) els.toggleAwayMode.checked = Boolean(data.away_mode);
      renderRoutinesList(data.learned_routines || []);
    } catch {
      // noop
    }
  }

  async function toggleAutonomySetting(payload) {
    try {
      const res = await fetch(`${API_BASE}/api/autonomy/toggle`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      if (els.toggleAutoMode) els.toggleAutoMode.checked = Boolean(data.auto_mode);
      if (els.toggleAwayMode) els.toggleAwayMode.checked = Boolean(data.away_mode);
      showToast(data.message || "Đã cập nhật chế độ AI Tự trị.", "success");
    } catch (err) {
      showToast(`Lỗi cập nhật AI Tự trị: ${err.message}`, "error");
      fetchAutonomyStatus();
    }
  }

  async function trainAutonomyNow() {
    if (!els.btnTrainRoutines) return;
    els.btnTrainRoutines.disabled = true;
    const prevText = els.btnTrainRoutines.textContent;
    els.btnTrainRoutines.textContent = "⏳ Đang học từ lịch sử...";
    try {
      const res = await fetch(`${API_BASE}/api/autonomy/train`, { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      renderRoutinesList(data.learned_routines || []);
      showToast(data.message || "Đã học xong thói quen mới.", "success");
    } catch (err) {
      showToast(`Lỗi học thói quen: ${err.message}`, "error");
    } finally {
      els.btnTrainRoutines.disabled = false;
      els.btnTrainRoutines.textContent = prevText;
    }
  }

  function showEmergencyBanner(text) {
    if (!els.emergencyBanner || !els.emergencyText) return;
    els.emergencyText.textContent = text;
    els.emergencyBanner.classList.remove("hidden");
  }

  function markMessageRendered(messageId) {
    if (messageId === undefined || messageId === null) return false;
    const key = String(messageId);
    if (renderedMessageIds.has(key)) return true;
    renderedMessageIds.add(key);
    return false;
  }

  function handleEmergencyReport(msg) {
    if (markMessageRendered(msg.message_id)) return;
    const text = msg.content || msg.message || "Cảnh báo an toàn khẩn cấp từ hệ thống!";
    showEmergencyBanner(text);

    // Nếu là cảnh báo rung chấn SW-420 -> bật ngay trạng thái nháy đỏ trên thẻ cảm biến SW-420
    if (msg.sensor === "vibration" || msg.alert_type === "earthquake") {
      renderSpecialSensors({
        sw420_vibration: {
          has_data: true,
          location: msg.location || "living_room",
          location_vi: (msg.metrics && msg.metrics.location_vi) || LOCATION_VI[msg.location] || "",
          value: msg.value,
          is_vibrating: true,
          status_vi: "CẢNH BÁO RUNG CHẤN!",
          updated_at_hcm: msg.timestamp_hcm || "",
          updated_time: (msg.server_time_hcm && msg.server_time_hcm.time) || "",
        },
      });
    }

    // Ngắt giọng đọc thường đang phát để ưu tiên đọc to cảnh báo khẩn cấp
    stopSpeaking();

    const resolvedMsgType = msg.message_type || msg.msg_type || "emergency_report";
    const rendered = appendMessage(
      "assistant",
      text,
      msg.action || null,
      Boolean(msg.mqtt_published),
      {
        msgType: resolvedMsgType,
        metrics: msg.metrics || null,
        route: msg.route || "autonomy_safety",
        timestampHcm: msg.timestamp_hcm || "",
      }
    );

    showToast(text, "error");
    postToParent({
      type: "ALERT",
      level: "urgent",
      alertType: msg.alert_type || msg.sensor || "emergency",
      message: text,
    });
    fetchChatSessions();

    if (autoSpeakReply) {
      speakText(text, rendered.speakBtn, { interrupt: true, isAuto: true });
    }
  }

  function handleAutonomyAlert(msg) {
    if (markMessageRendered(msg.message_id)) return;
    const text = msg.message || "Cảnh báo an toàn khẩn cấp từ hệ thống!";
    showEmergencyBanner(text);
    stopSpeaking();
    const rendered = appendMessage("assistant", text, null, false, {
      msgType: "emergency_alert",
      metrics: msg.metrics || null,
      route: msg.route || "autonomy_safety",
    });
    showToast(text, "error");
    postToParent({
      type: "ALERT",
      level: "urgent",
      alertType: msg.alert_type || "security",
      message: text,
    });
    if (autoSpeakReply) {
      speakText(text, rendered.speakBtn, { interrupt: true, isAuto: true });
    }
  }

  function handleAutonomyAction(msg) {
    if (markMessageRendered(msg.message_id)) return;
    const text = msg.content || msg.message || "Tôi đã tự động điều chỉnh thiết bị cho bạn.";
    if (msg.sensor === "light" || msg.alert_type === "low_light") {
      renderSpecialSensors({
        cds_light: {
          has_data: true,
          location: msg.location || "living_room",
          location_vi: (msg.metrics && msg.metrics.location_vi) || LOCATION_VI[msg.location] || "",
          value: msg.value,
          display_value: (msg.metrics && msg.metrics.value) || String(msg.value ?? "--"),
          is_dark: true,
          status_vi: "Trời tối - Thiếu sáng",
          updated_at_hcm: msg.timestamp_hcm || "",
          updated_time: (msg.server_time_hcm && msg.server_time_hcm.time) || "",
        },
      });
    }
    const rendered = appendMessage(
      "assistant",
      text,
      msg.action && msg.action.tool ? msg.action : null,
      Boolean(msg.mqtt_published),
      {
        msgType: "autonomy_action",
        bubbleClass: "proactive-bubble",
        route: msg.route || "autonomy_routine",
      }
    );
    fetchAutonomyStatus();
    fetchChatSessions();
    if (autoSpeakReply) {
      speakText(text, rendered.speakBtn, { interrupt: false, isAuto: true });
    }
  }

  function handleSensorAlert(msg) {
    if (markMessageRendered(msg.message_id)) return;
    const text = msg.content || msg.message || "Cảm biến vừa ghi nhận thay đổi trong nhà.";
    if (msg.sensor === "light" || msg.alert_type === "low_light") {
      renderSpecialSensors({
        cds_light: {
          has_data: true,
          location: msg.location || "living_room",
          location_vi: (msg.metrics && msg.metrics.location_vi) || LOCATION_VI[msg.location] || "",
          value: msg.value,
          display_value: (msg.metrics && msg.metrics.value) || String(msg.value ?? "--"),
          is_dark: true,
          status_vi: "Trời tối - Thiếu sáng",
          updated_at_hcm: msg.timestamp_hcm || "",
          updated_time: (msg.server_time_hcm && msg.server_time_hcm.time) || "",
        },
      });
    }
    const rendered = appendMessage("assistant", text, null, false, {
      msgType: "sensor_alert",
      bubbleClass: "sensor-alert-bubble",
      route: msg.route || "autonomy_sensor",
      suggestion: msg.suggested_action || null,
    });
    showToast(text, "warn");
    postToParent({
      type: "ALERT",
      level: "info",
      alertType: msg.alert_type || "sensor_alert",
      message: text,
    });
    fetchChatSessions();
    if (autoSpeakReply) {
      speakText(text, rendered.speakBtn, { interrupt: false, isAuto: true });
    }
  }

  function handleScheduleExecuted(msg) {
    if (markMessageRendered(msg.message_id)) return;
    const text = msg.content || msg.message || "Đến giờ hẹn rồi, tôi vừa thực hiện yêu cầu cho bạn xong nhé.";
    const rendered = appendMessage("assistant", text, null, Boolean(msg.mqtt_published), {
      msgType: "schedule_executed",
      bubbleClass: "proactive-bubble",
      route: "schedule",
      timestampHcm: msg.timestamp_hcm || "",
    });
    showToast(text, "success");
    postToParent({
      type: "ALERT",
      level: "info",
      alertType: "schedule_executed",
      message: text,
    });
    fetchSchedules();
    fetchChatSessions();
    if (autoSpeakReply) {
      speakText(text, rendered.speakBtn, { interrupt: false, isAuto: true });
    }
  }

  function _populateSchedulesContainer(container, list) {
    if (!container) return;
    container.innerHTML = "";

    if (list.length === 0) {
      const empty = document.createElement("span");
      empty.className = "control-meta";
      empty.textContent = "Chưa có lịch hẹn nào đang chờ.";
      container.appendChild(empty);
      return;
    }

    list.forEach((task) => {
      const item = document.createElement("div");
      item.className = "schedule-item";

      const main = document.createElement("div");
      main.className = "schedule-item-main";

      const title = document.createElement("div");
      title.className = "schedule-item-title";
      title.textContent = task.description || "Lịch hẹn";
      title.title = task.description || "";

      const timeEl = document.createElement("div");
      timeEl.className = "schedule-item-time";
      timeEl.textContent = `⏰ ${formatShortHcmTime(task.execute_at)}`;

      main.appendChild(title);
      main.appendChild(timeEl);

      const cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "schedule-cancel-btn";
      cancelBtn.title = "Hủy lịch hẹn này";
      cancelBtn.setAttribute("aria-label", "Hủy lịch hẹn");
      cancelBtn.textContent = "×";
      cancelBtn.addEventListener("click", () => cancelScheduleById(task.id));

      item.appendChild(main);
      item.appendChild(cancelBtn);
      container.appendChild(item);
    });
  }

  function renderSchedulesList(tasks) {
    const list = Array.isArray(tasks) ? tasks : [];
    if (els.schedulesCount) {
      els.schedulesCount.textContent = String(list.length);
    }
    if (els.embedSchedulesCount) {
      els.embedSchedulesCount.textContent = String(list.length);
    }
    _populateSchedulesContainer(els.schedulesList, list);
    _populateSchedulesContainer(els.embedSchedulesList, list);
  }

  async function fetchSchedules() {
    try {
      const res = await fetch(`${API_BASE}/api/schedules`);
      if (!res.ok) return;
      const data = await res.json();
      renderSchedulesList(data.schedules || []);
    } catch {
      // noop
    }
  }

  async function cancelScheduleById(taskId) {
    if (!taskId) return;
    try {
      const res = await fetch(`${API_BASE}/api/schedules/${encodeURIComponent(taskId)}`, {
        method: "DELETE",
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      await fetchSchedules();
      showToast("Đã hủy lịch hẹn.", "success");
    } catch (err) {
      showToast(`Không thể hủy lịch hẹn: ${err.message}`, "error");
    }
  }

  function handleAutonomySuggestion(msg) {
    const text = msg.message || "Quản gia có đề xuất thực hiện thao tác theo thói quen.";
    const rendered = appendMessage("assistant", text, null, false, {
      bubbleClass: "proactive-bubble",
      suggestion: msg.suggested_action || null,
    });
    if (autoSpeakReply) {
      speakText(text, rendered.speakBtn, { interrupt: false, isAuto: true });
    }
  }

  // --------------------------------------------------------------------------
  // 6.5. Giao tiếp giọng nói tiếng Việt hai chiều (Web Speech STT & Neural/Browser TTS)
  // --------------------------------------------------------------------------
  function syncVoiceSettingsUI() {
    if (els.toggleAutoSendVoice) {
      els.toggleAutoSendVoice.checked = autoSendVoice;
    }
    if (els.toggleAutoSpeak) {
      els.toggleAutoSpeak.checked = autoSpeakReply;
    }
    if (els.selectVoiceModel) {
      els.selectVoiceModel.value = selectedVoiceModel;
    }
    if (els.rangeSpeechRate) {
      els.rangeSpeechRate.value = String(speechRate);
    }
    if (els.rangeSpeechRateVal) {
      els.rangeSpeechRateVal.textContent = `${speechRate.toFixed(2)}x`;
    }
    if (els.topbarSpeakBtn) {
      els.topbarSpeakBtn.classList.toggle("active", autoSpeakReply);
      els.topbarSpeakBtn.setAttribute("aria-pressed", String(autoSpeakReply));
      if (els.topbarSpeakIcon) {
        els.topbarSpeakIcon.textContent = autoSpeakReply ? "🔊" : "🔇";
      }
      if (els.topbarSpeakLabel) {
        els.topbarSpeakLabel.textContent = autoSpeakReply ? "Tự đọc" : "Tắt loa";
      }
    }
  }

  function setAutoSendVoice(enabled) {
    autoSendVoice = Boolean(enabled);
    try {
      localStorage.setItem(AUTO_SEND_VOICE_KEY, String(autoSendVoice));
    } catch (err) {
      console.error("[TTS ERROR]", err);
    }
    syncVoiceSettingsUI();
  }

  function setAutoSpeakReply(enabled) {
    autoSpeakReply = Boolean(enabled);
    try {
      localStorage.setItem(AUTO_SPEAK_KEY, String(autoSpeakReply));
    } catch (err) {
      console.error("[TTS ERROR]", err);
    }
    if (!autoSpeakReply) {
      lastBlockedTtsItem = null;
      hideAutoplayBlockedBanner();
      stopSpeaking();
    }
    syncVoiceSettingsUI();
  }

  function setVoiceModel(model) {
    selectedVoiceModel = model || "vi-VN-NamMinhNeural";
    try {
      localStorage.setItem(VOICE_MODEL_KEY, selectedVoiceModel);
    } catch (err) {
      console.error("[TTS ERROR]", err);
    }
    syncVoiceSettingsUI();
  }

  function setSpeechRate(rate) {
    speechRate = Number(parseFloat(rate || "1.05").toFixed(2));
    try {
      localStorage.setItem(SPEECH_RATE_KEY, String(speechRate));
    } catch (err) {
      console.error("[TTS ERROR]", err);
    }
    syncVoiceSettingsUI();
  }

  function formatEdgeRateParam(rateFloat) {
    const pct = Math.round((Number(rateFloat || 1.05) - 1.0) * 100);
    return pct >= 0 ? `+${pct}%` : `${pct}%`;
  }

  function showAutoplayBlockedBanner(blockedItem) {
    if (blockedItem && blockedItem.rawText) {
      lastBlockedTtsItem = blockedItem;
    }
    if (!els.autoplayBlockedBanner) return;
    if (els.autoplayBlockedText) {
      els.autoplayBlockedText.textContent =
        "🔇 Trình duyệt đang chặn tự phát tiếng — bấm vào đây để bật âm thanh";
    }
    els.autoplayBlockedBanner.classList.remove("hidden");
    els.autoplayBlockedBanner.style.display = "flex";
  }

  function hideAutoplayBlockedBanner() {
    if (!els.autoplayBlockedBanner) return;
    els.autoplayBlockedBanner.classList.add("hidden");
    els.autoplayBlockedBanner.style.display = "none";
  }

  function handleAutoplayBannerActivate() {
    const pending = lastBlockedTtsItem;
    lastBlockedTtsItem = null;
    hideAutoplayBlockedBanner();
    stopSpeaking();
    unlockAudioPlayback(true);
    if (pending && pending.rawText) {
      const btn = pending.triggerBtn && pending.triggerBtn.isConnected ? pending.triggerBtn : null;
      speakText(pending.rawText, btn, {
        interrupt: false,
        isAuto: false,
      });
    } else {
      speakText(TEST_SPEAKER_TEXT, els.testSpeakerBtn || null, {
        interrupt: false,
        isAuto: false,
      });
    }
  }

  function handleTestSpeakerClick(btn) {
    if (btn && activeSpeakBtn === btn && isSpeaking) {
      stopSpeaking();
      return;
    }
    stopSpeaking();
    unlockAudioPlayback(true);
    hideAutoplayBlockedBanner();
    speakText(TEST_SPEAKER_TEXT, btn || null, {
      interrupt: false,
      isAuto: false,
    });
  }

  // Làm sạch văn bản trước khi đọc TTS (bỏ markdown, JSON, ký tự đặc biệt & thuật ngữ kỹ thuật)
  function cleanTextForSpeech(rawText) {
    if (!rawText) return "";
    return String(rawText)
      .replace(/```[\s\S]*?```/g, " ")
      .replace(/\{[^{}]*"tool"[^{}]*\}/g, " ")
      .replace(/\bmqtt(?:\s+broker)?\b/gi, "hệ thống thiết bị")
      .replace(/\bsensor_cache\b/gi, "hệ thống cảm biến")
      .replace(/`([^`]*)`/g, "$1")
      .replace(/[*_#~>|\\[\]{}]/g, " ")
      .replace(/https?:\/\/\S+/g, " ")
      .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/gu, " ")
      .replace(/\s+/g, " ")
      .trim();
  }

  function pickVietnameseVoice() {
    if (!("speechSynthesis" in window)) return null;
    const voices = window.speechSynthesis.getVoices() || [];
    if (!voices.length) return null;

    const viVoices = voices.filter(
      (v) => v.lang && v.lang.toLowerCase().replace("_", "-").startsWith("vi")
    );
    if (!viVoices.length) return null;

    // Ưu tiên giọng Google / Microsoft tiếng Việt tự nhiên hơn nếu có
    const preferred =
      viVoices.find((v) => /google|natural|hoaimy|namminh|microsoft/i.test(v.name)) ||
      viVoices[0];
    cachedViVoice = preferred;
    return preferred;
  }

  function setSpeakButtonActive(btn) {
    if (!btn) return;
    if (!btn.dataset.idleHtml) {
      btn.dataset.idleHtml = btn.innerHTML;
    }
    activeSpeakBtn = btn;
    btn.classList.add("speaking");
    btn.setAttribute("aria-pressed", "true");
    if (btn.id === "testSpeakerBtn") {
      btn.innerHTML =
        '<span aria-hidden="true">⏹</span><span class="voice-pill-label">Đang phát</span>';
    } else if (btn.id === "sidebarTestSpeakerBtn") {
      btn.innerHTML = "⏹ Đang phát thử...";
    } else {
      btn.innerHTML = '<span aria-hidden="true">⏹</span><span>Dừng đọc</span>';
    }
  }

  function resetSpeakButtonVisual(btn) {
    if (!btn) return;
    btn.classList.remove("speaking");
    btn.setAttribute("aria-pressed", "false");
    if (btn.dataset.idleHtml) {
      btn.innerHTML = btn.dataset.idleHtml;
    } else if (btn.id === "testSpeakerBtn") {
      btn.innerHTML =
        '<span aria-hidden="true">🔉</span><span class="voice-pill-label">Test loa</span>';
    } else if (btn.id === "sidebarTestSpeakerBtn") {
      btn.innerHTML = "🔊 Test loa";
    } else {
      btn.innerHTML = '<span aria-hidden="true">🔊</span><span>Nghe lại</span>';
    }
  }

  function stopSpeaking() {
    ttsPlaybackSeq += 1;
    activeRunId = 0;
    ttsQueue.length = 0;

    if (activeTtsController) {
      try {
        activeTtsController.abort();
      } catch (err) {
        console.error("[TTS ERROR]", err);
      }
      activeTtsController = null;
    }

    if (activePlaybackCancel) {
      const cancelFn = activePlaybackCancel;
      activePlaybackCancel = null;
      try {
        cancelFn();
      } catch (err) {
        console.error("[TTS ERROR]", err);
      }
    }

    const audio = els.butlerAudio || document.getElementById("butlerAudio");
    if (audio) {
      try {
        audio.onended = null;
        audio.onerror = null;
        audio.onloadedmetadata = null;
        audio.pause();
        if (audio.readyState > 0) {
          audio.currentTime = 0;
        }
      } catch (err) {
        console.error("[TTS ERROR]", err);
      }
    }
    activeAudio = null;

    if (activeAudioUrl) {
      try {
        URL.revokeObjectURL(activeAudioUrl);
      } catch (err) {
        console.error("[TTS ERROR]", err);
      }
      activeAudioUrl = null;
    }

    if ("speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
      } catch (err) {
        console.error("[TTS ERROR]", err);
      }
    }

    if (activeSpeakBtn) {
      resetSpeakButtonVisual(activeSpeakBtn);
      activeSpeakBtn = null;
    }

    isSpeaking = false;
  }

  function speakWithBrowserTTS(cleaned, seq = ttsPlaybackSeq, runId = activeRunId) {
    return new Promise((resolve) => {
      if (seq !== ttsPlaybackSeq || (runId && activeRunId !== runId)) {
        resolve();
        return;
      }
      if (!("speechSynthesis" in window)) {
        console.error("[TTS ERROR]", new Error("Browser speechSynthesis is unavailable"));
        resolve();
        return;
      }

      let settled = false;
      let watchdog = null;

      const finish = () => {
        if (settled) return;
        settled = true;
        if (watchdog) {
          clearTimeout(watchdog);
          watchdog = null;
        }
        if (activePlaybackCancel === cancelBrowserTts) {
          activePlaybackCancel = null;
        }
        resolve();
      };

      const cancelBrowserTts = () => {
        try {
          window.speechSynthesis.cancel();
        } catch (err) {
          console.error("[TTS ERROR]", err);
        }
        finish();
      };

      activePlaybackCancel = cancelBrowserTts;

      try {
        window.speechSynthesis.cancel();
        const utterance = new SpeechSynthesisUtterance(cleaned);
        utterance.lang = "vi-VN";
        utterance.rate = speechRate;
        utterance.pitch = 1.0;

        const voice = cachedViVoice || pickVietnameseVoice();
        if (voice) {
          utterance.voice = voice;
        }

        utterance.onend = finish;
        utterance.onerror = (ev) => {
          const errCode = ev && ev.error ? ev.error : "";
          if (errCode !== "canceled" && errCode !== "interrupted") {
            console.error("[TTS ERROR]", ev || new Error("speechSynthesis error"));
          }
          finish();
        };

        const maxMs = Math.max(15000, Math.min(90000, cleaned.length * 180));
        watchdog = setTimeout(() => {
          console.error("[TTS ERROR]", new Error(`speechSynthesis timeout after ${maxMs}ms`));
          cancelBrowserTts();
        }, maxMs);

        window.speechSynthesis.speak(utterance);
        if (window.speechSynthesis.paused) {
          window.speechSynthesis.resume();
        }
      } catch (err) {
        console.error("[TTS ERROR]", err);
        finish();
      }
    });
  }

  async function fetchSingleTtsEndpoint(endpoint, payload, currentSeq, runId) {
    const controller = new AbortController();
    activeTtsController = controller;
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      try {
        controller.abort();
      } catch (err) {
        console.error("[TTS ERROR]", err);
      }
    }, TTS_FETCH_TIMEOUT_MS);

    try {
      const resp = await fetch(`${API_BASE}${endpoint}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: payload,
        signal: controller.signal,
      });
      if (!resp.ok) {
        throw new Error(`${endpoint} HTTP ${resp.status}`);
      }
      const blob = await resp.blob();
      if (!blob || blob.size < 100) {
        throw new Error(`${endpoint} trả về audio rỗng (${blob ? blob.size : 0} bytes)`);
      }
      return blob.type && blob.type.startsWith("audio/")
        ? blob
        : new Blob([blob], { type: "audio/mpeg" });
    } catch (err) {
      if (timedOut) {
        throw new Error(`${endpoint} timeout sau ${TTS_FETCH_TIMEOUT_MS}ms`);
      }
      if (currentSeq !== ttsPlaybackSeq || activeRunId !== runId) {
        const abortErr = new Error("TTS cancelled");
        abortErr.name = "AbortError";
        throw abortErr;
      }
      throw err;
    } finally {
      clearTimeout(timer);
      if (activeTtsController === controller) {
        activeTtsController = null;
      }
    }
  }

  function playAudioOnButlerElement(audio, objectUrl, currentSeq, runId) {
    return new Promise((resolve, reject) => {
      if (currentSeq !== ttsPlaybackSeq || activeRunId !== runId) {
        resolve();
        return;
      }

      let settled = false;
      let watchdog = null;

      const cleanupListeners = () => {
        if (watchdog) {
          clearTimeout(watchdog);
          watchdog = null;
        }
        audio.onended = null;
        audio.onerror = null;
        audio.onloadedmetadata = null;
        if (activePlaybackCancel === cancelAudio) {
          activePlaybackCancel = null;
        }
      };

      const settleResolve = () => {
        if (settled) return;
        settled = true;
        cleanupListeners();
        resolve();
      };

      const settleReject = (err) => {
        if (settled) return;
        settled = true;
        cleanupListeners();
        reject(err);
      };

      const cancelAudio = () => {
        try {
          audio.pause();
        } catch (err) {
          console.error("[TTS ERROR]", err);
        }
        settleResolve();
      };

      activePlaybackCancel = cancelAudio;

      audio.onended = () => {
        settleResolve();
      };

      audio.onerror = () => {
        const mediaErr = audio.error;
        const code = mediaErr ? mediaErr.code : "unknown";
        const msg =
          mediaErr && mediaErr.message
            ? mediaErr.message
            : `HTMLMediaElement error code ${code}`;
        const err = new Error(`Butler audio playback error: ${msg}`);
        err.name = code === 4 ? "NotSupportedError" : "MediaPlaybackError";
        settleReject(err);
      };

      const scheduleWatchdog = (ms) => {
        if (watchdog) clearTimeout(watchdog);
        watchdog = setTimeout(() => {
          const timeoutErr = new Error(`Butler audio playback timeout after ${ms}ms`);
          timeoutErr.name = "PlaybackTimeoutError";
          try {
            audio.pause();
          } catch (err) {
            console.error("[TTS ERROR]", err);
          }
          settleReject(timeoutErr);
        }, ms);
      };

      audio.onloadedmetadata = () => {
        if (Number.isFinite(audio.duration) && audio.duration > 0) {
          scheduleWatchdog(Math.ceil((audio.duration + 8) * 1000));
        }
      };

      // Watchdog dự phòng chống treo nếu metadata không báo thời lượng
      scheduleWatchdog(120000);

      try {
        audio.pause();
        audio.muted = false;
        audio.volume = 1;
        audio.src = objectUrl;
        activeAudio = audio;

        const playPromise = audio.play();
        if (playPromise && typeof playPromise.then === "function") {
          playPromise
            .then(() => {
              audioUnlocked = true;
              hideAutoplayBlockedBanner();
              lastBlockedTtsItem = null;
              detachGlobalUnlockListeners();
            })
            .catch((playErr) => {
              settleReject(playErr);
            });
        } else {
          audioUnlocked = true;
          hideAutoplayBlockedBanner();
          lastBlockedTtsItem = null;
          detachGlobalUnlockListeners();
        }
      } catch (err) {
        settleReject(err);
      }
    });
  }

  async function processTtsQueue() {
    if (isSpeaking) return;
    if (ttsQueue.length === 0) return;

    const item = ttsQueue.shift();
    if (!item || !item.cleaned) {
      if (ttsQueue.length > 0) {
        setTimeout(processTtsQueue, 0);
      }
      return;
    }

    isSpeaking = true;
    const currentSeq = ttsPlaybackSeq;
    const runId = ++ttsRunSeq;
    activeRunId = runId;

    const { rawText, cleaned, triggerBtn, isAuto } = item;
    let localAudioUrl = null;

    setSpeakButtonActive(triggerBtn);

    try {
      // Nếu người dùng chọn Giọng mặc định trình duyệt và máy có giọng tiếng Việt sẵn
      if (selectedVoiceModel === "browser") {
        const browserViVoice = cachedViVoice || pickVietnameseVoice();
        if (browserViVoice) {
          await speakWithBrowserTTS(cleaned, currentSeq, runId);
          return;
        }
        console.warn(
          "[TTS] Trình duyệt không có sẵn giọng tiếng Việt (speechSynthesis), tự chuyển sang phát âm thanh MP3 từ server."
        );
      }

      // Ưu tiên gọi Server TTS Streaming: POST /api/tts/stream -> POST /api/tts -> Web Speech API
      const voiceToRequest =
        selectedVoiceModel === "browser" ? "vi-VN-NamMinhNeural" : selectedVoiceModel;
      const payload = JSON.stringify({
        text: cleaned,
        voice: voiceToRequest,
        rate: formatEdgeRateParam(speechRate),
      });

      let audioBlob = null;
      try {
        audioBlob = await fetchSingleTtsEndpoint("/api/tts/stream", payload, currentSeq, runId);
      } catch (streamErr) {
        if (streamErr && streamErr.name === "AbortError") throw streamErr;
        console.error("[TTS ERROR]", streamErr);
        audioBlob = await fetchSingleTtsEndpoint("/api/tts", payload, currentSeq, runId);
      }

      if (currentSeq !== ttsPlaybackSeq || activeRunId !== runId) {
        return;
      }

      localAudioUrl = URL.createObjectURL(audioBlob);
      activeAudioUrl = localAudioUrl;

      const audio = getSharedAudioElement();
      await playAudioOnButlerElement(audio, localAudioUrl, currentSeq, runId);
    } catch (err) {
      if (err && err.name === "AbortError") {
        return;
      }
      if (currentSeq !== ttsPlaybackSeq || activeRunId !== runId) {
        return;
      }

      console.error("[TTS ERROR]", err);

      if (err && err.name === "NotAllowedError") {
        // Trình duyệt chặn Autoplay -> hiện thanh thông báo có thể bấm để mở khóa & nghe ngay
        showAutoplayBlockedBanner({ rawText, triggerBtn, isAuto });
        return;
      }

      // Tự động lùi về giọng trình duyệt (tiếng Việt) khi /api/tts* lỗi hoặc không giải mã được audio
      await speakWithBrowserTTS(cleaned, currentSeq, runId);
    } finally {
      if (localAudioUrl) {
        try {
          URL.revokeObjectURL(localAudioUrl);
        } catch (revokeErr) {
          console.error("[TTS ERROR]", revokeErr);
        }
        if (activeAudioUrl === localAudioUrl) {
          activeAudioUrl = null;
        }
      }

      if (activeRunId === runId) {
        const audio = els.butlerAudio || document.getElementById("butlerAudio");
        if (audio && activeAudio === audio) {
          audio.onended = null;
          audio.onerror = null;
          audio.onloadedmetadata = null;
          activeAudio = null;
        }
        if (triggerBtn && activeSpeakBtn === triggerBtn) {
          resetSpeakButtonVisual(triggerBtn);
          activeSpeakBtn = null;
        }
        activeRunId = 0;
        isSpeaking = false;

        if (ttsQueue.length > 0) {
          setTimeout(() => {
            processTtsQueue();
          }, 0);
        }
      } else if (triggerBtn && activeSpeakBtn !== triggerBtn) {
        resetSpeakButtonVisual(triggerBtn);
      }
    }
  }

  function speakText(rawText, triggerBtn = null, options = {}) {
    const interrupt = Boolean(options.interrupt);
    const isAuto = options.isAuto !== undefined ? Boolean(options.isAuto) : !triggerBtn;

    // Nếu bấm lại chính nút đang phát -> dừng đọc
    if (triggerBtn && !isAuto && activeSpeakBtn === triggerBtn && isSpeaking) {
      stopSpeaking();
      return;
    }

    const cleaned = cleanTextForSpeech(rawText);
    if (!cleaned) return;

    if (interrupt) {
      stopSpeaking();
    }

    if (ttsQueue.length >= TTS_MAX_QUEUE_LENGTH) {
      ttsQueue.shift();
    }

    ttsQueue.push({
      rawText: String(rawText),
      cleaned,
      triggerBtn,
      isAuto,
    });

    processTtsQueue();
  }

  function setListeningUI(active) {
    isListening = active;
    if (els.micBtn) {
      els.micBtn.classList.toggle("listening", active);
      els.micBtn.setAttribute("aria-pressed", String(active));
      els.micBtn.title = active
        ? "Đang lắng nghe... Bấm để dừng"
        : "Nhấn để nói tiếng Việt (Micro)";
    }
    if (els.listeningBanner) {
      els.listeningBanner.classList.toggle("hidden", !active);
    }
  }

  function isMicOriginAllowed() {
    const host = window.location.hostname;
    const isLocalHost = host === "localhost" || host === "127.0.0.1" || host === "[::1]";
    return window.isSecureContext || window.location.protocol === "https:" || isLocalHost;
  }

  function startListening() {
    // Chống dội âm (Anti-feedback): ngắt ngay giọng đọc AI khi người dùng bấm Micro & mở khóa Autoplay đồng bộ
    stopSpeaking();
    unlockAudioPlayback(true);

    if (isSending) {
      showToast("Quản gia đang xử lý câu trước, vui lòng đợi một lát.", "warn");
      return;
    }

    if (!isMicOriginAllowed()) {
      showToast(
        "Trình duyệt chặn Micro trên HTTP mạng LAN. Hãy mở bằng link HTTPS (Cloudflare Tunnel) hoặc http://localhost:8000/app/.",
        "warn"
      );
      return;
    }

    const SpeechRecognitionCtor =
      window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRecognitionCtor) {
      showToast(
        "Trình duyệt này chưa hỗ trợ nhận diện giọng nói (Web Speech API). Hãy mở bằng Chrome hoặc Edge.",
        "error"
      );
      return;
    }

    if (isListening && recognition) {
      try {
        recognition.stop();
      } catch {
        setListeningUI(false);
      }
      return;
    }

    recognition = new SpeechRecognitionCtor();
    recognition.lang = "vi-VN";
    recognition.interimResults = true;
    recognition.continuous = false;
    recognition.maxAlternatives = 1;

    speechBaseText = els.chatInput.value.trim();
    latestRecognizedText = "";
    hadRecognitionError = false;

    recognition.onstart = () => {
      setListeningUI(true);
    };

    recognition.onresult = (event) => {
      let finalChunk = "";
      let interimChunk = "";
      for (let i = 0; i < event.results.length; i++) {
        const transcript = event.results[i][0]?.transcript || "";
        if (event.results[i].isFinal) {
          finalChunk += transcript;
        } else {
          interimChunk += transcript;
        }
      }
      const spoken = `${finalChunk}${interimChunk}`.trim();
      latestRecognizedText = spoken;
      els.chatInput.value = speechBaseText ? `${speechBaseText} ${spoken}`.trim() : spoken;
      autoResizeTextarea();
    };

    recognition.onerror = (event) => {
      hadRecognitionError = true;
      const code = event.error || "unknown";
      if (code === "not-allowed" || code === "service-not-allowed") {
        showToast(
          "Bạn đã từ chối quyền Micro. Hãy bấm biểu tượng ổ khóa trên thanh địa chỉ để cho phép Micro.",
          "error"
        );
      } else if (code === "no-speech") {
        showToast("Không nghe thấy giọng nói nào. Hãy bấm Micro và thử nói lại.", "warn");
      } else if (code === "audio-capture") {
        showToast("Không tìm thấy thiết bị Micro trên máy.", "error");
      } else if (code === "network") {
        showToast("Lỗi mạng khi nhận diện giọng nói. Hãy kiểm tra kết nối Internet.", "error");
      } else if (code !== "aborted") {
        showToast(`Lỗi nhận diện giọng nói (${code}).`, "error");
      }
    };

    recognition.onend = () => {
      const textToSend = els.chatInput.value.trim();
      const hasSpokenContent = latestRecognizedText.trim().length > 0 && textToSend.length > 0;
      setListeningUI(false);
      recognition = null;

      if (!hadRecognitionError && autoSendVoice && hasSpokenContent && !isSending) {
        sendChatMessage(textToSend);
      }
    };

    try {
      recognition.start();
    } catch (err) {
      setListeningUI(false);
      showToast(`Không thể bật Micro: ${err.message}`, "error");
    }
  }

  // --------------------------------------------------------------------------
  // 7. Vẽ tin nhắn, Thẻ hành động & Khung chat AI (POST /api/chat)
  // --------------------------------------------------------------------------
  function buildActionCard(action, mqttPublished) {
    if (!action || typeof action !== "object") return null;

    const tool = action.tool;
    if (tool !== "control_device" && tool !== "get_sensor") return null;
    const args = action.args || {};
    const card = document.createElement("div");
    card.className = "action-card";

    const top = document.createElement("div");
    top.className = "action-card-top";

    const typeBadge = document.createElement("span");
    typeBadge.className = "action-type-badge";
    typeBadge.textContent =
      tool === "control_device" ? "⚡ Hành động điều khiển thiết bị" : "📡 Tra cứu cảm biến";

    const statusBadge = document.createElement("span");
    if (tool === "control_device") {
      statusBadge.className = `mqtt-badge ${mqttPublished ? "mqtt-sent" : "mqtt-offline"}`;
      statusBadge.textContent = mqttPublished ? "✓ Đã gửi tới thiết bị" : "⚠ Chưa kết nối hệ thống";
    } else {
      statusBadge.className = "mqtt-badge mqtt-sensor";
      statusBadge.textContent = "Đã kiểm tra cảm biến";
    }

    top.appendChild(typeBadge);
    top.appendChild(statusBadge);
    card.appendChild(top);

    const meta = document.createElement("div");
    meta.className = "action-meta-grid";

    const addField = (label, value) => {
      const span = document.createElement("span");
      span.innerHTML = `${label}: <strong></strong>`;
      span.querySelector("strong").textContent = value;
      meta.appendChild(span);
    };

    const locKey = args.location || "";
    const locLabel = LOCATION_VI[locKey] || locKey;
    if (locKey) addField("Khu vực", locLabel);

    if (tool === "control_device") {
      const devKey = args.device || "";
      const devLabel = DEVICE_VI[devKey] || devKey;
      if (devKey) addField("Thiết bị", devLabel);
      if (args.state !== undefined) {
        const stMap = { ON: "Bật", OFF: "Tắt", OPEN: "Mở", CLOSE: "Đóng" };
        const stRaw = String(args.state).toUpperCase();
        addField("Trạng thái", stMap[stRaw] || stRaw);
      }
      if (args.value !== undefined) addField("Mức", `${args.value}%`);
    } else if (tool === "get_sensor") {
      const sensorKey = args.sensor || "";
      const sensorLabel = SENSOR_VI[sensorKey] || sensorKey;
      if (sensorKey) addField("Cảm biến", sensorLabel);
    }

    card.appendChild(meta);
    return card;
  }

  function buildSourcesBox(sources) {
    if (!Array.isArray(sources) || sources.length === 0) return null;

    const validSources = sources.filter((s) => s && typeof s.url === "string" && s.url.trim());
    if (validSources.length === 0) return null;

    const box = document.createElement("div");
    box.className = "sources-box";

    const title = document.createElement("div");
    title.className = "sources-title";
    title.textContent = "🔗 Nguồn tham khảo từ Web Search";
    box.appendChild(title);

    const list = document.createElement("div");
    list.className = "sources-list";

    validSources.forEach((src, idx) => {
      const link = document.createElement("a");
      link.className = "source-chip";
      link.href = src.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.title = src.snippet ? `${src.title || src.url}\n\n${src.snippet}` : (src.title || src.url);

      let domain = "";
      try {
        domain = new URL(src.url).hostname.replace(/^www\./, "");
      } catch {
        domain = src.url;
      }

      const textSpan = document.createElement("span");
      textSpan.className = "source-chip-text";
      textSpan.textContent = `[${idx + 1}] ${src.title || domain}`;

      link.appendChild(textSpan);
      list.appendChild(link);
    });

    box.appendChild(list);
    return box;
  }

  function buildEmergencyReportCard(content, metrics, fallbackTime) {
    const card = document.createElement("div");
    card.className = "emergency-report-card";

    const header = document.createElement("div");
    header.className = "emergency-report-header";

    const badge = document.createElement("span");
    badge.className = "emergency-report-badge";
    badge.textContent = "🚨 Cảnh báo khẩn cấp";

    const timeSpan = document.createElement("span");
    timeSpan.className = "emergency-report-time";
    timeSpan.textContent = (metrics && metrics.formatted_time) || fallbackTime || "";

    header.appendChild(badge);
    if (timeSpan.textContent) header.appendChild(timeSpan);
    card.appendChild(header);

    const textDiv = document.createElement("div");
    textDiv.className = "emergency-report-content";
    textDiv.textContent = content;
    card.appendChild(textDiv);

    if (metrics && typeof metrics === "object") {
      const table = document.createElement("table");
      table.className = "emergency-metrics-table";

      const rows = [
        ["Khu vực", metrics.location_vi || LOCATION_VI[metrics.location] || metrics.location || "--"],
        ["Cảm biến", metrics.sensor_vi || SENSOR_VI[metrics.sensor] || metrics.sensor || "--"],
        ["Chỉ số đo được", metrics.value !== undefined && metrics.value !== null ? String(metrics.value) : "--", true],
        ["Ngưỡng an toàn", metrics.threshold || "--"],
        ["Thời gian TP.HCM", metrics.formatted_time || metrics.timestamp_hcm || "--"],
      ];
      if (metrics.other_sensors_text) {
        rows.push(["Cảm biến khác", String(metrics.other_sensors_text)]);
      }

      rows.forEach(([label, val, highlight]) => {
        const tr = document.createElement("tr");
        const th = document.createElement("th");
        th.textContent = label;
        const td = document.createElement("td");
        if (highlight) td.className = "emergency-metrics-val";
        td.textContent = val;
        tr.appendChild(th);
        tr.appendChild(td);
        table.appendChild(tr);
      });

      card.appendChild(table);
    }

    return card;
  }

  function appendMessage(role, content, action = null, mqttPublished = false, meta = {}) {
    els.welcomeView.classList.add("hidden");

    const row = document.createElement("div");
    row.className = `message-row role-${role}`;

    const isEmergencyMsg =
      role === "assistant" &&
      meta &&
      (meta.msgType === "emergency_alert" || meta.msgType === "emergency_report");

    if (role === "assistant") {
      const avatar = document.createElement("div");
      avatar.className = isEmergencyMsg ? "assistant-avatar assistant-avatar-alert" : "assistant-avatar";
      avatar.setAttribute("aria-hidden", "true");
      if (isEmergencyMsg) {
        avatar.textContent = "🚨";
      } else {
        const dot = document.createElement("span");
        dot.className = "assistant-avatar-dot";
        avatar.appendChild(dot);
      }
      row.appendChild(avatar);
    }

    const body = document.createElement("div");
    body.className = "message-body";

    if (isEmergencyMsg) {
      body.appendChild(
        buildEmergencyReportCard(content, meta.metrics || null, meta.timestampHcm || "")
      );
    } else {
      const bubble = document.createElement("div");
      bubble.className = meta && meta.bubbleClass ? `message-bubble ${meta.bubbleClass}` : "message-bubble";
      bubble.textContent = content;
      body.appendChild(bubble);
    }

    if (role === "assistant" && meta && meta.suggestion) {
      const sug = meta.suggestion;
      const sugBar = document.createElement("div");
      sugBar.className = "suggestion-actions";

      const approveBtn = document.createElement("button");
      approveBtn.type = "button";
      approveBtn.className = "suggestion-approve-btn";
      approveBtn.textContent = "✓ Xác nhận thực hiện";
      approveBtn.addEventListener("click", () => {
        sendManualControl(sug.location, sug.device, sug.state, sug.value ?? 100);
        sugBar.remove();
      });

      const dismissBtn = document.createElement("button");
      dismissBtn.type = "button";
      dismissBtn.className = "suggestion-dismiss-btn";
      dismissBtn.textContent = "Bỏ qua";
      dismissBtn.addEventListener("click", () => sugBar.remove());

      sugBar.appendChild(approveBtn);
      sugBar.appendChild(dismissBtn);
      body.appendChild(sugBar);
    }

    if (role === "assistant" && action) {
      const actionCard = buildActionCard(action, mqttPublished);
      if (actionCard) body.appendChild(actionCard);
    }

    if (role === "assistant" && meta && Array.isArray(meta.sources) && meta.sources.length > 0) {
      const sourcesBox = buildSourcesBox(meta.sources);
      if (sourcesBox) body.appendChild(sourcesBox);
    }

    let speakBtn = null;
    if (role === "assistant" && content) {
      const actionsBar = document.createElement("div");
      actionsBar.className = "message-actions";

      speakBtn = document.createElement("button");
      speakBtn.type = "button";
      speakBtn.className = "speak-msg-btn";
      speakBtn.setAttribute("aria-label", "Nghe lại câu trả lời của Quản gia AI");
      speakBtn.setAttribute("aria-pressed", "false");
      speakBtn.innerHTML = '<span aria-hidden="true">🔊</span><span>Nghe lại</span>';
      speakBtn.addEventListener("click", () => {
        if (activeSpeakBtn === speakBtn && isSpeaking) {
          stopSpeaking();
          return;
        }
        stopSpeaking();
        unlockAudioPlayback(true);
        hideAutoplayBlockedBanner();
        speakText(content, speakBtn, { interrupt: false, isAuto: false });
      });
      actionsBar.appendChild(speakBtn);

      if (meta && meta.route && ROUTE_META[meta.route]) {
        const rInfo = ROUTE_META[meta.route];
        const routeBadge = document.createElement("span");
        routeBadge.className = `route-badge ${rInfo.cls}`;
        routeBadge.textContent = rInfo.label;
        actionsBar.appendChild(routeBadge);
      }

      if (meta && meta.webSearched) {
        const wsBadge = document.createElement("span");
        wsBadge.className = "route-badge route-websearch";
        wsBadge.textContent = "🌐 Web Search";
        actionsBar.appendChild(wsBadge);
      }

      body.appendChild(actionsBar);
    }

    row.appendChild(body);
    els.messagesContainer.appendChild(row);
    scrollToBottom();
    return { row, speakBtn };
  }

  function appendThinkingIndicator() {
    els.welcomeView.classList.add("hidden");

    const row = document.createElement("div");
    row.className = "message-row role-assistant";
    row.id = "thinkingRow";

    const avatar = document.createElement("div");
    avatar.className = "assistant-avatar";
    avatar.setAttribute("aria-hidden", "true");
    const dot = document.createElement("span");
    dot.className = "assistant-avatar-dot";
    avatar.appendChild(dot);

    const indicator = document.createElement("div");
    indicator.className = "thinking-indicator";
    indicator.innerHTML = `
      <span class="typing-dots" aria-hidden="true"><span></span><span></span><span></span></span>
      <span>Quản gia đang xử lý...</span>
    `;

    row.appendChild(avatar);
    row.appendChild(indicator);
    els.messagesContainer.appendChild(row);
    scrollToBottom();
    return row;
  }

  async function sendChatMessage(rawMessage) {
    const text = rawMessage.trim();
    if (!text || isSending) return;

    // Đảm bảo âm thanh đã được mở khóa đồng bộ TRƯỚC khi await fetch('/api/chat')
    unlockAudioPlayback(false);

    isSending = true;
    els.chatInput.value = "";
    autoResizeTextarea();
    updateSendButtonState();

    appendMessage("user", text);
    const thinkingRow = appendThinkingIndicator();

    try {
      const res = await fetch(`${API_BASE}/api/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: text,
          session_id: getSessionId(),
        }),
      });
      const data = await res.json();
      thinkingRow.remove();

      if (!res.ok) {
        throw new Error(data.detail || `HTTP ${res.status}`);
      }

      const replyText = data.reply || "(Không có nội dung phản hồi)";
      const rendered = appendMessage(
        "assistant",
        replyText,
        data.action || null,
        Boolean(data.mqtt_published),
        {
          route: data.route || null,
          webSearched: Boolean(data.web_searched),
          sources: Array.isArray(data.sources) ? data.sources : [],
        }
      );

      fetchChatSessions();
      if (data.route === "schedule") {
        fetchSchedules();
      }
      if (data.route === "scene") {
        fetchAutonomyStatus();
      }

      if (autoSpeakReply) {
        speakText(replyText, rendered.speakBtn, { interrupt: false, isAuto: true });
      }
    } catch (err) {
      thinkingRow.remove();
      appendMessage(
        "assistant",
        `Xin lỗi, hiện không thể kết nối tới Quản gia AI (${err.message}). Bạn vui lòng kiểm tra lại kết nối máy chủ hệ thống nhé.`
      );
      showToast(`Lỗi gửi tin nhắn: ${err.message}`, "error");
    } finally {
      isSending = false;
      updateSendButtonState();
      els.chatInput.focus();
    }
  }

  function formatShortHcmTime(isoStr) {
    if (!isoStr || typeof isoStr !== "string") return "";
    // 2026-12-12T14:50:12+07:00 -> 14:50 · 12/12
    const m = isoStr.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/);
    if (!m) return isoStr;
    return `${m[4]}:${m[5]} · ${m[3]}/${m[2]}`;
  }

  function syncEmbedSessionSelect(sessions, currentSid) {
    if (!els.embedSessionSelect) return;
    const list = Array.isArray(sessions) ? sessions : [];
    els.embedSessionSelect.innerHTML = "";

    let hasCurrent = false;
    list.forEach((sess) => {
      const opt = document.createElement("option");
      opt.value = sess.session_id;
      const label = (sess.title || sess.session_id || "").slice(0, 40);
      opt.textContent = `${label} (${sess.message_count ?? 0})`;
      if (sess.session_id === currentSid) {
        opt.selected = true;
        hasCurrent = true;
      }
      els.embedSessionSelect.appendChild(opt);
    });

    if (!hasCurrent) {
      const currentOpt = document.createElement("option");
      currentOpt.value = currentSid;
      currentOpt.textContent = "Cuộc trò chuyện hiện tại";
      currentOpt.selected = true;
      els.embedSessionSelect.insertBefore(currentOpt, els.embedSessionSelect.firstChild);
    }
  }

  function renderSessionsList(sessions) {
    const currentSid = getSessionId();
    syncEmbedSessionSelect(sessions, currentSid);
    if (!els.sessionsList) return;
    els.sessionsList.innerHTML = "";

    if (!Array.isArray(sessions) || sessions.length === 0) {
      const empty = document.createElement("span");
      empty.className = "control-meta";
      empty.textContent = "Chưa có cuộc trò chuyện nào được lưu.";
      els.sessionsList.appendChild(empty);
      return;
    }

    sessions.forEach((sess) => {
      const item = document.createElement("div");
      item.className = `session-item${sess.session_id === currentSid ? " active" : ""}`;

      const main = document.createElement("div");
      main.className = "session-item-main";
      main.addEventListener("click", () => switchSession(sess.session_id));

      const title = document.createElement("div");
      title.className = "session-item-title";
      title.textContent = sess.title || sess.session_id;
      title.title = sess.title || sess.session_id;

      const time = document.createElement("div");
      time.className = "session-item-time";
      const timeStr = formatShortHcmTime(sess.updated_at_hcm);
      time.textContent = `${timeStr} · ${sess.message_count ?? 0} tin`;

      main.appendChild(title);
      main.appendChild(time);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "session-delete-btn";
      delBtn.title = "Xóa cuộc trò chuyện này";
      delBtn.setAttribute("aria-label", "Xóa cuộc trò chuyện");
      delBtn.textContent = "🗑";
      delBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        deleteSessionById(sess.session_id, sess.title);
      });

      item.appendChild(main);
      item.appendChild(delBtn);
      els.sessionsList.appendChild(item);
    });
  }

  async function fetchChatSessions() {
    try {
      const res = await fetch(`${API_BASE}/api/chat/sessions`);
      if (!res.ok) return;
      const data = await res.json();
      renderSessionsList(data.sessions || []);
    } catch {
      // noop
    }
  }

  async function switchSession(sessionId) {
    if (!sessionId || isSending) return;
    stopSpeaking();
    localStorage.setItem(SESSION_STORAGE_KEY, sessionId);
    await loadChatHistory();
    await fetchChatSessions();
    if (isMobileViewport()) closeMobileSidebar();
  }

  async function deleteSessionById(sessionId, title) {
    const label = title || sessionId;
    if (!window.confirm(`Bạn có chắc muốn xóa cuộc trò chuyện "${label}" không?`)) {
      return;
    }
    try {
      const res = await fetch(
        `${API_BASE}/api/chat/sessions/${encodeURIComponent(sessionId)}`,
        { method: "DELETE" }
      );
      if (!res.ok) throw new Error(`HTTP ${res.status}`);

      if (getSessionId() === sessionId) {
        const nextSid = `chat_${Date.now()}`;
        localStorage.setItem(SESSION_STORAGE_KEY, nextSid);
        els.messagesContainer.innerHTML = "";
        els.welcomeView.classList.remove("hidden");
        els.sessionBadge.textContent = `Phiên: ${nextSid}`;
      }
      await fetchChatSessions();
      showToast("Đã xóa cuộc trò chuyện.", "success");
    } catch (err) {
      showToast(`Không thể xóa cuộc trò chuyện: ${err.message}`, "error");
    }
  }

  // Tải lại lịch sử hội thoại khi F5 hoặc chuyển phiên (GET /api/chat/history)
  async function loadChatHistory() {
    const sid = getSessionId();
    els.sessionBadge.textContent = `Phiên: ${sid}`;

    try {
      const res = await fetch(
        `${API_BASE}/api/chat/history?session_id=${encodeURIComponent(sid)}`
      );
      if (!res.ok) return;
      const data = await res.json();
      const messages = Array.isArray(data.messages) ? data.messages : [];

      els.messagesContainer.innerHTML = "";
      renderedMessageIds.clear();
      if (messages.length === 0) {
        els.welcomeView.classList.remove("hidden");
        return;
      }

      els.welcomeView.classList.add("hidden");
      messages.forEach((m) => {
        if (m.id !== undefined && m.id !== null) {
          renderedMessageIds.add(String(m.id));
        }
        const msgType = m.message_type || m.msg_type || "normal";
        let extraClass;
        if (msgType === "autonomy_action" || msgType === "schedule_executed") extraClass = "proactive-bubble";
        else if (msgType === "sensor_alert") extraClass = "sensor-alert-bubble";
        appendMessage(
          m.role === "user" ? "user" : "assistant",
          m.content || "",
          m.action || null,
          Boolean(m.mqtt_published),
          {
            msgType,
            metrics: m.metrics || null,
            timestampHcm: m.timestamp_hcm || m.timestamp || "",
            bubbleClass: extraClass,
            route: m.route || null,
            webSearched: Boolean(m.web_searched),
            sources: Array.isArray(m.sources) ? m.sources : [],
          }
        );
      });
    } catch {
      // Giữ nguyên màn hình chào nếu backend tạm thời chưa phản hồi
    }
  }

  // Nút Tạo cuộc trò chuyện mới -> tạo session_id mới (chat_ + timestamp)
  async function resetConversation() {
    if (isSending) return;
    const newSid = `chat_${Date.now()}`;
    localStorage.setItem(SESSION_STORAGE_KEY, newSid);
    els.sessionBadge.textContent = `Phiên: ${newSid}`;
    els.messagesContainer.innerHTML = "";
    els.welcomeView.classList.remove("hidden");
    await fetchChatSessions();
    showToast("Đã tạo cuộc trò chuyện mới.", "success");
    if (isMobileViewport()) closeMobileSidebar();
    els.chatInput.focus();
  }

  // --------------------------------------------------------------------------
  // 8. Gắn sự kiện & Khởi động ứng dụng
  // --------------------------------------------------------------------------
  function bindEvents() {
    els.openSidebarBtn.addEventListener("click", toggleSidebar);
    els.closeSidebarBtn.addEventListener("click", closeMobileSidebar);
    els.sidebarOverlay.addEventListener("click", closeMobileSidebar);

    els.themeToggleBtn.addEventListener("click", toggleTheme);
    els.topbarThemeBtn.addEventListener("click", toggleTheme);
    els.topbarSpeakBtn.addEventListener("click", () => {
      const nextVal = !autoSpeakReply;
      if (nextVal) unlockAudioPlayback(true);
      setAutoSpeakReply(nextVal);
    });
    if (els.testSpeakerBtn) {
      els.testSpeakerBtn.addEventListener("click", () =>
        handleTestSpeakerClick(els.testSpeakerBtn)
      );
    }
    if (els.sidebarTestSpeakerBtn) {
      els.sidebarTestSpeakerBtn.addEventListener("click", () =>
        handleTestSpeakerClick(els.sidebarTestSpeakerBtn)
      );
    }
    if (els.autoplayBlockedBanner) {
      els.autoplayBlockedBanner.addEventListener("click", handleAutoplayBannerActivate);
      els.autoplayBlockedBanner.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          handleAutoplayBannerActivate();
        }
      });
    }
    els.toggleAutoSendVoice.addEventListener("change", () =>
      setAutoSendVoice(els.toggleAutoSendVoice.checked)
    );
    els.toggleAutoSpeak.addEventListener("change", () => {
      if (els.toggleAutoSpeak.checked) unlockAudioPlayback(true);
      setAutoSpeakReply(els.toggleAutoSpeak.checked);
    });
    if (els.selectVoiceModel) {
      els.selectVoiceModel.addEventListener("change", () =>
        setVoiceModel(els.selectVoiceModel.value)
      );
    }
    if (els.rangeSpeechRate) {
      els.rangeSpeechRate.addEventListener("input", () => {
        if (els.rangeSpeechRateVal) {
          els.rangeSpeechRateVal.textContent = `${Number(els.rangeSpeechRate.value).toFixed(2)}x`;
        }
      });
      els.rangeSpeechRate.addEventListener("change", () =>
        setSpeechRate(els.rangeSpeechRate.value)
      );
    }
    if (els.toggleAutoMode) {
      els.toggleAutoMode.addEventListener("change", () =>
        toggleAutonomySetting({ auto_mode: els.toggleAutoMode.checked })
      );
    }
    if (els.toggleAwayMode) {
      els.toggleAwayMode.addEventListener("change", () =>
        toggleAutonomySetting({ away_mode: els.toggleAwayMode.checked })
      );
    }
    if (els.btnTrainRoutines) {
      els.btnTrainRoutines.addEventListener("click", trainAutonomyNow);
    }
    if (els.dismissEmergencyBtn && els.emergencyBanner) {
      els.dismissEmergencyBtn.addEventListener("click", () =>
        els.emergencyBanner.classList.add("hidden")
      );
    }
    els.micBtn.addEventListener("click", () => {
      unlockAudioPlayback(true);
      startListening();
    });
    els.newChatBtn.addEventListener("click", () => {
      stopSpeaking();
      resetConversation();
    });
    if (els.refreshSessionsBtn) {
      els.refreshSessionsBtn.addEventListener("click", fetchChatSessions);
    }
    if (els.refreshSchedulesBtn) {
      els.refreshSchedulesBtn.addEventListener("click", fetchSchedules);
    }
    els.refreshHealthBtn.addEventListener("click", () => {
      fetchHealth();
      fetchSensors();
      showToast("Đã làm mới trạng thái hệ thống.", "success");
    });

    // 4 chip gợi ý lệnh nhanh
    document.querySelectorAll(".suggestion-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        unlockAudioPlayback(true);
        const prompt = chip.getAttribute("data-prompt") || "";
        if (prompt) sendChatMessage(prompt);
      });
    });

    // Mở khóa âm thanh đồng bộ ngay khi bấm nút Gửi
    if (els.sendBtn) {
      els.sendBtn.addEventListener("click", () => unlockAudioPlayback(true));
    }

    // Tự giãn dòng + Enter để gửi, Shift+Enter xuống dòng
    els.chatInput.addEventListener("input", autoResizeTextarea);
    els.chatInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        unlockAudioPlayback(true);
        sendChatMessage(els.chatInput.value);
      }
    });

    els.chatForm.addEventListener("submit", (e) => {
      e.preventDefault();
      unlockAudioPlayback(true);
      sendChatMessage(els.chatInput.value);
    });

    bindManualControls();

    // Điều khiển riêng cho chế độ nhúng (?embed=true)
    if (els.embedExpandBtn) {
      els.embedExpandBtn.addEventListener("click", () => {
        postToParent({ type: "TOGGLE_EXPAND" });
      });
    }
    if (els.embedCloseBtn) {
      els.embedCloseBtn.addEventListener("click", () => {
        postToParent({ type: "CLOSE" });
      });
    }
    if (els.embedSessionSelect) {
      els.embedSessionSelect.addEventListener("change", () => {
        const nextSid = els.embedSessionSelect.value;
        if (nextSid && nextSid !== getSessionId()) {
          switchSession(nextSid);
        }
      });
    }
    if (els.embedNewChatBtn) {
      els.embedNewChatBtn.addEventListener("click", () => {
        stopSpeaking();
        resetConversation();
      });
    }
    if (els.embedSchedulesBtn && els.embedSchedulesDrawer) {
      els.embedSchedulesBtn.addEventListener("click", () => {
        const isOpen = !els.embedSchedulesDrawer.classList.contains("hidden");
        els.embedSchedulesDrawer.classList.toggle("hidden", isOpen);
        els.embedSchedulesBtn.classList.toggle("active", !isOpen);
        els.embedSchedulesBtn.setAttribute("aria-expanded", String(!isOpen));
        if (!isOpen) fetchSchedules();
      });
    }
  }

  function init() {
    if (isEmbedMode) {
      document.body.classList.add("embed-mode");
    }
    const savedTheme = localStorage.getItem(THEME_STORAGE_KEY) || "dark";
    applyTheme(savedTheme);
    syncVoiceSettingsUI();

    if ("speechSynthesis" in window) {
      pickVietnameseVoice();
      window.speechSynthesis.onvoiceschanged = pickVietnameseVoice;
    }

    bindEvents();
    attachGlobalUnlockListeners();
    updateSendButtonState();

    fetchHealth();
    fetchSensors();
    fetchAutonomyStatus();
    fetchChatSessions();
    fetchSchedules();
    loadChatHistory();
    connectWebSocket();

    // Kiểm tra lại /health định kỳ mỗi 15 giây
    setInterval(fetchHealth, 15000);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
