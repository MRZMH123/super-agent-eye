"""Start one local application server and open its browser UI after startup."""

import argparse
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
import webbrowser


ROOT = Path(__file__).resolve().parents[1]
STATE = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "SuperAgentEye"
RECORD = STATE / "application.instance.json"


@contextmanager
def single_instance():
    import msvcrt

    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "application.lock").open("a+b") as lock:
        # Windows releases the byte-range lock even when the process is terminated.
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise RuntimeError("已有应用占用服务。若仍在使用旧版，请先关闭旧版启动窗口。") from error
        yield


def request(record, path, *, stop=False):
    connection = http.client.HTTPConnection("127.0.0.1", record["port"], timeout=1.5)
    try:
        if stop:
            connection.request("POST", path, body=b"{}", headers={
                "Content-Type": "application/json", "X-SAE-Stop-Token": record["stopToken"]})
        else:
            connection.request("GET", path)
        response = connection.getresponse()
        if response.status != 200:
            return {}
        return json.loads(response.read(8192))
    finally:
        connection.close()


def active_instance():
    try:
        record = json.loads(RECORD.read_text(encoding="utf-8"))
        if not isinstance(record["port"], int) or not 0 < record["port"] < 65536 or not record["instance"]:
            return None
        info = request(record, "/api/health")
        if info.get("service") == "super-agent-eye-app" and info.get("instance") == record["instance"]:
            return record
    except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
        pass
    return None


def serve(port):

    sys.path.insert(0, str(ROOT))
    sys.dont_write_bytecode = True
    import uvicorn
    from backend.main import app

    with single_instance(), socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind(("127.0.0.1", port))
        except OSError as error:
            raise RuntimeError(f"无法使用端口 {port}，请运行 Start.cmd --port 8767 选择其他端口。") from error
        listener.listen()
        port = listener.getsockname()[1]
        url = f"http://127.0.0.1:{port}/"

        record = {"port": port, "pid": os.getpid(), "instance": secrets.token_hex(16),
                  "stopToken": secrets.token_urlsafe(32)}
        class LocalServer(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets=sockets)
                if self.started:
                    tmp = RECORD.with_suffix(".tmp")
                    tmp.write_text(json.dumps(record), encoding="utf-8")
                    tmp.replace(RECORD)
                    print(f"Super Agent Eye   {url}\n按 Ctrl+C 停止后台服务。", flush=True)

        config = uvicorn.Config(app, host="127.0.0.1", port=port,
                                proxy_headers=False, access_log=False, ws="none", log_level="warning")
        server = LocalServer(config)
        app.state.instance = record["instance"]
        app.state.stop_token = record["stopToken"]
        app.state.stop_service = lambda: setattr(server, "should_exit", True)
        try:
            server.run(sockets=[listener])
        finally:
            RECORD.unlink(missing_ok=True)
        if not server.started:
            raise RuntimeError("本地应用启动失败，请检查上方错误信息。")


def desktop(port, open_browser):
    record = active_instance()
    if not record:
        STATE.mkdir(parents=True, exist_ok=True)
        log_path = STATE / "startup.log"
        with log_path.open("ab") as log:
            # Separate standard handles and a new process group let Explorer/Start.cmd exit.
            proc = subprocess.Popen([sys.executable, "-X", "utf8", "-B", __file__, "--no-browser",
                                     "--port", str(port)], cwd=ROOT, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=log, close_fds=True,
                                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            record = active_instance()
            if record:
                break
            if proc.poll() is not None:
                break
            time.sleep(.15)
        if not record:
            raise RuntimeError(f"服务未就绪。请检查是否已关闭旧版服务，查看启动日志 {log_path}。")
    url = f"http://127.0.0.1:{record['port']}/app/"
    print(f"工作台 {url}   双击 Stop.cmd 可关闭服务。", flush=True)
    if open_browser and not webbrowser.open(url):
        print(f"请在浏览器中打开 {url}。")


def stop():
    record = active_instance()
    if not record:
        print("没有检测到运行中的新版服务。")
        return
    # Obtain a wait-only process handle while the responding instance is still alive.
    # This also waits for Windows to release the log and camera/runtime DLL handles.
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x00100000, False, record.get("pid", 0))
    try:
        if not request(record, "/api/service/stop", stop=True).get("stopping"):
            raise RuntimeError("服务未接受关闭请求。")
        if handle:
            if kernel.WaitForSingleObject(handle, 15000) != 0:
                raise RuntimeError("服务仍在关闭，请稍后再试。")
        else:
            deadline = time.monotonic() + 15
            while RECORD.exists() and time.monotonic() < deadline:
                time.sleep(.15)
            if RECORD.exists():
                raise RuntimeError("服务仍在关闭，请稍后再试。")
    finally:
        if handle:
            kernel.CloseHandle(handle)
    print("本机服务已关闭。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766, help="loopback port; 0 selects a free port")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--no-browser", action="store_true", help="run in the foreground without a browser")
    mode.add_argument("--background", action="store_true", help="run separately without opening a browser")
    mode.add_argument("--stop", action="store_true", help="stop the running local service")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("port must be in 0..65535")
    if args.stop:
        stop()
    elif args.no_browser:
        serve(args.port)
    else:
        desktop(args.port, not args.background)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
