"""Protect the API key at rest with Windows DPAPI (current Windows user only)."""
import base64
import ctypes
import os


class _Blob(ctypes.Structure):
    _fields_ = [('cbData', ctypes.c_uint32), ('pbData', ctypes.POINTER(ctypes.c_char))]


def _dpapi(data, protect):
    if os.name != 'nt':
        return data
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(data, len(data))
    src = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out)):
        raise OSError('Windows could not protect/unprotect the API key.')
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def protect(text):
    return base64.b64encode(_dpapi(text.encode('utf-8'), True)).decode('ascii') if text else ''


def unprotect(blob):
    return _dpapi(base64.b64decode(blob), False).decode('utf-8') if blob else ''
