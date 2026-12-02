"""Validate saved footage looks and build their FFmpeg filter chain."""

import math


_LOOK_BOUNDS = {
    "exposure": (-1, 1),
    "contrast": (-1, 1),
    "highlights": (-1, 1),
    "shadows": (-1, 1),
    "saturation": (-1, 1),
    "warmth": (-1, 1),
    "tint": (-1, 1),
    "sharpness": (0, 100),
    "blur": (0, 100),
    "grain": (0, 100),
    "vignette": (0, 100),
}


def footage_look(value: object) -> dict[str, float]:
    if not isinstance(value, dict):
        raise ValueError("Footage adjustments must be an object.")
    result = {}
    for name, amount in value.items():
        if name not in _LOOK_BOUNDS:
            raise ValueError("Choose a supported footage adjustment.")
        minimum, maximum = _LOOK_BOUNDS[name]
        if type(amount) not in (int, float) or not minimum <= amount <= maximum:
            raise ValueError(f"Footage {name} must be a number from {minimum} to {maximum}.")
        result[name] = float(amount)
    return result


def cut_footage_look(cut: dict) -> dict[str, float] | None:
    """Keep inheritance distinct from a separate, neutral clip look."""
    if "footageLook" not in cut:
        return None
    if cut["file"] is None:
        raise ValueError("Choose a clip to adjust. Timeline gaps stay black.")
    return footage_look(cut["footageLook"])


def footage_filters(look: dict[str, float], width: int, height: int) -> list[str]:
    exposure = look.get("exposure", 0)
    contrast = look.get("contrast", 0)
    highlights = look.get("highlights", 0)
    shadows = look.get("shadows", 0)
    saturation = look.get("saturation", 0)
    warmth = look.get("warmth", 0)
    tint = look.get("tint", 0)
    sharpness = look.get("sharpness", 0)
    blur = look.get("blur", 0)
    vignette = look.get("vignette", 0)
    grain = look.get("grain", 0)
    filters = []

    # Match the preview's sRGB operators. The YUV stages handle normalization and encoding.
    if exposure or contrast or saturation or warmth or tint or highlights or shadows or sharpness or blur:
        if width % 16 == 8:
            # FFmpeg's fast YUV420p-to-GBRP conversion can leave the last eight
            # columns unwritten at these widths, including 1080-pixel exports.
            filters.append("scale=iw:ih:flags=bicubic+accurate_rnd")
        filters.append("format=gbrp")
    if saturation:
        # SVG saturate uses a fixed luma vector and mixes it into each output channel.
        channels = "rgb"
        luma = (0.213, 0.715, 0.072)
        matrix = [
            f"{output}{source}={-saturation * weight + (1 + saturation if output == source else 0):.8f}"
            for output in channels
            for source, weight in zip(channels, luma)
        ]
        filters.append("colorchannelmixer=" + ":".join(matrix))
    if exposure or contrast or warmth or tint:
        contrast_gain = 2 ** contrast
        gain = 2 ** exposure * contrast_gain
        pivot = 127.5 * (1 - contrast_gain)
        warmth_gain = 2 ** (0.3 * warmth)
        tint_gain = 2 ** (0.2 * tint)
        channels = [
            f"{channel}='val*{gain * factor:.8f}{pivot * factor:+.8f}'"
            for channel, factor in zip("rgb", (warmth_gain * tint_gain, 1 / tint_gain, tint_gain / warmth_gain))
        ]
        filters.append("lutrgb=" + ":".join(channels))
    if highlights or shadows:
        # These curves leave pure black and white anchored and weight each end of the tonal range.
        x = "(val/255)"
        inverse = f"(1-{x})"
        correction = (f"0.85*({highlights:.8f}*{x}*{x}*{inverse}"
                      f"{shadows:+.8f}*{x}*{inverse}*{inverse})")
        curve = f"val+255*{correction}"
        filters.append("lutrgb=" + ":".join(f"{channel}='{curve}'" for channel in "rgb"))
    if sharpness:
        # Match the preview's cross-shaped 3x3 kernel. FFmpeg stores integer coefficients.
        strength = round(sharpness * 100)
        kernel = f"0 {-strength} 0 {-strength} {40000 + 4 * strength} {-strength} 0 {-strength} 0"
        filters.append("convolution=" + ":".join(f"{plane}m='{kernel}':{plane}rdiv=0.000025" for plane in range(3)))
    if blur:
        sigma = min(width, height) * 0.012 * blur / 100
        filters.append(f"gblur=sigma={sigma:.6f}:steps=2")
    if vignette:
        angle = (math.pi / 3) * vignette / 100
        filters.extend(("format=rgb24", f"vignette=angle={angle:.8f}:dither=0"))
    if filters:
        filters.append("format=yuv420p")
    if grain:
        strength = max(1, round(grain * 0.45))
        filters.append(f"noise=c0s={strength}:c0f=t+u:c0_seed=420")
    return filters
