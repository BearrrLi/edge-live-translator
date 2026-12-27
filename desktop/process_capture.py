"""Capture the rendered audio of a single application (WASAPI process loopback).

Windows 11 22H2+ exposes a "process loopback" mode of WASAPI: one process can
listen to what another process is playing, without touching the mixer. The
technique and the COM plumbing mirror the C++ project `SWBullet/asio-bridge`
(see src/wasapi_process_capture.cpp), ported to comtypes.

The entry point is `ProcessCapture`: construct it with a pid (see
`resolve_app_pid` / `list_audio_apps`) and call `start(on_audio)`; the capture
thread then delivers float32 mono 16 kHz blocks of 100 ms each.
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys
import threading
import time
from ctypes import POINTER, byref, c_float, c_int, c_int64, c_ubyte, c_uint32, c_uint64, c_ulong, c_ushort, c_void_p, c_wchar_p

import numpy as np

# comtypes initialises COM on first import using sys.coinit_flags (default
# STA); soundcard uses MTA, so pin comtypes to MTA for the whole project.
sys.coinit_flags = 0

import comtypes
from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK = "VAD\\Process_Loopback"

AUDCLNT_SHAREMODE_SHARED = 0
AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000
AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000
AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY = 0x08000000

AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK = 1
PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE = 0

WAVE_FORMAT_IEEE_FLOAT = 3
WAVE_FORMAT_EXTENSIBLE = 0xFFFE
VT_BLOB = 65

AUDCLNT_BUFFERFLAGS_SILENT = 0x2

AUDIO_SESSION_STATE_INACTIVE = 0
AUDIO_SESSION_STATE_ACTIVE = 1
AUDIO_SESSION_STATE_EXPIRED = 2

BLOCK_MS = 100


# --------------------------------------------------------------------- structs
class WAVEFORMATEX(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", c_ushort),
        ("nChannels", c_ushort),
        ("nSamplesPerSec", c_ulong),
        ("nAvgBytesPerSec", c_ulong),
        ("nBlockAlign", c_ushort),
        ("wBitsPerSample", c_ushort),
        ("cbSize", c_ushort),
    ]


class WAVEFORMATEXTENSIBLE(ctypes.Structure):
    _fields_ = [
        ("Format", WAVEFORMATEX),
        ("wValidBitsPerSample", c_ushort),
        ("dwChannelMask", c_ulong),
        ("SubFormat", c_ubyte * 16),
    ]


class AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS(ctypes.Structure):
    _fields_ = [
        ("TargetProcessId", c_ulong),
        ("ProcessLoopbackMode", c_int),
    ]


class _ACTIVATION_UNION(ctypes.Union):
    _fields_ = [("ProcessLoopbackParams", AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS)]


class AUDIOCLIENT_ACTIVATION_PARAMS(ctypes.Structure):
    _fields_ = [
        ("ActivationType", c_int),
        ("u", _ACTIVATION_UNION),
    ]


class _BLOB(ctypes.Structure):
    _fields_ = [("cbSize", c_ulong), ("pBlobData", POINTER(c_ubyte))]


class _PROPVARIANT_UNION(ctypes.Union):
    _fields_ = [("blob", _BLOB), ("uhVal", c_uint64), ("pointer", c_void_p)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", c_ushort),
        ("wReserved1", c_ushort),
        ("wReserved2", c_ushort),
        ("wReserved3", c_ushort),
        ("u", _PROPVARIANT_UNION),
    ]


# ------------------------------------------------------------------- COM 接口
class IActivateAudioInterfaceAsyncOperation(IUnknown):
    _iid_ = GUID("{72A22D78-CDE4-431D-B8CC-843A71199B6D}")
    _methods_ = [
        COMMETHOD(
            [], HRESULT, "GetActivateResult",
            (["out"], POINTER(HRESULT), "activateResult"),
            (["out"], POINTER(POINTER(IUnknown)), "activatedInterface"),
        ),
    ]


class IActivateAudioInterfaceCompletionHandler(IUnknown):
    _iid_ = GUID("{41D949AB-9862-444A-80F6-C261334DA5EB}")
    _methods_ = [
        COMMETHOD(
            [], HRESULT, "ActivateCompleted",
            (["in"], POINTER(IActivateAudioInterfaceAsyncOperation), "activateOperation"),
        ),
    ]


class IAudioClient(IUnknown):
    _iid_ = GUID("{1CB9AD4C-DBFA-4C32-B178-C2F568A703B2}")
    _methods_ = [
        COMMETHOD(
            [], HRESULT, "Initialize",
            (["in"], c_int, "ShareMode"),
            (["in"], c_ulong, "StreamFlags"),
            (["in"], c_int64, "hnsBufferDuration"),
            (["in"], c_int64, "hnsPeriodicity"),
            (["in"], c_void_p, "pFormat"),
            (["in"], c_void_p, "AudioSessionGuid"),
        ),
        COMMETHOD([], HRESULT, "GetBufferSize", (["out"], POINTER(c_uint32), "p")),
        COMMETHOD([], HRESULT, "GetStreamLatency", (["out"], POINTER(c_int64), "p")),
        COMMETHOD([], HRESULT, "GetCurrentPadding", (["out"], POINTER(c_uint32), "p")),
        COMMETHOD([], HRESULT, "IsFormatSupported",
                  (["in"], c_int, "ShareMode"),
                  (["in"], c_void_p, "pFormat"),
                  (["out"], POINTER(c_void_p), "ppClosestMatch")),
        COMMETHOD([], HRESULT, "GetMixFormat", (["out"], POINTER(c_void_p), "ppFormat")),
        COMMETHOD([], HRESULT, "GetDevicePeriod",
                  (["out"], POINTER(c_int64), "pDefault"),
                  (["out"], POINTER(c_int64), "pMinimum")),
        COMMETHOD([], HRESULT, "Start"),
        COMMETHOD([], HRESULT, "Stop"),
        COMMETHOD([], HRESULT, "Reset"),
        COMMETHOD([], HRESULT, "SetEventHandle", (["in"], c_void_p, "eventHandle")),
        COMMETHOD([], HRESULT, "GetService",
                  (["in"], POINTER(GUID), "riid"),
                  (["out"], POINTER(c_void_p), "ppv")),
    ]


class IAudioCaptureClient(IUnknown):
    _iid_ = GUID("{C8ADBD64-E71E-48A0-A4DE-185C395CD317}")
    _methods_ = [
        COMMETHOD(
            [], HRESULT, "GetBuffer",
            (["out"], POINTER(POINTER(c_ubyte)), "ppData"),
            (["out"], POINTER(c_uint32), "pNumFramesToRead"),
            (["out"], POINTER(c_uint32), "pdwFlags"),
            (["out"], POINTER(c_uint64), "pu64DevicePosition"),
            (["out"], POINTER(c_uint64), "pu64QPCPosition"),
        ),
        COMMETHOD([], HRESULT, "ReleaseBuffer", (["in"], c_uint32, "NumFramesRead")),
        COMMETHOD([], HRESULT, "GetNextPacketSize", (["out"], POINTER(c_uint32), "p")),
    ]


class _ActivationHandler(comtypes.COMObject):
    """Receives the result of ActivateAudioInterfaceAsync."""

    _com_interfaces_ = [IActivateAudioInterfaceCompletionHandler]

    def __init__(self) -> None:
        super().__init__()
        self.done = threading.Event()
        self.operation = None
        self.hresult = HRESULT(0x80004005)  # E_FAIL until we hear otherwise

    def ActivateCompleted(self, operation):  # noqa: N802 (COM naming)
        self.operation = operation
        self.done.set()
        return 0


_mmdevapi = ctypes.WinDLL("Mmdevapi.dll")
_ActivateAudioInterfaceAsync = _mmdevapi.ActivateAudioInterfaceAsync
_ActivateAudioInterfaceAsync.restype = ctypes.c_long
_ActivateAudioInterfaceAsync.argtypes = [
    c_wchar_p,
    POINTER(GUID),
    POINTER(PROPVARIANT),
    POINTER(comtypes.IUnknown),
    POINTER(POINTER(IActivateAudioInterfaceAsyncOperation)),
]


def _activate_process_loopback(pid: int, timeout: float = 5.0, pump=None):
    """Ask the audio engine for an IAudioClient bound to one process.

    Windows 11 24H2 shows a consent prompt the first time an app captures
    another app, so this must run on a UI thread; pass ``pump`` (a callable
    that processes window messages, e.g. ``root.update``) so the prompt can
    appear while we wait for the completion callback.
    """
    params = AUDIOCLIENT_ACTIVATION_PARAMS()
    params.ActivationType = AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK
    params.u.ProcessLoopbackParams.TargetProcessId = pid
    params.u.ProcessLoopbackParams.ProcessLoopbackMode = (
        PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE
    )

    prop = PROPVARIANT()
    prop.vt = VT_BLOB
    prop.u.blob.cbSize = ctypes.sizeof(params)
    prop.u.blob.pBlobData = ctypes.cast(byref(params), POINTER(c_ubyte))

    handler = _ActivationHandler()
    operation = POINTER(IActivateAudioInterfaceAsyncOperation)()
    # Hand COM a real interface pointer for the callback handler; the local
    # variable keeps the reference alive for the whole async operation.
    handler_iface = handler.QueryInterface(IActivateAudioInterfaceCompletionHandler)
    completion = ctypes.cast(handler_iface, POINTER(comtypes.IUnknown))
    hr = _ActivateAudioInterfaceAsync(
        VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK,
        byref(IAudioClient._iid_),
        byref(prop),
        completion,
        byref(operation),
    )
    if hr < 0:
        raise OSError(f"ActivateAudioInterfaceAsync 失败: 0x{hr & 0xFFFFFFFF:08X}")
    deadline = time.time() + timeout
    while not handler.done.is_set() and time.time() < deadline:
        if pump is not None:
            try:
                pump()
            except Exception:
                pass
        time.sleep(0.01)
    if not handler.done.is_set():
        raise TimeoutError("等待进程回环激活超时")
    # comtypes turns out-parameters into plain return values.
    activate_hr, unknown = handler.operation.GetActivateResult()
    code = int(activate_hr)
    if code < 0:
        raise OSError(f"进程回环激活被拒绝: 0x{code & 0xFFFFFFFF:08X}")
    if not unknown:
        raise OSError("进程回环激活未返回接口")
    return unknown.QueryInterface(IAudioClient)


# ------------------------------------------------------------------ win32 bits
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateEventW.restype = c_void_p
_kernel32.CreateEventW.argtypes = [c_void_p, c_int, c_int, c_wchar_p]
_kernel32.SetEvent.restype = c_int
_kernel32.SetEvent.argtypes = [c_void_p]
_kernel32.CloseHandle.restype = c_int
_kernel32.CloseHandle.argtypes = [c_void_p]
_kernel32.WaitForMultipleObjects.restype = c_uint32
_kernel32.WaitForMultipleObjects.argtypes = [
    c_uint32, POINTER(c_void_p), c_int, c_uint32,
]

_ole32 = ctypes.WinDLL("ole32")
_ole32.CoTaskMemFree.restype = None
_ole32.CoTaskMemFree.argtypes = [c_void_p]


class IAudioMeterInformation(IUnknown):
    _iid_ = GUID("{C02216F6-8C67-4B5B-9D00-D008E73E0064}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetPeakValue", (["out"], POINTER(c_float), "pfPeak")),
    ]


def _log(message: str) -> None:
    """Print with the same timestamp style as the desktop app."""
    try:
        print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)
    except Exception:
        pass


def _peak_of(session) -> float:
    """Peak level of an audio session (0.0 when unavailable)."""
    try:
        meter = session._ctl.QueryInterface(IAudioMeterInformation)
        return float(meter.GetPeakValue())
    except Exception:
        return 0.0


def list_audio_apps(limit: int = 8) -> list[str]:
    """Process names that own an audio session right now, loudest first."""
    try:
        from pycaw.pycaw import AudioUtilities

        sessions = AudioUtilities.GetAllSessions()
    except Exception:
        return []
    own_pid = os.getpid()
    best: dict = {}
    for session in sessions:
        try:
            if session.ProcessId in (0, own_pid):
                continue
            process = session.Process
            if process is None:
                continue
            state = session.State
            if state == AUDIO_SESSION_STATE_EXPIRED:
                continue
            name = process.name()
            if not name:
                continue
            active = 1 if state == AUDIO_SESSION_STATE_ACTIVE else 0
            peak = _peak_of(session)
            key = name.lower()
            row = best.get(key)
            if row is None or (active, peak) > (row[0], row[1]):
                best[key] = (active, peak, name)
        except Exception:
            continue
    ordered = sorted(best.values(), key=lambda row: (-row[0], -row[1], row[2].lower()))
    return [row[2] for row in ordered[: max(1, int(limit))]]


def resolve_app_pid(spec: str) -> int:
    """Find the process id for an app such as ``msedge.exe``.

    Prefers a process of that name that is playing audio right now; falls back
    to the process-tree root (the capture mode includes children), so apps that
    are open but momentarily quiet can still be selected.
    """
    wanted = str(spec or "").strip().lower()
    if not wanted:
        raise RuntimeError("应用名为空")

    # 1) A process with that name that owns an audio session.
    try:
        from pycaw.pycaw import AudioUtilities

        candidates = []
        for session in AudioUtilities.GetAllSessions():
            if session.ProcessId == os.getpid():
                continue
            process = session.Process
            if process is None or process.name().lower() != wanted:
                continue
            if session.State == AUDIO_SESSION_STATE_EXPIRED:
                continue
            active = session.State == AUDIO_SESSION_STATE_ACTIVE
            candidates.append((active, _peak_of(session), session.ProcessId))
        if candidates:
            candidates.sort(key=lambda row: (not row[0], -row[1]))
            return int(candidates[0][2])
    except Exception:
        pass

    # 2) Any running process with that name: the top of its tree captures all
    #    of its children, which is what browsers need for this to work at all.
    try:
        import psutil

        rows = []
        for proc in psutil.process_iter(["pid", "name", "ppid"]):
            try:
                if (proc.info.get("name") or "").lower() == wanted:
                    rows.append((int(proc.info["pid"]), int(proc.info.get("ppid") or 0)))
            except Exception:
                continue
    except Exception:
        rows = []
    if rows:
        pids = {row[0] for row in rows}
        for pid, ppid in rows:
            if ppid not in pids:
                return pid
        return rows[0][0]
    raise RuntimeError(f"找不到正在运行的应用 {spec}")


# ------------------------------------------------------------- audio decoding
def _decode(raw: bytes, channels: int, tag: int, bits: int) -> np.ndarray:
    """Raw interleaved PCM bytes -> float32 mono samples in [-1, 1]."""
    if tag == WAVE_FORMAT_IEEE_FLOAT and bits == 32:
        data = np.frombuffer(raw, dtype="<f4").astype(np.float32)
    elif tag == 0x0001 and bits == 16:  # WAVE_FORMAT_PCM
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif tag == 0x0001 and bits == 32:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    elif tag == 0x0001 and bits == 24:
        packed = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        value = packed[:, 0] | (packed[:, 1] << 8) | (packed[:, 2] << 16)
        value = np.where(value >= 0x800000, value - 0x1000000, value)
        data = value.astype(np.float32) / 8388608.0
    else:
        raise RuntimeError(f"不支持的音频格式: tag={tag}, bits={bits}")
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return np.ascontiguousarray(data)


class _Resampler:
    """Block resampler for float32 mono audio (boxcar anti-alias + linear)."""

    def __init__(self, src_rate: int, dst_rate: int) -> None:
        self.src_rate = int(src_rate)
        self.dst_rate = int(dst_rate)
        self._index_cache: dict = {}
        self._kernel = None
        if (
            self.src_rate > self.dst_rate
            and self.src_rate % self.dst_rate == 0
            and self.src_rate // self.dst_rate > 1
        ):
            length = self.src_rate // self.dst_rate
            self._kernel = np.ones(length, dtype=np.float32) / length

    def process(self, block: np.ndarray) -> np.ndarray:
        if self.src_rate == self.dst_rate or block.size == 0:
            return block
        block = np.asarray(block, dtype=np.float32)
        if self._kernel is not None:
            block = np.convolve(block, self._kernel, mode="same").astype(np.float32)
        n = block.size
        entry = self._index_cache.get(n)
        if entry is None:
            n_out = max(1, int(round(n * self.dst_rate / self.src_rate)))
            old_idx = np.arange(n, dtype=np.float64)
            new_idx = np.arange(n_out, dtype=np.float64) * (n / n_out)
            entry = (old_idx, new_idx)
            if len(self._index_cache) > 16:
                self._index_cache.clear()
            self._index_cache[n] = entry
        old_idx, new_idx = entry
        return np.interp(new_idx, old_idx, block).astype(np.float32)


def _pid_alive(pid: int) -> bool:
    try:
        import psutil

        return psutil.pid_exists(pid)
    except Exception:
        return True


class ProcessCapture:
    """Streams one application's audio as 16 kHz mono float32 blocks.

    Same surface as `capture.LoopbackCapture`: `start(on_audio)`, `stop()`,
    `.error` and `.device_name`, so the desktop pipeline can swap between the
    two without caring which one is running.
    """

    def __init__(
        self,
        pid: int,
        samplerate: int = 16000,
        app_name: str = "",
    ) -> None:
        self.pid = int(pid)
        self.samplerate = int(samplerate)
        self.app_name = app_name or f"进程 {pid}"
        self.device_name = f"{self.app_name} (pid {self.pid})"
        self.block_frames = max(160, int(self.samplerate * BLOCK_MS / 1000))
        self.error: Exception | None = None
        self._on_audio = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._audio_event = None  # created on the capture thread
        self._wake_event = _kernel32.CreateEventW(None, False, False, None)
        self._saw_audio = False
        self._started_at = time.monotonic()
        self._last_idle_log = 0.0

    # ------------------------------------------------------------------ public
    def start(self, on_audio) -> None:
        self._on_audio = on_audio
        self._thread = threading.Thread(
            target=self._run, name="process-capture", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        for handle in (self._audio_event, self._wake_event):
            if handle:
                _kernel32.SetEvent(handle)

    # ------------------------------------------------------------------ worker
    def _run(self) -> None:
        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except OSError:
            pass  # already initialised on this thread
        client = None
        mix_ptr = None
        try:
            client = _activate_process_loopback(self.pid)
            mix_ptr = client.GetMixFormat()
            if not mix_ptr:
                raise OSError("GetMixFormat 返回了空指针")
            fmt = ctypes.cast(mix_ptr, POINTER(WAVEFORMATEXTENSIBLE)).contents
            channels = int(fmt.Format.nChannels)
            rate = int(fmt.Format.nSamplesPerSec)
            bits = int(fmt.Format.wBitsPerSample)
            tag = int(fmt.Format.wFormatTag)
            if tag == WAVE_FORMAT_EXTENSIBLE:
                tag = struct.unpack_from("<H", bytes(fmt.SubFormat))[0]
            if channels < 1 or rate < 8000:
                raise OSError(
                    f"意外的音频格式: {rate} Hz, {channels} ch, {bits} bit"
                )
            block_align = channels * ((bits + 7) // 8)

            shared = AUDCLNT_SHAREMODE_SHARED
            main_flags = (
                AUDCLNT_STREAMFLAGS_LOOPBACK | AUDCLNT_STREAMFLAGS_EVENTCALLBACK
            )
            try:
                client.Initialize(shared, main_flags, 2000000, 0, mix_ptr, None)
            except comtypes.COMError:
                # Some builds accept the stream without the loopback flag.
                client.Initialize(
                    shared,
                    AUDCLNT_STREAMFLAGS_EVENTCALLBACK,
                    2000000,
                    0,
                    mix_ptr,
                    None,
                )
            _log(f"应用音频格式：{rate} Hz，{channels} 声道，{bits} bit（tag {tag}）")

            self._audio_event = _kernel32.CreateEventW(None, False, False, None)
            if not self._audio_event:
                raise OSError("创建音频事件失败")
            client.SetEventHandle(self._audio_event)

            raw_client = client.GetService(byref(IAudioCaptureClient._iid_))
            if not raw_client:
                raise OSError("获取 IAudioCaptureClient 失败")
            capture_client = ctypes.cast(raw_client, POINTER(IAudioCaptureClient))
            client.Start()
            self._pump(capture_client, channels, block_align, tag, bits, rate)
        except Exception as exc:
            self.error = exc
            _log(f"应用音频捕获失败（{self.device_name}）：{exc}")
        finally:
            try:
                if client is not None:
                    client.Stop()
            except Exception:
                pass
            if mix_ptr:
                try:
                    _ole32.CoTaskMemFree(mix_ptr)
                except Exception:
                    pass
            for handle in (self._audio_event, self._wake_event):
                if handle:
                    _kernel32.CloseHandle(handle)
            self._audio_event = None
            self._wake_event = None
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass

    def _pump(
        self,
        capture_client,
        channels: int,
        block_align: int,
        tag: int,
        bits: int,
        rate: int,
    ) -> None:
        resampler = _Resampler(rate, self.samplerate)
        accumulate = np.empty(0, dtype=np.float32)
        events = (c_void_p * 2)(self._audio_event, self._wake_event)
        last_alive_check = time.monotonic()
        while not self._stop.is_set():
            _kernel32.WaitForMultipleObjects(2, events, False, 200)
            while not self._stop.is_set():
                packet = capture_client.GetNextPacketSize()
                if not packet:
                    break
                data_ptr, frames, flags, _dev, _qpc = capture_client.GetBuffer()
                if not frames:
                    capture_client.ReleaseBuffer(frames)
                    continue
                if flags & AUDCLNT_BUFFERFLAGS_SILENT or not data_ptr:
                    n_out = max(1, int(round(frames * self.samplerate / rate)))
                    chunk = np.zeros(n_out, dtype=np.float32)
                else:
                    raw = ctypes.string_at(data_ptr, frames * block_align)
                    chunk = _decode(raw, channels, tag, bits)
                    if rate != self.samplerate:
                        chunk = resampler.process(chunk)
                capture_client.ReleaseBuffer(frames)
                if not self._saw_audio:
                    self._saw_audio = True
                    _log(f"正在捕获应用音频（{self.device_name}）")
                accumulate = np.concatenate([accumulate, chunk])
                while len(accumulate) >= self.block_frames:
                    self._on_audio(accumulate[: self.block_frames])
                    accumulate = accumulate[self.block_frames :]
            now = time.monotonic()
            if now - last_alive_check >= 2.0:
                last_alive_check = now
                if not _pid_alive(self.pid):
                    raise RuntimeError(f"目标应用已退出（{self.device_name}）")
            if (
                not self._saw_audio
                and now - self._started_at > 20.0
                and now - self._last_idle_log > 30.0
            ):
                self._last_idle_log = now
                _log(f"应用音频：{self.device_name} 暂无声音输出，继续等待…")
