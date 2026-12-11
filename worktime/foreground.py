"""On-demand observations of the Windows foreground window for a consented session."""
import ctypes
from ctypes import wintypes
import ntpath
import os
import re

from .browser_address import BrowserAddress


_BROWSERS = {
    "chrome": "Google Chrome", "msedge": "Microsoft Edge", "firefox": "Mozilla Firefox",
    "brave": "Brave", "vivaldi": "Vivaldi", "opera": "Opera", "360chrome": "360 极速浏览器",
    "360se": "360 安全浏览器", "qqbrowser": "QQ 浏览器",
}
_OFFICE = {
    "winword": "Microsoft Word", "excel": "Microsoft Excel", "powerpnt": "Microsoft PowerPoint",
    "wps": "WPS 文字", "et": "WPS 表格", "wpp": "WPS 演示",
}
_EDITORS = {
    **_OFFICE, "notepad": "记事本", "notepad++": "Notepad++", "code": "Visual Studio Code",
    "code - insiders": "Visual Studio Code Insiders", "cursor": "Cursor",
    "acrord32": "Adobe Acrobat Reader", "acrobat": "Adobe Acrobat",
    "sumatrapdf": "SumatraPDF", "sublime_text": "Sublime Text",
}
_APPLICATIONS = {
    **_BROWSERS, **_EDITORS, "explorer": "文件资源管理器", "windowsterminal": "Windows 终端",
    "devenv": "Visual Studio", "wechat": "微信", "weixin": "微信", "dingtalk": "钉钉",
    "feishu": "飞书", "outlook": "Microsoft Outlook",
}
_DIVIDER = re.compile(r"\s+[-–—]\s+")
_OFFICE_SUFFIX = re.compile(r"^(?:Microsoft (?:365 )?)?(?:Word|Excel|PowerPoint)\b|^WPS\b", re.I)
_FILE_SUFFIX = re.compile(r"\.[\w+-]{1,12}$")


def document_name(program, caption):
    """Use the document segment from known editors, stripping paths and product labels."""
    caption = caption.lstrip("*●• ").strip()
    segments = _DIVIDER.split(caption)
    if program in _OFFICE:
        product = next((i for i, part in enumerate(segments[1:], 1) if _OFFICE_SUFFIX.match(part)), None)
        stem = " - ".join(segments[:product]) if product is not None else caption
    elif program in ("code", "code - insiders", "cursor", "sublime_text"):
        # Default titles have a document, optional workspace, then product.
        # Preserve dividers within filenames, stopping before the workspace.
        boundary = next((i for i, part in enumerate(segments) if _FILE_SUFFIX.search(part)), 0)
        stem = " - ".join(segments[:boundary + 1])
    else:
        stem = " - ".join(segments[:-1]) if len(segments) > 1 else caption
    stem = re.sub(r"\s*(?:\[只读\]|\[Read-Only\]|\[兼容模式\]|\[Compatibility Mode\])\s*$", "", stem, flags=re.I)
    name = ntpath.basename(stem).strip()
    if not name or not name.isprintable() or any(c in name for c in '<>:"|?*') or len(name) > 255:
        return None
    if _FILE_SUFFIX.search(name) or name in ("Dockerfile", "Makefile", "LICENSE", "README"):
        return name
    # Word, Excel and PowerPoint can hide extensions in the title even for saved files.
    if program in _OFFICE and product is not None:
        return name
    return None


class ForegroundReader:
    supported = os.name == "nt"

    def __init__(self):
        self.browser = BrowserAddress()
        if self.supported:
            self.user = ctypes.WinDLL("user32", use_last_error=True)
            self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            self.user.GetForegroundWindow.argtypes = []
            self.user.GetForegroundWindow.restype = wintypes.HWND
            self.user.GetShellWindow.argtypes = []
            self.user.GetShellWindow.restype = wintypes.HWND
            self.user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            self.user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            self.kernel.OpenProcess.restype = wintypes.HANDLE
            self.kernel.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
            ]
            self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]

    def read(self):
        if not self.supported:
            raise OSError("桌面活动统计需要 Windows 交互桌面。")
        hwnd = self.user.GetForegroundWindow()
        if not hwnd or hwnd == self.user.GetShellWindow():
            return None
        pid = wintypes.DWORD()
        if not self.user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
            return None
        process = self.kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            if ctypes.get_last_error() == 5:
                raise OSError("系统限制读取当前应用，切换窗口后将自动重试。")
            return None
        try:
            path = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(path))
            if not self.kernel.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(length)):
                return None
            executable = ntpath.splitext(ntpath.basename(path.value))[0]
        finally:
            self.kernel.CloseHandle(process)
        program = executable.casefold()
        if not program or program in ("lockapp", "logonui"):
            return None
        app = _APPLICATIONS.get(program, executable)
        kind, name = "app", app
        if program in _BROWSERS:
            kind, name = self.browser.read(hwnd) or ("app", app)
        elif program in _EDITORS:
            title = ctypes.create_unicode_buffer(1024)
            if self.user.GetWindowTextW(hwnd, title, len(title)):
                document = document_name(program, title.value)
                if document:
                    kind, name = "file", document
        if self.user.GetForegroundWindow() != hwnd:
            return None
        return {"app": app, "kind": kind, "name": name}

    def close(self):
        self.browser.close()
