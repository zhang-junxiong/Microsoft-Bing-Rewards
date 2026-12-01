"""Windows DPAPI protection for locally stored tokens.

Falls back to plain text when DPAPI is unavailable, so existing configs keep
working and non-Windows development is not blocked.
"""
from __future__ import annotations

import base64
import ctypes
import sys
from ctypes import wintypes

PREFIX = "dpapi:"
_IS_WINDOWS = sys.platform == "win32"


class _Blob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _make_blob(data: bytes) -> tuple[_Blob, ctypes.Array]:
    buffer = ctypes.create_string_buffer(data, len(data))
    blob = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    return blob, buffer


def _crypt32():
    library = ctypes.WinDLL("crypt32", use_last_error=True)
    library.CryptProtectData.argtypes = [
        ctypes.POINTER(_Blob), wintypes.LPCWSTR, ctypes.POINTER(_Blob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob),
    ]
    library.CryptProtectData.restype = wintypes.BOOL
    library.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_Blob), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_Blob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob),
    ]
    library.CryptUnprotectData.restype = wintypes.BOOL
    return library


def _free(pointer) -> None:
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        kernel32.LocalFree(ctypes.cast(pointer, ctypes.c_void_p))
    except Exception:
        pass


def protect(text: str) -> str:
    """Encrypt a secret for the current Windows user; return plain text on failure."""
    if not text or text.startswith(PREFIX) or not _IS_WINDOWS:
        return text
    try:
        in_blob, _buffer = _make_blob(text.encode("utf-8"))
        out_blob = _Blob()
        if not _crypt32().CryptProtectData(
            ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
        ):
            return text
        try:
            raw = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            _free(out_blob.pbData)
        return PREFIX + base64.b64encode(raw).decode("ascii")
    except Exception:
        return text


def unprotect(text: str) -> str:
    """Decrypt a DPAPI value; return an empty string when it belongs to another user."""
    if not text or not text.startswith(PREFIX):
        return text
    if not _IS_WINDOWS:
        return ""
    try:
        raw = base64.b64decode(text[len(PREFIX):])
        in_blob, _buffer = _make_blob(raw)
        out_blob = _Blob()
        description = wintypes.LPWSTR()
        if not _crypt32().CryptUnprotectData(
            ctypes.byref(in_blob), ctypes.byref(description), None, None, None, 0,
            ctypes.byref(out_blob),
        ):
            return ""
        try:
            data = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            _free(out_blob.pbData)
            _free(description)
        return data.decode("utf-8")
    except Exception:
        return ""
