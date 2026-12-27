const SERVER_URL = "ws://127.0.0.1:8765";

let stream = null;
let captureContext = null; // one native-rate context: audible playback + PCM tap
let captureSource = null;
let processorNode = null; // AudioWorkletNode, or ScriptProcessorNode fallback
let silentGain = null;
let ws = null;
let active = false;
let language = null;
let translator = null;
let reconnectTimer = null;

// No outage buffering / notices: if the backend is not connected, audio is
// simply dropped and the WebSocket retries quietly. The old 12-second ring and
// outage/overflow toasts were not requested and are removed.

// Announce readiness so the background worker can safely hand off the stream id.
chrome.runtime.sendMessage({ type: "offscreen-ready" }).catch(() => {});

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message.type === "offscreen-start") {
    start(message.streamId, message.language, message.translator).then(
      () => sendResponse({ ok: true }),
      (e) => sendResponse({ ok: false, error: String((e && e.message) || e) })
    );
    return true; // keep the channel open for the async response
  }
  if (message.type === "offscreen-stop") {
    stop();
    sendResponse({ ok: true });
  }
  return false;
});

function postStatus(status) {
  chrome.runtime.sendMessage({ type: "offscreen-status", status }).catch(() => {});
}

function notify(payload) {
  chrome.runtime.sendMessage(payload).catch(() => {});
}

async function start(streamId, selectedLanguage, selectedTranslator) {
  stop(false);
  language = selectedLanguage || null;
  translator = selectedTranslator || null;
  active = true;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        mandatory: {
          chromeMediaSource: "tab",
          chromeMediaSourceId: streamId,
        },
      },
      video: false,
    });

    // tabCapture mutes the tab. ONE native-rate AudioContext both restores the
    // sound to the speakers and taps it for ASR. (The previous version created
    // two AudioContexts and converted PCM on the main thread with
    // ScriptProcessor; that extra real-time audio path coincided with visible
    // video stutter when the extension was switched on.)
    try {
      captureContext = new AudioContext({ latencyHint: "playback" });
    } catch (e) {
      captureContext = new AudioContext();
    }
    // An offscreen page has no user gesture, so the context may start suspended.
    await captureContext.resume().catch(() => {});
    captureSource = captureContext.createMediaStreamSource(stream);
    // This is what makes the captured (otherwise muted) tab audible again.
    captureSource.connect(captureContext.destination);

    let usingWorklet = false;
    if (captureContext.audioWorklet) {
      try {
        await captureContext.audioWorklet.addModule("pcm-worklet.js");
        processorNode = new AudioWorkletNode(captureContext, "pcm-tap", {
          processorOptions: { chunkFrames: 4096 },
          numberOfInputs: 1,
          numberOfOutputs: 1,
          channelCount: 1,
          channelCountMode: "explicit",
        });
        processorNode.port.onmessage = (event) => {
          const pcm = event.data;
          // Backend unavailable: drop the chunk. No ring buffer, no notice.
          if (pcm && ws && ws.readyState === WebSocket.OPEN) ws.send(pcm.buffer);
        };
        usingWorklet = true;
      } catch (e) {
        postStatus("warning: AudioWorklet unavailable: " + ((e && e.message) || e));
        processorNode = null;
      }
    }
    if (!usingWorklet) {
      // Fallback only: deprecated ScriptProcessor runs on the page main thread.
      processorNode = captureContext.createScriptProcessor(4096, 1, 1);
      processorNode.onaudioprocess = (event) => {
        const input = event.inputBuffer.getChannelData(0);
        const pcm = new Int16Array(input.length);
        for (let i = 0; i < input.length; i += 1) {
          let sample = input[i];
          if (sample > 1) sample = 1;
          else if (sample < -1) sample = -1;
          pcm[i] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
        }
        if (ws && ws.readyState === WebSocket.OPEN) ws.send(pcm.buffer);
      };
    }
    silentGain = captureContext.createGain();
    silentGain.gain.value = 0;
    captureSource.connect(processorNode);
    processorNode.connect(silentGain);
    silentGain.connect(captureContext.destination);

    if (captureContext.state !== "running") {
      postStatus("warning: audio context is " + captureContext.state);
    }

    connectWs();
    postStatus("capturing");
  } catch (e) {
    active = false;
    postStatus("error: " + ((e && e.message) || e));
    throw e;
  }
}

function connectWs() {
  if (!active) return;
  try {
    ws = new WebSocket(SERVER_URL);
  } catch (e) {
    scheduleReconnect();
    return;
  }
  ws.binaryType = "arraybuffer";

  ws.onopen = () => {
    postStatus("connected");
    notify({ type: "subtitle-status", status: "ready" });
    try {
      ws.send(
        JSON.stringify({
          type: "hello",
          sampleRate: captureContext ? captureContext.sampleRate : null,
          playbackSampleRate: captureContext ? captureContext.sampleRate : null,
        })
      );
      ws.send(
        JSON.stringify({
          type: "config",
          language: language || "",
          translator: translator || "",
        })
      );
    } catch (e) {}
  };
  ws.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data);
      if (data.type === "subtitle") {
        notify({
          type: "subtitle",
          seq: data.seq,
          text: data.text,
          translation: data.translation,
        });
      } else if (data.type === "subtitle-notice") {
        notify({ type: "subtitle-notice", text: data.text || "" });
      }
    } catch (e) {
      // ignore non-JSON or malformed messages
    }
  };
  ws.onclose = () => {
    postStatus("disconnected");
    notify({ type: "subtitle-status", status: "offline" });
    if (active) {
      // Quietly retry the connection. No outage/overflow toast and no audio
      // buffering; chunks captured while offline are simply dropped.
      scheduleReconnect();
    }
  };
  ws.onerror = () => {};
}

function scheduleReconnect() {
  if (reconnectTimer) clearTimeout(reconnectTimer);
  reconnectTimer = setTimeout(connectWs, 1500);
}

function stop(notify = true) {
  active = false;
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (ws) {
    try {
      ws.onclose = null;
      ws.close();
    } catch (e) {}
    ws = null;
  }
  if (processorNode) {
    try {
      if (processorNode.port) {
        processorNode.port.onmessage = null;
        processorNode.port.close();
      }
      processorNode.onaudioprocess = null;
      processorNode.disconnect();
    } catch (e) {}
    processorNode = null;
  }
  if (captureSource) {
    try {
      captureSource.disconnect();
    } catch (e) {}
    captureSource = null;
  }
  if (silentGain) {
    try {
      silentGain.disconnect();
    } catch (e) {}
    silentGain = null;
  }
  if (captureContext) {
    try {
      captureContext.close();
    } catch (e) {}
    captureContext = null;
  }
  if (stream) {
    try {
      stream.getTracks().forEach((track) => track.stop());
    } catch (e) {}
    stream = null;
  }
  if (notify) postStatus("stopped");
}
