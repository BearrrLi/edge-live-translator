let state = { running: false, tabId: null, status: "stopped", offscreenReady: false, windowFullscreenId: null, windowFullscreenPrevState: null };

const LANG_KEY = "pref_lang";
const ENGINE_KEY = "pref_engine";
const BACKEND_WS_URL = "ws://127.0.0.1:8765";
// MV3 service workers are recycled after a short idle period. Without persisting
// the captured tab, the next toolbar click sees `running` from the offscreen
// document but has no tabId, so it stops then immediately starts a new capture
// (the observed "need two more clicks to stop" bug).
const SESSION_STATE_KEY = "capture_state";
let stateHydrated = false;
let stateHydratePromise = null;

async function hydrateState() {
  if (stateHydrated) return;
  if (!stateHydratePromise) {
    stateHydratePromise = (async () => {
      try {
        const data = await chrome.storage.session.get(SESSION_STATE_KEY);
        const saved = data && data[SESSION_STATE_KEY];
        if (saved && typeof saved === "object") {
          state.running = !!saved.running;
          state.tabId = Number.isInteger(saved.tabId) ? saved.tabId : null;
          state.status = typeof saved.status === "string" ? saved.status : "stopped";
          state.windowFullscreenId = Number.isInteger(saved.windowFullscreenId) ? saved.windowFullscreenId : null;
          state.windowFullscreenPrevState = typeof saved.windowFullscreenPrevState === "string" ? saved.windowFullscreenPrevState : null;
        }
      } catch (e) {
        // storage.session unavailable: fall back to in-memory state
      }
      stateHydrated = true;
    })();
  }
  await stateHydratePromise;
}

async function persistState() {
  try {
    await chrome.storage.session.set({
      [SESSION_STATE_KEY]: {
        running: !!state.running,
        tabId: Number.isInteger(state.tabId) ? state.tabId : null,
        status: state.status,
        windowFullscreenId: Number.isInteger(state.windowFullscreenId) ? state.windowFullscreenId : null,
        windowFullscreenPrevState: state.windowFullscreenPrevState || null,
      },
    });
  } catch (e) {
    // ignore persistence failures; in-memory state still works
  }
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  (async () => {
    try {
      if (message.type === "start") {
        await start(
          message.streamId,
          message.tabId,
          message.language,
          message.translator
        );
        sendResponse({ ok: true });
      } else if (message.type === "stop") {
        await stop();
        sendResponse({ ok: true });
      } else if (message.type === "force-stop") {
        await stop();
        sendResponse({ ok: true });
      } else if (message.type === "get-state") {
        await reconcileState();
        sendResponse({
          ok: true,
          state: { running: state.running, tabId: state.tabId, status: state.status },
        });
      } else if (message.type === "offscreen-status") {
        state.status = message.status;
        await persistState();
        sendResponse({ ok: true });
      } else if (message.type === "offscreen-ready") {
        state.offscreenReady = true;
        sendResponse({ ok: true });
      } else if (message.type === "page-fullscreen") {
        await syncWindowFullscreen(sender.tab, !!message.fullscreen);
        sendResponse({ ok: true });
      } else if (
        message.type === "subtitle" ||
        message.type === "subtitle-status" ||
        message.type === "subtitle-notice"
      ) {
        if (state.tabId != null) {
          try {
            await chrome.tabs.sendMessage(state.tabId, {
              type: message.type,
              seq: message.seq,
              text: message.text,
              translation: message.translation,
              status: message.status,
            });
          } catch (e) {
            // content script may not be present on this page
          }
        }
        sendResponse({ ok: true });
      } else {
        sendResponse({ ok: false, error: "unknown message type" });
      }
    } catch (e) {
      sendResponse({ ok: false, error: String((e && e.message) || e) });
    }
  })();
  return true;
});

function restoreStateForWindow(prev) {
  return (prev === "maximized" || prev === "fullscreen") ? prev : "normal";
}

async function leaveWindowFullscreenIfOurs() {
  if (state.windowFullscreenId == null) return;
  const winId = state.windowFullscreenId;
  const prev = state.windowFullscreenPrevState;
  state.windowFullscreenId = null;
  state.windowFullscreenPrevState = null;
  try { await chrome.windows.update(winId, { state: restoreStateForWindow(prev) }); } catch (e) {}
  await persistState();
}

