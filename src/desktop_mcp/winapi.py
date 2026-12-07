"""Low-level Win32 API bindings, DPI awareness, and window/clipboard helpers."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import threading
import time
from typing import Any

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

try:
    shcore = ctypes.WinDLL("shcore", use_last_error=True)
except OSError:
    shcore = None

try:
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
except OSError:
    dwmapi = None

# Process DPI awareness constants
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
PROCESS_PER_MONITOR_DPI_AWARE = 2

# Virtual screen metrics
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

# ShowWindow commands
SW_HIDE = 0
SW_RESTORE = 9
SW_SHOW = 5
SW_SHOWNOACTIVATE = 4
SW_MINIMIZE = 6
SW_MAXIMIZE = 3

# Layered / overlay window & hook constants
WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
WM_DESTROY = 0x0002
WM_QUIT = 0x0012
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
WM_APP = 0x8000
WH_KEYBOARD_LL = 13
VK_ESCAPE = 0x1B
LLKHF_LOWER_IL_INJECTED = 0x02
LLKHF_INJECTED = 0x10

# SystemParametersInfo & SetWindowPos constants
SPI_GETWORKAREA = 0x0030
HWND_TOP = ctypes.c_void_p(0)
HWND_TOPMOST = ctypes.c_void_p(-1)
HWND_NOTOPMOST = ctypes.c_void_p(-2)
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

# DWM attributes
DWMWA_EXTENDED_FRAME_BOUNDS = 9

# Clipboard constants
CF_DIB = 8
CF_UNICODETEXT = 13
CF_HDROP = 15
GMEM_MOVEABLE = 0x0002

# Window & cursor status constants
WM_INPUTLANGCHANGEREQUEST = 0x0050
GA_ROOT = 2
GW_OWNER = 4
KLF_ACTIVATE = 0x00000001
IDC_WAIT_ID = 32514
IDC_APPSTARTING_ID = 32650
TH32CS_SNAPPROCESS = 0x00000002

# SendInput constants
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

ULONG_PTR = ctypes.c_size_t


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class CURSORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hCursor", wintypes.HANDLE),
        ("ptScreenPos", POINT),
    ]


class DROPFILES(ctypes.Structure):
    _fields_ = [
        ("pFiles", wintypes.DWORD),
        ("pt", POINT),
        ("fNC", wintypes.BOOL),
        ("fWide", wintypes.BOOL),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ULONG_PTR),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HANDLE),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HANDLE),
    ]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", POINT),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_input",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("_input", _INPUT_UNION),
    ]


# Configure signatures for 64-bit safety
user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT

user32.GetCursorPos.argtypes = (ctypes.POINTER(POINT),)
user32.GetCursorPos.restype = wintypes.BOOL

user32.GetCursorInfo.argtypes = (ctypes.POINTER(CURSORINFO),)
user32.GetCursorInfo.restype = wintypes.BOOL

user32.LoadCursorW.argtypes = (wintypes.HINSTANCE, ctypes.c_void_p)
user32.LoadCursorW.restype = wintypes.HANDLE

user32.WindowFromPoint.argtypes = (POINT,)
user32.WindowFromPoint.restype = wintypes.HWND

user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
user32.GetAncestor.restype = wintypes.HWND

user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
user32.GetWindow.restype = wintypes.HWND

user32.IsHungAppWindow.argtypes = (wintypes.HWND,)
user32.IsHungAppWindow.restype = wintypes.BOOL

user32.GetKeyboardLayout.argtypes = (wintypes.DWORD,)
user32.GetKeyboardLayout.restype = wintypes.HKL

user32.LoadKeyboardLayoutW.argtypes = (wintypes.LPCWSTR, wintypes.UINT)
user32.LoadKeyboardLayoutW.restype = wintypes.HKL

user32.ActivateKeyboardLayout.argtypes = (wintypes.HKL, wintypes.UINT)
user32.ActivateKeyboardLayout.restype = wintypes.HKL

user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.PostMessageW.restype = wintypes.BOOL

shell32.DragQueryFileW.argtypes = (wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT)
shell32.DragQueryFileW.restype = wintypes.UINT

kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
kernel32.Process32FirstW.restype = wintypes.BOOL
kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
kernel32.Process32NextW.restype = wintypes.BOOL
kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
kernel32.TerminateProcess.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
kernel32.CloseHandle.restype = wintypes.BOOL

user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(RECT))
user32.GetWindowRect.restype = wintypes.BOOL

user32.GetWindowDC.argtypes = (wintypes.HWND,)
user32.GetWindowDC.restype = wintypes.HDC

user32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
user32.ReleaseDC.restype = ctypes.c_int

user32.PrintWindow.argtypes = (wintypes.HWND, wintypes.HDC, wintypes.UINT)
user32.PrintWindow.restype = wintypes.BOOL

user32.IsWindow.argtypes = (wintypes.HWND,)
user32.IsWindow.restype = wintypes.BOOL

user32.IsWindowVisible.argtypes = (wintypes.HWND,)
user32.IsWindowVisible.restype = wintypes.BOOL

user32.IsIconic.argtypes = (wintypes.HWND,)
user32.IsIconic.restype = wintypes.BOOL

user32.IsZoomed.argtypes = (wintypes.HWND,)
user32.IsZoomed.restype = wintypes.BOOL

user32.SetWindowPos.argtypes = (
    wintypes.HWND,
    ctypes.c_void_p,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
)
user32.SetWindowPos.restype = wintypes.BOOL

user32.SystemParametersInfoW.argtypes = (
    wintypes.UINT,
    wintypes.UINT,
    ctypes.c_void_p,
    wintypes.UINT,
)
user32.SystemParametersInfoW.restype = wintypes.BOOL

user32.GetForegroundWindow.argtypes = ()
user32.GetForegroundWindow.restype = wintypes.HWND

user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
user32.SetForegroundWindow.restype = wintypes.BOOL

user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
user32.ShowWindow.restype = wintypes.BOOL

user32.BringWindowToTop.argtypes = (wintypes.HWND,)
user32.BringWindowToTop.restype = wintypes.BOOL

user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
user32.GetWindowTextLengthW.restype = ctypes.c_int

user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetWindowTextW.restype = ctypes.c_int

user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetClassNameW.restype = ctypes.c_int

user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
user32.GetWindowThreadProcessId.restype = wintypes.DWORD

user32.AttachThreadInput.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.BOOL)
user32.AttachThreadInput.restype = wintypes.BOOL

user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
user32.GetSystemMetrics.restype = ctypes.c_int

user32.VkKeyScanW.argtypes = (wintypes.WCHAR,)
user32.VkKeyScanW.restype = ctypes.c_short

user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
user32.MapVirtualKeyW.restype = wintypes.UINT

user32.OpenClipboard.argtypes = (wintypes.HWND,)
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.argtypes = ()
user32.CloseClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.argtypes = ()
user32.EmptyClipboard.restype = wintypes.BOOL
user32.GetClipboardData.argtypes = (wintypes.UINT,)
user32.GetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = (wintypes.UINT, wintypes.HANDLE)
user32.SetClipboardData.restype = wintypes.HANDLE

kernel32.GetCurrentThreadId.argtypes = ()
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
kernel32.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalLock.argtypes = (wintypes.HGLOBAL,)
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = (wintypes.HGLOBAL,)
kernel32.GlobalUnlock.restype = wintypes.BOOL

MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HANDLE, wintypes.HDC, ctypes.POINTER(RECT), wintypes.LPARAM
)
user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
user32.MonitorFromWindow.restype = wintypes.HANDLE
user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(MONITORINFO))
user32.GetMonitorInfoW.restype = wintypes.BOOL
user32.EnumDisplayMonitors.argtypes = (wintypes.HDC, ctypes.POINTER(RECT), MONITORENUMPROC, wintypes.LPARAM)
user32.EnumDisplayMonitors.restype = wintypes.BOOL

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = (WNDENUMPROC, wintypes.LPARAM)
user32.EnumWindows.restype = wintypes.BOOL

kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
kernel32.GetModuleHandleW.restype = wintypes.HMODULE

user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.DefWindowProcW.restype = LRESULT

user32.RegisterClassExW.argtypes = (ctypes.POINTER(WNDCLASSEXW),)
user32.RegisterClassExW.restype = wintypes.ATOM

user32.CreateWindowExW.argtypes = (
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
)
user32.CreateWindowExW.restype = wintypes.HWND

user32.DestroyWindow.argtypes = (wintypes.HWND,)
user32.DestroyWindow.restype = wintypes.BOOL

user32.SetWindowDisplayAffinity.argtypes = (wintypes.HWND, wintypes.DWORD)
user32.SetWindowDisplayAffinity.restype = wintypes.BOOL

user32.UpdateLayeredWindow.argtypes = (
    wintypes.HWND,
    wintypes.HDC,
    ctypes.POINTER(POINT),
    ctypes.POINTER(SIZE),
    wintypes.HDC,
    ctypes.POINTER(POINT),
    wintypes.COLORREF,
    ctypes.POINTER(BLENDFUNCTION),
    wintypes.DWORD,
)
user32.UpdateLayeredWindow.restype = wintypes.BOOL

user32.GetMessageW.argtypes = (ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
user32.GetMessageW.restype = ctypes.c_int
user32.PeekMessageW.argtypes = (ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT)
user32.PeekMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = (ctypes.POINTER(MSG),)
user32.TranslateMessage.restype = wintypes.BOOL
user32.DispatchMessageW.argtypes = (ctypes.POINTER(MSG),)
user32.DispatchMessageW.restype = LRESULT
user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.PostThreadMessageW.restype = wintypes.BOOL
user32.PostQuitMessage.argtypes = (ctypes.c_int,)
user32.PostQuitMessage.restype = None

user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.UnhookWindowsHookEx.argtypes = (wintypes.HHOOK,)
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.CallNextHookEx.restype = LRESULT

gdi32.CreateCompatibleDC.argtypes = (wintypes.HDC,)
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.DeleteDC.argtypes = (wintypes.HDC,)
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.CreateDIBSection.argtypes = (
    wintypes.HDC,
    ctypes.POINTER(BITMAPINFOHEADER),
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wintypes.HANDLE,
    wintypes.DWORD,
)
gdi32.CreateDIBSection.restype = wintypes.HBITMAP

gdi32.CreateCompatibleBitmap.argtypes = (wintypes.HDC, ctypes.c_int, ctypes.c_int)
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.GetDIBits.argtypes = (
    wintypes.HDC,
    wintypes.HBITMAP,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.UINT,
)
gdi32.GetDIBits.restype = ctypes.c_int

user32.MonitorFromPoint.argtypes = (POINT, wintypes.DWORD)
user32.MonitorFromPoint.restype = wintypes.HANDLE
if shcore is not None:
    shcore.GetDpiForMonitor.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.POINTER(wintypes.UINT),
        ctypes.POINTER(wintypes.UINT),
    )
user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
user32.GetWindowLongW.restype = wintypes.LONG
user32.VkKeyScanExW.argtypes = (wintypes.WCHAR, wintypes.HKL)
user32.VkKeyScanExW.restype = ctypes.c_short
user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
user32.GetAsyncKeyState.restype = ctypes.c_short

kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.GlobalSize.argtypes = (wintypes.HGLOBAL,)
kernel32.GlobalSize.restype = ctypes.c_size_t
kernel32.GlobalFree.argtypes = (wintypes.HGLOBAL,)
kernel32.GlobalFree.restype = wintypes.HGLOBAL

advapi32.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
advapi32.OpenProcessToken.restype = wintypes.BOOL
advapi32.GetTokenInformation.argtypes = (
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
)
advapi32.GetTokenInformation.restype = wintypes.BOOL

_dpi_lock = threading.Lock()
_dpi_initialized = False


def ensure_dpi_aware() -> None:
    """Enable Per-Monitor DPI Awareness v2 once for accurate screen & input coordinates."""
    global _dpi_initialized
    if _dpi_initialized:
        return
    with _dpi_lock:
        if _dpi_initialized:
            return
        try:
            user32.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
            user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
            if not user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
                raise OSError("SetProcessDpiAwarenessContext failed")
        except (AttributeError, OSError):
            if shcore is not None:
                try:
                    shcore.SetProcessDpiAwareness(PROCESS_PER_MONITOR_DPI_AWARE)
                except OSError:
                    user32.SetProcessDPIAware()
            else:
                user32.SetProcessDPIAware()
        _dpi_initialized = True


def get_virtual_screen_bounds() -> tuple[int, int, int, int]:
    """Return (left, top, width, height) of the entire virtual desktop."""
    ensure_dpi_aware()
    left = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    top = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    width = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    height = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    return left, top, width, height


def get_work_area() -> tuple[int, int, int, int]:
    """Return primary monitor usable work area (left, top, right, bottom) excluding taskbar."""
    ensure_dpi_aware()
    rect = RECT()
    if not user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return rect.left, rect.top, rect.right, rect.bottom


def get_monitor_work_area(
    monitor_id: int | None = None,
    hwnd: int | None = None,
) -> tuple[int, int, int, int]:
    """Return usable work area (left, top, right, bottom) for `monitor_id` (1-based) or `hwnd`'s monitor."""
    ensure_dpi_aware()
    if monitor_id is None and hwnd is None:
        return get_work_area()

    if hwnd is not None and monitor_id is None:
        hmon = user32.MonitorFromWindow(wintypes.HWND(hwnd), 2)  # MONITOR_DEFAULTTONEAREST
        if hmon:
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                w = mi.rcWork
                return int(w.left), int(w.top), int(w.right), int(w.bottom)
        return get_work_area()

    work_areas: list[tuple[int, int, int, int]] = []

    def _cb(hmon: int, _hdc: int, _lprect: Any, _lparam: int) -> bool:
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            w = mi.rcWork
            work_areas.append((int(w.left), int(w.top), int(w.right), int(w.bottom)))
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(_cb), 0)
    idx = max(1, int(monitor_id or 1)) - 1
    if 0 <= idx < len(work_areas):
        return work_areas[idx]
    return get_work_area()


