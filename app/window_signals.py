import ctypes
import sys
from ctypes import wintypes


class WindowSignal:
    """A session-local auto-reset event for waking the desktop window."""

    def __init__(self, name=r"Local\BingRewardsDesktop_ShowReminder_v1"):
        self.name = name
        self.kernel = None
        self.handle = None
        self.already_open = False
        if sys.platform == "win32":
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CreateEventW.argtypes = [
                wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR
            ]
            kernel.CreateEventW.restype = wintypes.HANDLE
            kernel.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
            kernel.OpenEventW.restype = wintypes.HANDLE
            kernel.SetEvent.argtypes = [wintypes.HANDLE]
            kernel.SetEvent.restype = wintypes.BOOL
            kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel.WaitForSingleObject.restype = wintypes.DWORD
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel.CloseHandle.restype = wintypes.BOOL
            self.kernel = kernel
            ctypes.set_last_error(0)
            self.handle = kernel.CreateEventW(None, False, False, name)
            self.already_open = bool(self.handle) and ctypes.get_last_error() == 183

    def send_to_owner(self) -> bool:
        # An older instance may have the mutex but no reminder listener. Drop
        # our own handle first so OpenEvent only finds another process's event.
        self.close()
        if self.kernel is None:
            return False
        event_modify_state = 0x0002
        peer = self.kernel.OpenEventW(event_modify_state, False, self.name)
        if not peer:
            return False
        try:
            return bool(self.kernel.SetEvent(peer))
        finally:
            self.kernel.CloseHandle(peer)

    def consume(self) -> bool:
        return bool(self.handle) and self.kernel.WaitForSingleObject(self.handle, 0) == 0

    def close(self) -> None:
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None
