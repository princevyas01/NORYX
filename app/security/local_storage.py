"""Windows-native DPAPI encryption for local owner voice reference profiles."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
from pathlib import Path

CRYPTPROTECT_UI_FORBIDDEN = 0x01
DEFAULT_ENTROPY = b"NORYX-OWNER-PROFILE-V1"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wt.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _make_blob(data: bytes) -> tuple[_DATA_BLOB, ctypes.Array[ctypes.c_ubyte]]:
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    blob = _DATA_BLOB(cbData=len(data), pbData=ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    return blob, buf


def dpapi_protect(plaintext: bytes, entropy: bytes = DEFAULT_ENTROPY) -> bytes:
    """Encrypt bytes using Windows DPAPI tied to the current local Windows user."""
    if not plaintext:
        raise ValueError("Cannot DPAPI-protect empty payload")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    in_blob, _in_buf = _make_blob(plaintext)
    ent_blob, _ent_buf = _make_blob(entropy)
    out_blob = _DATA_BLOB()

    ok = bool(
        crypt32.CryptProtectData(
            ctypes.byref(in_blob),
            "NORYX Local Voice Profile",
            ctypes.byref(ent_blob),
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        )
    )
    if not ok:
        err = ctypes.get_last_error()
        raise RuntimeError(f"Windows DPAPI CryptProtectData failed (WinError {err})")

    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def dpapi_unprotect(ciphertext: bytes, entropy: bytes = DEFAULT_ENTROPY) -> bytes:
    """Decrypt bytes previously encrypted with `dpapi_protect`."""
    if not ciphertext:
        raise ValueError("Encrypted DPAPI payload is empty")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    in_blob, _in_buf = _make_blob(ciphertext)
    ent_blob, _ent_buf = _make_blob(entropy)
    out_blob = _DATA_BLOB()

    ok = bool(
        crypt32.CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            ctypes.byref(ent_blob),
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        )
    )
    if not ok:
        err = ctypes.get_last_error()
        raise RuntimeError(f"Windows DPAPI CryptUnprotectData failed (WinError {err})")

    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def write_protected_file(path: Path, plaintext: bytes) -> None:
    """Atomically write DPAPI-encrypted bytes to `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    protected = dpapi_protect(plaintext)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(protected)
    tmp.replace(path)


def read_protected_file(path: Path) -> bytes:
    """Read and decrypt DPAPI-protected bytes from `path`."""
    raw = path.read_bytes()
    return dpapi_unprotect(raw)
