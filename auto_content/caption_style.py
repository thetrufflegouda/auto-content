import math
import re
import unicodedata
from dataclasses import dataclass


CAPTION_STYLE_NUMBERS = {
    "textSize": 100,
    "textTracking": 0,
    "textStretchX": 100,
    "textStretchY": 100,
    "textOutline": 4,
    "textShadow": 2,
    "textShadowAngle": 45,
    "textShadowSoftness": 4,
    "textGlow": 0,
    "textMotionDuration": 0.22,
}
_POSITIVE_STYLES = {"textSize", "textStretchX", "textStretchY", "textMotionDuration", "lineSpacing"}
_SIGNED_STYLES = {"textTracking", "textShadowAngle"}
CAPTION_STYLE_COLORS = {
    "textOutlineColor": "#000000", "textShadowColor": "#000000", "textGlowColor": "#f5f7fa",
}
CAPTION_MOTIONS = {"none", "fade", "pop", "slide", "blur"}
CAPTION_TEXT_CHOICES = {
    "letterCase": {"original", "lowercase", "uppercase"},
    "layout": {"justify", "center", "left", "right"},
}
CAPTION_TEXTURES = {"textBlur": "Text blur", "textGrain": "Text grain"}
WORD_STYLE_FIELDS = {
    "font", "accent", "textMotion", "lineSpacing",
    *CAPTION_TEXT_CHOICES, *CAPTION_TEXTURES, *CAPTION_STYLE_NUMBERS, *CAPTION_STYLE_COLORS,
}


def font_family(value):
    if not isinstance(value, str):
        raise ValueError("Choose a local typeface by family name.")
    value = value.strip()
    if not value or len(value) > 100 or "," in value or any(
        unicodedata.category(char) in {"Cc", "Cs", "Zl", "Zp"} for char in value
    ):
        raise ValueError("Use a font family name without commas or line breaks.")
    return value


def caption_number(value, key):
    try:
        finite = type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        raise ValueError(f"{key} must be a finite number.")
    if key in _POSITIVE_STYLES and value <= 0:
        raise ValueError(f"{key} must be greater than zero.")
    if key not in _SIGNED_STYLES and value < 0:
        raise ValueError(f"{key} must be zero or greater.")
    return float(value)


def caption_style_patch(patch):
    values = {}
    for key in CAPTION_STYLE_NUMBERS:
        if key in patch:
            values[key] = caption_number(patch[key], key)
    for key in CAPTION_STYLE_COLORS:
        if key not in patch:
            continue
        value = patch[key]
        if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
            raise ValueError(f"Use a six-digit hex color for {key}.")
        values[key] = value
    if "textMotion" in patch:
        value = patch["textMotion"]
        if not isinstance(value, str) or value not in CAPTION_MOTIONS:
            raise ValueError("Choose a supported entrance motion.")
        values["textMotion"] = value
    return values


def caption_text_patch(patch):
    values = caption_style_patch(patch)
    if "font" in patch:
        values["font"] = font_family(patch["font"])
    for key, choices in CAPTION_TEXT_CHOICES.items():
        if key in patch:
            value = patch[key]
            if not isinstance(value, str) or value not in choices:
                raise ValueError(f"Choose a supported value for {key}.")
            values[key] = value
    if "lineSpacing" in patch:
        values["lineSpacing"] = caption_number(patch["lineSpacing"], "lineSpacing")
    if "accent" in patch:
        value = patch["accent"]
        if not isinstance(value, str) or not re.fullmatch(r"#[a-fA-F0-9]{6}", value):
            raise ValueError("Use a six-digit hex color for the lyric accent.")
        values["accent"] = value
    for key, label in CAPTION_TEXTURES.items():
        if key in patch:
            value = patch[key]
            if type(value) is not int:
                raise ValueError(f"{label} must be a whole number.")
            caption_number(value, label)
            values[key] = value
    return values


def word_style_override(value):
    if not isinstance(value, dict) or not value.keys() <= WORD_STYLE_FIELDS:
        raise ValueError("Use only word appearance settings in a lyric style override.")
    return caption_text_patch(value)


@dataclass(frozen=True)
class CaptionAppearance:
    size: float
    tracking: float
    stretch_x: float
    stretch_y: float
    outline: float
    outline_color: str
    shadow: float
    shadow_angle: float
    shadow_softness: float
    shadow_color: str
    glow: float
    glow_color: str
    motion: str
    motion_duration: float

    @classmethod
    def read(cls, settings):
        # Appearance fields stay absent in saved templates made before the controls existed.
        if settings.get("captions") != "single" and not any(
            key in settings for key in (*CAPTION_STYLE_NUMBERS, *CAPTION_STYLE_COLORS, "textMotion")
        ):
            return None
        values = {key: settings.get(key, default) for key, default in CAPTION_STYLE_NUMBERS.items()}
        colors = {key: settings.get(key, default) for key, default in CAPTION_STYLE_COLORS.items()}
        return cls(
            values["textSize"] / 100, values["textTracking"], values["textStretchX"] / 100,
            values["textStretchY"] / 100, values["textOutline"] / 100, colors["textOutlineColor"],
            values["textShadow"] / 100, values["textShadowAngle"] % 360, values["textShadowSoftness"] / 100,
            colors["textShadowColor"], values["textGlow"] / 100, colors["textGlowColor"],
            settings.get("textMotion", "none"), values["textMotionDuration"],
        )
