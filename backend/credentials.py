"""Server-side credentials in the environment or the Windows user's vault."""
import argparse
import ctypes
import getpass
import os
import re
import warnings
from ctypes import wintypes as wt


TARGET = "SuperAgentEye/DeepSeek"
AMAP_TARGET = "SuperAgentEye/AMap"


class Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wt.DWORD), ("Type", wt.DWORD), ("TargetName", wt.LPWSTR),
        ("Comment", wt.LPWSTR), ("LastWritten", wt.FILETIME),
        ("CredentialBlobSize", wt.DWORD), ("CredentialBlob", ctypes.c_void_p),
        ("Persist", wt.DWORD), ("AttributeCount", wt.DWORD),
        ("Attributes", ctypes.c_void_p), ("TargetAlias", wt.LPWSTR), ("UserName", wt.LPWSTR),
    ]


def _read_blob(target):
    if os.name != "nt":
        return b""
    api = ctypes.WinDLL("Advapi32", use_last_error=True)
    credential = ctypes.POINTER(Credential)()
    api.CredReadW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.POINTER(ctypes.POINTER(Credential))]
    api.CredFree.argtypes = [ctypes.c_void_p]
    if not api.CredReadW(target, 1, 0, ctypes.byref(credential)):
        return b""
    try:
        record = credential.contents
        return ctypes.string_at(record.CredentialBlob, record.CredentialBlobSize)
    finally:
        api.CredFree(credential)


def load_key():
    return os.environ.get("DEEPSEEK_API_KEY", "").strip() or _read_blob(TARGET).decode("utf-8")


def load_amap_key():
    environment = os.environ.get("AMAP_WEB_SERVICE_KEY", "").strip()
    if environment:
        return environment
    blob = _read_blob(AMAP_TARGET)
    # Credential Manager's UI stores a password as UTF-16LE. Our helper stores ASCII.
    try:
        key = blob.decode("utf-16-le" if b"\0" in blob else "ascii").rstrip("\0")
    except UnicodeError:
        return ""
    return key if re.fullmatch(r"[A-Za-z0-9_-]{8,128}", key) else ""


def _write_key(key, target, user):
    blob = ctypes.create_string_buffer(key.encode("ascii"))
    record = Credential(Type=1, TargetName=target, UserName=user, Persist=2,
                        CredentialBlobSize=len(key), CredentialBlob=ctypes.cast(blob, ctypes.c_void_p))
    api = ctypes.WinDLL("Advapi32", use_last_error=True)
    api.CredWriteW.argtypes = [ctypes.POINTER(Credential), wt.DWORD]
    if not api.CredWriteW(ctypes.byref(record), 0):
        raise ctypes.WinError(ctypes.get_last_error())


def save_windows_key(key):
    if os.name != "nt":
        raise RuntimeError("Use DEEPSEEK_API_KEY on this platform.")
    if not key.isascii() or not 8 <= len(key) <= 256 or any(c.isspace() for c in key):
        raise ValueError("密钥格式无效")
    _write_key(key, TARGET, "DeepSeek")


def save_amap_key(key):
    if os.name != "nt":
        raise RuntimeError("Use AMAP_WEB_SERVICE_KEY on this platform.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", key):
        raise ValueError("密钥格式无效")
    _write_key(key, AMAP_TARGET, "AMap")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provider", choices=["deepseek", "amap"], nargs="?", default="deepseek")
    is_amap = parser.parse_args().provider == "amap"
    label = "AMap Web Service" if is_amap else "DeepSeek API"
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        value = getpass.getpass(f"{label} key (hidden): ").strip()
    (save_amap_key if is_amap else save_windows_key)(value)
    print("Saved to this Windows user's Credential Manager.")
