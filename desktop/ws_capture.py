"""Receive the Edge tab audio stream from the browser extension.

The bundled extension (extension/offscreen.js) captures the active tab with
chrome.tabCapture, connects to ws://127.0.0.1:8765 and streams Int16 PCM.
This module turns those frames into the float32 mono 16 kHz 100 ms blocks
that the rest of the desktop pipeline consumes - the exact same shape
`capture.LoopbackCapture` produces, so both are interchangeable.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time

import numpy as np

try:
    import av
except Exception:  # pragma: no cover - av ships with the venv already
    av = None

from websockets.asyncio.server import serve

HOST = "127.0.0.1"
PORT = 8765
BLOCK_MS = 100
DEFAULT_SOURCE_RATE = 48000


def _log(message: str) -> None:
    try:
        print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)
    except Exception:
        pass


class WsCapture:
    """Same surface as capture.LoopbackCapture, but audio arrives over WebSocket."""

    def __init__(self, samplerate: int = 16000, port: int = PORT) -> None:
        self.samplerate = int(samplerate)
        self.port = int(port)
        self.block_frames = max(160, int(self.samplerate * BLOCK_MS / 1000))
        self.device_name = "Edge 标签页（浏览器扩展）"
        self.error: Exception | None = None
        self._on_audio = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._loop = None
        self._stop_future = None

    def start(self, on_audio) -> None:
        self._on_audio = on_audio
        self._thread = threading.Thread(target=self._run, name="ws-capture", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        loop = self._loop
        future = self._stop_future
        if loop is not None and future is not None:
            def _wake() -> None:
                if not future.done():
                    future.set_result(None)

            try:
                loop.call_soon_threadsafe(_wake)
            except RuntimeError:
                pass

    # ---------------------------------------------------------- worker thread
    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._serve())
        except Exception as exc:
            self.error = exc
            _log(f"扩展音频接收失败：{exc}")
        finally:
            try:
                loop.close()
            except Exception:
                pass
            self._loop = None

    async def _serve(self) -> None:
        if self._stop.is_set():
            return
        self._stop_future = asyncio.get_event_loop().create_future()
        try:
            async with serve(self._handler, HOST, self.port):
                _log(f"等待 Edge 扩展连接（ws://{HOST}:{self.port}）…")
                await self._stop_future
        except OSError as exc:
            raise RuntimeError(
                f"无法监听 {HOST}:{self.port}（端口被占用？）：{exc}"
            ) from exc

    async def _handler(self, websocket) -> None:
        _log("Edge 扩展已连接")
        source_rate = DEFAULT_SOURCE_RATE
        resampler = self._make_resampler(source_rate)
        accumulate = np.empty(0, dtype=np.float32)
        saw_audio = False
        bin_count = 0
        txt_count = 0
        worst_ms = 0.0
        total_frames = 0
        try:
            async for message in websocket:
                if isinstance(message, (bytes, bytearray)):
                    bin_count += 1
                    if not message:
                        continue
                    if not saw_audio:
                        saw_audio = True
                        _log(f"正在接收扩展音频（{source_rate} Hz → 16 kHz）")
                    pcm = np.frombuffer(bytes(message), dtype=np.int16)
                    t0 = time.perf_counter()
                    block = self._convert(pcm, source_rate, resampler)
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    worst_ms = max(worst_ms, elapsed_ms)
                    total_frames += int(block.size)
                    if block.size == 0:
                        continue
                    accumulate = np.concatenate([accumulate, block])
                    while len(accumulate) >= self.block_frames:
                        self._on_audio(
                            np.array(accumulate[: self.block_frames], dtype=np.float32)
                        )
                        accumulate = accumulate[self.block_frames :]
                    continue
                txt_count += 1
                try:
                    control = json.loads(message)
                except Exception:
                    continue
                kind = control.get("type")
                if kind == "hello":
                    try:
                        rate = int(control.get("sampleRate") or DEFAULT_SOURCE_RATE)
                    except (TypeError, ValueError):
                        rate = DEFAULT_SOURCE_RATE
                    source_rate = rate if rate > 0 else DEFAULT_SOURCE_RATE
                    resampler = self._make_resampler(source_rate)
                elif kind == "config":
                    _log(
                        "扩展端配置：language=%s translator=%s（桌面设置优先）"
                        % (
                            control.get("language") or "auto",
                            control.get("translator") or "auto",
                        )
                    )
        except Exception as exc:
            _log(f"扩展连接异常：{exc}")
        finally:
            _log(
                "Edge 扩展已断开（bin=%d txt=%d out_frames=%d worst_convert=%.1fms）"
                % (bin_count, txt_count, total_frames, worst_ms)
            )

    # -------------------------------------------------------------- helpers
    def _make_resampler(self, source_rate: int):
        if av is None or int(source_rate) == self.samplerate:
            return None
        return av.AudioResampler(format="s16", layout="mono", rate=self.samplerate)

    def _convert(self, pcm: np.ndarray, source_rate: int, resampler) -> np.ndarray:
        if pcm.size == 0:
            return np.empty(0, dtype=np.float32)
        if resampler is None or int(source_rate) == self.samplerate:
            return pcm.astype(np.float32) / 32768.0
        frame = av.AudioFrame.from_ndarray(
            pcm.reshape(1, -1), format="s16", layout="mono"
        )
        frame.sample_rate = int(source_rate)
        converted = [out.to_ndarray().reshape(-1) for out in resampler.resample(frame)]
        if not converted:
            return np.empty(0, dtype=np.float32)
        return np.concatenate(converted).astype(np.float32) / 32768.0
