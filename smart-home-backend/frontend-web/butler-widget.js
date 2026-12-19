/* ==========================================================================
   Smart Home AI Butler — 1-Line Embeddable Floating Widget (Pure Vanilla JS)
   Nhúng 1 dòng: <script src="http://localhost:8000/app/butler-widget.js" defer></script>
   Tùy chọn: data-server="https://..." data-title="Quản gia AI"
   ========================================================================== */
(() => {
  "use strict";

  if (window.__SMART_BUTLER_WIDGET_LOADED__) return;
  window.__SMART_BUTLER_WIDGET_LOADED__ = true;

  // 1. Suy ra BASE_URL từ chính thẻ <script> (ưu tiên thuộc tính data-server nếu có)
  const scriptEl =
    document.currentScript ||
    document.querySelector('script[src*="butler-widget.js"]');

  function resolveBaseUrl(el) {
    const override = el && el.getAttribute("data-server");
    if (override && override.trim()) {
      return override.trim().replace(/\/+$/, "");
    }
    if (el && el.src) {
      try {
        return new URL(el.src, window.location.href).origin;
      } catch {
        // fallback bên dưới
      }
    }
    return "http://localhost:8000";
  }

  const BASE_URL = resolveBaseUrl(scriptEl);
  const WIDGET_TITLE =
    (scriptEl && scriptEl.getAttribute("data-title") && scriptEl.getAttribute("data-title").trim()) ||
    "Quản gia AI Smart Home";
  const IFRAME_URL = `${BASE_URL}/app/?embed=true`;
  const LOGO_URL = `${BASE_URL}/app/logo.png?v=3`;

  // 2. Chèn CSS cô lập hoàn toàn với tiền tố .sbw-* (không ảnh hưởng CSS trang chính)
  const WIDGET_CSS = `
.sbw-root, .sbw-root * {
  box-sizing: border-box;
  font-family: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
}
.sbw-root {
  position: fixed;
  right: 20px;
  bottom: 20px;
  z-index: 99999;
  pointer-events: none;
}
.sbw-launcher {
  pointer-events: auto;
  position: relative;
  width: 60px;
  height: 60px;
  border-radius: 50%;
  border: 2px solid rgba(255, 255, 255, 0.25);
  background: linear-gradient(135deg, #f59e0b 0%, #ea580c 100%);
  color: #ffffff;
  box-shadow: 0 10px 28px rgba(234, 88, 12, 0.42), 0 4px 12px rgba(0, 0, 0, 0.25);
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 0;
  transition: transform 0.2s ease, box-shadow 0.2s ease, background 0.2s ease;
}
.sbw-launcher:hover {
  transform: translateY(-2px) scale(1.04);
  box-shadow: 0 14px 32px rgba(234, 88, 12, 0.52), 0 6px 16px rgba(0, 0, 0, 0.3);
}
.sbw-launcher:active {
  transform: scale(0.96);
}
.sbw-launcher.sbw-urgent {
  background: linear-gradient(135deg, #ef4444 0%, #b91c1c 100%);
  animation: sbwPulseUrgent 1.15s infinite ease-in-out;
}
.sbw-launcher-logo {
  width: 34px;
  height: 34px;
  object-fit: contain;
  display: block;
  filter: invert(1) brightness(1.12);
}
.sbw-launcher-fallback {
  display: none;
  width: 28px;
  height: 28px;
}
.sbw-launcher.sbw-no-logo .sbw-launcher-logo {
  display: none;
}
.sbw-launcher.sbw-no-logo .sbw-launcher-fallback {
  display: block;
}
.sbw-badge {
  position: absolute;
  top: -4px;
  right: -4px;
  min-width: 22px;
  height: 22px;
  padding: 0 6px;
  border-radius: 999px;
  background: #dc2626;
  color: #ffffff;
  border: 2px solid #ffffff;
  font-size: 11px;
  font-weight: 700;
  line-height: 18px;
  text-align: center;
  display: none;
  box-shadow: 0 2px 8px rgba(220, 38, 38, 0.5);
}
.sbw-badge.sbw-show {
  display: inline-block;
}
.sbw-toast {
  pointer-events: auto;
  position: fixed;
  right: 20px;
  bottom: 92px;
  z-index: 99999;
  width: min(340px, calc(100vw - 32px));
  padding: 12px 14px;
  border-radius: 14px;
  background: #1f1917;
  color: #fef2f2;
  border: 1.5px solid #ef4444;
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.45);
  display: flex;
  align-items: flex-start;
  gap: 10px;
  cursor: pointer;
  opacity: 0;
  visibility: hidden;
  transform: translateY(12px) scale(0.96);
  transition: opacity 0.22s ease, transform 0.22s ease, visibility 0.22s ease;
}
.sbw-toast.sbw-visible {
  opacity: 1;
  visibility: visible;
  transform: translateY(0) scale(1);
}
.sbw-toast-icon {
  font-size: 18px;
  line-height: 1.2;
  flex-shrink: 0;
}
.sbw-toast-body {
  flex: 1;
  min-width: 0;
}
.sbw-toast-title {
  font-size: 12px;
  font-weight: 700;
  color: #fca5a5;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  margin-bottom: 3px;
}
.sbw-toast-msg {
  font-size: 13px;
  line-height: 1.45;
  color: #fff7ed;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.sbw-toast-close {
  border: none;
  background: transparent;
  color: #fca5a5;
  font-size: 18px;
  line-height: 1;
  padding: 0 2px;
  cursor: pointer;
  flex-shrink: 0;
}
.sbw-drawer {
  position: fixed;
  right: 20px;
  bottom: 92px;
  z-index: 99999;
  width: 410px;
  height: min(720px, calc(100vh - 96px));
  border-radius: 18px;
  overflow: hidden;
  background: #131314;
  border: 1px solid rgba(245, 158, 11, 0.35);
  box-shadow: 0 20px 60px rgba(0, 0, 0, 0.48), 0 0 0 1px rgba(255, 255, 255, 0.06);
  opacity: 0;
  visibility: hidden;
  pointer-events: none;
  transform: translateY(18px) scale(0.96);
  transform-origin: bottom right;
  transition: opacity 0.22s ease, transform 0.22s ease, visibility 0.22s ease, width 0.24s ease, height 0.24s ease;
}
.sbw-drawer.sbw-open {
  opacity: 1;
  visibility: visible;
  pointer-events: auto;
  transform: translateY(0) scale(1);
}
.sbw-drawer.sbw-expanded {
  width: min(92vw, 1100px);
  height: 88vh;
  bottom: 6vh;
  right: 4vw;
}
.sbw-frame {
  width: 100%;
  height: 100%;
  border: 0;
  display: block;
  background: #131314;
}
@keyframes sbwPulseUrgent {
  0%, 100% {
    box-shadow: 0 0 0 0 rgba(239, 68, 68, 0.72), 0 10px 28px rgba(185, 28, 28, 0.5);
    transform: scale(1);
  }
  50% {
    box-shadow: 0 0 0 14px rgba(239, 68, 68, 0), 0 12px 32px rgba(185, 28, 28, 0.65);
    transform: scale(1.06);
  }
}
@media (max-width: 520px) {
  .sbw-root {
    right: 14px;
    bottom: 14px;
  }
  .sbw-drawer,
  .sbw-drawer.sbw-expanded {
    inset: 0;
    right: 0;
    bottom: 0;
    width: 100vw;
    height: 100dvh;
    border-radius: 0;
    border: none;
  }
  .sbw-toast {
    right: 14px;
    bottom: 84px;
  }
}
`;

  function mountWidget() {
    if (document.getElementById("sbw-root")) return;

    const styleEl = document.createElement("style");
    styleEl.id = "sbw-styles";
    styleEl.textContent = WIDGET_CSS;
    document.head.appendChild(styleEl);

    const root = document.createElement("div");
    root.id = "sbw-root";
    root.className = "sbw-root";

    // Nút nổi Launcher góc dưới bên phải
    const launcher = document.createElement("button");
    launcher.type = "button";
    launcher.className = "sbw-launcher";
    launcher.title = WIDGET_TITLE;
    launcher.setAttribute("aria-label", `Mở ${WIDGET_TITLE}`);
    launcher.setAttribute("aria-expanded", "false");
    launcher.innerHTML =
      `<img class="sbw-launcher-logo" src="${LOGO_URL}" alt="${WIDGET_TITLE}" />` +
      `<svg class="sbw-launcher-fallback" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">` +
      `<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path></svg>` +
      `<span class="sbw-badge" aria-live="polite">0</span>`;

    const logoImg = launcher.querySelector(".sbw-launcher-logo");
    if (logoImg) {
      logoImg.addEventListener("error", () => {
        launcher.classList.add("sbw-no-logo");
      });
    }
    const badgeEl = launcher.querySelector(".sbw-badge");

    // Toast cảnh báo khẩn cấp nổi phía trên nút Launcher khi khung đang đóng
    const toast = document.createElement("div");
    toast.className = "sbw-toast";
    toast.setAttribute("role", "alert");
    toast.innerHTML =
      `<span class="sbw-toast-icon" aria-hidden="true">🚨</span>` +
      `<div class="sbw-toast-body">` +
      `<div class="sbw-toast-title">Cảnh báo khẩn cấp Smart Home</div>` +
      `<div class="sbw-toast-msg"></div>` +
      `</div>` +
      `<button type="button" class="sbw-toast-close" aria-label="Đóng thông báo">×</button>`;
    const toastMsgEl = toast.querySelector(".sbw-toast-msg");
    const toastCloseBtn = toast.querySelector(".sbw-toast-close");

    // Khung Drawer chứa iframe (khởi tạo sẵn ngay từ đầu, chỉ ẩn/hiện bằng CSS để giữ WebSocket ngầm)
    const drawer = document.createElement("div");
    drawer.className = "sbw-drawer";
    drawer.setAttribute("aria-hidden", "true");

    const iframe = document.createElement("iframe");
    iframe.className = "sbw-frame";
    iframe.src = IFRAME_URL;
    iframe.title = WIDGET_TITLE;
    iframe.allow = "microphone; autoplay; clipboard-write";
    iframe.setAttribute("allow", "microphone; autoplay; clipboard-write");
    drawer.appendChild(iframe);

    root.appendChild(launcher);
    document.body.appendChild(drawer);
    document.body.appendChild(toast);
    document.body.appendChild(root);

    let isOpen = false;
    let isExpanded = false;
    let unreadCount = 0;
    let toastTimer = null;

    function updateBadge() {
      if (!badgeEl) return;
      if (unreadCount > 0) {
        badgeEl.textContent = unreadCount > 9 ? "9+" : String(unreadCount);
        badgeEl.classList.add("sbw-show");
      } else {
        badgeEl.textContent = "0";
        badgeEl.classList.remove("sbw-show");
      }
    }

    function hideToast() {
      if (toastTimer) {
        clearTimeout(toastTimer);
        toastTimer = null;
      }
      toast.classList.remove("sbw-visible");
    }

    function showUrgentToast(message) {
      if (toastMsgEl) {
        toastMsgEl.textContent = message || "Phát hiện cảnh báo khẩn cấp từ hệ thống Smart Home!";
      }
      toast.classList.add("sbw-visible");
      if (toastTimer) clearTimeout(toastTimer);
      toastTimer = setTimeout(hideToast, 12000);
    }

    function openDrawer() {
      isOpen = true;
      drawer.classList.add("sbw-open");
      drawer.setAttribute("aria-hidden", "false");
      launcher.setAttribute("aria-expanded", "true");
      launcher.classList.remove("sbw-urgent");
      unreadCount = 0;
      updateBadge();
      hideToast();
    }

    function closeDrawer() {
      isOpen = false;
      drawer.classList.remove("sbw-open");
      drawer.setAttribute("aria-hidden", "true");
      launcher.setAttribute("aria-expanded", "false");
    }

    function toggleDrawer() {
      if (isOpen) closeDrawer();
      else openDrawer();
    }

    function toggleExpand() {
      isExpanded = !isExpanded;
      drawer.classList.toggle("sbw-expanded", isExpanded);
    }

    launcher.addEventListener("click", toggleDrawer);
    toast.addEventListener("click", (e) => {
      if (e.target === toastCloseBtn) return;
      openDrawer();
    });
    if (toastCloseBtn) {
      toastCloseBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        hideToast();
      });
    }

    // Lắng nghe postMessage từ iframe Quản gia AI
    window.addEventListener("message", (event) => {
      const data = event.data;
      if (!data || typeof data !== "object" || data.source !== "smart-butler") {
        return;
      }

      if (data.type === "CLOSE") {
        closeDrawer();
      } else if (data.type === "TOGGLE_EXPAND") {
        toggleExpand();
      } else if (data.type === "ALERT") {
        if (!isOpen) {
          unreadCount += 1;
          updateBadge();
          if (data.level === "urgent") {
            launcher.classList.add("sbw-urgent");
            showUrgentToast(data.message);
          }
        }
      }

      // Phát sự kiện chuẩn cho trang web chính nếu đồng đội muốn lắng nghe
      try {
        window.dispatchEvent(new CustomEvent("butler:event", { detail: data }));
      } catch {
        // noop
      }
    });

    // API gọn nhẹ cho trang web chính nếu cần gọi từ nút riêng
    window.SmartButlerWidget = {
      open: openDrawer,
      close: closeDrawer,
      toggle: toggleDrawer,
      toggleExpand,
      get baseUrl() {
        return BASE_URL;
      },
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mountWidget);
  } else {
    mountWidget();
  }
})();