def is_window_maximized(hwnd: int) -> bool:
    return bool(user32.IsZoomed(wintypes.HWND(hwnd)))


def move_resize_window(
    hwnd: int,
    x: int,
    y: int,
    width: int,
    height: int,
    topmost: bool | None = None,
    activate: bool = False,
) -> None:
    """Restore if maximized/minimized, then position and resize a window cleanly."""
    ensure_dpi_aware()
    h = wintypes.HWND(hwnd)
    if user32.IsIconic(h) or user32.IsZoomed(h):
        user32.ShowWindow(h, SW_RESTORE)
    z_insert = HWND_TOP
    if topmost is True:
        z_insert = HWND_TOPMOST
    elif topmost is False:
        z_insert = HWND_NOTOPMOST
    flags = SWP_SHOWWINDOW | (0 if activate else SWP_NOACTIVATE)
    if not user32.SetWindowPos(h, z_insert, int(x), int(y), int(width), int(height), flags):
        raise ctypes.WinError(ctypes.get_last_error())


def set_window_topmost(hwnd: int, enabled: bool = True) -> None:
    """Pin or unpin a window above normal non-topmost windows."""
    ensure_dpi_aware()
    h = wintypes.HWND(hwnd)
    z_insert = HWND_TOPMOST if enabled else HWND_NOTOPMOST
    flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
    if not user32.SetWindowPos(h, z_insert, 0, 0, 0, 0, flags):
        raise ctypes.WinError(ctypes.get_last_error())


