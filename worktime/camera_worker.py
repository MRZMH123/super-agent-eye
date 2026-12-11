"""Driver subprocess. Its stdout carries only bounded BGR frames and control records."""
import ctypes
import os
import sys
import threading


MAX_PIXELS = 1920 * 1080


def _exit_with_parent(parent_pid):
    # A blocked camera open/read cannot notice EOF. Also watch the lifetime of
    # the actual parent process on Windows so a killed service releases its camera.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32)
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x00100000, False, parent_pid)  # SYNCHRONIZE
    if not handle or os.getppid() != parent_pid:
        os._exit(0)
    kernel.WaitForSingleObject(ctypes.c_void_p(handle), ctypes.c_uint32(0xFFFFFFFF))
    os._exit(0)


def run(backend, parent_pid):
    if os.name == "nt":
        ctypes.windll.kernel32.SetErrorMode(3)  # never display a native crash dialog
        threading.Thread(target=_exit_with_parent, args=(parent_pid,), daemon=True).start()
    import cv2
    import numpy as np

    output = sys.stdout.buffer
    backend_id = {"DirectShow": cv2.CAP_DSHOW, "MediaFoundation": cv2.CAP_MSMF, "default": cv2.CAP_ANY}[backend]
    cap = None
    try:
        cap = cv2.VideoCapture(0, backend_id)
        if not cap.isOpened():
            raise RuntimeError("设备未打开")
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        while sys.stdin.buffer.readline(8) == b"R\n":
            ok, frame = cap.read()
            if not ok or frame is None or frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3:
                raise RuntimeError("设备没有返回 BGR 画面")
            h, w = frame.shape[:2]
            if w * h > MAX_PIXELS:
                scale = (MAX_PIXELS / (w * h)) ** .5
                frame = cv2.resize(frame, (max(1, int(w * scale)), max(1, int(h * scale))),
                                   interpolation=cv2.INTER_AREA)
                h, w = frame.shape[:2]
            output.write(f"F {w} {h}\n".encode("ascii"))
            output.write(memoryview(np.ascontiguousarray(frame)).cast("B"))
            output.flush()
    except (BrokenPipeError, OSError):
        # The parent may have stopped while a driver was opening.
        return
    except Exception as exc:
        message = str(exc).replace("\n", " ").replace("\r", " ")[:160]
        output.write(b"E " + message.encode("utf-8", errors="replace") + b"\n")
        output.flush()
    finally:
        if cap is not None:
            cap.release()


if __name__ == "__main__":
    run(sys.argv[1], int(sys.argv[2]))