async function syncWindowFullscreen(tab, fullscreen) {
  await hydrateState();
  if (!tab || tab.windowId == null) return;
  try {
    if (fullscreen) {
      if (!state.running || state.tabId !== tab.id || state.windowFullscreenId != null) return;
      let prev = "normal";
      try { const w = await chrome.windows.get(tab.windowId); if (w && w.state) prev = w.state; } catch (e) {}
      state.windowFullscreenId = tab.windowId;
      state.windowFullscreenPrevState = prev;
      await persistState();
      await chrome.windows.update(tab.windowId, { state: "fullscreen" });
    } else if (state.windowFullscreenId === tab.windowId) {
      await leaveWindowFullscreenIfOurs();
    }
  } catch (e) {
    console.warn("window fullscreen sync failed:", e);
  }
}

async function ensureOffscreen() {
  // Always rebuild from a fresh document: a stale offscreen (e.g. left over
  // from before an extension reload) can silently miss start messages.
  let exists = false;
  try {
    exists = !!(chrome.offscreen.hasDocument && (await chrome.offscreen.hasDocument()));
  } catch (e) {
    exists = false;
  }
  if (exists) {
    try {
      await chrome.offscreen.closeDocument();
    } catch (e) {
      // ignore
    }
  }
  state.offscreenReady = false;
  try {
    await chrome.offscreen.createDocument({
      url: "offscreen.html",
      reasons: ["USER_MEDIA", "AUDIO_PLAYBACK"],
      justification: "Capture tab audio and relay it to the local ASR server",
    });
  } catch (e) {
    // Likely a duplicate create; the readiness wait below still applies.
  }
  await waitFor(() => state.offscreenReady, 2500);
}

// The MV3 service worker can be recycled while the offscreen capture keeps
// running, which resets `state`. Trust the offscreen document as the source of
// truth so the popup does not offer "start" while a capture is still active.
async function reconcileState() {
  await hydrateState();
  let exists = false;
  try {
    exists = !!(chrome.offscreen.hasDocument && (await chrome.offscreen.hasDocument()));
  } catch (e) {
    exists = false;
  }
  if (exists) {
    if (!state.running || state.tabId == null) {
      state.running = true;
      state.status = "capturing";
      await persistState();
    }
  } else if (state.running) {
    // Persisted state can outlive an offscreen document after an extension
    // reload/crash; do not leave the toolbar stuck claiming it is running.
    state.running = false;
    state.tabId = null;
    state.status = "stopped";
    await persistState();
  }
}

function waitFor(predicate, timeoutMs) {
  return new Promise((resolve) => {
    const startedAt = Date.now();
    (function poll() {
      if (predicate()) {
        resolve(true);
        return;
      }
      if (Date.now() - startedAt > timeoutMs) {
        resolve(false);
        return;
      }
      setTimeout(poll, 50);
    })();
  });
}

async function sendOffscreenStart(payload) {
  try {
    return await chrome.runtime.sendMessage({ type: "offscreen-start", ...payload });
  } catch (e) {
    return { ok: false, error: String((e && e.message) || e) };
  }
}

async function start(streamId, tabId, language, translator) {
  await hydrateState();
  // Always clear any previous capture so a stale stream never blocks the new one.
  await stop();
  await ensureOffscreen();

  // Make sure the subtitle content script is present even if the page was
  // loaded before the extension was installed.
  try {
    await chrome.scripting.executeScript({
      target: { tabId },
      files: ["content.js"],
    });
    await chrome.tabs.sendMessage(tabId, {
      type: "subtitle-status",
      status: "starting",
    });
  } catch (e) {
    // content.js is idempotent; ignore injection errors on restricted pages.
  }

  const payload = { streamId, tabId, language, translator };
  let res = await sendOffscreenStart(payload);
  if (!res || !res.ok) {
    // One retry on a freshly rebuilt offscreen document.
    try {
      await chrome.offscreen.closeDocument();
    } catch (e) {
      // ignore
    }
    await ensureOffscreen();
    res = await sendOffscreenStart(payload);
  }
  if (!res || !res.ok) {
    await stop();
    throw new Error((res && res.error) || "offscreen start failed");
  }

  state.running = true;
  state.tabId = tabId;
  state.status = "starting";
  markBadge(tabId);
  await persistState();
}

async function stop() {
  await hydrateState();
  const tabId = state.tabId;
  state.running = false;
  state.tabId = null;
  state.status = "stopped";
  state.offscreenReady = false;
  await persistState();
  await leaveWindowFullscreenIfOurs();
  if (tabId != null) {
    clearBadge(tabId);
    try {
      await chrome.tabs.sendMessage(tabId, {
        type: "subtitle-status",
        status: "stopped",
      });
    } catch (e) {
      // content script may not be present
    }
  }
  try {
    await chrome.runtime.sendMessage({ type: "offscreen-stop" });
  } catch (e) {
    // no offscreen document yet
  }
  try {
    await chrome.offscreen.closeDocument();
  } catch (e) {
    // already closed
  }
}

