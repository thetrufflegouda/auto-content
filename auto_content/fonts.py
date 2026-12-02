"""List font families the desktop session can use for local caption styling."""

import ctypes
import struct
import sys
from contextlib import contextmanager
from ctypes import wintypes
from functools import lru_cache


_LOGFONT_FAMILY_SIZE = 32
_LOGFONT_FAMILY_BYTES = (_LOGFONT_FAMILY_SIZE - 1) * 2


class _LogFont(ctypes.Structure):
    _fields_ = [
        ("height", wintypes.LONG), ("width", wintypes.LONG),
        ("escapement", wintypes.LONG), ("orientation", wintypes.LONG),
        ("weight", wintypes.LONG), ("italic", wintypes.BYTE),
        ("underline", wintypes.BYTE), ("strikeout", wintypes.BYTE),
        ("charset", wintypes.BYTE), ("out_precision", wintypes.BYTE),
        ("clip_precision", wintypes.BYTE), ("quality", wintypes.BYTE),
        ("pitch_and_family", wintypes.BYTE), ("family", wintypes.WCHAR * _LOGFONT_FAMILY_SIZE),
    ]


def _mac_font_families() -> list[str]:
    # The editor's HTTP request threads can call Core Text without the AppKit event loop.
    frameworks = "/System/Library/Frameworks"
    text = ctypes.CDLL(f"{frameworks}/CoreText.framework/CoreText")
    core = ctypes.CDLL(f"{frameworks}/CoreFoundation.framework/CoreFoundation")
    ref, index = ctypes.c_void_p, ctypes.c_long
    text.CTFontManagerCopyAvailableFontFamilyNames.argtypes = []
    text.CTFontManagerCopyAvailableFontFamilyNames.restype = ref
    core.CFArrayGetCount.argtypes, core.CFArrayGetCount.restype = [ref], index
    core.CFArrayGetValueAtIndex.argtypes, core.CFArrayGetValueAtIndex.restype = [ref, index], ref
    core.CFStringGetLength.argtypes, core.CFStringGetLength.restype = [ref], index
    core.CFStringGetMaximumSizeForEncoding.argtypes = [index, ctypes.c_uint32]
    core.CFStringGetMaximumSizeForEncoding.restype = index
    core.CFStringGetCString.argtypes = [ref, ctypes.c_void_p, index, ctypes.c_uint32]
    core.CFStringGetCString.restype = ctypes.c_ubyte
    core.CFRelease.argtypes, core.CFRelease.restype = [ref], None

    available = text.CTFontManagerCopyAvailableFontFamilyNames()
    if not available:
        return []
    utf8 = 0x08000100
    names = set()
    try:
        for i in range(core.CFArrayGetCount(available)):
            value = core.CFArrayGetValueAtIndex(available, i)
            size = 1 + core.CFStringGetMaximumSizeForEncoding(core.CFStringGetLength(value), utf8)
            buffer = ctypes.create_string_buffer(size)
            if core.CFStringGetCString(value, buffer, size, utf8):
                name = buffer.value.decode("utf-8")
                if name.isprintable() and "," not in name:
                    names.add(name)
    finally:
        core.CFRelease(available)
    return sorted(names, key=str.casefold)


def installed_families() -> list[str]:
    if sys.platform == "darwin":
        return _mac_font_families()
    if sys.platform != "win32":
        return []

    visit = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.POINTER(_LogFont), ctypes.c_void_p,
                              wintypes.DWORD, wintypes.LPARAM)
    user32 = ctypes.WinDLL("user32")
    gdi32 = ctypes.WinDLL("gdi32")
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    gdi32.EnumFontFamiliesExW.argtypes = [wintypes.HDC, ctypes.POINTER(_LogFont), visit,
                                        wintypes.LPARAM, wintypes.DWORD]
    families = {}

    @visit
    def collect(font, _metrics, _kind, _data):
        name = font.contents.family.strip()
        if name and not name.startswith("@") and name.isprintable() and "," not in name:
            families.setdefault(name.casefold(), name)
        return 1

    context = user32.GetDC(None)
    if not context:
        return []
    try:
        description = _LogFont(charset=1)  # DEFAULT_CHARSET includes installed families across scripts.
        gdi32.EnumFontFamiliesExW(context, ctypes.byref(description), collect, 0, 0)
    finally:
        user32.ReleaseDC(None, context)
    return [name for name in sorted(families.values(), key=str.casefold) if _picker_family(name)]


def _picker_family(name: str) -> bool:
    if len(name.encode("utf-16-le")) < _LOGFONT_FAMILY_BYTES:
        return True
    # LOGFONT has room for 31 UTF-16 units. A full buffer can be a truncated name.
    with _select_exact_font(name, 400) as selected:
        return selected is not None


@contextmanager
def _select_exact_font(name: str, weight: int):
    gdi = ctypes.WinDLL("gdi32")
    gdi.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi.CreateCompatibleDC.restype = wintypes.HDC
    gdi.DeleteDC.argtypes = [wintypes.HDC]
    gdi.CreateFontIndirectW.argtypes = [ctypes.POINTER(_LogFont)]
    gdi.CreateFontIndirectW.restype = wintypes.HANDLE
    gdi.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
    gdi.SelectObject.restype = wintypes.HANDLE
    gdi.DeleteObject.argtypes = [wintypes.HANDLE]
    gdi.GetTextFaceW.argtypes = [wintypes.HDC, ctypes.c_int, wintypes.LPWSTR]
    context = gdi.CreateCompatibleDC(None)
    if not context:
        yield None
        return

    handle = previous = None
    try:
        description = _LogFont(height=-40, weight=weight, charset=1, family=name)
        handle = gdi.CreateFontIndirectW(ctypes.byref(description))
        previous = gdi.SelectObject(context, handle) if handle else None
        resolved = ctypes.create_unicode_buffer(128)
        if (previous and gdi.GetTextFaceW(context, len(resolved), resolved)
                and resolved.value.casefold() == name.casefold()):
            yield gdi, context
        else:
            yield None
    finally:
        if previous:
            gdi.SelectObject(context, previous)
        if handle:
            gdi.DeleteObject(handle)
        gdi.DeleteDC(context)


@lru_cache(maxsize=128)
def caption_font_scale(family: str) -> float | None:
    """Return the installed face's Windows height-to-em conversion used by libass."""
    if sys.platform != "win32" or not family or not family.isprintable() or family.startswith("@"):
        return None
    lookup = "Arial" if family == "default" else family
    if len(lookup.encode("utf-16-le")) > _LOGFONT_FAMILY_BYTES:
        return None
    with _select_exact_font(lookup, 700 if family == "default" else 400) as selected:
        if selected is None:
            return None
        gdi, context = selected
        gdi.GetFontData.argtypes = [wintypes.HDC, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        gdi.GetFontData.restype = wintypes.DWORD

        def table_bytes(tag, offset, count):
            data = ctypes.create_string_buffer(count)
            read = gdi.GetFontData(context, int.from_bytes(tag, "little"), offset, data, count)
            return data.raw if read == count else None

        # OpenType head.unitsPerEm and OS/2.usWinAscent / usWinDescent.
        head = table_bytes(b"head", 18, 2)
        metrics = table_bytes(b"OS/2", 74, 4)
        if head is None or metrics is None:
            return None
        units = struct.unpack(">H", head)[0]
        height = sum(struct.unpack(">hh", metrics))
        return units / height if units > 0 and height > 0 else None
