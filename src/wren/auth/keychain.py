"""Read and update a generic password through macOS Security.framework.

The password stays in-process. Refresh updates the item in place so the old
record survives a failed write.
"""

from ctypes import CDLL, byref, c_char_p, c_int32, c_uint32, c_void_p, string_at

SERVICE = "Wren ChatGPT sign-in"
_ITEM_NOT_FOUND = -25300


class KeychainError(Exception):
    pass


class Keychain:
    def __init__(self, account: str) -> None:
        try:
            security = CDLL("/System/Library/Frameworks/Security.framework/Security")
            core = CDLL(
                "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
            )
        except OSError:
            raise KeychainError("macOS Keychain services are unavailable") from None

        item_key = [c_void_p, c_uint32, c_char_p, c_uint32, c_char_p]
        self._find = security.SecKeychainFindGenericPassword
        self._find.argtypes = [*item_key, c_void_p, c_void_p, c_void_p]
        self._find.restype = c_int32
        self._add = security.SecKeychainAddGenericPassword
        self._add.argtypes = [*item_key, c_uint32, c_char_p, c_void_p]
        self._add.restype = c_int32
        self._update = security.SecKeychainItemModifyContent
        self._update.argtypes = [c_void_p, c_void_p, c_uint32, c_char_p]
        self._update.restype = c_int32
        self._free_content = security.SecKeychainItemFreeContent
        self._free_content.argtypes = [c_void_p, c_void_p]
        self._free_content.restype = c_int32
        self._release = core.CFRelease
        self._release.argtypes = [c_void_p]
        self._release.restype = None

        service_bytes = SERVICE.encode()
        account_bytes = account.encode()
        self._key = (
            None,
            len(service_bytes),
            service_bytes,
            len(account_bytes),
            account_bytes,
        )

    def read(self) -> bytes | None:
        length = c_uint32()
        data = c_void_p()
        status = self._find(*self._key, byref(length), byref(data), None)
        if status == _ITEM_NOT_FOUND:
            return None
        self._check(status, "read")
        try:
            return string_at(data, length.value)
        finally:
            self._free_content(None, data)

    def write(self, record: bytes) -> None:
        item = c_void_p()
        status = self._find(*self._key, None, None, byref(item))
        if status == _ITEM_NOT_FOUND:
            self._check(self._add(*self._key, len(record), record, None), "save")
            return
        self._check(status, "find")
        try:
            self._check(self._update(item, None, len(record), record), "update")
        finally:
            self._release(item)

    @staticmethod
    def _check(status: int, operation: str) -> None:
        if status:
            raise KeychainError(
                f"Couldn't {operation} the ChatGPT sign-in in macOS Keychain "
                f"(OSStatus {status}). Unlock your Keychain and allow Wren access."
            )
