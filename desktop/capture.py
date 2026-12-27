"""Capture whatever a speaker is playing (WASAPI loopback).

Only *loopback* devices are ever used, so the capture can never accidentally
pick up a real microphone (which is what happens with Bluetooth headsets when
the device name matches both the output and the microphone).
"""

from __future__ import annotations

import threading

import numpy as np
import soundcard as sc


MIC_SUFFIX = "（麦克风）"


def list_capture_devices() -> list[str]:
    """Every capturable input: playback monitors first, then real microphones."""
    loopbacks: list[str] = []
    microphones: list[str] = []
    try:
        for device in sc.all_microphones(include_loopback=True):
            if device.isloopback:
                loopbacks.append(device.name)
            else:
                microphones.append(device.name + MIC_SUFFIX)
    except Exception:
        pass
    return loopbacks + microphones


class LoopbackCapture:
    """Records system audio and hands float32 mono blocks to a callback."""

    def __init__(
        self,
        samplerate: int = 16000,
        block_ms: int = 100,
        device_name: str = "",
    ) -> None:
        self.samplerate = samplerate
        self.block_frames = max(160, int(samplerate * block_ms / 1000))
        self.requested_name = device_name or ""
        self.device_name = ""
        self.error: Exception | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, on_audio) -> None:
        device = self._resolve_device()
        self.device_name = device.name
        self._thread = threading.Thread(
            target=self._run,
            args=(on_audio, device),
            name="audio-capture",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _resolve_device(self):
        """Pick the requested input; without a request, use the speaker loopback."""
        loopbacks = []
        microphones = []
        for device in sc.all_microphones(include_loopback=True):
            (loopbacks if device.isloopback else microphones).append(device)
        if not loopbacks and not microphones:
            raise RuntimeError("找不到可用的音频输入设备")

        if self.requested_name:
            wanted = self.requested_name
            prefer_microphone = wanted.endswith(MIC_SUFFIX)
            if prefer_microphone:
                wanted = wanted[: -len(MIC_SUFFIX)]
            groups = (microphones, loopbacks) if prefer_microphone else (loopbacks, microphones)
            for group in groups:
                for device in group:
                    if device.name == wanted:
                        return device
            for group in groups:
                for device in group:
                    if wanted in device.name or device.name in wanted:
                        return device

        if not loopbacks:
            return microphones[0]
        speaker = sc.default_speaker()
        for device in loopbacks:
            if device.name == speaker.name:
                return device
        for device in loopbacks:
            if speaker.name in device.name or device.name in speaker.name:
                return device
        return loopbacks[0]

    def _run(self, on_audio, device) -> None:
        try:
            with device.recorder(samplerate=self.samplerate, channels=2) as recorder:
                while not self._stop.is_set():
                    data = recorder.record(numframes=self.block_frames)
                    mono = data.mean(axis=1).astype(np.float32)
                    on_audio(mono)
        except Exception as exc:  # surfaced to the caller through .error
            self.error = exc