chrome.tabs.onRemoved.addListener(async (tabId) => {
  await hydrateState();
  if (state.tabId === tabId) {
    await stop().catch(() => {});
  }
});

// Navigating ends the tab-capture stream; reflect that in the UI so the icon
// never claims to be working while nothing is being captured.
chrome.tabs.onUpdated.addListener(async (tabId, changeInfo) => {
  await hydrateState();
  if (changeInfo.status === "loading" && state.tabId === tabId) {
    await stop().catch(() => {});
  }
});

// --------------------------------------------------------------------------
// Toolbar toggle: one click starts capturing the current tab, the next click
// stops. (There is no popup anymore; the browser requires this single click
// as the user gesture that authorises tab capture.)

chrome.action.onClicked.addListener((tab) => {
  handleToolbarClick(tab);
});

function backendReachable(timeoutMs = 1000) {
  // The desktop backend serves only WebSocket on this port. Probe it BEFORE
  // tabCapture: if nothing is listening, just show the error badge and do not
  // start capture at all (starting then failing caused a large video hiccup).
  return new Promise((resolve) => {
    let ws = null;
    let settled = false;
    let timer = null;
    const finish = (ok) => {
      if (settled) return;
      settled = true;
      if (timer) clearTimeout(timer);
      try { if (ws) ws.close(); } catch (e) {}
      resolve(ok);
    };
    timer = setTimeout(() => finish(false), timeoutMs);
    try {
      ws = new WebSocket(BACKEND_WS_URL);
    } catch (e) {
      finish(false);
      return;
    }
    ws.onopen = () => finish(true);
    ws.onerror = () => finish(false);
    ws.onclose = () => finish(false);
  });
}

async function handleToolbarClick(tab) {
  try {
    if (!tab || tab.id == null) return;
    await hydrateState();
    await reconcileState();
    if (state.running && (state.tabId === tab.id || state.tabId == null)) {
      // One click on the captured tab always STOPS. This must run even when the
      // service worker was recycled: previously state.tabId was null here, so
      // the stop path fell through into a fresh start and needed two more clicks.
      if (state.tabId == null) state.tabId = tab.id; // best-effort badge/content cleanup
      await stop();
      return;
    }
    if (state.running) {
      // Clicking another tab switches the capture over to it.
      await stop();
    }
    if (!(await backendReachable())) {
      console.warn("Live Translator backend is not reachable; capture not started");
      setBadgeError(tab.id);
      return;
    }
    let streamId = null;
    let mintError = "";
    try {
      streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tab.id });
    } catch (err) {
      mintError = String((err && err.message) || err);
    }
    if (!streamId && mintError && /active stream/i.test(mintError)) {
      // A stale capture survived a recycled service worker; clean and retry.
      await stop();
      try {
        streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tab.id });
      } catch (err2) {
        mintError = String((err2 && err2.message) || err2);
      }
    }
    if (!streamId) {
      console.warn("tabCapture failed:", mintError);
      setBadgeError(tab.id);
      return;
    }
    const stored = await chrome.storage.local.get([LANG_KEY, ENGINE_KEY]);
    await start(streamId, tab.id, stored[LANG_KEY] || "", stored[ENGINE_KEY] || "");
  } catch (e) {
    console.warn("toggle failed:", e);
    setBadgeError(tab.id);
    await stop().catch(() => {});
  }
}

function markBadge(tabId) {
  if (tabId == null) return;
  try {
    chrome.action.setBadgeText({ text: "ON", tabId }).catch(() => {});
    chrome.action.setBadgeBackgroundColor({ color: "#2ecc71", tabId }).catch(() => {});
  } catch (e) {
    // badge is cosmetic
  }
}

function clearBadge(tabId) {
  if (tabId == null) return;
  try {
    chrome.action.setBadgeText({ text: "", tabId }).catch(() => {});
  } catch (e) {
    // ignore
  }
}

function setBadgeError(tabId) {
  if (tabId == null) return;
  try {
    chrome.action.setBadgeText({ text: "!", tabId }).catch(() => {});
    chrome.action.setBadgeBackgroundColor({ color: "#e74c3c", tabId }).catch(() => {});
  } catch (e) {
    // ignore
  }
}

// Warm the persisted capture state as soon as the service worker starts.
hydrateState().catch(() => {});
