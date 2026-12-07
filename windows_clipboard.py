"""Read and publish Explorer file lists without capturing other clipboard data."""

import ctypes
from ctypes import wintypes
from pathlib import Path
import struct


CF_HDROP = 15
CF_UNICODETEXT = 13
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
shell32 = ctypes.windll.shell32
user32.GetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE
kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HANDLE
kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
kernel32.GlobalFree.argtypes = [wintypes.HANDLE]
shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
shell32.DragQueryFileW.restype = wintypes.UINT


def sequence():
    return user32.GetClipboardSequenceNumber()


def files():
    if not user32.OpenClipboard(None):
        return None
    try:
        handle = user32.GetClipboardData(CF_HDROP)
        if not handle:
            return []
        paths = []
        for index in range(shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0)):
            size = shell32.DragQueryFileW(handle, index, None, 0) + 1
            path = ctypes.create_unicode_buffer(size)
            if shell32.DragQueryFileW(handle, index, path, size):
                paths.append(Path(path.value))
        return paths
    finally:
        user32.CloseClipboard()


def text():
    if not user32.OpenClipboard(None):
        return None
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        address = kernel32.GlobalLock(handle)
        if not address:
            return ""
        try:
            return ctypes.wstring_at(address)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def publish_text(value, owner):
    data = (value + "\0").encode("utf-16le")
    handle = kernel32.GlobalAlloc(2, len(data))
    if not handle:
        raise ctypes.WinError()
    try:
        address = kernel32.GlobalLock(handle)
        if not address:
            raise ctypes.WinError()
        try:
            ctypes.memmove(address, data, len(data))
        finally:
            kernel32.GlobalUnlock(handle)
        if not user32.OpenClipboard(wintypes.HWND(owner)):
            raise OSError("Windows clipboard is busy")
        try:
            if not user32.EmptyClipboard() or not user32.SetClipboardData(CF_UNICODETEXT, handle):
                raise OSError("Could not publish text to the Windows clipboard")
            handle = None
        finally:
            user32.CloseClipboard()
    finally:
        if handle:
            kernel32.GlobalFree(handle)


def publish(paths, owner):
    names = ("\0".join(str(Path(path).absolute()) for path in paths) + "\0\0").encode("utf-16le")
    dropfiles = struct.pack("<IiiII", 20, 0, 0, 0, 1) + names
    handle = kernel32.GlobalAlloc(2, len(dropfiles))
    if not handle:
        raise ctypes.WinError()
    try:
        address = kernel32.GlobalLock(handle)
        if not address:
            raise ctypes.WinError()
        try:
            ctypes.memmove(address, dropfiles, len(dropfiles))
        finally:
            kernel32.GlobalUnlock(handle)
        if not user32.OpenClipboard(wintypes.HWND(owner)):
            raise OSError("Explorer clipboard is busy")
        try:
            if not user32.EmptyClipboard() or not user32.SetClipboardData(CF_HDROP, handle):
                raise OSError("Could not publish files to the Windows clipboard")
            handle = None
        finally:
            user32.CloseClipboard()
    finally:
        if handle:
            kernel32.GlobalFree(handle)
