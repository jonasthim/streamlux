"""Register the shared OFL fonts for this GTK process only."""

import ctypes
from functools import cache
from pathlib import Path

import gi

gi.require_version("PangoCairo", "1.0")
from gi.repository import PangoCairo


@cache
def set_fonts():
    try:
        fontconfig = ctypes.CDLL("libfontconfig.so.1")
    except OSError:
        return
    fontconfig.FcConfigAppFontAddFile.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    fontconfig.FcConfigAppFontAddFile.restype = ctypes.c_int
    for path in Path(__file__).with_name("fonts").glob("*.ttf"):
        fontconfig.FcConfigAppFontAddFile(None, bytes(path))
    PangoCairo.FontMap.get_default().changed()