def get_cursor_pos() -> tuple[int, int]:
    """Return current cursor (x, y) in virtual screen physical pixels."""
    ensure_dpi_aware()
    pt = POINT()
    if not user32.GetCursorPos(ctypes.byref(pt)):
        raise ctypes.WinError(ctypes.get_last_error())
    return pt.x, pt.y


def get_window_rect(hwnd: int) -> tuple[int, int, int, int]:
    """Return (left, top, right, bottom) of window, preferring DWM extended frame bounds."""
    ensure_dpi_aware()
    rect = RECT()
    if dwmapi is not None:
        hr = dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(DWMWA_EXTENDED_FRAME_BOUNDS),
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if hr == 0:
            return rect.left, rect.top, rect.right, rect.bottom
    if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        raise ctypes.WinError(ctypes.get_last_error())
    return rect.left, rect.top, rect.right, rect.bottom


def get_window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(wintypes.HWND(hwnd), buf, length + 1)
    return buf.value


def get_window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    n = user32.GetClassNameW(wintypes.HWND(hwnd), buf, 256)
    return buf.value[:n] if n > 0 else ""


def get_window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return int(pid.value)


def get_process_name(pid: int) -> str:
    """Resolve executable basename for a PID via Win32 OpenProcess/QueryFullProcessImageNameW."""
    if pid <= 0:
        return ""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(512)
        kernel32.QueryFullProcessImageNameW.argtypes = (
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        )
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            path = buf.value
            return path.rsplit("\\", 1)[-1]
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _open_clipboard(retries: int = 25, delay_s: float = 0.02) -> None:
    """Open the clipboard, retrying while another process (clipboard manager, RDP) holds it."""
    for _ in range(retries):
        if user32.OpenClipboard(None):
            return
        time.sleep(delay_s)
    raise ctypes.WinError(ctypes.get_last_error())


