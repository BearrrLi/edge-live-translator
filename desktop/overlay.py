"""Frameless, always-on-top subtitle overlay built from three layers.

Design notes:
  * background / border / text live in separate windows so their opacity can
    be adjusted independently;
  * the rounded corners are rendered with Pillow (4x supersampling), which
    removes the jagged edges of GDI-drawn arcs;
  * the windows are only re-raised when something actually changes, so the
    overlay does not flicker.

Interactions:
  * drag the top bar to move, drag a corner to resize
  * single click the top bar to open/close the settings panel
  * single click the top-right corner line to quit
"""

from __future__ import annotations

import ctypes
import math
import time
import tkinter as tk
from tkinter import font as tkfont

from core.languages import (
    TARGET_LANGUAGE_PROFILES,
    LANGUAGE_CHOICES,
    SOURCE_LANGUAGE_LABELS,
    SOURCE_LANGUAGE_CHARS,
    SUPPORTED_SOURCE_LANGUAGES,
    get_target_language,
    normalize_source_languages,
)
from core.prompts import uses_native_translation_template

KEY_COLOR = "#010203"
PANEL_COLOR = "#0e1116"
BORDER_COLOR = "#43505f"
HANDLE_COLOR = "#a9b8c9"
TEXT_COLOR = "#ffffff"
LABEL_COLOR = "#c3ceda"
BUTTON_COLOR = "#232b37"
BUTTON_BORDER = "#3d4c5e"
DISABLED_BUTTON_COLOR = "#151b24"
DISABLED_BORDER = "#2a3442"
DISABLED_TEXT_COLOR = "#5d6b7a"
ACCENT_COLOR = "#2f6feb"
FONT_FAMILY = "更纱黑体 SC"
FONT_WEIGHT = "bold"
DRAFT_COLOR = "#b9d5ff"
DRAFT_SUFFIX = " …"
DRAFT_HOLD_S = 3.0
SUBTITLE_UPDATE_MODES = ("sentence", "realtime")
SUBTITLE_UPDATE_MODE_LABELS = {"sentence": "整句更新", "realtime": "实时更新"}
SAME_LANGUAGE_MODES = ("direct", "proofread")
SAME_LANGUAGE_MODE_LABELS = {"direct": "同语直出", "proofread": "同语校对"}
# Single-character labels for the target-language row (full names stay in tooltips).
TARGET_LANGUAGE_CHARS = {"zh-Hans": "简", "zh-Hant": "繁", "en": "英", "ja": "日", "ko": "韩"}
# Collapse-to-ball + page resize animations (60 fps).
ANIM_FRAME_MS = 16
COLLAPSE_ANIM_S = 0.28
PAGE_ANIM_S = 0.24
BALL_DIAMETER = 43
BALL_VOLUME_MIN = 2.8
BALL_VOLUME_MAX = 14.5
# Volume mapping: dB scale over a wide speech range.  -38 dB (~0.013) is the
# floor, -22 dB (~0.079) is full scale; ambient / music stays small, normal
# dialogue sits around 27-32px, and loud syllables reach the top (~0.08 RMS);
# the old -16 dB ceiling was almost never reached in real videos.
BALL_LEVEL_DB_FLOOR = -38.0
BALL_LEVEL_DB_CEIL = -22.0
# Slightly slowed, damped spring at 60fps (was omega 30 / zeta 0.92): a softer
# glide without lag.  First frame is ~17% of the target (was 25%); release is
# gentler too, but still reaches zero in about 0.25s.
BALL_LEVEL_OMEGA = 25.0
BALL_LEVEL_ZETA = 0.95
BALL_LEVEL_DT = 1.0 / 60.0
# Below this normalised level there is no audible input -> hide the centre dot.
BALL_VOLUME_DOT_MIN_LEVEL = 0.05

CORNER_RADIUS = 16
HANDLE_HIT = 34
PADDING = 16
TOP_BAR = 28
MOVE_BAR_HALF = 26

BORDER_THICKNESS = 2.0
HANDLE_THICKNESS = 4.0
MOVE_BAR_THICKNESS = 6.0
SUPERSAMPLE = 4

MIN_WIDTH = 280
MIN_HEIGHT = 80
INITIAL_WIDTH = 620
INITIAL_HEIGHT = 170
BOTTOM_MARGIN = 150

MIN_FONT_SIZE = 12
MAX_FONT_SIZE = 30
OPACITY_MIN = 0.10
OPACITY_MAX = 1.00
OPACITY_STEP = 0.05

DEFAULT_TEXT_COLOR = "#ffffff"

PANEL_WIDTH = 470
PANEL_DETAIL_WIDTH = 600
PANEL_ROW_H = 30
PANEL_GAP = 6
PANEL_PAD = 14

# Frame presets for the "翻译框图形" setting. "rounded" is the original look.
FRAME_STYLES = ("rounded", "sharp", "pill", "borderless")
FRAME_STYLE_LABELS = {
    "rounded": "圆角",
    "sharp": "直角",
    "pill": "胶囊",
    "borderless": "无边框",
}

# Limits for the ASR parameters exposed on the detailed settings page.
BEAM_MIN = 1
BEAM_MAX = 10
BEAM_STEP = 1
NOSPEECH_MIN = 0.10
NOSPEECH_MAX = 0.95
NOSPEECH_STEP = 0.05

# Hover explanations shown next to each ASR parameter on the detail page.
ASR_TIPS = {
    "beam": "束搜索宽度：越大通常越准确，但识别更慢。1 最快；实时字幕建议 1–5。修改后从下一句起生效。",
    "nospeech": "无语音阈值：no_speech_prob 高于它且置信度低时，该段会被判为无声而丢弃。调低会更积极地丢句，调高保留更多但可能把噪声当语音。",
    "vad": "切句灵敏度：越大越容易判为语音。调高能接住轻声，但在安静环境更易误触发。",
    "silence": "静音切句：一句话后静音超过该时长才交给识别。越小延迟越低，但可能把句子切碎。",
    "maxspeech": "最长句子：连续说话超过该时长会强制切段。越大句子越完整但字幕更晚，越小越及时但可能断句。",
}

VAD_MIN = 0.10
VAD_MAX = 0.90
VAD_STEP = 0.05
SILENCE_MIN = 200
SILENCE_MAX = 1500
SILENCE_STEP = 100
MAXSPEECH_MIN = 4.0
MAXSPEECH_MAX = 20.0
MAXSPEECH_STEP = 1.0


def _hwnd_of(win: tk.Misc) -> int:
    user32 = ctypes.windll.user32
    return user32.GetParent(win.winfo_id()) or win.winfo_id()


def _set_click_through(win: tk.Misc, enabled: bool) -> None:
    try:
        user32 = ctypes.windll.user32
        hwnd = _hwnd_of(win)
        gwl_exstyle = -20
        ws_ex_transparent = 0x00000020
        style = user32.GetWindowLongW(hwnd, gwl_exstyle)
        if enabled:
            style |= ws_ex_transparent
        else:
            style &= ~ws_ex_transparent
        user32.SetWindowLongW(hwnd, gwl_exstyle, style)
    except Exception:
        pass


def _prepare_transparent(win: tk.Misc) -> None:
    win.overrideredirect(True)
    win.attributes("-topmost", True)
    try:
        win.attributes("-transparentcolor", KEY_COLOR)
    except tk.TclError:
        pass


def _render_line(entry: dict) -> str:
    """One subtitle row; a pending row is still raw ASR or a partial stream."""
    text = entry.get("text", "")
    return text + " …" if entry.get("pending") else text


