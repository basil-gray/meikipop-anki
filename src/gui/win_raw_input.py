# src/gui/win_raw_input.py
"""Windows only: read the mouse wheel through Raw Input instead of a low-level mouse hook.

A low-level hook (what pynput's mouse.Listener installs) makes every cursor movement in the whole
system wait on a Python callback, so the cursor stutters whenever another thread holds the GIL.
Raw input is delivered as WM_INPUT messages after the fact and never holds up the cursor.
"""
import ctypes
from ctypes import wintypes

WM_INPUT = 0x00FF

_RID_INPUT = 0x10000003
_RIM_TYPEMOUSE = 0
_RIDEV_REMOVE = 0x00000001
_RIDEV_INPUTSINK = 0x00000100  # receive input even when the window is not in the foreground
_RI_MOUSE_WHEEL = 0x0400
_WHEEL_DELTA = 120

_HID_USAGE_PAGE_GENERIC = 0x01
_HID_USAGE_GENERIC_MOUSE = 0x02


class _RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wintypes.USHORT),
                ("usUsage", wintypes.USHORT),
                ("dwFlags", wintypes.DWORD),
                ("hwndTarget", wintypes.HWND)]


class _RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", wintypes.DWORD),
                ("dwSize", wintypes.DWORD),
                ("hDevice", wintypes.HANDLE),
                ("wParam", wintypes.WPARAM)]


class _RAWMOUSE(ctypes.Structure):
    # usButtonFlags/usButtonData live in a union that starts on a 4-byte boundary
    _fields_ = [("usFlags", wintypes.USHORT),
                ("_pad", wintypes.USHORT),
                ("usButtonFlags", wintypes.USHORT),
                ("usButtonData", ctypes.c_short),
                ("ulRawButtons", wintypes.ULONG),
                ("lLastX", wintypes.LONG),
                ("lLastY", wintypes.LONG),
                ("ulExtraInformation", wintypes.ULONG)]


class _RAWINPUT(ctypes.Structure):
    _fields_ = [("header", _RAWINPUTHEADER),
                ("mouse", _RAWMOUSE),
                ("_spare", ctypes.c_byte * 32)]  # room for the larger keyboard/HID variants


_user32 = ctypes.WinDLL("user32", use_last_error=True)

_RegisterRawInputDevices = _user32.RegisterRawInputDevices
_RegisterRawInputDevices.argtypes = [ctypes.POINTER(_RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT]
_RegisterRawInputDevices.restype = wintypes.BOOL

_GetRawInputData = _user32.GetRawInputData
_GetRawInputData.argtypes = [wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p,
                             ctypes.POINTER(wintypes.UINT), wintypes.UINT]
_GetRawInputData.restype = wintypes.UINT

_HEADER_SIZE = ctypes.sizeof(_RAWINPUTHEADER)
_POINTER_MASK = (1 << (8 * ctypes.sizeof(ctypes.c_void_p))) - 1
_buffer = _RAWINPUT()  # only touched from the GUI thread


def _register(flags, hwnd) -> bool:
    device = _RAWINPUTDEVICE(_HID_USAGE_PAGE_GENERIC, _HID_USAGE_GENERIC_MOUSE, flags, hwnd)
    return bool(_RegisterRawInputDevices(ctypes.byref(device), 1, ctypes.sizeof(_RAWINPUTDEVICE)))


def start_mouse_capture(hwnd: int) -> bool:
    """Deliver WM_INPUT for the mouse to hwnd, whichever window has focus."""
    return _register(_RIDEV_INPUTSINK, hwnd)


def stop_mouse_capture() -> bool:
    return _register(_RIDEV_REMOVE, None)


def wheel_steps_from_msg(message_ptr: int):
    """Given a pointer to a native MSG, return the wheel movement in notches (positive = up/away)
    if it is a WM_INPUT wheel event, otherwise None."""
    msg = wintypes.MSG.from_address(message_ptr)
    if msg.message != WM_INPUT:
        return None
    size = wintypes.UINT(ctypes.sizeof(_buffer))
    handle = msg.lParam & _POINTER_MASK  # LPARAM is signed, HRAWINPUT is a pointer
    read = _GetRawInputData(handle,_RID_INPUT, ctypes.byref(_buffer), ctypes.byref(size), _HEADER_SIZE)
    if read == 0xFFFFFFFF or read == 0:
        return None
    if _buffer.header.dwType != _RIM_TYPEMOUSE or not (_buffer.mouse.usButtonFlags & _RI_MOUSE_WHEEL):
        return None
    return _buffer.mouse.usButtonData / _WHEEL_DELTA