def get_clipboard_text() -> str:
    """Read Unicode text from the Windows clipboard."""
    _open_clipboard()
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _alloc_global(data: bytes) -> int:
    hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not hmem:
        raise ctypes.WinError(ctypes.get_last_error())
    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        kernel32.GlobalFree(hmem)
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        ctypes.memmove(ptr, data, len(data))
    finally:
        kernel32.GlobalUnlock(hmem)
    return hmem


def _write_clipboard_formats(formats: dict[int, bytes]) -> None:
    """Replace the clipboard content with the given raw formats."""
    _open_clipboard()
    try:
        user32.EmptyClipboard()
        for fmt, data in formats.items():
            hmem = _alloc_global(data)
            if not user32.SetClipboardData(fmt, hmem):
                error = ctypes.get_last_error()
                kernel32.GlobalFree(hmem)
                raise ctypes.WinError(error)
    finally:
        user32.CloseClipboard()


def _write_clipboard_bytes(fmt: int, data: bytes) -> None:
    _write_clipboard_formats({fmt: data})


def snapshot_clipboard() -> dict[int, bytes]:
    """Copy the text, file-list and bitmap formats so they can be restored after a paste."""
    saved: dict[int, bytes] = {}
    _open_clipboard()
    try:
        for fmt in (CF_UNICODETEXT, CF_HDROP, CF_DIB):
            handle = user32.GetClipboardData(fmt)
            if not handle:
                continue
            size = kernel32.GlobalSize(handle)
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                continue
            try:
                saved[fmt] = ctypes.string_at(ptr, size)
            finally:
                kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()
    return saved


