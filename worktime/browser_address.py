"""Read the active browser's address control through Windows UI Automation."""
import os
from pathlib import Path
import queue
import subprocess
import threading
import time


# This worker uses Windows' bundled .NET UIAutomationClient. It visits browser
# controls only, skips document subtrees and never requests the focused input.
# A separate process gives even a hung accessibility provider a hard deadline.
_PROBE = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$type = [Windows.Automation.ControlType]
$containers = @($type::Window, $type::Pane, $type::Custom, $type::Group, $type::ToolBar, $type::ComboBox)
$walker = [Windows.Automation.TreeWalker]::ControlViewWalker
function Read-Address($window) {
    $root = [Windows.Automation.AutomationElement]::FromHandle([IntPtr]$window)
    if (!$root) { return }
    $pending = New-Object 'Collections.Generic.LinkedList[Windows.Automation.AutomationElement]'
    [void]$pending.AddLast($root)
    $visited = 0
    while ($pending.Count -and $visited -lt 140) {
        $element = $pending.First.Value
        $pending.RemoveFirst()
        $visited++
        $current = $element.Current
        if ($current.ControlType -eq $type::Edit) {
            if ($current.IsPassword -or $current.HasKeyboardFocus -or $current.IsOffscreen) { continue }
            if ($current.AutomationId -notin @('addressEditBox', 'urlbar-input', 'omnibox') -and
                $current.ClassName -notmatch 'OmniboxView') {
                if ($current.Name -notmatch '^(Address and search bar|Search or enter (a )?(web )?address|地址和搜索栏|地址和搜尋列|地址栏和搜索栏|地址栏)$') { continue }
                $ancestor = $walker.GetParent($element)
                for ($depth = 0; $ancestor -and $depth -lt 9; $depth++) {
                    if ($ancestor.Current.ControlType -in @($type::ToolBar, $type::Window)) { break }
                    $ancestor = $walker.GetParent($ancestor)
                }
                if (!$ancestor -or $ancestor.Current.ControlType -ne $type::ToolBar) { continue }
            }
            $pattern = $null
            if ($element.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$pattern)) {
                $address = $pattern.Current.Value.Trim()
                if ($address -match '^(?:[a-z]:[\\/]|file://)') {
                    $path = if ($address -match '^file://') {
                        ([uri]$address).LocalPath
                    } else {
                        [uri]::UnescapeDataString(($address -split '[?#]', 2)[0])
                    }
                    $leaf = [IO.Path]::GetFileName($path)
                    if ($leaf -and [IO.Path]::HasExtension($leaf)) { return 'file' + [char]9 + $leaf }
                } elseif ($address -and $address -notmatch '\s') {
                    if ($address -notmatch '^[a-z][a-z0-9+.-]*://') { $address = 'https://' + $address }
                    $uri = $null
                    if ([uri]::TryCreate($address, [UriKind]::Absolute, [ref]$uri) -and
                        $uri.Scheme -in @('https','http') -and $uri.HostNameType -in @('Dns','IPv4','IPv6')) {
                        return 'website' + [char]9 + $uri.IdnHost.ToLowerInvariant()
                    }
                }
            }
            return
        }
        if ($containers -notcontains $current.ControlType) { continue }
        $child = $walker.GetFirstChild($element)
        for ($i = 0; $child -and $i -lt 180; $i++) {
            $role = $child.Current.ControlType
            if ($role -eq $type::ToolBar -or $role -eq $type::Edit) {
                [void]$pending.AddFirst($child)
            } elseif ($containers -contains $role) {
                [void]$pending.AddLast($child)
            }
            $child = $walker.GetNextSibling($child)
        }
    }
}
[Console]::WriteLine('ready')
while (($request = [Console]::ReadLine()) -ne $null) {
    try { $reply = Read-Address ([long]$request) } catch { $reply = '' }
    [Console]::WriteLine([string]$reply)
}
"""


def _receive(pipe, replies):
    for line in pipe:
        replies.put(line.decode('utf-8', errors='replace').rstrip('\r\n'))
    replies.put(None)


class BrowserAddress:
    def __init__(self):
        self.process = None
        self.ready = False
        self.retry_at = 0.0

    def read(self, hwnd):
        if time.monotonic() < self.retry_at:
            return None
        try:
            if self.process is None:
                system = Path(os.environ['SystemRoot']) / 'System32' / 'WindowsPowerShell' / 'v1.0'
                self.process = subprocess.Popen(
                    [str(system / 'powershell.exe'), '-NoProfile', '-NonInteractive', '-Command', _PROBE],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                self.replies = queue.Queue()
                threading.Thread(target=_receive, args=(self.process.stdout, self.replies),
                                 name='browser-address-reply', daemon=True).start()
                self.launched = time.monotonic()
            if not self.ready:
                try:
                    initialized = self.replies.get_nowait()
                except queue.Empty:
                    if time.monotonic() - self.launched < 5:
                        return None
                    raise TimeoutError
                if initialized != 'ready':
                    raise OSError
                self.ready = True
            self.process.stdin.write(f'{int(hwnd)}\n'.encode('ascii'))
            self.process.stdin.flush()
            reply = self.replies.get(timeout=1.0)
            if reply is None:
                raise OSError
            kind, _, name = reply.partition('\t')
            if kind in ('website', 'file') and name and name.isprintable():
                return kind, name[:255]
        except (OSError, KeyError, queue.Empty):
            self.close()
            self.retry_at = time.monotonic() + 10
        return None

    def close(self):
        proc, self.process = self.process, None
        self.ready = False
        if proc:
            proc.kill()
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()
