# Copyright (c) 2022 Eyeware Tech SA. All rights reserved.
#
# Licensed under the MIT License. See LICENSE file for license information.

# Qt libraries
from PySide6 import QtCore

# Built-in libraries
import ctypes
from ctypes import wintypes
from typing import Iterable, Optional, Set

_TH32CS_SNAPPROCESS = 0x00000002
_INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value


class _ProcessEntry(ctypes.Structure):
    # PROCESSENTRY32W, from the Windows API
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
_kernel32.Process32FirstW.restype = wintypes.BOOL
_kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
_kernel32.Process32NextW.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL


def running_executables() -> Set[str]:
    """
    File names of the running programs, in lower case. Raises OSError if Windows cannot list them
    """
    snapshot = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snapshot == _INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(_ProcessEntry)
        names = set()
        found = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while found:
            names.add(entry.szExeFile.lower())
            found = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        return names
    finally:
        _kernel32.CloseHandle(snapshot)


class GameWatcher(QtCore.QObject):
    """
    Tells when one of the given games starts or ends, by checking the running programs every few seconds
    """
    gameStarted = QtCore.Signal(str)
    gameEnded = QtCore.Signal(str)

    _POLL_INTERVAL_MS: int = 2000

    def __init__(self, executables: Iterable[str], parent: QtCore.QObject = None) -> None:
        super().__init__(parent)
        self._executables = tuple(executables)
        self._running_game: Optional[str] = None
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(self._POLL_INTERVAL_MS)
        self._timer.timeout.connect(self.poll)
        self._timer.start()

    def runningGame(self) -> Optional[str]:
        return self._running_game

    def poll(self) -> None:
        try:
            running = running_executables()
        except OSError:
            # Keeps the last known state until Windows answers again
            return
        game = next((name for name in self._executables if name.lower() in running), None)
        if game == self._running_game:
            return
        if self._running_game is not None:
            ended, self._running_game = self._running_game, None
            self.gameEnded.emit(ended)
        if game is not None:
            self._running_game = game
            self.gameStarted.emit(game)