def restore_clipboard(saved: dict[int, bytes]) -> None:
    """Put back what `snapshot_clipboard` returned (empties the clipboard if it was empty)."""
    _write_clipboard_formats(saved)


def set_clipboard_text(text: str) -> None:
    """Write Unicode text to the Windows clipboard."""
    _write_clipboard_bytes(CF_UNICODETEXT, (text + "\0").encode("utf-16-le"))


def set_clipboard_dib(dib_bytes: bytes) -> None:
    """Write a packed DIB (BITMAPINFOHEADER + pixels) image to the Windows clipboard."""
    _write_clipboard_bytes(CF_DIB, dib_bytes)


def set_clipboard_files(paths: list[str]) -> list[str]:
    """Publish a list of file/folder paths (CF_HDROP) to the Windows clipboard."""
    from pathlib import Path

    resolved = [str(Path(p).expanduser().resolve()) for p in paths if str(p).strip()]
    if not resolved:
        raise ValueError("paths must contain at least one valid path")

    df = DROPFILES()
    df.pFiles = ctypes.sizeof(DROPFILES)
    df.pt = POINT(0, 0)
    df.fNC = 0
    df.fWide = 1

    payload = ("\0".join(resolved) + "\0\0").encode("utf-16-le")
    _write_clipboard_bytes(CF_HDROP, bytes(df) + payload)
    return resolved


