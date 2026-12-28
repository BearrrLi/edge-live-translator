"""Runtime configuration read from config.json + environment variables.

Secrets live in a separate file (secrets.json, gitignored) and are loaded by
load_api_key(): environment DEEPSEEK_API_KEY > secrets.json > legacy config.json.
Config.json keeps only non-secret tunables.  JSON writes use write_json_atomic().
"""

from __future__ import annotations

import json
import logging
import os
import tempfile

log = logging.getLogger("live-translator")

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
CONFIG_PATH = os.path.join(PROJECT_ROOT, "config.json")
SECRETS_PATH = os.path.join(PROJECT_ROOT, "secrets.json")


def read_json_file(path: str) -> dict:
    """Return a JSON object from path, or {} when missing/corrupt."""
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        return {}


def write_json_atomic(path: str, data: dict) -> None:
    """Write JSON through a same-directory temp file + os.replace (crash-safe)."""
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-write-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def load_api_key(file_config: dict | None = None) -> str:
    """Resolve the DeepSeek key: environment > secrets.json > legacy config."""
    env_value = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if env_value:
        return env_value
    secret = read_json_file(SECRETS_PATH).get("deepseek_api_key", "")
    if isinstance(secret, str) and secret.strip():
        return secret.strip()
    if isinstance(file_config, dict):
        legacy = file_config.get("deepseek_api_key", "")
        if isinstance(legacy, str):
            return legacy.strip()
    return ""


def save_api_key(api_key: str) -> None:
    """Store a new API key in secrets.json (never config.json)."""
    secrets = read_json_file(SECRETS_PATH)
    secrets["deepseek_api_key"] = (api_key or "").strip()
    write_json_atomic(SECRETS_PATH, secrets)


def migrate_legacy_api_key() -> bool:
    """Move deepseek_api_key from config.json into secrets.json once."""
    config = read_json_file(CONFIG_PATH)
    if not config or "deepseek_api_key" not in config:
        return False
    legacy = config.get("deepseek_api_key", "")
    if isinstance(legacy, str) and legacy.strip():
        secrets = read_json_file(SECRETS_PATH)
        if not str(secrets.get("deepseek_api_key", "")).strip():
            secrets["deepseek_api_key"] = legacy.strip()
            write_json_atomic(SECRETS_PATH, secrets)
    config.pop("deepseek_api_key", None)
    write_json_atomic(CONFIG_PATH, config)
    return True


def _load_file_config() -> dict:
    path = os.path.join(os.path.dirname(__file__), "..", "config.json")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as exc:
        log.warning("Could not read config.json (%s); using defaults/env.", exc)
        return {}


FILE_CONFIG: dict = _load_file_config()


def _cfg(env_key: str, file_key: str, default):
    """Environment variables take precedence over config.json values."""
    value = os.getenv(env_key)
    if value is not None and value != "":
        return value
    if file_key in FILE_CONFIG:
        return FILE_CONFIG[file_key]
    return default


class Config:
    """Runtime configuration: config.json first, environment variables override."""

    def __init__(self) -> None:
        self.model = str(_cfg("WHISPER_MODEL", "whisper_model", "small"))
        self.device = str(_cfg("WHISPER_DEVICE", "whisper_device", "auto"))
        self.compute_type = (
            str(_cfg("WHISPER_COMPUTE_TYPE", "whisper_compute_type", "")).strip() or None
        )
        self.language = (
            str(_cfg("WHISPER_LANGUAGE", "whisper_language", "")).strip() or None
        )
        self.beam_size = int(_cfg("WHISPER_BEAM_SIZE", "whisper_beam_size", 1))
        self.no_speech_threshold = float(
            _cfg("WHISPER_NO_SPEECH_THRESHOLD", "whisper_no_speech_threshold", 0.6)
        )
        self.initial_prompt = (
            str(_cfg("WHISPER_INITIAL_PROMPT", "whisper_initial_prompt", "")).strip()
            or None
        )
        self.vad_threshold = float(_cfg("VAD_THRESHOLD", "vad_threshold", 0.5))
        self.vad_min_silence_ms = int(_cfg("VAD_MIN_SILENCE_MS", "vad_min_silence_ms", 700))
        self.vad_max_speech_s = float(_cfg("VAD_MAX_SPEECH_S", "vad_max_speech_s", 12))
        self.debug_audio = str(
            _cfg("WHISPER_DEBUG_AUDIO", "debug_audio", "")
        ).strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        self.debug_audio_path = str(
            _cfg(
                "WHISPER_DEBUG_AUDIO_PATH",
                "debug_audio_path",
                os.path.abspath(
                    os.path.join(os.path.dirname(__file__), "..", "debug_audio.wav")
                ),
            )
        )
        # Keep the Whisper model inside the project by default so the whole
        # setup stays self-contained (no files written to the home cache).
        default_download_root = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "models")
        )
        self.download_root = str(
            _cfg("WHISPER_DOWNLOAD_ROOT", "download_root", default_download_root)
        )

        self.host = str(_cfg("SERVER_HOST", "server_host", "127.0.0.1"))
        self.port = int(_cfg("SERVER_PORT", "server_port", 8765))

        self.api_key = load_api_key(FILE_CONFIG)
        self.api_base = str(
            _cfg("DEEPSEEK_BASE_URL", "deepseek_base_url", "https://api.deepseek.com")
        ).rstrip("/")
        self.deepseek_model = str(
            _cfg("DEEPSEEK_MODEL", "deepseek_model", "deepseek-flash")
        )
        self.translator = str(
            _cfg("TRANSLATOR", "translator", "deepseek")
        ).strip().lower()
        self.qwen_base_url = str(
            _cfg("QWEN_BASE_URL", "qwen_base_url", "http://127.0.0.1:11434/v1")
        ).rstrip("/")
        self.qwen_model = str(_cfg("QWEN_MODEL", "qwen_model", "qwen2.5:3b"))
        self.target_language = str(_cfg("TARGET_LANGUAGE", "target_language", "简体中文"))
        # Set by the desktop settings window (desktop/settings.json). The
        # browser backend leaves this empty and behaves as before.
        self.scene_prompt = ""
        # "sentence" = wait for the whole VAD segment; "realtime" = 0.8s
        # provisional drafts. Set from desktop/settings.json by desktop/main.py.
        self.subtitle_update_mode = "sentence"
        # "direct" = same-language ASR text passthrough; "proofread" = model proofreading.
        self.same_language_mode = str(
            _cfg("SAME_LANGUAGE_MODE", "same_language_mode", "direct")
        ).strip().lower()
        if self.same_language_mode not in ("direct", "proofread"):
            self.same_language_mode = "direct"


def deepseek_extra_body(model_name: str) -> dict | None:
    """Disable DeepSeek thinking for low-latency subtitle translation.

    deepseek-flash (V4.1-Flash) enables thinking mode by default (effort=high).
    The official OpenAI-compatible switch is
    ``extra_body={"thinking": {"type": "disabled"}}``.  Only send it for
    DeepSeek models; local Ollama models must not receive this field.
    """
    name = str(model_name or "").strip().lower()
    if name.startswith("deepseek"):
        return {"thinking": {"type": "disabled"}}
    return None


