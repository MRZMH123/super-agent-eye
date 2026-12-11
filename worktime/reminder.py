"""Windows click-through reminder. No mouse coordinates or events are recorded."""
import ctypes
from ctypes import wintypes
import os


def show_until_click(cancel):
    """Return True only when a new desktop mouse button press dismisses the notice."""
    if os.name != "nt":
        raise RuntimeError("桌面休息提醒需要 Windows 交互桌面。")
    user = ctypes.WinDLL("user32", use_last_error=True)
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = ctypes.c_void_p
    ssize = ctypes.c_ssize_t
    uint, dword, integer = wintypes.UINT, wintypes.DWORD, ctypes.c_int
    text = wintypes.LPCWSTR
    hook_proc = ctypes.WINFUNCTYPE(ssize, integer, ctypes.c_size_t, ssize)

    def winfn(dll, name, result, *args):
        f = getattr(dll, name)
        f.restype = result
        f.argtypes = args
        return f

    create = winfn(user, "CreateWindowExW", handle, dword, text, text, dword,
                   integer, integer, integer, integer, handle, handle, handle, handle)
    display = winfn(user, "SetWindowPos", wintypes.BOOL, handle, handle, integer, integer,
                    integer, integer, uint)
    opacity = winfn(user, "SetLayeredWindowAttributes", wintypes.BOOL, handle, dword, ctypes.c_ubyte, dword)
    next_hook = winfn(user, "CallNextHookEx", ssize, handle, integer, ctypes.c_size_t, ssize)
    install = winfn(user, "SetWindowsHookExW", handle, integer, hook_proc, handle, dword)
    uninstall = winfn(user, "UnhookWindowsHookEx", wintypes.BOOL, handle)
    peek = winfn(user, "PeekMessageW", wintypes.BOOL, ctypes.POINTER(wintypes.MSG), handle, uint, uint, uint)
    dispatch = winfn(user, "DispatchMessageW", ssize, ctypes.POINTER(wintypes.MSG))
    destroy = winfn(user, "DestroyWindow", wintypes.BOOL, handle)
    send = winfn(user, "SendMessageW", ssize, handle, uint, ctypes.c_size_t, ssize)
    create_font = winfn(gdi, "CreateFontW", handle, *(integer,) * 5, *(dword,) * 8, text)
    delete_object = winfn(gdi, "DeleteObject", wintypes.BOOL, handle)
    module = winfn(kernel, "GetModuleHandleW", handle, text)(None)

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("size", dword), ("monitor", wintypes.RECT),
                    ("work", wintypes.RECT), ("flags", dword)]

    foreground = winfn(user, "GetForegroundWindow", handle)()
    screen = winfn(user, "MonitorFromWindow", handle, handle, dword)(foreground, 1)
    info = MonitorInfo()
    info.size = ctypes.sizeof(info)
    if not winfn(user, "GetMonitorInfoW", wintypes.BOOL, handle, ctypes.POINTER(MonitorInfo))(screen, ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())

    bounds = info.work
    width, height = min(400, bounds.right - bounds.left), 118
    x = (bounds.left + bounds.right - width) // 2
    y = (bounds.top + bounds.bottom - height) // 2
    # Layered + transparent passes the original click through even over the notice.
    # NOACTIVATE / SWP_NOACTIVATE keep the user's active document and keyboard focus.
    ex_style = 0x00080000 | 0x00000020 | 0x08000000 | 0x00000080 | 0x00000008
    window = create(ex_style, "STATIC", "", 0x80000000 | 0x00800000,
                    x, y, width, height, None, None, module, None)
    if not window:
        raise ctypes.WinError(ctypes.get_last_error())
    hook = font = hint_font = None
    clicked = False

    @hook_proc
    def observe(code, message, data):
        nonlocal clicked
        if code >= 0 and message in (0x0201, 0x0204, 0x0207, 0x020B):
            clicked = True
        # The hook only signals the reminder loop; never swallow the event.
        return next_hook(None, code, message, data)

    try:
        # Two static text children, no focus or tab stops. Destroyed with the parent.
        title = create(0, "STATIC", "请您适当休息", 0x50000001, 0, 18, width - 2, 44,
                       window, None, module, None)
        hint = create(0, "STATIC", "点击屏幕任意位置关闭提醒", 0x50000001, 0, 72, width - 2, 30,
                      window, None, module, None)
        font = create_font(-28, 0, 0, 0, 600, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
        hint_font = create_font(-16, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
        if font and title:
            send(title, 0x0030, font, 1)
        if hint_font and hint:
            send(hint, 0x0030, hint_font, 1)
        if not opacity(window, 0, 255, 2):
            raise ctypes.WinError(ctypes.get_last_error())
        hook = install(14, observe, module, 0)  # WH_MOUSE_LL
        if not hook:
            raise ctypes.WinError(ctypes.get_last_error())
        if not display(window, handle(-1), x, y, width, height, 0x0040 | 0x0010):
            raise ctypes.WinError(ctypes.get_last_error())
        msg = wintypes.MSG()
        while not cancel.is_set():
            while peek(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message not in (0x0010, 0x0012):  # WM_CLOSE / WM_QUIT
                    dispatch(ctypes.byref(msg))
            if clicked:
                return True
            cancel.wait(0.02)
        return False
    finally:
        if hook:
            uninstall(hook)
        destroy(window)
        if font:
            delete_object(font)
        if hint_font:
            delete_object(hint_font)