def get_clipboard_files() -> list[str]:
    """Read file/folder paths (CF_HDROP) currently stored on the Windows clipboard."""
    _open_clipboard()
    try:
        hdrop = user32.GetClipboardData(CF_HDROP)
        if not hdrop:
            return []
        count = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
        paths: list[str] = []
        for idx in range(count):
            length = shell32.DragQueryFileW(hdrop, idx, None, 0)
            if length <= 0:
                continue
            buf = ctypes.create_unicode_buffer(length + 1)
            shell32.DragQueryFileW(hdrop, idx, buf, length + 1)
            paths.append(buf.value)
        return paths
    finally:
        user32.CloseClipboard()


def get_cursor_status() -> dict[str, object]:
    """Return current cursor coordinates, handle, and whether Windows shows a busy cursor."""
    ensure_dpi_aware()
    ci = CURSORINFO()
    ci.cbSize = ctypes.sizeof(CURSORINFO)
    if not user32.GetCursorInfo(ctypes.byref(ci)):
        x, y = get_cursor_pos()
        return {"x": x, "y": y, "flags": 0, "hcursor": 0, "is_busy": False}

    h_wait = user32.LoadCursorW(None, ctypes.c_void_p(IDC_WAIT_ID))
    h_busy = user32.LoadCursorW(None, ctypes.c_void_p(IDC_APPSTARTING_ID))
    cur = int(ci.hCursor or 0)
    busy_handles = {int(h) for h in (h_wait, h_busy) if h}
    return {
        "x": int(ci.ptScreenPos.x),
        "y": int(ci.ptScreenPos.y),
        "flags": int(ci.flags),
        "hcursor": cur,
        "is_busy": cur in busy_handles,
    }


def is_window_hung(hwnd: int) -> bool:
    """Return True if Windows considers the window thread unresponsive."""
    h = wintypes.HWND(hwnd)
    if not user32.IsWindow(h):
        raise ValueError(f"Window handle {hwnd} does not exist")
    return bool(user32.IsHungAppWindow(h))


def get_keyboard_layout(hwnd: int | None = None) -> dict[str, object]:
    """Return the active keyboard layout (LANGID + ISO/human tag) for `hwnd` or foreground window."""
    ensure_dpi_aware()
    target = wintypes.HWND(hwnd) if hwnd is not None else user32.GetForegroundWindow()
    tid = user32.GetWindowThreadProcessId(target, None) if target else 0
    hkl = int(user32.GetKeyboardLayout(tid) or 0)
    lang_id = hkl & 0xFFFF
    names = {0x0409: "en-US", 0x0419: "ru-RU", 0x0809: "en-GB", 0x0407: "de-DE"}
    return {
        "hwnd": int(target) if target else 0,
        "hkl": hex(hkl),
        "lang_id": f"{lang_id:04X}",
        "klid": f"{lang_id:08X}",
        "layout": names.get(lang_id, f"0x{lang_id:04X}"),
    }


_LAYOUT_ALIASES = {
    "en": "00000409",
    "en-us": "00000409",
    "eng": "00000409",
    "us": "00000409",
    "ru": "00000419",
    "ru-ru": "00000419",
    "rus": "00000419",
}


def set_keyboard_layout(layout: str, hwnd: int | None = None) -> dict[str, object]:
    """Switch active input language ('en', 'ru', or 8-hex KLID) for `hwnd` or foreground window."""
    ensure_dpi_aware()
    klid = _LAYOUT_ALIASES.get(layout.lower().strip(), layout.strip())
    if len(klid) == 4:
        klid = "0000" + klid
    hkl = user32.LoadKeyboardLayoutW(klid, KLF_ACTIVATE)
    if not hkl:
        raise ValueError(f"Could not load keyboard layout {layout!r} ({klid})")

    target = wintypes.HWND(hwnd) if hwnd is not None else user32.GetForegroundWindow()
    if target:
        user32.PostMessageW(target, WM_INPUTLANGCHANGEREQUEST, 0, int(hkl))
    user32.ActivateKeyboardLayout(hkl, 0)
    return {
        "requested": layout,
        "klid": klid.upper(),
        "hwnd": int(target) if target else 0,
        "hkl": hex(int(hkl)),
    }


