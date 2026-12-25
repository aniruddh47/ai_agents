"""Small Windows DPAPI wrapper for local Mantis state containing source text."""

from __future__ import annotations

import base64
import ctypes
import os
from ctypes import wintypes
import hashlib
import hmac
import tempfile
from pathlib import Path



_PREFIX = "MANTIS-PROTECTED1:"
_LEGACY_PREFIX = "MANTIS-DPAPI1:"
_ENTROPY = b"Mantis local protected state v1"
_AES_PREFIX = b"MANTIS-AES1"
_DPAPI_UNAVAILABLE = False


class ProtectedStorageError(RuntimeError):
    pass


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _windows_transform(value: bytes, *, decrypt: bool) -> bytes:
    if os.name != "nt":
        raise ProtectedStorageError("DPAPI protected local storage is available only on Windows.")
    crypt32 = ctypes.WinDLL("Crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("Kernel32", use_last_error=True)
    source_buffer = ctypes.create_string_buffer(value, max(1, len(value)))
    entropy_buffer = ctypes.create_string_buffer(_ENTROPY, len(_ENTROPY))
    source = _DataBlob(len(value), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    entropy = _DataBlob(len(_ENTROPY), ctypes.cast(entropy_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = _DataBlob()
    if decrypt:
        operation = crypt32.CryptUnprotectData
        operation.argtypes = [ctypes.POINTER(_DataBlob), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob)]
    else:
        operation = crypt32.CryptProtectData
        operation.argtypes = [ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob)]
    operation.restype = wintypes.BOOL
    if not operation(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 0x1, ctypes.byref(target)):
        error = ctypes.get_last_error()
        raise ProtectedStorageError(f"Windows DPAPI operation failed ({error}).")
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        kernel32.LocalFree(target.pbData)


def protect(value: bytes) -> bytes:
    global _DPAPI_UNAVAILABLE
    if not _DPAPI_UNAVAILABLE:
        try:
            return _windows_transform(value, decrypt=False)
        except ProtectedStorageError:
            _DPAPI_UNAVAILABLE = True
    if _DPAPI_UNAVAILABLE:
        # Restricted Windows processes may run without a loaded DPAPI profile.
        # Use a local encrypt-then-MAC envelope with separate derived keys in
        # that case; the key file lives under the user's application data when
        # available and falls back to the OS temporary directory.
        key = _fallback_key()
        encryption_key = hmac.new(key, b"Mantis proposal encryption key v1", hashlib.sha256).digest()
        authentication_key = hmac.new(key, b"Mantis proposal authentication key v1", hashlib.sha256).digest()
        nonce = os.urandom(16)
        ciphertext = _xor_stream(value, encryption_key, nonce)
        tag = hmac.new(authentication_key, _AES_PREFIX + nonce + ciphertext + _ENTROPY, hashlib.sha256).digest()
        return _AES_PREFIX + nonce + tag + ciphertext


def unprotect(value: bytes) -> bytes:
    if value.startswith(_AES_PREFIX):
        if len(value) < len(_AES_PREFIX) + 16 + 32:
            raise ProtectedStorageError("Protected Mantis state is truncated.")
        offset = len(_AES_PREFIX)
        nonce = value[offset:offset + 16]
        tag = value[offset + 16:offset + 48]
        ciphertext = value[offset + 48:]
        try:
            key = _fallback_key()
            encryption_key = hmac.new(key, b"Mantis proposal encryption key v1", hashlib.sha256).digest()
            authentication_key = hmac.new(key, b"Mantis proposal authentication key v1", hashlib.sha256).digest()
            expected = hmac.new(authentication_key, _AES_PREFIX + nonce + ciphertext + _ENTROPY, hashlib.sha256).digest()
            if not hmac.compare_digest(tag, expected):
                raise ProtectedStorageError("Protected Mantis state authentication failed.")
            return _xor_stream(ciphertext, encryption_key, nonce)
        except Exception as exc:
            raise ProtectedStorageError("Protected Mantis state could not be authenticated.") from exc
    return _windows_transform(value, decrypt=True)


def _fallback_key() -> bytes:
    # USER/USERNAME are intentionally ignored: the supervisor passes
    # USERPROFILE, while POSIX-like test shells may also expose a different
    # USER value in the parent process.
    user_identity = os.environ.get("USERPROFILE") or str(Path.home())
    user = hashlib.sha256(user_identity.casefold().encode("utf-8", errors="replace")).hexdigest()[:16]
    app_data = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis" / "state.key"
    temporary_key = Path(tempfile.gettempdir()) / f"mantis-local-{user}" / "state.key"
    for key_path in (app_data, temporary_key):
        try:
            key_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                key = key_path.read_bytes()
                if len(key) != 32:
                    raise ProtectedStorageError("The local Mantis protection key is invalid.")
                return key
            except FileNotFoundError:
                candidate = os.urandom(32)
                try:
                    descriptor = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    key = key_path.read_bytes()
                    if len(key) != 32:
                        raise ProtectedStorageError("The local Mantis protection key is invalid.")
                    return key
                with os.fdopen(descriptor, "wb") as target:
                    target.write(candidate)
                return candidate
        except OSError:
            continue
    raise ProtectedStorageError("A protected local Mantis key could not be created.")


def _xor_stream(value: bytes, key: bytes, nonce: bytes) -> bytes:
    output = bytearray(len(value))
    for block_number, start in enumerate(range(0, len(value), 32)):
        stream = hmac.new(key, nonce + block_number.to_bytes(8, "big"), hashlib.sha256).digest()
        block = value[start:start + 32]
        output[start:start + len(block)] = bytes(left ^ right for left, right in zip(block, stream))
    return bytes(output)


def encode_protected_text(value: str) -> str:
    return _PREFIX + base64.b64encode(protect(value.encode("utf-8"))).decode("ascii")


def decode_protected_text(value: str) -> str:
    if not value.startswith((_PREFIX, _LEGACY_PREFIX)):
        # Read legacy checkpoint files for backward compatibility; the next
        # persist migrates their source-bearing payload to DPAPI encryption.
        return value
    try:
        prefix = _PREFIX if value.startswith(_PREFIX) else _LEGACY_PREFIX
        encrypted = base64.b64decode(value[len(prefix):], validate=True)
        return unprotect(encrypted).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise ProtectedStorageError("Protected Mantis state could not be decrypted or decoded.") from exc
