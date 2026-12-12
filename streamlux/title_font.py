"""Resolve an installed font file for Pillow using the desktop font configuration."""

import ctypes
from functools import cache, lru_cache

FC_MATCH_PATTERN = 0
FC_RESULT_MATCH = 0
FC_WEIGHT_REGULAR = 80
FC_WEIGHT_BOLD = 200
FC_SLANT_ROMAN = 0
FC_SLANT_ITALIC = 100


@cache
def _fontconfig():
    try:
        library = ctypes.CDLL("libfontconfig.so.1")
    except OSError:
        return None
    pointer, string, integer = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int
    int_ref = ctypes.POINTER(integer)
    signatures = {
        "FcPatternCreate": (pointer, []),
        "FcPatternDestroy": (None, [pointer]),
        "FcPatternAddString": (integer, [pointer, string, string]),
        "FcPatternAddInteger": (integer, [pointer, string, integer]),
        "FcConfigSubstitute": (integer, [pointer, pointer, integer]),
        "FcDefaultSubstitute": (None, [pointer]),
        "FcFontMatch": (pointer, [pointer, pointer, int_ref]),
        "FcPatternGetString": (integer, [pointer, string, integer, ctypes.POINTER(string)]),
        "FcPatternGetInteger": (integer, [pointer, string, integer, int_ref]),
    }
    for name, (returns, arguments) in signatures.items():
        function = getattr(library, name)
        function.restype, function.argtypes = returns, arguments
    return library


@lru_cache(maxsize=128)
def match_title_font(family, font_style):
    library = _fontconfig()
    if library is None or not (pattern := library.FcPatternCreate()):
        return None
    bold = font_style in {"Bold", "Bold Italic"}
    italic = font_style in {"Italic", "Bold Italic"}
    try:
        if not library.FcPatternAddString(pattern, b"family", (family or "DejaVu Sans").encode("utf-8")):
            return None
        if not library.FcPatternAddInteger(pattern, b"weight", FC_WEIGHT_BOLD if bold else FC_WEIGHT_REGULAR):
            return None
        if not library.FcPatternAddInteger(pattern, b"slant", FC_SLANT_ITALIC if italic else FC_SLANT_ROMAN):
            return None
        if not library.FcConfigSubstitute(None, pattern, FC_MATCH_PATTERN):
            return None
        library.FcDefaultSubstitute(pattern)
        result = ctypes.c_int()
        if not (match := library.FcFontMatch(None, pattern, ctypes.byref(result))):
            return None
        try:
            filename = ctypes.c_char_p()
            index = ctypes.c_int()
            if library.FcPatternGetString(match, b"file", 0, ctypes.byref(filename)) != FC_RESULT_MATCH:
                return None
            library.FcPatternGetInteger(match, b"index", 0, ctypes.byref(index))
            return filename.value, index.value
        finally:
            library.FcPatternDestroy(match)
    finally:
        library.FcPatternDestroy(pattern)