def list_processes(name_contains: str | None = None) -> list[dict[str, object]]:
    """List running Windows processes via Toolhelp32 snapshot."""
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    needle = name_contains.lower().strip() if name_contains else None
    items: list[dict[str, object]] = []
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            exe = pe.szExeFile
            if not needle or needle in exe.lower():
                items.append(
                    {
                        "pid": int(pe.th32ProcessID),
                        "parent_pid": int(pe.th32ParentProcessID),
                        "threads": int(pe.cntThreads),
                        "name": exe,
                    }
                )
            ok = kernel32.Process32NextW(snap, ctypes.byref(pe))
    finally:
        kernel32.CloseHandle(snap)
    return items


def terminate_process(pid: int | None = None, name: str | None = None) -> dict[str, object]:
    """Terminate a process by PID or executable name (blocking current server PID)."""
    current_pid = os.getpid()
    pids: list[int] = []
    if pid is not None:
        pids.append(int(pid))
    elif name:
        low = name.lower().strip()
        for p in list_processes():
            pname = str(p["name"]).lower()
            if pname == low or pname == f"{low}.exe":
                pids.append(int(p["pid"]))
    else:
        raise ValueError("Provide either pid or name to terminate_process")

    if not pids:
        raise LookupError(f"No running process found matching pid={pid!r}, name={name!r}")

    PROCESS_TERMINATE = 0x0001
    killed: list[int] = []
    for target_pid in pids:
        if target_pid == current_pid or target_pid <= 4:
            continue
        handle = kernel32.OpenProcess(PROCESS_TERMINATE, False, target_pid)
        if not handle:
            continue
        try:
            if kernel32.TerminateProcess(handle, 1):
                killed.append(target_pid)
        finally:
            kernel32.CloseHandle(handle)
    return {"killed_pids": killed, "count": len(killed)}


def _token_elevated(process_handle: int) -> bool | None:
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(process_handle, 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
        return None
    try:
        value = wintypes.DWORD()
        needed = wintypes.DWORD()
        ok = advapi32.GetTokenInformation(
            token, 20, ctypes.byref(value), ctypes.sizeof(value), ctypes.byref(needed)  # TokenElevation
        )
        return bool(value.value) if ok else None
    finally:
        kernel32.CloseHandle(token)


def is_process_elevated(pid: int) -> bool | None:
    """True/False if the elevation of `pid` is readable, None when Windows denies the query."""
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        return _token_elevated(handle)
    finally:
        kernel32.CloseHandle(handle)


def is_input_blocked_by_elevation(hwnd: int) -> bool:
    """True when `hwnd` runs as administrator and this server does not (UIPI drops our input)."""
    if is_process_elevated(os.getpid()):
        return False
    pid = get_window_pid(hwnd)
    return pid > 0 and is_process_elevated(pid) is True


def root_window_from_point(x: int, y: int) -> int:
    """Top-level window under a screen point (0 if none)."""
    child = user32.WindowFromPoint(POINT(int(x), int(y)))
    return int(user32.GetAncestor(child, GA_ROOT) or 0)


def is_window_cloaked(hwnd: int) -> bool:
    if dwmapi is None:
        return False
    value = wintypes.DWORD(0)
    hr = dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(hwnd), wintypes.DWORD(14), ctypes.byref(value), ctypes.sizeof(value)
    )
    return hr == 0 and value.value != 0


def is_window_click_through(hwnd: int) -> bool:
    return bool(user32.GetWindowLongW(wintypes.HWND(hwnd), -20) & WS_EX_TRANSPARENT)
