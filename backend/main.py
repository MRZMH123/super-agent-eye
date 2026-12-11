import mimetypes
import json
import math
import os
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr, StrictBool
from starlette.datastructures import Headers, MutableHeaders

from .credentials import load_amap_key, load_key
from .deepseek import MODELS, ProviderError, answer_question, locate_regions
from .encyclopedia import Encyclopedia
from . import navigation


ROOT = Path(__file__).resolve().parents[1]
BODY_LIMIT = 9 * 1024 * 1024
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("application/wasm", ".wasm")


class LocalOnly:
    """Restrict browser callers to the local app and bound incoming image data."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        host = headers.get("host", "")
        method = scope["method"]
        api = scope["path"].startswith("/api/")

        async def reject(code, text):
            await JSONResponse({"detail": text}, status_code=code)(scope, receive, send)

        if not re.fullmatch(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?", host):
            return await reject(403, "仅支持本机访问。")
        if api and (headers.get("origin", "http://" + host) != "http://" + host
                    or headers.get("sec-fetch-site") == "cross-site"):
            return await reject(403, "请从本机应用页面发起请求。")
        if method == "POST" and api:
            audio = scope["path"] == "/api/speech/transcribe"
            expected = "audio/wav" if audio else "application/json"
            if headers.get("content-type", "").split(";")[0].strip().lower() != expected:
                return await reject(415, "请求须使用 " + expected + "。")
            if audio:
                from .speech import MAX_WAV_BYTES
                limit = MAX_WAV_BYTES
            else:
                limit = BODY_LIMIT if scope["path"] in {
                    "/api/solve", "/api/regions", "/api/encyclopedia", "/api/encyclopedia/preview",
                    "/api/encyclopedia/identify",
                } else 65536
            too_large = "录音过长，单次最多 60 秒。" if audio else "请求内容过大。"
            length = headers.get("content-length")
            if length is not None and (not length.isdecimal() or int(length) > limit):
                return await reject(413, too_large)
            data = bytearray()
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                data.extend(message.get("body", b""))
                if len(data) > limit:
                    return await reject(413, too_large)
                if not message.get("more_body"):
                    break
            original = receive
            replay = True

            async def buffered():
                nonlocal replay
                if replay:
                    replay = False
                    return {"type": "http.request", "body": bytes(data), "more_body": False}
                return await original()
            receive = buffered

        async def response(message):
            if message["type"] == "http.response.start":
                out = MutableHeaders(scope=message)
                out["X-Content-Type-Options"] = "nosniff"
                out["X-Frame-Options"] = "DENY"
                out["Cross-Origin-Resource-Policy"] = "same-origin"
                if api:
                    out["Cache-Control"] = "no-store"
                elif scope["path"].startswith("/app/"):
                    # The desktop updater replaces HTML and ES modules at stable URLs.
                    out["Cache-Control"] = "no-cache"
            await send(message)
        await self.app(scope, receive, response)


class Question(BaseModel):
    question: str = Field(default="", max_length=24000)
    image: str | None = Field(default=None, max_length=BODY_LIMIT)
    model: Literal["flash", "pro"] = "flash"


class KeyUpdate(BaseModel):
    apiKey: SecretStr


class WorkStart(BaseModel):
    activityConsent: StrictBool = False


class Regions(BaseModel):
    scene: Literal["solve"]
    image: str = Field(min_length=1, max_length=BODY_LIMIT)


class EncyclopediaCrop(BaseModel):
    image: str = Field(min_length=1, max_length=BODY_LIMIT)


class PreviewCrop(EncyclopediaCrop):
    ticket: str = Field(min_length=1, max_length=100)


class MaskBox(BaseModel):
    left: int = Field(ge=0, le=512, strict=True)
    top: int = Field(ge=0, le=512, strict=True)
    right: int = Field(ge=1, le=512, strict=True)
    bottom: int = Field(ge=1, le=512, strict=True)


class ConsentedCrop(PreviewCrop):
    consent: StrictBool
    useLocalModel: StrictBool = False
    question: str = Field(default="", max_length=8000)
    masks: list[MaskBox] = Field(default_factory=list, max_length=32)


class CatalogQuestion(BaseModel):
    context: str = Field(default="", max_length=16000)
    question: str = Field(min_length=1, max_length=8000)
    model: Literal["flash", "pro"] = "flash"


class DemoFrame(BaseModel):
    status: Literal["tracking", "stopped"]
    frame: dict | None


def finite_number(value):
    return type(value) in (int, float) and -1e308 <= value <= 1e308 and math.isfinite(value)


def valid_demo_frame(frame):
    if not isinstance(frame, dict) or not finite_number(frame.get("timestampMs")) or "pointer" not in frame:
        return False
    hands = frame.get("hands")
    if not isinstance(hands, list) or len(hands) > 2:
        return False
    for hand in hands:
        points = hand.get("landmarks") if isinstance(hand, dict) else None
        if not isinstance(points, list) or len(points) != 21:
            return False
        if not all(isinstance(p, dict) and all(finite_number(p.get(c)) for c in "xyz") for p in points):
            return False
    return True


def default_monitor():
    from worktime import WorkMonitor
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    directory = Path(os.environ.get("SAE_DATA_DIR") or base / "SuperAgentEye")
    return WorkMonitor(data_dir=directory)


def create_app(monitor_factory=default_monitor, key_loader=load_key, answerer=answer_question,
               amap_key_loader=load_amap_key):
    @asynccontextmanager
    async def lifespan(app):
        app.state.monitor = monitor_factory()
        app.state.key = key_loader()
        app.state.amap_key = amap_key_loader()
        try:
            yield
        finally:
            app.state.monitor.close()
            app.state.key = ""
            app.state.amap_key = ""

    app = FastAPI(title="Super Agent Eye", version="1.0.0", docs_url=None, redoc_url=None,
                  lifespan=lifespan)
    app.add_middleware(LocalOnly)
    model_slots = threading.BoundedSemaphore(3)
    navigation_slots = threading.BoundedSemaphore(3)
    encyclopedia = Encyclopedia()
    review_slot = threading.BoundedSemaphore(1)
    frame_lock = threading.Lock()
    snapshot = {"schemaVersion": 1, "status": "idle", "frame": None, "receivedAt": None, "sequence": 0}
    last_frame_at = 0.0

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, exc):
        # Pydantic errors can contain the submitted image or credential.
        return JSONResponse({"detail": "输入格式无效，请检查后重试。"}, status_code=422)

    @app.get("/")
    def home():
        return RedirectResponse("/app/", status_code=302)

    @app.get("/api/health")
    def health():
        return {"service": "super-agent-eye-app", "status": "ok", "version": 1,
                "instance": getattr(app.state, "instance", None)}

    @app.post("/api/service/stop", include_in_schema=False)
    def stop_service(request: Request):
        expected = getattr(app.state, "stop_token", "")
        token = request.headers.get("x-sae-stop-token", "")
        if not expected or not token.isascii() or not secrets.compare_digest(token, expected):
            raise HTTPException(403, "请使用本机 Stop.cmd 退出服务。")
        app.state.stop_service()
        return {"stopping": True}

    @app.post("/api/speech/transcribe")
    async def transcribe(request: Request):
        from starlette.concurrency import run_in_threadpool
        from .speech import SpeechError, transcribe as recognize
        try:
            return {"text": await run_in_threadpool(recognize, await request.body())}
        except SpeechError as exc:
            raise HTTPException(exc.status, str(exc)) from None

    @app.get("/demo/", response_class=HTMLResponse, include_in_schema=False)
    def desktop_demo():
        # The same static demo also ships independently with the L0 Go launcher.
        html = (ROOT / "demo" / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(html.replace("<head>", '<head><meta name="sae-camera" content="shared">', 1),
                            headers={"Cache-Control": "no-cache"})

    @app.get("/api/settings")
    def settings():
        return {"configured": bool(app.state.key), "models": list(MODELS),
                "amapConfigured": bool(app.state.amap_key),
                "encyclopediaCloud": bool(encyclopedia.url or encyclopedia.token)}

    @app.post("/api/settings/key")
    def set_key(entry: KeyUpdate):
        key = entry.apiKey.get_secret_value().strip()
        if not re.fullmatch(r"[!-~]{8,256}", key):
            raise HTTPException(422, "密钥格式无效。")
        app.state.key = key
        return settings()

    @app.exception_handler(ProviderError)
    async def provider_failure(request, exc):
        delay = getattr(exc, "retry_after", None) or ("1" if exc.status == 429 else None)
        return JSONResponse({"detail": str(exc)}, status_code=exc.status,
                            headers={"Retry-After": delay} if delay else None)

    def bounded_call(slots, operation, *args):
        if not slots.acquire(blocking=False):
            raise HTTPException(429, "正在处理其他请求，请稍后重试。", headers={"Retry-After": "1"})
        try:
            return operation(*args)
        finally:
            slots.release()

    @app.post("/api/navigation/locate")
    def locate(gps: navigation.Location):
        return bounded_call(navigation_slots, navigation.convert_location, app.state.amap_key, gps)

    @app.post("/api/navigation/places")
    def places(search: navigation.PlaceSearch):
        return bounded_call(navigation_slots, navigation.search_places, app.state.amap_key, search)

    @app.post("/api/navigation/walking")
    def walking(trip: navigation.WalkingRoute):
        return bounded_call(navigation_slots, navigation.plan_walk, app.state.amap_key, trip)

    @app.post("/api/solve")
    def solve(question: Question):
        return bounded_call(model_slots, answerer, "solve", question.question, question.image, question.model, app.state.key)

    @app.post("/api/encyclopedia")
    def search_catalog(crop: EncyclopediaCrop):
        return encyclopedia.search(crop.image)

    @app.post("/api/encyclopedia/preview")
    def review_crop(crop: PreviewCrop):
        return bounded_call(review_slot, encyclopedia.preview, crop.image, crop.ticket)

    @app.post("/api/encyclopedia/identify")
    def identify_crop(crop: ConsentedCrop):
        if not crop.consent:
            raise HTTPException(422, "请先核对裁剪图并同意发送。")
        return bounded_call(model_slots, encyclopedia.identify, crop.image, crop.ticket, crop.masks,
                            answerer, app.state.key, crop.useLocalModel, crop.question)

    @app.post("/api/encyclopedia/question")
    def ask_catalog(question: CatalogQuestion):
        if not question.question.strip():
            raise HTTPException(422, "请输入要询问的问题。")
        context = question.context.strip()
        evidence = (f"上次显示的百科资料\n{context}" if context else
                    "本次只有用户输入的文字。请依据描述回答，指出需要补充的特征。若需要看图，请引导用户核对选区后在线识别，勿声称看到了图片。")
        prompt = f"{evidence}\n\n用户问题\n{question.question}"
        return bounded_call(model_slots, answerer, "encyclopedia", prompt, None, question.model, app.state.key)

    @app.post("/api/regions")
    def regions(payload: Regions):
        return bounded_call(model_slots, locate_regions, payload.scene, payload.image, app.state.key)

    @app.get("/api/work/status")
    def work_status():
        return app.state.monitor.status()

    @app.post("/api/work/start")
    def start_work(entry: WorkStart | None = None):
        return app.state.monitor.start(activity_consent=bool(entry and entry.activityConsent))

    @app.post("/api/work/stop")
    def stop_work():
        return app.state.monitor.stop()

    @app.post("/api/camera/preview")
    def preview():
        return {"lease": app.state.monitor.acquire_preview()}

    @app.delete("/api/camera/preview/{lease}", status_code=204)
    def release_preview(lease: str):
        app.state.monitor.release_preview(lease)
        return Response(status_code=204)

    @app.get("/api/camera/frame.jpg")
    def camera_frame(lease: str, head: bool = False):
        import cv2
        monitor = app.state.monitor
        capture_id = observation = None
        try:
            snapshot = getattr(monitor, "preview_snapshot", None)
            head_snapshot = getattr(monitor, "preview_head_snapshot", None)
            if head and head_snapshot is not None:
                capture_id, frame, observation = head_snapshot(lease)
            elif snapshot is None:
                frame = monitor.preview_frame(lease)
            else:
                capture_id, frame = snapshot(lease)
        except KeyError:
            raise HTTPException(410, "预览已过期，请重新打开摄像头。") from None
        if frame is None:
            status = app.state.monitor.status()
            raise HTTPException(503, status.get("lastError") or "暂未收到摄像头画面，请检查系统权限或设备。")
        ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
        if not ok:
            raise HTTPException(503, "摄像头画面编码失败。")
        headers = {"X-Camera-Frame-Id": str(capture_id)} if capture_id is not None else {}
        if observation is not None:
            headers["X-Head-Observation"] = json.dumps(observation, separators=(",", ":"), allow_nan=False)
        return Response(encoded.tobytes(), media_type="image/jpeg", headers=headers)

    @app.post("/api/v1/frame", status_code=204)
    def publish_demo(update: DemoFrame):
        nonlocal last_frame_at
        frame = update.frame
        if update.status == "tracking":
            if not valid_demo_frame(frame):
                raise HTTPException(422, "手势帧无效。")
        elif frame is not None:
            raise HTTPException(422, "停止采集时应清空手势帧。")
        with frame_lock:
            last_frame_at = time.monotonic()
            snapshot.update(status=update.status, frame=frame, sequence=snapshot["sequence"] + 1,
                            receivedAt=datetime.now(timezone.utc).isoformat())
        return Response(status_code=204)

    @app.get("/api/v1/frame")
    def read_demo():
        with frame_lock:
            result = snapshot.copy()
            if result["status"] == "tracking" and time.monotonic() - last_frame_at >= 2:
                result.update(status="stale", frame=None)
            return result

    for folder in ("app", "sdk", "vendor", "demo"):
        app.mount("/" + folder, StaticFiles(directory=ROOT / folder, html=True), name=folder)
    return app


app = create_app()
