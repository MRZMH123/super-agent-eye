"""Use a private, never activated Win32 desktop. Do not inject physical mouse input."""
import ctypes
from ctypes import wintypes
import os
import threading
import time
import unittest
from unittest.mock import patch
import uuid

from worktime.reminder import show_until_click


@unittest.skipUnless(os.name == "nt", "Windows desktop only")
class NativeReminderTests(unittest.TestCase):
    def test_window_is_click_through_and_callback_forwards_input(self):
        user = ctypes.WinDLL("user32", use_last_error=True)
        user.CreateDesktopW.restype = ctypes.c_void_p
        name = "SuperAgentEyeTest-" + uuid.uuid4().hex
        desktop = user.CreateDesktopW(name, None, None, 0, 0x10000000, None)
        if not desktop:
            self.skipTest("此用户会话不允许创建隔离桌面。")
        desk = ctypes.c_void_p(desktop)
        self.addCleanup(user.CloseDesktop, desk)
        cancel = threading.Event()
        values, forwarded, callback = [], [], []
        dll_loader = ctypes.WinDLL

        # Keep real registration and real window creation. Deliver the event straight
        # to the registered observer without moving or clicking the user's mouse.
        def intercept_install(*args):
            f = user.SetWindowsHookExW
            f.argtypes, f.restype = intercept_install.argtypes, intercept_install.restype
            hook = f(*args)
            callback.append(args[1])
            return hook

        def next_hook(_handle, code, message, data):
            forwarded.append((code, message))
            return 0

        class UserAPI:
            SetWindowsHookExW = staticmethod(intercept_install)
            CallNextHookEx = staticmethod(next_hook)
            def __getattr__(self, key):
                return getattr(user, key)

        def loader(name, **kw):
            return UserAPI() if name == "user32" else dll_loader(name, **kw)

        def worker():
            try:
                if not user.SetThreadDesktop(desk):
                    raise ctypes.WinError(ctypes.get_last_error())
                values.append(show_until_click(cancel))
            except BaseException as error:
                values.append(error)

        found = []
        wnd_enum = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        @wnd_enum
        def capture(hwnd, _):
            if user.IsWindowVisible(ctypes.c_void_p(hwnd)):
                found.append(ctypes.c_void_p(hwnd))
            return True

        with patch("worktime.reminder.ctypes.WinDLL", loader):
            thread = threading.Thread(target=worker)
            thread.start()
            try:
                deadline = time.monotonic() + 3
                while not found and thread.is_alive() and time.monotonic() < deadline:
                    user.EnumDesktopWindows(desk, capture, 0)
                    time.sleep(.02)
                self.assertTrue(found and callback, str(values))
                ex_style = user.GetWindowLongW(found[0], -20)
                self.assertTrue(ex_style & 0x00080000 and ex_style & 0x20 and ex_style & 0x08000000)
                titles = []
                @wnd_enum
                def child_text(hwnd, _):
                    buffer = ctypes.create_unicode_buffer(80)
                    user.GetWindowTextW(ctypes.c_void_p(hwnd), buffer, 80)
                    titles.append(buffer.value)
                    return True
                user.EnumChildWindows(found[0], child_text, 0)
                self.assertIn("请您适当休息", titles)
                callback[0](0, 0x0200, 0)  # moving the mouse must keep the notice alive
                time.sleep(.10)
                self.assertTrue(thread.is_alive())
                self.assertEqual(callback[0](0, 0x0201, 0), 0)  # new button press
                thread.join(2)
                self.assertEqual(values, [True])
                self.assertEqual(forwarded[-2:], [(0, 0x0200), (0, 0x0201)])
            finally:
                cancel.set()
                thread.join(2)