def fit_draft_text(text: str, max_width: int, measure) -> str:
    """One-line blue draft text: keep the newest tail, prepend an ellipsis."""
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    suffix = DRAFT_SUFFIX
    if measure(text + suffix) <= max_width:
        return text + suffix
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi) // 2
        candidate = text[mid:].lstrip()
        if not candidate or measure("…" + candidate + suffix) <= max_width:
            hi = mid
        else:
            lo = mid + 1
    tail = text[lo:].lstrip()
    if not tail:
        return ""
    result = "…" + tail + suffix
    # Fonts can have small non-monotonic kerning; trim if the estimate missed.
    while tail and measure(result) > max_width:
        tail = tail[1:].lstrip()
        result = ("…" + tail + suffix) if tail else ""
    return result


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    text = str(value).lstrip("#")
    if len(text) != 6:
        return (255, 255, 255)
    try:
        return tuple(int(text[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
    except ValueError:
        return (255, 255, 255)


def _draw_round_rect(canvas, x1, y1, x2, y2, r, fill, outline, width, tags):
    d = r * 2
    corners = (
        (x1, y1, 90),
        (x2 - d, y1, 0),
        (x2 - d, y2 - d, 270),
        (x1, y2 - d, 180),
    )
    if fill:
        canvas.create_rectangle(x1 + r, y1, x2 - r, y2, fill=fill, outline="", tags=tags)
        canvas.create_rectangle(x1, y1 + r, x2, y2 - r, fill=fill, outline="", tags=tags)
        for bx, by, start in corners:
            canvas.create_arc(
                bx, by, bx + d, by + d, start=start, extent=90,
                style=tk.PIESLICE, fill=fill, outline="", tags=tags,
            )
    if outline:
        canvas.create_line(x1 + r, y1, x2 - r, y1, fill=outline, width=width, tags=tags)
        canvas.create_line(x1 + r, y2, x2 - r, y2, fill=outline, width=width, tags=tags)
        canvas.create_line(x1, y1 + r, x1, y2 - r, fill=outline, width=width, tags=tags)
        canvas.create_line(x2, y1 + r, x2, y2 - r, fill=outline, width=width, tags=tags)
        for bx, by, start in corners:
            canvas.create_arc(
                bx, by, bx + d, by + d, start=start, extent=90,
                style=tk.ARC, outline=outline, width=width, tags=tags,
            )


def _compose_subtitle_text(entries: list[dict]) -> str:
    """Join one VAD chunk's child lines with spaces; chunks stay on new rows.

    Natural sentence splitting produces several child subtitles per chunk at
    once.  Showing each child as a separate row made the box jump by several
    rows in one instant; space-joining children of the same chunk turns that
    into one flowing paragraph while each child still updates in place as its
    translation arrives.
    """
    groups: list[tuple[object, list[str]]] = []
    for entry in entries:
        rendered = _render_line(entry)
        if not rendered:
            continue
        chunk = entry.get("chunk")
        if chunk is None:
            chunk = ("seq", entry.get("seq"))
        if groups and groups[-1][0] == chunk:
            groups[-1][1].append(rendered)
        else:
            groups.append((chunk, [rendered]))
    return "\n".join(" ".join(parts) for _chunk, parts in groups)

def _source_label(option: str) -> str:
    """Display name for an audio-source option (mirrors main.source_label)."""
    if not option:
        return "系统默认扬声器"
    if option.startswith("app:"):
        return "应用：" + option[4:]
    if option.startswith("ext:"):
        return "Edge 标签页（浏览器扩展）"
    return option


class DevicePopup:
    """Dropdown list of capture devices, styled like the subtitle box."""

    def __init__(self, panel: "SettingsPanel", options, current, on_pick) -> None:
        self.panel = panel
        self.overlay = panel.overlay
        s = self.overlay.scale
        self.options = list(options)
        self.current = current
        self.on_pick = on_pick
        self.row_h = int(30 * s)
        self.pad = int(9 * s)
        self.width = panel.width
        self.height = self.pad * 2 + self.row_h * len(self.options) + int(4 * s)
        self.x = 0
        self.y = 0

        self.win = tk.Toplevel(self.overlay.root)
        _prepare_transparent(self.win)
        # Match the settings panel: an opaque dark popup, so the panel text
        # behind it never bleeds through.
        try:
            self.win.attributes("-alpha", 1.0)
        except tk.TclError:
            pass
        self.canvas = tk.Canvas(
            self.win, bg=KEY_COLOR, highlightthickness=0, bd=0,
            width=self.width, height=self.height,
        )
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Button-1>", self._on_click)
        self._draw()
        self._place()
        # No grab here: grabbing swallowed clicks aimed at the settings panel,
        # which made the expand button unable to close the list again.

    def _draw(self) -> None:
        ov = self.overlay
        s = ov.scale
        c = self.canvas
        c.delete("all")
        inset = max(1, int(s))
        _draw_round_rect(
            c, inset, inset, self.width - inset, self.height - inset,
            int(12 * s), PANEL_COLOR, BORDER_COLOR,
            max(2, int(BORDER_THICKNESS * s)), "popup",
        )
        for index, option in enumerate(self.options):
            y1 = self.pad + index * self.row_h
            y2 = y1 + self.row_h
            label = _source_label(option)
            if len(label) > 40:
                label = label[:39] + "…"
            if option == self.current:
                _draw_round_rect(
                    c, self.pad, y1, self.width - self.pad, y2,
                    int(8 * s), ACCENT_COLOR, "", 0, "popup",
                )
                color = "#ffffff"
            else:
                color = LABEL_COLOR
            c.create_text(
                self.pad + int(12 * s), (y1 + y2) // 2, text=label,
                fill=color, anchor="w", font=ov.small_font, tags="popup",
            )

    def _place(self) -> None:
        s = self.overlay.scale
        parent = self.panel
        button = next((b for b in parent._buttons if b[4] == "audio_source"), None)
        base_x = parent.canvas.winfo_rootx()
        base_y = parent.canvas.winfo_rooty()
        if button is not None:
            x = base_x + button[0]
            y = base_y + button[3] + int(4 * s)
            if y + self.height > self.win.winfo_screenheight() - 6:
                y = max(6, base_y + button[1] - self.height - int(4 * s))
        else:
            x, y = base_x, base_y
        x = min(max(0, x), self.win.winfo_screenwidth() - self.width - 6)
        self.x, self.y = x, y
        self.win.geometry(f"{self.width}x{self.height}+{x}+{y}")

    def _on_click(self, event) -> None:
        inside = (
            self.x <= event.x_root <= self.x + self.width
            and self.y <= event.y_root <= self.y + self.height
        )
        if not inside:
            self.close()
            return
        index = (event.y - self.pad) // self.row_h
        if 0 <= index < len(self.options):
            self.on_pick(self.options[index])
        self.close()

    def close(self) -> None:
        if self.panel._device_popup is self:
            self.panel._device_popup = None
        try:
            self.win.destroy()
        except tk.TclError:
            pass


class SettingsPanel:
    """Two-page settings window shown above the subtitle box.

    The default ("simple") page only shows the everyday controls; a gear at
    the bottom-right opens the detailed page (ASR tuning, API key, scene
    prompts). Clicking the gear (or 返回) switches back.
    """

    def __init__(self, overlay: "SubtitleOverlay") -> None:
        self.overlay = overlay
        s = overlay.scale
        self.page = "simple"
        self.width = int(PANEL_WIDTH * s)
        self.height = int(200 * s)
        self.win = tk.Toplevel(overlay.root)
        _prepare_transparent(self.win)
        self.win.configure(bg=PANEL_COLOR)
        self.win.withdraw()
        self.canvas = tk.Canvas(
            self.win, bg=KEY_COLOR, highlightthickness=0, bd=0,
            width=self.width, height=self.height,
        )
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Button-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", self._on_leave)
        self._visible = False
        self._buttons = []
        self._tooltips = []
        self._input_rects = {}
        self._hue_bar = (0, 0, 0, 0)
        self._drag_slider = None
        self._slider_images = {}
        self._device_popup = None
        self._notice = ""
        self._key_entry = None
        self._key_var = None
        self._prompt_text = None
        self._prompt_loaded_scene = None
        self._tip = None
        self._tip_key = None
        self._animating_page = False
        self._page_anim_after = None
        self._page_anim_from = None
        self._page_anim_to = None
        self._page_anim_started = 0.0
        self._draw()

    @property
    def visible(self) -> bool:
        return self._visible

    def _prompt_controls_locked(self) -> bool:
        fn = getattr(self.overlay, "uses_model_prompt_template", None)
        return bool(fn()) if fn else False

    def _layout(self):
        ov = self.overlay
        s = ov.scale
        pad = int(PANEL_PAD * s)
        row_h = int(PANEL_ROW_H * s)
        gap = int(PANEL_GAP * s)
        simple = self.page == "simple"
        width = int((PANEL_WIDTH if simple else PANEL_DETAIL_WIDTH) * s)
        buttons = []
        labels = []
        tooltips = []
        inputs = {}
        sliders = {"hue": (0, 0, 0, 0)}

        from tkinter import font as tkfont

        probe = tkfont.Font(family=FONT_FAMILY, size=int(12 * s), weight=FONT_WEIGHT)
        line_h = int(probe.metrics("linespace"))
        if simple:
            page_labels = [
                "音频来源", "识别语言", "字幕颜色", "翻译框图形",
                "字体大小", "背景透明", "框线透明", "文字透明", "翻译引擎",
            ]
        else:
            page_labels = ["字幕更新方式", "束搜索宽度", "无语音阈值", "切句灵敏度", "静音切句", "最长句子"]
        label_w = max(probe.measure(text) for text in page_labels) + int(20 * s)

        y = pad
        small_w = int(32 * s)
        value_w = int(56 * s)

        def value_row(row_y, label, action, value):
            labels.append((pad, row_y + row_h // 2, label, "w"))
            x = pad + label_w
            buttons.append((x, row_y, x + small_w, row_y + row_h, action + "_dec", "−"))
            x += small_w + int(6 * s)
            buttons.append((x, row_y, x + value_w, row_y + row_h, action + "_value", value))
            x += value_w + int(6 * s)
            buttons.append((x, row_y, x + small_w, row_y + row_h, action + "_inc", "+"))

        if simple:
            labels.append((pad, y + row_h // 2, "音频来源", "w"))
            x = pad + label_w
            arrow_w = int(34 * s)
            buttons.append(
                (x, y, width - pad - arrow_w - int(6 * s), y + row_h,
                 "audio_source", ov.audio_device_label())
            )
            buttons.append(
                (width - pad - arrow_w, y, width - pad, y + row_h,
                 "audio_toggle", "▲" if self._device_popup is not None else "▼")
            )
            y += row_h + gap

            labels.append((pad, y + row_h // 2, "识别语言", "w"))
            x = pad + label_w
            # Compact grid: every language is one character, 11 columns per row.
            lang_cols = min(11, len(LANGUAGE_CHOICES))
            lang_gap = int(4 * s)
            lang_row_gap = int(4 * s)
            avail = max(1, width - pad - x)
            lang_w = max(int(22 * s), (avail - lang_gap * (lang_cols - 1)) // lang_cols)
            lang_rows = (len(LANGUAGE_CHOICES) + lang_cols - 1) // lang_cols
            for idx, (code, text) in enumerate(LANGUAGE_CHOICES):
                col = idx % lang_cols
                row = idx // lang_cols
                bx = x + col * (lang_w + lang_gap)
                by = y + row * (row_h + lang_row_gap)
                buttons.append((bx, by, bx + lang_w, by + row_h, "lang_" + code, text))
            names = "、".join(
                f"{SOURCE_LANGUAGE_CHARS[c]}={SOURCE_LANGUAGE_LABELS[c]}"
                for c in SOURCE_LANGUAGE_CHARS
            )
            tooltips.append((
                x, y, width - pad,
                y + lang_rows * row_h + (lang_rows - 1) * lang_row_gap,
                "识别语言（可多选；自=自动检测）：" + names,
            ))
            y += lang_rows * row_h + (lang_rows - 1) * lang_row_gap + gap

            labels.append((pad, y + row_h // 2, "字幕颜色", "w"))
            swatch = row_h
            x = pad + label_w
            buttons.append((x, y, x + swatch, y + row_h, "color_black", ""))
            x += swatch + int(6 * s)
            hue_bar = (x, y, width - pad - swatch - int(6 * s), y + row_h)
            x = width - pad - swatch
            buttons.append((x, y, x + swatch, y + row_h, "color_white", ""))
            sliders["hue"] = hue_bar
            y += row_h + gap

            labels.append((pad, y + row_h // 2, "翻译框图形", "w"))
            x = pad + label_w
            shape_w = (width - pad - x - gap * (len(FRAME_STYLES) - 1)) // len(FRAME_STYLES)
            for style in FRAME_STYLES:
                buttons.append(
                    (x, y, x + shape_w, y + row_h, "shape_" + style,
                     FRAME_STYLE_LABELS[style])
                )
                x += shape_w + gap
            y += row_h + gap

            value_row(y, "字体大小", "font", str(ov.font_size)); y += row_h + gap
            value_row(y, "背景透明", "bg", f"{int(round(ov.bg_opacity * 100))}%"); y += row_h + gap
            value_row(y, "框线透明", "line", f"{int(round(ov.line_opacity * 100))}%"); y += row_h + gap
            value_row(y, "文字透明", "text", f"{int(round(ov.text_opacity * 100))}%"); y += row_h + gap

            labels.append((pad, y + row_h // 2, "翻译引擎", "w"))
            x = pad + label_w
            eng_w = (width - pad - x - gap) // 2
            buttons.append((x, y, x + eng_w, y + row_h, "engine_deepseek", "DeepSeek"))
            x += eng_w + gap
            buttons.append((x, y, x + eng_w, y + row_h, "engine_qwen", "本地模型"))
            y += row_h + gap

            gear = int(32 * s)
            buttons.append((width - pad - gear, y, width - pad, y + gear, "page_detail", "⚙"))
            labels.append((pad, y + gear // 2, "详细设置", "w"))
            height = y + gear + pad
            return {
                "width": width, "height": height, "buttons": buttons,
                "labels": labels, "tooltips": tooltips, "inputs": inputs,
                "hue": sliders["hue"],
            }

        # ---- detailed page -------------------------------------------------
        # Headings and helper lines are vertically centred inside a text block
        # that reserves the font's real linespace. Advancing by arbitrary pixel
        # constants used to make a heading overlap the row above/below it.
        back_w = int(84 * s)
        buttons.append((pad, y, pad + back_w, y + row_h, "page_simple", "← 返回"))
        labels.append((width // 2, y + row_h // 2, "详细设置", "center"))
        y += row_h + int(12 * s)

        labels.append((pad, y + line_h // 2, "字幕更新方式", "w"))
        y += line_h + int(6 * s)
        x = pad
        mode_w = (width - pad * 2 - gap) // 2
        update_tips = {
            "sentence": "整句更新：等整句说完后再显示最终字幕；更稳定、省算力。",
            "realtime": "实时更新：说话中每 0.8 秒显示蓝色临时原文，句末用定稿替换；更早看到但会改字，约 4 倍 ASR 耗时。",
        }
        for mode in SUBTITLE_UPDATE_MODES:
            buttons.append(
                (x, y, x + mode_w, y + row_h, "update_" + mode,
                 SUBTITLE_UPDATE_MODE_LABELS[mode])
            )
            tip = update_tips.get(mode)
            if tip:
                tooltips.append((x, y, x + mode_w, y + row_h, tip))
            x += mode_w + gap
        y += row_h + int(16 * s)

        labels.append((pad, y + line_h // 2, "同语言处理", "w"))
        y += line_h + int(6 * s)
        x = pad
        same_w = (width - pad * 2 - gap) // 2
        same_tips = {
            "direct": "同语直出：源语言=目标语言时直接显示识别原文（不调模型，最快）。",
            "proofread": "同语校对：用当前翻译引擎只修正错字/漏字/重复/标点/断句，不翻译；会多一次模型调用，慢一些。",
        }
        for mode in SAME_LANGUAGE_MODES:
            buttons.append((
                x, y, x + same_w, y + row_h, "same_lang_" + mode,
                SAME_LANGUAGE_MODE_LABELS[mode],
            ))
            tip = same_tips.get(mode)
            if tip:
                tooltips.append((x, y, x + same_w, y + row_h, tip))
            x += same_w + gap
        y += row_h + int(16 * s)

        labels.append((pad, y + line_h // 2, "ASR 参数（悬停查看说明）", "w"))
        y += line_h + int(8 * s)
        asr_rows = [
            ("束搜索宽度", "beam", f"{ov.beam_size}", ASR_TIPS["beam"]),
            ("无语音阈值", "nospeech", f"{ov.no_speech_threshold:.2f}", ASR_TIPS["nospeech"]),
            ("切句灵敏度", "vad", f"{ov.vad_threshold:.2f}", ASR_TIPS["vad"]),
            ("静音切句", "silence", f"{ov.min_silence_ms / 1000:.1f}s", ASR_TIPS["silence"]),
            ("最长句子", "maxspeech", f"{ov.max_speech_s:.0f}s", ASR_TIPS["maxspeech"]),
        ]
        for label, action, value, tip in asr_rows:
            value_row(y, label, action, value)
            tooltips.append((pad, y, width - pad, y + row_h, tip))
            y += row_h + gap

        y += int(10 * s)
        labels.append((pad, y + line_h // 2, "LLM API Key", "w"))
        y += line_h + int(6 * s)
        save_w = int(64 * s)
        inputs["api_key"] = (pad, y, width - pad - save_w - gap, y + row_h)
        buttons.append((width - pad - save_w, y, width - pad, y + row_h, "api_save", "保存"))
        y += row_h + gap
        labels.append((pad, y + line_h // 2, "保存即生效，写入 secrets.json；环境变量优先。", "w"))
        y += line_h + int(18 * s)

        labels.append((pad, y + line_h // 2, "目标语言", "w"))
        y += line_h + int(6 * s)
        x = pad
        target_items = list(TARGET_LANGUAGE_PROFILES.items())
        target_w = (width - pad * 2 - gap * (len(target_items) - 1)) // max(1, len(target_items))
        for code, profile in target_items:
            buttons.append((
                x, y, x + target_w, y + row_h, "target_" + code,
                TARGET_LANGUAGE_CHARS.get(code, profile.label),
            ))
            x += target_w + gap
        tooltips.append((
            pad, y, width - pad, y + row_h,
            "目标语言：简=简体中文、繁=繁體中文、英=English、日=日本語、韩=한국어",
        ))
        y += row_h + gap

        prompt_locked = self._prompt_controls_locked()
        scene_heading = "翻译场景（本地模型自带模板，已停用）" if prompt_locked else "翻译场景"
        labels.append((pad, y + line_h // 2, scene_heading, "w"))
        y += line_h + int(6 * s)
        x = pad
        scene_ids = list(ov.scene_prompts.keys())
        scene_w = (width - pad * 2 - gap * (len(scene_ids) - 1)) // max(1, len(scene_ids))
        for sid in scene_ids:
            label = ov.scene_defs.get(sid, {}).get("label", sid)
            buttons.append((x, y, x + scene_w, y + row_h, "scene_" + sid, label))
            x += scene_w + gap
        y += row_h + gap
        prompt_heading = (
            "场景提示词（本地模型自带模板，已停用）" if prompt_locked
            else "场景提示词（可编辑，会追加到翻译系统提示）"
        )
        labels.append((pad, y + line_h // 2, prompt_heading, "w"))
        y += line_h + int(6 * s)
        prompt_h = int(88 * s)
        inputs["prompt"] = (pad, y, width - pad, y + prompt_h)
        y += prompt_h + gap
        # Size from the real font metrics + generous padding; the old fixed
        # 92/96*s button widths made the two labels run into each other at
        # larger DPI scales.
        reset_label, save_label = "恢复默认", "保存提示词"
        label_pad_x = int(12 * s)
        reset_w = max(int(92 * s), probe.measure(reset_label) + 2 * label_pad_x)
        prompt_save_w = max(int(96 * s), probe.measure(save_label) + 2 * label_pad_x)
        prompt_btn_gap = max(gap, int(10 * s))
        buttons.append((width - pad - prompt_save_w, y, width - pad, y + row_h, "prompt_save", save_label))
        rx2 = width - pad - prompt_save_w - prompt_btn_gap
        buttons.append((rx2 - reset_w, y, rx2, y + row_h, "prompt_reset", reset_label))
        y += row_h + gap
        labels.append((pad, y + line_h // 2, self._notice or "", "w"))
        y += line_h + int(6 * s)

        gear = int(32 * s)
        buttons.append((width - pad - gear, y, width - pad, y + gear, "page_detail", "⚙"))
        labels.append((pad, y + gear // 2, "提示：悬停按钮或 ASR 参数可查看说明", "w"))
        height = y + gear + pad
        return {
            "width": width, "height": height, "buttons": buttons,
            "labels": labels, "tooltips": tooltips, "inputs": inputs,
            "hue": sliders["hue"],
        }

    def _draw(self) -> None:
        ov = self.overlay
        s = ov.scale
        layout = self._layout()
        self.width = layout["width"]
        self.height = layout["height"]
        self.canvas.config(width=self.width, height=self.height)
        self.canvas.delete("all")
        self._slider_images = {}
        self._buttons = layout["buttons"]
        self._tooltips = layout["tooltips"]
        self._input_rects = layout["inputs"]
        self._hue_bar = layout["hue"]
        inset = max(1, int(s))
        _draw_round_rect(
            self.canvas, inset, inset, self.width - inset, self.height - inset,
            int(14 * s), PANEL_COLOR, BORDER_COLOR, max(2, int(BORDER_THICKNESS * s)),
            "panel",
        )
        radius = int(9 * s)
        prompt_locked = self._prompt_controls_locked()
        for x1, y1, x2, y2, action, label in layout["buttons"]:
            if action == "color_black":
                _draw_round_rect(
                    self.canvas, x1, y1, x2, y2, radius, "#000000",
                    BUTTON_BORDER, max(1, int(s)), "panel",
                )
                continue
            if action == "color_white":
                _draw_round_rect(
                    self.canvas, x1, y1, x2, y2, radius, "#ffffff",
                    BUTTON_BORDER, max(1, int(s)), "panel",
                )
                continue
            fill, border = BUTTON_COLOR, BUTTON_BORDER
            if action.endswith("_value"):
                fill, border = "#171d25", "#2a3644"
            elif action.startswith("shape_"):
                fill = ACCENT_COLOR if ov.frame_style == action[6:] else BUTTON_COLOR
            elif action.startswith("update_"):
                fill = ACCENT_COLOR if getattr(ov, "subtitle_update_mode", "sentence") == action[7:] else BUTTON_COLOR
            elif action.startswith("same_lang_"):
                fill = ACCENT_COLOR if getattr(ov, "same_language_mode", "direct") == action[10:] else BUTTON_COLOR
            elif action.startswith("scene_"):
                fill = ACCENT_COLOR if ov.scene == action[6:] else BUTTON_COLOR
            elif action.startswith("target_"):
                current_target = get_target_language(ov.target_language).code
                fill = ACCENT_COLOR if current_target == action[7:] else BUTTON_COLOR
            elif action == "engine_deepseek":
                fill = ACCENT_COLOR if ov.engine == "deepseek" else BUTTON_COLOR
            elif action == "engine_qwen":
                fill = ACCENT_COLOR if ov.engine == "qwen" else BUTTON_COLOR
            elif action.startswith("lang_"):
                code = action[5:]
                selected = (code == "auto" and not ov.languages) or (
                    code != "auto" and code in ov.languages
                )
                fill = ACCENT_COLOR if selected else BUTTON_COLOR
            elif action == "page_detail" and self.page == "detail":
                fill = ACCENT_COLOR
            disabled = prompt_locked and (
                action.startswith("scene_") or action.startswith("prompt_")
            )
            if disabled:
                fill, border = DISABLED_BUTTON_COLOR, DISABLED_BORDER
            _draw_round_rect(
                self.canvas, x1, y1, x2, y2, radius, fill, border,
                max(1, int(s)), "panel",
            )
            font = ov.small_font
            if action == "page_detail":
                font = ("Segoe UI Symbol", int(16 * s), "normal")
            self.canvas.create_text(
                (x1 + x2) // 2, (y1 + y2) // 2, text=label,
                fill=DISABLED_TEXT_COLOR if disabled else LABEL_COLOR,
                font=font, tags="panel",
            )
        for x, y, text, anchor in layout["labels"]:
            if not text:
                continue
            self.canvas.create_text(
                x, y, text=text, fill=LABEL_COLOR, anchor=anchor,
                font=ov.small_font, tags="panel",
            )
        x1, y1, x2, y2 = self._hue_bar
        if x2 > x1:
            photo = self._hue_image(int(x2 - x1), int(y2 - y1))
            self.canvas.create_image(x1, y1, anchor="nw", image=photo, tags="panel")
            self.canvas.create_rectangle(x1, y1, x2, y2, outline=BUTTON_BORDER, tags="panel")
        self._sync_inputs()

    def _ensure_inputs(self) -> None:
        if self._key_entry is not None:
            return
        ov = self.overlay
        s = ov.scale
        field_font = (FONT_FAMILY, int(11 * s), "normal")
        self._key_var = tk.StringVar(master=self.win, value=ov.api_key)
        self._key_entry = tk.Entry(
            self.win, textvariable=self._key_var, show="•",
            bg="#171d25", fg="#e8eef5", insertbackground="#ffffff",
            relief="flat", highlightthickness=1, highlightbackground=BUTTON_BORDER,
            highlightcolor=ACCENT_COLOR, font=field_font,
        )
        self._key_entry.bind("<Return>", lambda _event: self._save_api_key())
        self._prompt_text = tk.Text(
            self.win, wrap="word", undo=True,
            bg="#171d25", fg="#e8eef5", insertbackground="#ffffff",
            selectbackground=ACCENT_COLOR, relief="flat",
            highlightthickness=1, highlightbackground=BUTTON_BORDER,
            highlightcolor=ACCENT_COLOR, font=field_font,
            padx=int(6 * s), pady=int(4 * s),
        )

    def _sync_inputs(self) -> None:
        if self.page != "detail":
            if self._key_entry is not None:
                self._key_entry.place_forget()
            if self._prompt_text is not None:
                self._prompt_text.place_forget()
            return
        self._ensure_inputs()
        rect = self._input_rects.get("api_key")
        if rect is not None:
            x1, y1, x2, y2 = rect
            self._key_entry.place(
                x=x1, y=y1, width=max(10, x2 - x1), height=max(10, y2 - y1)
            )
            self._key_entry.lift()
        locked = self._prompt_controls_locked()
        scene = self.overlay.scene
        if self._prompt_loaded_scene != scene:
            self._prompt_text.configure(state="normal")
            self._prompt_text.delete("1.0", "end")
            self._prompt_text.insert("1.0", self.overlay.scene_prompts.get(scene, ""))
            self._prompt_text.edit_reset()
            self._prompt_loaded_scene = scene
        # Specialised local models have their own template: keep the editor
        # visible but read-only and dim, instead of silently ignoring edits.
        self._prompt_text.configure(state="disabled" if locked else "normal")
        self._prompt_text.configure(
            fg=DISABLED_TEXT_COLOR if locked else "#e8eef5"
        )
        rect = self._input_rects.get("prompt")
        if rect is not None:
            x1, y1, x2, y2 = rect
            self._prompt_text.place(
                x=x1, y=y1, width=max(10, x2 - x1), height=max(10, y2 - y1)
            )
            self._prompt_text.lift()

    def _hue_image(self, width: int, height: int):
        key = (width, height)
        if key in self._slider_images:
            return self._slider_images[key]
        import colorsys

        from PIL import Image, ImageTk

        img = Image.new("RGB", (256, 1))
        for i in range(256):
            r, g, b = colorsys.hsv_to_rgb(i / 256.0, 1.0, 1.0)
            img.putpixel((i, 0), (int(r * 255), int(g * 255), int(b * 255)))
        img = img.resize((max(2, width), max(2, height)), Image.NEAREST)
        photo = ImageTk.PhotoImage(img)
        self._slider_images[key] = photo
        return photo

    def _hue_at(self, x: int, y: int) -> bool:
        x1, y1, x2, y2 = self._hue_bar
        return x1 <= x <= x2 and y1 <= y <= y2

    def _apply_hue(self, x: int) -> None:
        import colorsys

        x1, _y1, x2, _y2 = self._hue_bar
        ratio = max(0.0, min(1.0, (x - x1) / max(1, x2 - x1)))
        r, g, b = colorsys.hsv_to_rgb(ratio, 1.0, 1.0)
        self.overlay.set_text_color(
            "#%02x%02x%02x" % (int(r * 255), int(g * 255), int(b * 255))
        )

    # ------------------------------------------------------------ page switching

    def _set_page(self, page: str) -> None:
        if page == self.page:
            return
        old_w, old_h = self.width, self.height
        try:
            old_x, old_y = self.win.winfo_x(), self.win.winfo_y()
        except tk.TclError:
            old_x, old_y = 0, 0
        if self.page == "detail":
            self._commit_prompt()
        self._hide_tip()
        self.page = page
        self._notice = ""
        if page == "simple":
            self._prompt_loaded_scene = None
        elif self._key_var is not None:
            self._key_var.set(self.overlay.api_key)
        self._draw()
        tx, ty = self._target_position(self.width, self.height)
        self._start_page_animation(
            (old_x, old_y, old_w, old_h), (tx, ty, self.width, self.height)
        )

    # -------------------------------------------- 60fps page-size transition

    def _cancel_page_animation(self) -> None:
        self._animating_page = False
        if self._page_anim_after is not None:
            try:
                self.win.after_cancel(self._page_anim_after)
            except tk.TclError:
                pass
            self._page_anim_after = None

    def _start_page_animation(self, frm, to) -> None:
        self._cancel_page_animation()
        self._page_anim_from = tuple(float(v) for v in frm)
        self._page_anim_to = tuple(float(v) for v in to)
        self._page_anim_started = time.monotonic()
        self._animating_page = True
        try:
            self.win.geometry("%dx%d+%d+%d" % (int(frm[2]), int(frm[3]), int(frm[0]), int(frm[1])))
        except tk.TclError:
            self._animating_page = False
            return
        self._page_anim_after = self.win.after(ANIM_FRAME_MS, self._page_anim_tick)

    def _page_anim_tick(self) -> None:
        self._page_anim_after = None
        if not self._animating_page or not self._visible:
            self._animating_page = False
            return
        p = min(1.0, (time.monotonic() - self._page_anim_started) / PAGE_ANIM_S)
        e = 1.0 - (1.0 - p) ** 3
        fx, fy, fw, fh = self._page_anim_from
        tx, ty, tw, th = self._page_anim_to
        x = int(round(fx + (tx - fx) * e))
        y = int(round(fy + (ty - fy) * e))
        w = max(1, int(round(fw + (tw - fw) * e)))
        h = max(1, int(round(fh + (th - fh) * e)))
        try:
            self.win.geometry("%dx%d+%d+%d" % (w, h, x, y))
            # Keep the canvas exactly under the tweened window; otherwise the
            # newly exposed Toplevel background flashes light during growth.
            self.canvas.configure(width=w, height=h)
        except tk.TclError:
            self._animating_page = False
            return
        if p >= 1.0:
            self._animating_page = False
            self.reposition()
        else:
            self._page_anim_after = self.win.after(ANIM_FRAME_MS, self._page_anim_tick)

    def _commit_prompt(self) -> bool:
        if self.page != "detail" or self._prompt_text is None:
            return False
        text = self._prompt_text.get("1.0", "end-1c")
        changed = self.overlay.set_scene_prompt(text)
        if changed:
            self._notice = "提示词已保存"
        return changed

    def _save_prompt(self) -> None:
        changed = self._commit_prompt()
        if not changed:
            self._notice = "提示词没有改动"
        self._draw()

    def _reset_prompt(self) -> None:
        if self._prompt_text is None:
            return
        scene = self.overlay.scene
        default = self.overlay.scene_defs.get(scene, {}).get("prompt", "")
        self._prompt_text.delete("1.0", "end")
        self._prompt_text.insert("1.0", default)
        self.overlay.set_scene_prompt(default)
        self._notice = "已恢复该场景的默认提示词"
        self._draw()

    def _save_api_key(self) -> None:
        if self._key_entry is None:
            return
        value = self._key_var.get().strip()
        self._key_var.set(value)
        self.overlay.set_api_key(value)
        self._notice = "API Key 已保存并立即生效" if value else "API Key 已清空"
        self._draw()

    # ---------------------------------------------------------- hover tooltips

    def _on_motion(self, event) -> None:
        if self._drag_slider:
            return
        text = None
        for x1, y1, x2, y2, tip_text in self._tooltips:
            if x1 <= event.x <= x2 and y1 <= event.y <= y2:
                text = tip_text
                break
        if text is None:
            self._hide_tip()
            return
        if text == self._tip_key and self._tip is not None:
            return
        self._show_tip(text, event.x_root, event.y_root)

    def _on_leave(self, _event) -> None:
        self._hide_tip()

    def _show_tip(self, text: str, x_root: int, y_root: int) -> None:
        self._hide_tip()
        s = self.overlay.scale
        tip = tk.Toplevel(self.win)
        tip.overrideredirect(True)
        tip.attributes("-topmost", True)
        label = tk.Label(
            tip, text=text, justify="left", wraplength=int(320 * s),
            bg="#1c2635", fg="#e8eef5", padx=int(8 * s), pady=int(6 * s),
            font=self.overlay.small_font,
        )
        label.pack()
        tip.update_idletasks()
        tw = tip.winfo_reqwidth()
        th = tip.winfo_reqheight()
        screen_w = tip.winfo_screenwidth()
        screen_h = tip.winfo_screenheight()
        x = x_root + int(16 * s)
        y = y_root + int(18 * s)
        if x + tw > screen_w - 4:
            x = max(4, x_root - tw - int(16 * s))
        if y + th > screen_h - 4:
            y = max(4, y_root - th - int(18 * s))
        tip.geometry("+%d+%d" % (x, y))
        self._tip = tip
        self._tip_key = text

    def _hide_tip(self) -> None:
        if self._tip is not None:
            try:
                self._tip.destroy()
            except tk.TclError:
                pass
        self._tip = None
        self._tip_key = None

    # ----------------------------------------------------------------- events

    def _find_button(self, x: int, y: int):
        for x1, y1, x2, y2, action, _label in self._buttons:
            if x1 <= x <= x2 and y1 <= y <= y2:
                return action
        return None

    def _on_press(self, event) -> None:
        self._hide_tip()
        if self._hue_at(event.x, event.y):
            if self._device_popup is not None:
                self._device_popup.close()
            self._drag_slider = True
            self._apply_hue(event.x)
            return
        action = self._find_button(event.x, event.y)
        # Any press outside the audio row closes the open device list.
        if self._device_popup is not None and action not in ("audio_source", "audio_toggle"):
            self._device_popup.close()
        if action is None:
            return
        if self._prompt_controls_locked() and (
            action.startswith("scene_") or action.startswith("prompt_")
        ):
            return
        if action == "color_black":
            self.overlay.set_text_color("#000000")
        elif action == "color_white":
            self.overlay.set_text_color("#ffffff")
        elif action == "page_detail":
            self._set_page("detail")
        elif action == "page_simple":
            self._set_page("simple")
        elif action == "api_save":
            self._save_api_key()
        elif action == "prompt_save":
            self._save_prompt()
        elif action == "prompt_reset":
            self._reset_prompt()
        elif action.startswith("scene_"):
            self._commit_prompt()
            self.overlay.run_settings_action(action)
        elif not action.endswith("_value"):
            self.overlay.run_settings_action(action)

    def _on_drag(self, event) -> None:
        if self._drag_slider:
            self._apply_hue(event.x)

    def show_device_menu(self) -> None:
        """Toggle a custom device list under the audio-source row."""
        ov = self.overlay
        if self._device_popup is not None:
            self._device_popup.close()
            return
        refresh = getattr(ov, "on_refresh_sources", None)
        if refresh is not None:
            try:
                refresh()
            except Exception:
                pass
        options = [""] + list(ov.audio_devices)
        if not options:
            return
        self._device_popup = DevicePopup(
            self, options, ov.audio_device, ov.set_audio_device
        )

    def _target_position(self, width: int, height: int):
        ov = self.overlay
        screen_w = self.win.winfo_screenwidth()
        screen_h = self.win.winfo_screenheight()
        x = ov.x + (ov.width - width) // 2
        x = max(0, min(x, max(0, screen_w - width)))
        y = ov.y - height - int(10 * ov.scale)
        if y < 4:
            y = ov.y + ov.height + int(10 * ov.scale)
        y = max(4, min(y, max(4, screen_h - height - 4)))
        return x, y

    def reposition(self) -> None:
        if self._animating_page:
            return
        x, y = self._target_position(self.width, self.height)
        self.win.geometry(f"{self.width}x{self.height}+{x}+{y}")

    def show(self) -> None:
        # Every open starts on the simple page; the gear enters the details.
        self._cancel_page_animation()
        self.page = "simple"
        self._notice = ""
        self._prompt_loaded_scene = None
        self._hide_tip()
        self._draw()
        self.reposition()
        self.win.deiconify()
        self.win.attributes("-topmost", True)
        self._visible = True

    def hide(self) -> None:
        self._cancel_page_animation()
        if self.page == "detail":
            self._commit_prompt()
        self._hide_tip()
        if self._device_popup is not None:
            self._device_popup.close()
        self.win.withdraw()
        self._visible = False

class SubtitleOverlay:
    def __init__(
        self,
        engine: str = "deepseek",
        font_size: int = 16,
        bg_opacity: float = 0.92,
        line_opacity: float = 1.0,
        text_opacity: float = 1.0,
        text_color: str = DEFAULT_TEXT_COLOR,
        languages: list | None = None,
        vad_threshold: float = 0.3,
        min_silence_ms: int = 700,
        max_speech_s: float = 12.0,
        audio_device: str = "",
        audio_devices: list | None = None,
        on_settings_change=None,
        on_refresh_sources=None,
        win_geometry: dict | None = None,
        frame_style: str = "rounded",
        beam_size: int = 1,
        no_speech_threshold: float = 0.6,
        api_key: str = "",
        scene: str = "general",
        scene_prompts: dict | None = None,
        scene_defs: dict | None = None,
        target_language: str = "简体中文",
        local_model: str = "qwen2.5:3b",
        subtitle_update_mode: str = "sentence",
        same_language_mode: str = "direct",
    ) -> None:
        self.engine = engine
        self.font_size = font_size
        self.bg_opacity = bg_opacity
        self.line_opacity = line_opacity
        self.text_opacity = text_opacity
        self.text_color = str(text_color)
        self.target_language = get_target_language(target_language).label
        self.local_model = str(local_model or "")
        self.subtitle_update_mode = (
            subtitle_update_mode if subtitle_update_mode in SUBTITLE_UPDATE_MODES else "sentence"
        )
        self.same_language_mode = (
            same_language_mode if same_language_mode in SAME_LANGUAGE_MODES else "direct"
        )
        self.languages = normalize_source_languages(languages or [])
        self.vad_threshold = float(vad_threshold)
        self.min_silence_ms = int(min_silence_ms)
        self.max_speech_s = float(max_speech_s)
        self.frame_style = frame_style if frame_style in FRAME_STYLES else "rounded"
        self.beam_size = int(beam_size)
        self.no_speech_threshold = float(no_speech_threshold)
        self.api_key = str(api_key or "")
        if not isinstance(scene_defs, dict) or not scene_defs:
            scene_defs = {"general": {"label": "通用", "prompt": ""}}
        self.scene_defs = {
            str(sid): {
                "label": str(spec.get("label", sid)),
                "prompt": str(spec.get("prompt", "")),
            }
            for sid, spec in scene_defs.items()
            if isinstance(spec, dict)
        }
        saved_prompts = scene_prompts if isinstance(scene_prompts, dict) else {}
        self.scene_prompts = {}
        for sid, spec in self.scene_defs.items():
            saved = saved_prompts.get(sid)
            self.scene_prompts[sid] = (
                saved if isinstance(saved, str) else spec.get("prompt", "")
            )
        if scene not in self.scene_prompts:
            scene = next(iter(self.scene_prompts), "general")
        self.scene = scene
        self.audio_device = str(audio_device or "")
        self.audio_devices = list(audio_devices or [])
        self.on_settings_change = on_settings_change
        self.on_refresh_sources = on_refresh_sources
        self._panel: SettingsPanel | None = None
        self._mode = None
        self._start = None
        self._click_through = None
        self._layer_through = False
        self._bg_input_enabled = None
        self._corner_images: dict = {}
        self._ball_sprites: dict = {}
        self._text_item = None
        # Each entry is {"seq": int | None, "text": str, "pending": bool}. A seq
        # ties an entry to one utterance so the raw ASR text can be shown first
        # and then replaced in place by the streaming and final translation.
        self.lines: list[dict] = []
        # A provisional ASR draft lives in its own single slot: it is never part
        # of `lines` (the final history), is drawn in blue with a trailing " …",
        # and is removed atomically when a final line for this seq arrives.
        self.draft: dict | None = None
        self._last_final_seq: int | None = None
        self._finalized_seqs: set[int] = set()
        self._last_draw_sig = None
        self.status = "正在启动…"
        # Collapse-to-ball state (60 fps geometry animation) and input level.
        self._collapsed = False
        self._anim_collapse = 0.0
        self._animating = False
        self._anim_target_collapsed = False
        self._anim_from = None
        self._anim_to = None
        self._anim_started = 0.0
        self._expanded_geom = None
        self._level_target = 0.0
        self._level_value = 0.0
        self._level_velocity = 0.0
        self._level_updated_at = 0.0
        self._anim_after = None
        self._ball_chrome_item = None

        self.root = tk.Tk()
        self.root.title("Live Translator")
        _prepare_transparent(self.root)
        self.scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        self.small_font = (FONT_FAMILY, int(12 * self.scale), FONT_WEIGHT)
        self.pad = int(PADDING * self.scale)
        self.top_bar = int(TOP_BAR * self.scale)
        self.radius = int(CORNER_RADIUS * self.scale)
        self.handle_hit = int(HANDLE_HIT * self.scale)
        self.corner_zone = self.radius + int(12 * self.scale)

        self.width = int(INITIAL_WIDTH * self.scale)
        self.height = int(INITIAL_HEIGHT * self.scale)
        self.min_width = int(MIN_WIDTH * self.scale)
        self.min_height = int(MIN_HEIGHT * self.scale)
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        self.x = (screen_w - self.width) // 2
        self.y = screen_h - self.height - int(BOTTOM_MARGIN * self.scale)
        self._restore_geometry(win_geometry, screen_w, screen_h)

        self.canvas = tk.Canvas(self.root, bg=KEY_COLOR, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self._refresh_font_metrics()

        self.bg_win = tk.Toplevel(self.root)
        _prepare_transparent(self.bg_win)
        self.bg_canvas = tk.Canvas(self.bg_win, bg=KEY_COLOR, highlightthickness=0, bd=0)
        self.bg_canvas.pack(fill="both", expand=True)

        self.text_win = tk.Toplevel(self.root)
        _prepare_transparent(self.text_win)
        self.text_canvas = tk.Canvas(self.text_win, bg=KEY_COLOR, highlightthickness=0, bd=0)
        self.text_canvas.pack(fill="both", expand=True)

        self.canvas.bind("<Button-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_motion)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        # While collapsed the background layer's filled circle is the largest
        # painted part of the ball.  Let it forward clicks to the same handlers
        # so clicking anywhere inside the ball (not only its ring/dot) expands.
        self.bg_canvas.bind("<Button-1>", self._on_press)
        self.bg_canvas.bind("<B1-Motion>", self._on_motion)
        self.bg_canvas.bind("<ButtonRelease-1>", self._on_release)

        self._apply_opacity()
        self._apply_geometry()
        self._draw_all()
        self._raise_layers()
        _set_click_through(self.bg_win, True)
        _set_click_through(self.text_win, True)
        self._layer_through = True
        self.root.after(150, self._tick)

    # ------------------------------------------------------------------ state

    def _refresh_font_metrics(self) -> None:
        self.font = (FONT_FAMILY, int(self.font_size * self.scale), FONT_WEIGHT)

    def _apply_opacity(self) -> None:
        c = max(0.0, min(1.0, getattr(self, "_anim_collapse", 0.0)))
        for win, value in (
            (self.bg_win, self.bg_opacity),
            (self.root, self.line_opacity),
            (self.text_win, self.text_opacity * (1.0 - c)),
        ):
            try:
                win.attributes("-alpha", max(0.0, min(1.0, value)))
            except tk.TclError:
                pass

    def _apply_geometry(self) -> None:
        geometry = f"{self.width}x{self.height}+{self.x}+{self.y}"
        for win in (self.bg_win, self.root, self.text_win):
            try:
                win.geometry(geometry)
            except tk.TclError:
                pass
        if self._panel is not None and self._panel.visible:
            self._panel.reposition()

    def _restore_geometry(self, saved, screen_w: int, screen_h: int) -> None:
        """Apply a remembered window shape (position and size)."""
        if not isinstance(saved, dict):
            return
        try:
            width = int(saved.get("width") or 0)
            height = int(saved.get("height") or 0)
            x = int(saved.get("x") or 0)
            y = int(saved.get("y") or 0)
        except (TypeError, ValueError):
            return
        if width < self.min_width or height < self.min_height:
            return
        if width > screen_w * 2 or height > screen_h * 2:
            return
        self.width, self.height = width, height
        # Multi-monitor coordinates may be negative; only reject absurd values
        # (e.g. after a monitor was unplugged) and fall back to the default spot.
        if (
            x < -screen_w * 2
            or x > screen_w * 2
            or y < -screen_h * 2
            or y > screen_h * 2
        ):
            x = (screen_w - width) // 2
            y = screen_h - height - int(BOTTOM_MARGIN * self.scale)
        self.x, self.y = x, y

    def _raise_layers(self) -> None:
        """Bring the three layers into the right order (rare, not periodic)."""
        try:
            for win in (self.bg_win, self.root, self.text_win):
                win.attributes("-topmost", True)
            self.bg_win.lift()
            self.root.lift()
            self.text_win.lift()
        except tk.TclError:
            pass
        if self._panel is not None and self._panel.visible:
            try:
                self._panel.win.lift()
                self._panel.win.attributes("-topmost", True)
            except tk.TclError:
                pass

    # ------------------------------------------------------------------ drawing

    def _draw_all(self) -> None:
        self._draw_background()
        self._draw_chrome()
        self._draw_text()

    def _frame_radius(self) -> int:
        """Corner radius for the selected frame preset."""
        if self.frame_style == "rounded":
            return self.radius
        if self.frame_style == "pill":
            return max(0, min(self.width, self.height) // 2)
        return 0

    def _effective_radius(self) -> int:
        """Frame radius; during collapse it morphs into a circle (h/2)."""
        w, h = self.width, self.height
        c = max(0.0, min(1.0, getattr(self, "_anim_collapse", 0.0)))
        r = self._frame_radius()
        if c > 0.0:
            r = int(round(r + (min(w, h) // 2 - r) * c))
        return max(0, min(int(r), min(w, h) // 2))

    def _draw_ball_background_sprite(self):
        """Anti-aliased round background for the collapsed ball."""
        from PIL import Image, ImageDraw, ImageTk

        w, h = self.width, self.height
        key = ("bg", w, h, int(round(self.scale * 100)))
        photo = self._ball_sprites.get(key)
        if photo is None:
            ss = SUPERSAMPLE
            img = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            margin = max(1.0, self.scale)
            lw = max(3, int(HANDLE_THICKNESS * self.scale))
            outer = min(w, h) / 2.0 - margin
            fill_r = max(0.5, outer - lw / 2.0)  # fill edge == ring centreline
            rgb = _hex_to_rgb(PANEL_COLOR)
            cx, cy = w / 2.0, h / 2.0
            draw.ellipse(
                [(cx - fill_r) * ss, (cy - fill_r) * ss,
                 (cx + fill_r) * ss - 1, (cy + fill_r) * ss - 1],
                fill=rgb + (255,),
            )
            photo = ImageTk.PhotoImage(img.resize((w, h), Image.BOX))
            self._ball_sprites[key] = photo
        return photo

    def _frame_inset(self) -> int:
        """Inset so the white frame is centred on the background edge.

        The fill ends at this inset and the frame centreline is at the same
        line; ceil(lw/2)+1 also keeps the outer half of the stroke inside the
        window (the old 1px edge clipped it).  At 125% DPI: lw=5, inset=4.
        """
        lw = max(3, int(HANDLE_THICKNESS * self.scale))
        return max(2, int(math.ceil(lw / 2.0)) + 1)

    def _draw_background(self) -> None:
        c = self.bg_canvas
        c.delete("all")
        if self._collapsed and getattr(self, "_anim_collapse", 0.0) >= 0.999:
            # Final ball: anti-aliased circle (Tk arcs are jagged and stroke at
            # the edge would clip).  Kept in the same background layer/opacity.
            c.create_image(0, 0, anchor="nw", image=self._draw_ball_background_sprite(), tags="bg")
            return
        inset = self._frame_inset()
        radius = self._effective_radius()
        anim = max(0.0, min(1.0, getattr(self, "_anim_collapse", 0.0)))
        if anim > 0.001:
            radius = min(radius, max(0, min(self.width, self.height) // 2 - inset))
        if radius > 0:
            _draw_round_rect(
                c, inset, inset, self.width - inset, self.height - inset,
                radius, PANEL_COLOR, None, 0, "bg",
            )
        else:
            c.create_rectangle(
                inset, inset, self.width - inset, self.height - inset,
                fill=PANEL_COLOR, outline="", tags="bg",
            )

    def _corner_image(self, quadrant: str):
        """Anti-aliased white corner arc, rendered once and cached."""
        radius = self._frame_radius()
        cache_key = (quadrant, int(self.scale * 100), radius)
        if cache_key in self._corner_images:
            return self._corner_images[cache_key]
        from PIL import Image, ImageDraw, ImageTk

        s = SUPERSAMPLE
        lw = max(3, int(HANDLE_THICKNESS * self.scale))
        span = radius + lw // 2 + 3
        img = Image.new("RGBA", (span * s, span * s), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        cx = span * s if quadrant in ("nw", "sw") else 0
        cy = span * s if quadrant in ("nw", "ne") else 0
        rr = radius * s
        box = [cx - rr, cy - rr, cx + rr, cy + rr]
        # Pillow measures angles clockwise from 3 o'clock (tkinter is the
        # other way round), so the quadrant ranges differ from the canvas code.
        angles = {
            "nw": (180, 270),
            "ne": (270, 360),
            "se": (0, 90),
            "sw": (90, 180),
        }[quadrant]
        draw.arc(box, start=angles[0], end=angles[1], fill=(255, 255, 255, 255), width=lw * s)
        small = img.resize((span, span), Image.BOX)
        photo = ImageTk.PhotoImage(small)
        self._corner_images[cache_key] = photo
        return photo

    def _ball_dot_radius(self) -> float:
        """Centre-dot radius in physical pixels; 0 means no volume -> no dot."""
        vs = max(0.0, min(1.0, getattr(self, "_level_value", 0.0)))
        if vs <= BALL_VOLUME_DOT_MIN_LEVEL:
            return 0.0
        rmin = BALL_VOLUME_MIN * self.scale
        rmax = BALL_VOLUME_MAX * self.scale
        return rmin + (rmax - rmin) * (vs ** 0.55)

    def _ball_chrome_sprite(self, dot_radius: float):
        """Anti-aliased white ring + optional centre dot for the collapsed ball."""
        from PIL import Image, ImageDraw, ImageTk

        w, h = self.width, self.height
        lw = max(3, int(HANDLE_THICKNESS * self.scale))
        dot_key = int(round(max(0.0, dot_radius) * 2))
        key = ("ring", w, h, lw, dot_key)
        photo = self._ball_sprites.get(key)
        if photo is None:
            ss = SUPERSAMPLE
            img = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            cx, cy = w / 2.0, h / 2.0
            # Leave a clear margin so the outer half of the stroke is never
            # clipped at the top/bottom/left/right window edges.
            margin = max(1.0, self.scale)
            outer = min(w, h) / 2.0 - margin
            draw.ellipse(
                [(cx - outer) * ss, (cy - outer) * ss,
                 (cx + outer) * ss - 1, (cy + outer) * ss - 1],
                outline=(255, 255, 255, 255), width=lw * ss,
            )
            if dot_key > 0:
                r = dot_key / 2.0
                draw.ellipse(
                    [(cx - r) * ss, (cy - r) * ss,
                     (cx + r) * ss - 1, (cy + r) * ss - 1],
                    fill=(255, 255, 255, 255),
                )
            photo = ImageTk.PhotoImage(img.resize((w, h), Image.BOX))
            self._ball_sprites[key] = photo
        return photo

    def _draw_chrome(self) -> None:
        c = self.canvas
        w, h = self.width, self.height
        inset = self._frame_inset()
        anim = max(0.0, min(1.0, getattr(self, "_anim_collapse", 0.0)))
        if anim >= 0.999 and self._collapsed:
            # Steady ball: only swap the cached image on the existing canvas
            # item; deleting/recreating the whole chrome every 60fps frame is
            # expensive and causes visible flicker.
            image = self._ball_chrome_sprite(self._ball_dot_radius())
            item = getattr(self, "_ball_chrome_item", None)
            if item is not None:
                try:
                    c.itemconfigure(item, image=image)
                    return
                except tk.TclError:
                    self._ball_chrome_item = None
            c.delete("chrome")
            self._ball_chrome_item = c.create_image(0, 0, anchor="nw", image=image, tags="chrome")
            return
        self._ball_chrome_item = None
        c.delete("chrome")
        if anim > 0.001:
            # Collapse transition / collapsed ball: a white ring with the same
            # thickness as the normal white frame handles, on the normal
            # transparent background.  A centre ball follows the input level.
            lw = max(3, int(HANDLE_THICKNESS * self.scale))
            ring_inset = self._frame_inset()
            ring_radius = min(
                self._effective_radius(),
                max(0, min(w, h) // 2 - ring_inset),
            )
            _draw_round_rect(
                c, ring_inset, ring_inset, w - ring_inset, h - ring_inset,
                ring_radius, None, "#ffffff", lw, "chrome",
            )
            if anim > 0.30:
                vr = self._ball_dot_radius() * min(1.0, (anim - 0.30) / 0.70)
                if vr > 1.0:
                    cx, cy = w / 2.0, h / 2.0
                    c.create_oval(
                        cx - vr, cy - vr, cx + vr, cy + vr,
                        fill="#ffffff", outline="", tags="chrome",
                    )
            return
        if self.frame_style == "sharp":
            # Square frame: short right-angle corner marks instead of arcs.
            arm = int(20 * self.scale)
            lw = max(3, int(HANDLE_THICKNESS * self.scale))
            for cx, sx in ((inset, 1), (w - inset, -1)):
                for cy, sy in ((inset, 1), (h - inset, -1)):
                    c.create_line(
                        cx, cy, cx + sx * arm, cy,
                        fill="#ffffff", width=lw, tags="chrome",
                    )
                    c.create_line(
                        cx, cy, cx, cy + sy * arm,
                        fill="#ffffff", width=lw, tags="chrome",
                    )
        elif self.frame_style != "borderless":
            # Only the four corners are outlined (white, anti-aliased); the rest
            # of the frame relies on the background layer.
            r = self._frame_radius()
            span = r + max(3, int(HANDLE_THICKNESS * self.scale)) // 2 + 3
            centres = {
                "nw": (inset + r, inset + r),
                "ne": (w - inset - r, inset + r),
                "se": (w - inset - r, h - inset - r),
                "sw": (inset + r, h - inset - r),
            }
            offsets = {
                "nw": (-span, -span),
                "ne": (0, -span),
                "se": (0, 0),
                "sw": (-span, 0),
            }
            for quadrant, (cx, cy) in centres.items():
                dx, dy = offsets[quadrant]
                c.create_image(cx + dx, cy + dy, anchor="nw",
                               image=self._corner_image(quadrant), tags="chrome")

        # Top move bar (horizontal line, no jaggies). Kept in every style so
        # the settings panel stays reachable; "borderless" hides the corners.
        bar_half = int(MOVE_BAR_HALF * self.scale)
        y = int(11 * self.scale)
        c.create_line(
            w // 2 - bar_half, y, w // 2 + bar_half, y,
            fill="#ffffff",
            width=max(4, int(MOVE_BAR_THICKNESS * self.scale)),
            capstyle=tk.ROUND, tags="chrome",
        )

    def _draw_text(self) -> None:
        if getattr(self, "_anim_collapse", 0.0) > 0.001 or self._collapsed:
            return
        c = self.text_canvas
        # poll_ui drains many events per tick; skip rebuilding the canvas when
        # the visible state did not change (e.g. a duplicate streaming chunk).
        line_sig = tuple((e.get("seq"), e.get("text"), bool(e.get("pending")), e.get("chunk")) for e in self.lines)
        sig = (
            self.font_size, self.width, self.height, self.text_color, self.status,
            self._frame_radius(), line_sig,
            None if self.draft is None else (self.draft.get("seq"), self.draft.get("text")),
        )
        if sig == getattr(self, "_last_draw_sig", None):
            return
        self._last_draw_sig = sig
        c.delete("all")
        self._text_item = None
        is_status = not self.lines and self.draft is None
        # A pending entry is still the raw transcript or a partially streamed
        # translation; the ellipsis marks it as not yet final.
        text = self.status if is_status else ""
        rgb = _hex_to_rgb(self.text_color)
        if is_status:
            fill = "#%02x%02x%02x" % tuple(max(30, int(v * 0.75)) for v in rgb)
        else:
            fill = self.text_color
        size = int(12 * self.scale) if is_status else int(self.font_size * self.scale)
        min_size = max(int(MIN_FONT_SIZE * self.scale), 1)
        corner_zone = self._frame_radius() + int(12 * self.scale)
        width = max(60, self.width - corner_zone * 2)
        draft_item = None
        draft_top = None
        if self.draft is not None:
            # Draft is a single blue line at the bottom, separate from finals.
            draft_font = tkfont.Font(font=(FONT_FAMILY, size, FONT_WEIGHT))
            dtext = fit_draft_text(self.draft.get("text", ""), width, draft_font.measure)
            if dtext:
                draft_item = c.create_text(
                    self.width // 2, self.height - self.pad, text=dtext,
                    fill=DRAFT_COLOR, font=(FONT_FAMILY, size, FONT_WEIGHT),
                    anchor="s", justify="center",
                )
                dbbox = c.bbox(draft_item)
                draft_top = dbbox[1] if dbbox is not None else self.height - self.pad
        if is_status and text:
            while True:
                item = c.create_text(
                    self.width // 2, self.height - self.pad, text=text, fill=fill,
                    font=(FONT_FAMILY, size, FONT_WEIGHT),
                    width=width, anchor="s", justify="center",
                )
                bbox = c.bbox(item)
                if bbox is None or bbox[1] >= self.top_bar:
                    break
                if size > min_size:
                    c.delete(item)
                    size = max(min_size, int(size * 0.85))
                    continue
                break
            self._text_item = item
        elif self.lines:
            # Pick the newest suffix of the history by its measured height.
            # Counting entries is wrong: entries from one VAD chunk form one
            # space-joined paragraph that can wrap over several display rows,
            # and Tk font sizes are points (so a fixed line_height guess also
            # undercounts rows at 125% DPI).  Guessing rows left a large blank
            # above the text after a corner-drag resize.
            # Dragging only changes the height, so keep the measured candidate
            # heights across redraws: a resize then needs no extra Tk layout.
            fit_cache = getattr(self, "_fit_cache", None)
            cache_key = (line_sig, width, self.font_size)
            if not isinstance(fit_cache, dict) or fit_cache.get("key") != cache_key:
                fit_cache = {"key": cache_key, "heights": {}}
                self._fit_cache = fit_cache
            heights = fit_cache["heights"]

            def fit_start(bottom_y: int):
                def fits(start: int) -> bool:
                    key = (size, start)
                    height = heights.get(key)
                    if height is None:
                        trial = c.create_text(
                            self.width // 2, bottom_y,
                            text=_compose_subtitle_text(self.lines[start:]), fill=fill,
                            font=(FONT_FAMILY, size, FONT_WEIGHT),
                            width=width, anchor="s", justify="center",
                        )
                        tb = c.bbox(trial)
                        c.delete(trial)
                        height = 0 if tb is None else tb[3] - tb[1]
                        heights[key] = height
                    return height <= bottom_y - self.top_bar

                if not fits(len(self.lines) - 1):
                    return None
                lo, hi = 0, len(self.lines) - 1
                while lo < hi:
                    mid = (lo + hi) // 2
                    if fits(mid):
                        hi = mid
                    else:
                        lo = mid + 1
                return lo

            while True:
                bottom_y = (draft_top - 4) if draft_top is not None else self.height - self.pad
                start = fit_start(bottom_y)
                if start is not None:
                    item = c.create_text(
                        self.width // 2, bottom_y,
                        text=_compose_subtitle_text(self.lines[start:]), fill=fill,
                        font=(FONT_FAMILY, size, FONT_WEIGHT),
                        width=width, anchor="s", justify="center",
                    )
                    break
                if draft_item is not None:
                    # Extremely short window: finals win, the draft is hidden.
                    c.delete(draft_item)
                    draft_item = None
                    draft_top = None
                    continue
                if size > min_size:
                    size = max(min_size, int(size * 0.85))
                    continue
                # Even the newest entry alone is taller than the box at the
                # minimum font size: keep it (clipped) instead of looping.
                item = c.create_text(
                    self.width // 2, bottom_y,
                    text=_compose_subtitle_text(self.lines[-1:]), fill=fill,
                    font=(FONT_FAMILY, size, FONT_WEIGHT),
                    width=width, anchor="s", justify="center",
                )
                break
            self._text_item = item
        elif draft_item is not None:
            self._text_item = draft_item
    # ------------------------------------------------------------------ settings

    def toggle_settings(self) -> None:
        if self._panel is None:
            self._panel = SettingsPanel(self)
        if self._panel.visible:
            self._panel.hide()
        else:
            self._panel.show()
            self._raise_layers()

    def run_settings_action(self, action: str) -> None:
        if action == "font_dec":
            self.set_font_size(self.font_size - 1)
        elif action == "font_inc":
            self.set_font_size(self.font_size + 1)
        elif action == "bg_dec":
            self.set_bg_opacity(self.bg_opacity - OPACITY_STEP)
        elif action == "bg_inc":
            self.set_bg_opacity(self.bg_opacity + OPACITY_STEP)
        elif action == "line_dec":
            self.set_line_opacity(self.line_opacity - OPACITY_STEP)
        elif action == "line_inc":
            self.set_line_opacity(self.line_opacity + OPACITY_STEP)
        elif action == "text_dec":
            self.set_text_opacity(self.text_opacity - OPACITY_STEP)
        elif action == "text_inc":
            self.set_text_opacity(self.text_opacity + OPACITY_STEP)
        elif action == "engine_deepseek":
            self.set_engine("deepseek")
        elif action == "engine_qwen":
            self.set_engine("qwen")
        elif action.startswith("lang_"):
            self.toggle_language(action[5:])
        elif action in ("audio_source", "audio_toggle"):
            if self._panel is not None:
                self._panel.show_device_menu()
        elif action == "vad_dec":
            self.set_vad_threshold(self.vad_threshold - VAD_STEP)
        elif action == "vad_inc":
            self.set_vad_threshold(self.vad_threshold + VAD_STEP)
        elif action == "silence_dec":
            self.set_min_silence(self.min_silence_ms - SILENCE_STEP)
        elif action == "silence_inc":
            self.set_min_silence(self.min_silence_ms + SILENCE_STEP)
        elif action == "maxspeech_dec":
            self.set_max_speech(self.max_speech_s - MAXSPEECH_STEP)
        elif action == "maxspeech_inc":
            self.set_max_speech(self.max_speech_s + MAXSPEECH_STEP)
        elif action == "beam_dec":
            self.set_beam_size(self.beam_size - BEAM_STEP)
        elif action == "beam_inc":
            self.set_beam_size(self.beam_size + BEAM_STEP)
        elif action == "nospeech_dec":
            self.set_no_speech_threshold(self.no_speech_threshold - NOSPEECH_STEP)
        elif action == "nospeech_inc":
            self.set_no_speech_threshold(self.no_speech_threshold + NOSPEECH_STEP)
        elif action.startswith("shape_"):
            self.set_frame_style(action[6:])
        elif action.startswith("scene_"):
            self.set_scene(action[6:])
        elif action.startswith("target_"):
            self.set_target_language(action[7:])
        elif action.startswith("update_"):
            self.set_subtitle_update_mode(action[7:])
        elif action.startswith("same_lang_"):
            self.set_same_language_mode(action[10:])

    def _after_setting_change(self, key: str, value) -> None:
        if self._panel is not None and self._panel.visible:
            self._panel._draw()
        if self.on_settings_change:
            self.on_settings_change(key, value)

    def set_font_size(self, size: int) -> None:
        size = max(MIN_FONT_SIZE, min(MAX_FONT_SIZE, int(size)))
        if size == self.font_size:
            return
        self.font_size = size
        self._refresh_font_metrics()
        self._draw_text()
        self._after_setting_change("font_size", size)

    def _clamp_opacity(self, value: float) -> float:
        return max(OPACITY_MIN, min(OPACITY_MAX, round(float(value), 2)))

    def set_bg_opacity(self, value: float) -> None:
        value = self._clamp_opacity(value)
        if abs(value - self.bg_opacity) < 0.001:
            return
        self.bg_opacity = value
        self._apply_opacity()
        self._after_setting_change("bg_opacity", value)

    def set_line_opacity(self, value: float) -> None:
        value = self._clamp_opacity(value)
        if abs(value - self.line_opacity) < 0.001:
            return
        self.line_opacity = value
        self._apply_opacity()
        self._after_setting_change("line_opacity", value)

    def set_text_opacity(self, value: float) -> None:
        value = self._clamp_opacity(value)
        if abs(value - self.text_opacity) < 0.001:
            return
        self.text_opacity = value
        self._apply_opacity()
        self._after_setting_change("text_opacity", value)

    def set_text_color(self, value: str) -> None:
        value = str(value).strip().lower()
        if not value.startswith("#") or len(value) != 7:
            return
        if value == self.text_color:
            return
        self.text_color = value
        self._draw_text()
        self._after_setting_change("text_color", value)

    def set_engine(self, engine: str) -> None:
        if engine not in ("deepseek", "qwen") or engine == self.engine:
            return
        self.engine = engine
        self._after_setting_change("engine", engine)

    def toggle_language(self, code: str) -> None:
        """Toggle one language in the recognition set; empty set = auto."""
        code = str(code)
        if code == "auto":
            if not self.languages:
                return
            self.languages = []
        else:
            if code not in SUPPORTED_SOURCE_LANGUAGES:
                return
            current = list(self.languages)
            if code in current:
                current.remove(code)
            else:
                current.append(code)
            self.languages = normalize_source_languages(current)
        self._after_setting_change("languages", list(self.languages))
        if self._panel is not None and self._panel.visible:
            self._panel._draw()

    def set_vad_threshold(self, value: float) -> None:
        value = round(max(VAD_MIN, min(VAD_MAX, float(value))), 2)
        if abs(value - self.vad_threshold) < 0.001:
            return
        self.vad_threshold = value
        self._after_setting_change("vad_threshold", value)

    def set_min_silence(self, value: int) -> None:
        value = max(SILENCE_MIN, min(SILENCE_MAX, int(value)))
        if value == self.min_silence_ms:
            return
        self.min_silence_ms = value
        self._after_setting_change("min_silence_ms", value)

    def set_max_speech(self, value: float) -> None:
        value = round(max(MAXSPEECH_MIN, min(MAXSPEECH_MAX, float(value))), 1)
        if abs(value - self.max_speech_s) < 0.001:
            return
        self.max_speech_s = value
        self._after_setting_change("max_speech_s", value)

    def set_subtitle_update_mode(self, mode: str) -> None:
        """Switch between whole-sentence updates and 0.8s provisional drafts."""
        mode = str(mode)
        if mode not in SUBTITLE_UPDATE_MODES or mode == self.subtitle_update_mode:
            return
        self.subtitle_update_mode = mode
        if mode == "sentence" and self.draft is not None:
            self.draft = None
            self._draw_text()
        self._after_setting_change("subtitle_update_mode", mode)

    def set_same_language_mode(self, mode: str) -> None:
        """Choose direct passthrough or model proofreading for same-language text."""
        mode = str(mode)
        if mode not in SAME_LANGUAGE_MODES or mode == self.same_language_mode:
            return
        self.same_language_mode = mode
        self._after_setting_change("same_language_mode", mode)

    def set_beam_size(self, value) -> None:
        value = max(BEAM_MIN, min(BEAM_MAX, int(round(float(value)))))
        if value == self.beam_size:
            return
        self.beam_size = value
        self._after_setting_change("beam_size", value)

    def set_no_speech_threshold(self, value) -> None:
        value = round(max(NOSPEECH_MIN, min(NOSPEECH_MAX, float(value))), 2)
        if abs(value - self.no_speech_threshold) < 0.001:
            return
        self.no_speech_threshold = value
        self._after_setting_change("no_speech_threshold", value)

    def set_frame_style(self, style: str) -> None:
        style = str(style)
        if style not in FRAME_STYLES or style == self.frame_style:
            return
        self.frame_style = style
        self._draw_all()
        self._after_setting_change("frame_style", style)

    def uses_model_prompt_template(self) -> bool:
        """Local translation-specialised models use their own prompt recipe."""
        return self.engine == "qwen" and uses_native_translation_template(self.local_model)

    def set_scene(self, scene: str) -> None:
        scene = str(scene)
        if self.uses_model_prompt_template():
            return
        if scene not in self.scene_prompts or scene == self.scene:
            return
        self.scene = scene
        self._after_setting_change("scene", scene)

    def set_target_language(self, code_or_label: str) -> None:
        profile = get_target_language(code_or_label)
        if profile.code not in TARGET_LANGUAGE_PROFILES:
            return
        if profile.code == get_target_language(self.target_language).code:
            return
        self.target_language = profile.label
        self._after_setting_change("target_language", profile.label)

    def set_scene_prompt(self, text: str) -> bool:
        if self.uses_model_prompt_template():
            return False
        text = str(text or "")
        if text == self.scene_prompts.get(self.scene, ""):
            return False
        self.scene_prompts[self.scene] = text
        self._after_setting_change("scene_prompts", dict(self.scene_prompts))
        return True

    def reset_scene_prompt(self) -> None:
        default = self.scene_defs.get(self.scene, {}).get("prompt", "")
        self.set_scene_prompt(default)

    def set_api_key(self, api_key: str) -> None:
        api_key = str(api_key or "").strip()
        if api_key == self.api_key:
            return
        self.api_key = api_key
        self._after_setting_change("api_key", api_key)

    def audio_device_label(self) -> str:
        name = _source_label(self.audio_device)
        if len(name) > 26:
            name = name[:25] + "…"
        return name

    def set_audio_devices(self, devices: list, current: str) -> None:
        self.audio_devices = list(devices or [])
        self.audio_device = str(current or "")
        if self._panel is not None and self._panel.visible:
            self._panel._draw()

    def set_audio_device(self, name: str) -> None:
        name = str(name or "")
        if name == self.audio_device:
            return
        self.audio_device = name
        self._after_setting_change("audio_device", name)

    def set_level(self, rms: float) -> None:
        """Feed input RMS (zero when VAD hears no speech) for the volume dot.

        Volume-ball work is skipped entirely while the expanded translation
        box is showing; after collapsing there is an expected short delay
        until the next level event arrives.
        """
        if not (self._collapsed or self._animating):
            return
        try:
            value = float(rms)
        except (TypeError, ValueError):
            return
        # dB scale: -38 dB floor .. -22 dB full scale.  Loud syllables reach
        # the top; normal speech 0.04-0.08 stays around 27-32px instead of
        # constantly pinning at the edge.
        db = 20.0 * math.log10(max(value, 1e-6))
        self._level_target = max(
            0.0,
            min(1.0, (db - BALL_LEVEL_DB_FLOOR) / (BALL_LEVEL_DB_CEIL - BALL_LEVEL_DB_FLOOR)),
        )
        self._level_updated_at = time.monotonic()

    def _begin_geom_anim(self, target, target_collapsed: bool) -> None:
        self._anim_from = (float(self.x), float(self.y), float(self.width), float(self.height))
        self._anim_to = tuple(float(v) for v in target)
        self._anim_started = time.monotonic()
        self._anim_target_collapsed = bool(target_collapsed)
        self._animating = True
        self._mode = None
        self._start = None

    def _start_collapse(self) -> None:
        if self._animating or self._collapsed:
            return
        if self._panel is not None and self._panel.visible:
            self._panel.hide()
        self._expanded_geom = (self.x, self.y, self.width, self.height)
        d = max(36, int(BALL_DIAMETER * self.scale))
        cx = self.x + self.width // 2
        cy = self.y + self.height // 2
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        bx = max(0, min(cx - d // 2, max(0, sw - d)))
        by = max(0, min(cy - d // 2, max(0, sh - d)))
        self._collapsed = True
        # Reset the volume state: the first fresh level event arrives with the
        # next 100 ms audio block (a short accepted delay after collapsing).
        self._level_target = 0.0
        self._level_value = 0.0
        self._level_velocity = 0.0
        self._level_updated_at = 0.0
        self._begin_geom_anim((bx, by, d, d), True)
        self._ensure_anim_loop()
        self._apply_opacity()

    def _start_expand(self) -> None:
        if self._animating or not self._collapsed:
            return
        target = self._expanded_geom or (self.x, self.y, self.width, self.height)
        self._collapsed = False
        self._set_bg_input(False)
        self._begin_geom_anim(target, False)
        self._apply_opacity()

    def _ensure_anim_loop(self) -> None:
        """Start the 60fps loop only while collapsing / collapsed."""
        if not (self._animating or self._collapsed):
            return
        if getattr(self, "_anim_after", None) is None:
            try:
                self._anim_after = self.root.after(ANIM_FRAME_MS, self._anim_tick)
            except tk.TclError:
                self._anim_after = None

    def _advance_level(self, dt: float | None = None) -> float:
        """One 60fps spring step: fast response with continuous glide."""
        target = self._level_target
        cur = self._level_value
        vel = float(getattr(self, "_level_velocity", 0.0))
        step = BALL_LEVEL_DT if dt is None else max(1e-4, float(dt))
        omega = BALL_LEVEL_OMEGA
        accel = omega * omega * (target - cur) - 2.0 * BALL_LEVEL_ZETA * omega * vel
        vel += accel * step
        nxt = cur + vel * step
        if nxt < 0.0:
            nxt, vel = 0.0, max(0.0, vel)
        elif nxt > 1.0:
            nxt, vel = 1.0, min(0.0, vel)
        if abs(target - nxt) < 0.0008 and abs(vel) < 0.01:
            nxt, vel = target, 0.0
        self._level_velocity = vel
        return nxt

    def _anim_tick(self) -> None:
        self._anim_after = None
        try:
            # If audio stops arriving (paused capture / disconnected extension),
            # let the centre dot fall back to hidden.
            if self._level_target > 0.0 and time.monotonic() - self._level_updated_at > 0.45:
                self._level_target = 0.0
            if self._animating:
                now = time.monotonic()
                p = min(1.0, (now - self._anim_started) / COLLAPSE_ANIM_S)
                e = 1.0 - (1.0 - p) ** 3
                fx, fy, fw, fh = self._anim_from
                tx, ty, tw, th = self._anim_to
                self.x = int(round(fx + (tx - fx) * e))
                self.y = int(round(fy + (ty - fy) * e))
                self.width = int(round(fw + (tw - fw) * e))
                self.height = int(round(fh + (th - fh) * e))
                self._anim_collapse = e if self._anim_target_collapsed else 1.0 - e
                self._apply_geometry()
                self._apply_opacity()
                self._draw_all()
                if p >= 1.0:
                    self._animating = False
                    self._anim_collapse = 1.0 if self._anim_target_collapsed else 0.0
                    self.x, self.y, self.width, self.height = [int(v) for v in self._anim_to]
                    self._apply_geometry()
                    self._apply_opacity()
                    self._last_draw_sig = None
                    self._draw_all()
                    self._raise_layers()
                    self._sync_click_through()
            elif self._collapsed:
                # Volume-ball dynamics run ONLY in the collapsed state.
                cur = self._level_value
                new = self._advance_level()
                self._level_value = new
                if abs(new - cur) > 0.0004:
                    self._draw_chrome()
        except tk.TclError:
            pass
        finally:
            if self._animating or self._collapsed:
                self._ensure_anim_loop()

    # ------------------------------------------------------------------ events    # ------------------------------------------------------------------ events

    def _hit_corner(self, x: int, y: int):
        m = self.handle_hit
        w, h = self.width, self.height
        if x < m and y < m:
            return "nw"
        if x > w - m and y < m:
            return "ne"
        if x > w - m and y > h - m:
            return "se"
        if x < m and y > h - m:
            return "sw"
        return None

    def _in_top_bar(self, y: int) -> bool:
        return y <= self.top_bar

    def _on_press(self, event) -> None:
        if self._animating:
            return
        if self._collapsed:
            self._mode = ("ball", None)
            self._start = (event.x_root, event.y_root, self.x, self.y, self.width, self.height)
            return
        corner = self._hit_corner(event.x, event.y)
        if corner:
            self._mode = ("resize", corner)
        elif self._in_top_bar(event.y):
            self._mode = ("move", None)
        else:
            self._mode = None
            return
        self._start = (
            event.x_root, event.y_root,
            self.x, self.y, self.width, self.height,
        )

    def _on_motion(self, event) -> None:
        if not self._mode or not self._start:
            return
        kind, corner = self._mode
        sx, sy, ox, oy, ow, oh = self._start
        dx, dy = event.x_root - sx, event.y_root - sy
        if abs(dx) < 3 and abs(dy) < 3:
            return
        if kind == "ball":
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            x = max(0, min(ox + dx, max(0, sw - ow)))
            y = max(0, min(oy + dy, max(0, sh - oh)))
            self.x, self.y = int(x), int(y)
            self._apply_geometry()
            return
        if kind == "move":
            x, y, w, h = ox + dx, oy + dy, ow, oh
        else:
            x1, y1, x2, y2 = ox, oy, ox + ow, oy + oh
            if "w" in corner:
                x1 += dx
            if "e" in corner:
                x2 += dx
            if "n" in corner:
                y1 += dy
            if "s" in corner:
                y2 += dy
            if x2 - x1 < self.min_width:
                if "w" in corner:
                    x1 = x2 - self.min_width
                else:
                    x2 = x1 + self.min_width
            if y2 - y1 < self.min_height:
                if "n" in corner:
                    y1 = y2 - self.min_height
                else:
                    y2 = y1 + self.min_height
            x, y, w, h = x1, y1, x2 - x1, y2 - y1
        self.x, self.y, self.width, self.height = x, y, w, h
        self._apply_geometry()
        self._draw_all()

    def _on_release(self, event) -> None:
        mode = self._mode
        start = self._start
        self._mode = None
        self._start = None
        if mode is None or start is None:
            return
        kind, detail = mode
        moved = abs(event.x_root - start[0]) >= 3 or abs(event.y_root - start[1]) >= 3
        if kind == "ball":
            if moved:
                self._finish_ball_drag()
            else:
                self._start_expand()
            return
        if moved:
            self._raise_layers()
            self._save_geometry()
            return
        if kind == "move" and self._in_top_bar(event.y):
            self.toggle_settings()
        elif kind == "resize" and detail == "nw":
            # single click on the top-left white line collapses to the ball
            self._start_collapse()
        elif kind == "resize" and detail == "ne":
            # single click on the top-right corner line quits the whole app
            self.root.destroy()

    def _expanded_geometry_for_ball(self):
        """Expanded geometry centred on the (possibly dragged) ball."""
        base = self._expanded_geom or (self.x, self.y, self.width, self.height)
        ew = max(self.min_width, int(base[2]))
        eh = max(self.min_height, int(base[3]))
        cx = self.x + self.width // 2
        cy = self.y + self.height // 2
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        ex = max(0, min(cx - ew // 2, max(0, sw - ew)))
        ey = max(0, min(cy - eh // 2, max(0, sh - eh)))
        return (ex, ey, ew, eh)

    def _finish_ball_drag(self) -> None:
        geom = self._expanded_geometry_for_ball()
        self._expanded_geom = geom
        self._raise_layers()
        if self.on_settings_change is None:
            return
        try:
            self.on_settings_change(
                "win_geometry",
                {"x": int(geom[0]), "y": int(geom[1]),
                 "width": int(geom[2]), "height": int(geom[3])},
            )
        except Exception:
            pass

    def _save_geometry(self) -> None:
        """Remember the window shape after a drag or resize."""
        if self._collapsed or self._animating:
            return
        if self.on_settings_change is None:
            return
        try:
            self.on_settings_change(
                "win_geometry",
                {
                    "x": int(self.x),
                    "y": int(self.y),
                    "width": int(self.width),
                    "height": int(self.height),
                },
            )
        except Exception:
            pass

    # ------------------------------------------------------------------ plumbing

    def _tick(self) -> None:
        # Only the click-through state needs polling; no window raising here.
        self._sync_click_through()
        if self.draft is not None and time.monotonic() - float(self.draft.get("at") or 0.0) >= DRAFT_HOLD_S:
            # No newer draft/final arrived: drop a stale provisional line.
            self.draft = None
            self._draw_text()
        self.root.after(200, self._tick)

    def _set_bg_input(self, enabled: bool) -> None:
        """Toggle the bg layer's clickability (only wanted while collapsed)."""
        if self._bg_input_enabled == enabled:
            return
        self._bg_input_enabled = enabled
        _set_click_through(self.bg_win, not enabled)

    def _sync_click_through(self) -> None:
        # The ball's dark interior is painted by the background layer; make that
        # layer clickable only in the settled collapsed state, when the whole
        # small circle acts as an expand button.
        self._set_bg_input(bool(self._collapsed and not self._animating))
        if not self._layer_through:
            _set_click_through(self.bg_win, True)
            _set_click_through(self.text_win, True)
            self._layer_through = True
        try:
            px = self.root.winfo_pointerx()
            py = self.root.winfo_pointery()
        except tk.TclError:
            return
        hot = self._mode is not None
        if not hot and not self._animating:
            inside = self.x <= px < self.x + self.width and self.y <= py < self.y + self.height
            if inside:
                if self._collapsed:
                    hot = True  # the whole small ball is clickable to expand
                else:
                    lx, ly = px - self.x, py - self.y
                    hot = self._in_top_bar(ly) or self._hit_corner(lx, ly) is not None
        self._apply_click_through(not hot)

    def _apply_click_through(self, through: bool) -> None:
        if self._click_through == through:
            return
        self._click_through = through
        _set_click_through(self.root, through)

    # ------------------------------------------------------------------ public

    def set_status(self, text: str) -> None:
        self.status = text
        self._draw_text()

    def set_draft(self, text: str, seq: int | None = None) -> None:
        """Show one provisional ASR line without adding it to final history.

        The draft is monotonic for the same seq: a shorter replacement and a
        duplicate text are ignored. It lives in its own slot and is cleared by
        a final push, a drop or by the 3-second hold timeout in `_tick`.
        """
        text = " ".join(str(text or "").split())
        if not text:
            if self.draft is not None:
                self.draft = None
                self._draw_text()
            return
        if seq is not None and self._last_final_seq is not None and seq <= self._last_final_seq:
            return
        now = time.monotonic()
        current = self.draft
        if current is not None:
            old_seq = current.get("seq")
            if old_seq == seq:
                old_text = current.get("text", "")
                if text == old_text:
                    current["at"] = now  # still alive: refresh hold, no redraw
                    return
                if len(text) < len(old_text):
                    return
            elif seq is not None and old_seq is not None and seq < old_seq:
                return
        self.draft = {"seq": seq, "text": text, "at": now}
        self._draw_text()

    def push_line(self, text: str, seq: int | None = None, pending: bool = False, chunk: int | None = None) -> None:
        """Append a line, or update the one already carrying this seq.

        Passing a seq turns the call into an upsert: the first push shows the
        raw ASR text, later pushes replace it with the streamed then final
        translation. Without a seq the call stays a plain append.
        """
        if not isinstance(text, str) or not text:
            return
        if seq is not None and pending and seq in self._finalized_seqs:
            return  # a late streaming partial must never overwrite a final line
        if seq is not None and self.draft is not None:
            dseq = self.draft.get("seq")
            if dseq is None or seq >= dseq:
                self.draft = None  # finalize atomically: clear draft, then upsert
        if seq is not None:
            # Any final line (raw final pending=True or its translation) locks
            # out a later draft for this or an older seq.
            self._last_final_seq = seq if self._last_final_seq is None else max(self._last_final_seq, seq)
        if seq is not None and not pending:
            self._finalized_seqs.add(seq)
        if seq is not None:
            for entry in reversed(self.lines):
                if entry.get("seq") == seq:
                    entry["text"] = text
                    entry["pending"] = pending
                    if chunk is not None:
                        entry["chunk"] = chunk
                    self._draw_text()
                    return
        self.lines.append({
            "seq": seq, "text": text, "pending": pending,
            "chunk": chunk if chunk is not None else seq,
        })
        if len(self.lines) > 60:
            self.lines = self.lines[-60:]
        self._draw_text()

    def drop_line(self, seq: int) -> None:
        """Remove the line for an utterance whose translation was rejected."""
        if seq is None:
            return
        if self.draft is not None and self.draft.get("seq") == seq:
            self.draft = None
        keep = [entry for entry in self.lines if entry.get("seq") != seq]
        if len(keep) != len(self.lines):
            self.lines = keep
            self._draw_text()

    def clear(self) -> None:
        self.lines = []
        self.draft = None
        self._last_final_seq = None
        self._finalized_seqs.clear()
        self._draw_text()

    def run(self) -> None:
        self.root.mainloop()
