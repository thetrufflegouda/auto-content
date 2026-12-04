"""Read and write portable lyric timing and appearance without project media."""

import json
import re
import unicodedata
from ntpath import isreserved

from .caption_style import CAPTION_STYLE_COLORS, CAPTION_STYLE_NUMBERS, word_style_override
from .draft_store import lyric_rows
from .project_file import _invalid_number, _json_object, _replace_file
from .render import DEFAULT_LINE_SPACING


LYRIC_FILE_SUFFIX = ".aclyrics"
_FORMAT = "auto-content-lyrics"
_VERSION = 1
_MAX_BYTES = 2 * 1024 * 1024
_DEFAULT_APPEARANCE = {
    **CAPTION_STYLE_NUMBERS, **CAPTION_STYLE_COLORS, "font": "default", "accent": "#f5f7fa",
    "layout": "justify", "lineSpacing": DEFAULT_LINE_SPACING, "letterCase": "original",
    "textBlur": 0, "textGrain": 0, "textMotion": "none",
}


def lyric_filename(name):
    stem = re.sub(r"[\W_]+", "-", unicodedata.normalize("NFKC", name).casefold())[:64].strip("-")
    filename = (stem or "saved-lyrics") + LYRIC_FILE_SUFFIX
    return "saved-lyrics" + LYRIC_FILE_SUFFIX if isreserved(filename) else filename


def _encode(document):
    data = json.dumps(document, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(data) > _MAX_BYTES:
        raise ValueError("These saved lyrics are too large to share as one .aclyrics file.")
    return data


def _file_path(path):
    if not path.is_absolute() or path.suffix.lower() != LYRIC_FILE_SUFFIX:
        raise ValueError("Choose an .aclyrics file.")


def _appearance(value):
    return _DEFAULT_APPEARANCE | word_style_override(value)


def _style_words(words, appearance, *, detached):
    styled = []
    for word in lyric_rows(words):
        overrides = word.pop("styleOverride", {})
        if detached:
            style = appearance | overrides
        else:
            style = {key: value for key, value in overrides.items() if value != appearance.get(key)}
        if style:
            word["styleOverride"] = style
        styled.append(word)
    return styled


def save_lyric_file(path, group, fallback_style):
    _file_path(path)
    appearance = _appearance(group.get("baseStyle", fallback_style if fallback_style is not None else {}))
    # Also check the detached representation that the importer will store.
    _encode(_style_words(group["words"], appearance, detached=True))
    data = _encode({
        "format": _FORMAT, "version": _VERSION, "name": group["name"], "baseStyle": appearance,
        "words": _style_words(group["words"], appearance, detached=False),
    })
    _replace_file(path.parent.resolve() / path.name, data)


def read_lyric_file(path):
    _file_path(path)
    if not path.is_file():
        raise ValueError("Choose an existing .aclyrics file.")
    with path.open("rb") as file:
        payload = file.read(_MAX_BYTES + 1)
    if len(payload) > _MAX_BYTES:
        raise ValueError("This .aclyrics file is too large.")
    try:
        document = json.loads(payload.decode("utf-8"), object_pairs_hook=_json_object, parse_constant=_invalid_number)
    except (UnicodeError, ValueError, RecursionError) as error:
        raise ValueError("This is not a readable Auto Content lyrics file.") from error
    if not isinstance(document, dict) or document.get("format") != _FORMAT:
        raise ValueError("This is not an Auto Content lyrics file.")
    if type(document.get("version")) is not int or document["version"] != _VERSION:
        raise ValueError("This Auto Content lyrics file version is unsupported.")
    if set(document) != {"format", "version", "name", "baseStyle", "words"}:
        raise ValueError("This .aclyrics file contains unsupported fields.")
    appearance = _appearance(document["baseStyle"])
    words = _style_words(document["words"], appearance, detached=True)
    _encode(words)
    return {"name": document["name"], "baseStyle": appearance, "words": words}
