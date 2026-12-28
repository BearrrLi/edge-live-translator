(() => {
  // Some browsers limit HTML fullscreen while tab audio is captured (tabCapture).
  // Let the background window-fullscreen-upgrade us and restore on exit. This hook
  // has its own guard so re-injecting the new content script on an old page adds it.
  if (!window.__edgeLiveTranslatorFullscreenHooked) {
    window.__edgeLiveTranslatorFullscreenHooked = true;
    document.addEventListener("fullscreenchange", () => {
      try {
        chrome.runtime.sendMessage({ type: "page-fullscreen", fullscreen: !!document.fullscreenElement });
      } catch (e) {}
    });
  }
  if (window.__edgeLiveTranslatorInjected) return;
  window.__edgeLiveTranslatorInjected = true;


  const MAX_LINES = 4;
  const BOX_WIDTH = 440; // fixed width keeps the box from shifting with text length
  const POS_KEY = "__edge_live_translator_pos";
  const HANDLE_WIDTH = 44;
  const HANDLE_HEIGHT = 5;

  let box = null;
  let handle = null;
  let statusEl = null;
  let entries = []; // { seq, text, translation, el }
  let pos = null; // { left, top } in viewport pixels, set after the user drags
  let dragState = null;
  let noticeEl = null;
  let noticeTimer = null;

  function ensureBox() {
    if (box) return;
    box = document.createElement("div");
    box.id = "__edge-live-translator-subtitles";
    box.style.cssText = [
      "position:fixed",
      "left:50%",
      "bottom:8%",
      "transform:translateX(-50%)",
      "z-index:2147483647",
      "width:" + BOX_WIDTH + "px",
      "max-width:86vw",
      "box-sizing:border-box",
      "pointer-events:none",
      "background:rgba(0,0,0,0.72)",
      "color:#ffffff",
      "border-radius:10px",
      "padding:16px 16px 8px",
      "font-family:system-ui,'Segoe UI',sans-serif",
      "text-align:center",
      "box-shadow:0 2px 12px rgba(0,0,0,0.45)",
      "line-height:1.35",
    ].join(";");

    handle = document.createElement("div");
    handle.title = "拖动可移动字幕框，双击复位";
    handle.style.cssText = [
      "position:absolute",
      "top:5px",
      "left:50%",
      "transform:translateX(-50%)",
      "width:" + HANDLE_WIDTH + "px",
      "height:" + HANDLE_HEIGHT + "px",
      "border-radius:3px",
      "background:#ffffff",
      "cursor:move",
      "pointer-events:auto",
      "user-select:none",
    ].join(";");
    handle.addEventListener("mousedown", onDragStart);
    handle.addEventListener("dblclick", onResetPosition);
    box.appendChild(handle);

    restorePosition();
    ensureAttached();
  }

  // Keep the subtitle box as a direct child of <html>. It is deliberately not
  // moved into fullscreen containers anymore, so it cannot interfere with a
  // player's own fullscreen handling.
  function ensureAttached() {
    if (!box) return;
    if (box.parentElement !== document.documentElement) {
      try {
        document.documentElement.appendChild(box);
      } catch (e) {
        // ignore
      }
    }
  }
  window.addEventListener("resize", clampPosition);

  // If a player removes foreign nodes from its container, put the box back.
  setInterval(ensureAttached, 5000);

  function makeLine(text) {
    const line = document.createElement("div");
    line.style.cssText = [
      "font-size:20px",
      "font-weight:600",
      "white-space:pre-wrap",
      "word-break:break-word",
    ].join(";");
    line.textContent = text;
    return line;
  }

  function restorePosition() {
    try {
      const saved = JSON.parse(localStorage.getItem(POS_KEY) || "null");
      if (saved && typeof saved.left === "number" && typeof saved.top === "number") {
        pos = { left: saved.left, top: saved.top };
      }
    } catch (e) {
      // ignore
    }
    applyPosition();
  }

  function applyPosition() {
    if (!box) return;
    if (pos) {
      box.style.left = pos.left + "px";
      box.style.top = pos.top + "px";
      box.style.bottom = "auto";
      box.style.transform = "none";
    } else {
      box.style.left = "50%";
      box.style.top = "auto";
      box.style.bottom = "8%";
      box.style.transform = "translateX(-50%)";
    }
  }

  function clampPosition() {
    if (!box || !pos) return;
    const rect = box.getBoundingClientRect();
    if (!rect.width && !rect.height) return;
    const maxLeft = Math.max(0, window.innerWidth - rect.width);
    const maxTop = Math.max(0, window.innerHeight - rect.height);
    pos.left = Math.min(Math.max(0, pos.left), maxLeft);
    pos.top = Math.min(Math.max(0, pos.top), maxTop);
    applyPosition();
  }

  function onDragStart(event) {
    if (!box || event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    const rect = box.getBoundingClientRect();
    dragState = {
      startX: event.clientX,
      startY: event.clientY,
      startLeft: rect.left,
      startTop: rect.top,
      width: rect.width,
      height: rect.height,
    };
    window.addEventListener("mousemove", onDragMove, true);
    window.addEventListener("mouseup", onDragEnd, true);
  }

  function onDragMove(event) {
    if (!dragState || !box) return;
    event.preventDefault();
    const maxLeft = Math.max(0, window.innerWidth - dragState.width);
    const maxTop = Math.max(0, window.innerHeight - dragState.height);
    const left = Math.min(
      Math.max(0, dragState.startLeft + (event.clientX - dragState.startX)),
      maxLeft
    );
    const top = Math.min(
      Math.max(0, dragState.startTop + (event.clientY - dragState.startY)),
      maxTop
    );
    pos = { left, top };
    applyPosition();
  }

  function onDragEnd() {
    if (!dragState) return;
    dragState = null;
    window.removeEventListener("mousemove", onDragMove, true);
    window.removeEventListener("mouseup", onDragEnd, true);
    try {
      localStorage.setItem(POS_KEY, JSON.stringify(pos));
    } catch (e) {
      // ignore
    }
  }

  function onResetPosition() {
    pos = null;
    try {
      localStorage.removeItem(POS_KEY);
    } catch (e) {
      // ignore
    }
    applyPosition();
  }

  function clearLines() {
    entries.forEach((e) => {
      if (e.el) e.el.remove();
    });
    entries = [];
  }

  function showNotice(text, timeoutMs = 6500) {
    if (!text) return;
    if (!noticeEl) {
      noticeEl = document.createElement("div");
      noticeEl.id = "__edge-live-translator-notice";
      noticeEl.setAttribute("role", "status");
      noticeEl.style.cssText = [
        "position:fixed",
        "top:16px",
        "left:50%",
        "transform:translateX(-50%)",
        "z-index:2147483647",
        "max-width:86vw",
        "box-sizing:border-box",
        "pointer-events:none",
        "background:rgba(120,52,20,0.94)",
        "color:#ffffff",
        "border:1px solid rgba(255,190,120,0.55)",
        "border-radius:8px",
        "padding:8px 14px",
        "font-family:system-ui,'Segoe UI',sans-serif",
        "font-size:14px",
        "line-height:1.45",
        "text-align:center",
        "box-shadow:0 2px 10px rgba(0,0,0,0.45)",
        "white-space:pre-wrap",
      ].join(";");
      (document.documentElement || document.body).appendChild(noticeEl);
    }
    noticeEl.textContent = text;
    noticeEl.style.display = "block";
    if (noticeTimer) clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => {
      if (noticeEl) noticeEl.style.display = "none";
    }, timeoutMs);
  }

  function showStatus(status) {
    if (status === "stopped") {
      clearLines();
      if (statusEl) statusEl.style.display = "none";
      if (box) box.style.display = "none";
      return;
    }
    // Waiting states intentionally no longer create the on-page box. When the
    // desktop overlay receives the audio, no subtitle messages are sent back
    // here, so an empty "waiting" box would only sit on the page and block the
    // view. The box now appears the moment an actual subtitle arrives.
  }

  function showSubtitle(message) {
    ensureBox();
    if (statusEl) statusEl.style.display = "none";

    let entry = entries.find((e) => e.seq === message.seq);
    if (entry) {
      entry.text = message.text;
      entry.translation = message.translation;
    } else {
      entry = {
        seq: message.seq,
        text: message.text,
        translation: message.translation,
        el: makeLine(message.translation || message.text || "…"),
      };
      entries.push(entry);
      box.appendChild(entry.el);
      while (entries.length > MAX_LINES) {
        const old = entries.shift();
        if (old && old.el) old.el.remove();
      }
    }

    entry.el.textContent = entry.translation || entry.text || "…";
    entries.forEach((e, index) => {
      const isLatest = index === entries.length - 1;
      const age = entries.length - 1 - index;
      e.el.style.opacity = isLatest ? "1" : String(Math.max(0.5, 1 - age * 0.16));
      e.el.style.fontSize = isLatest ? "20px" : "16px";
    });
    box.style.display = "block";
  }

  chrome.runtime.onMessage.addListener((message) => {
    if (message && message.type === "subtitle") {
      showSubtitle(message);
    } else if (message && message.type === "subtitle-status") {
      showStatus(message.status);
    } else if (message && message.type === "subtitle-notice") {
      showNotice(message.text || "");
    }
  });
})();
