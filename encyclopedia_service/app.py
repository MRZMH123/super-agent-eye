"""Single-worker search API for the 2 GB host. Run via the create_app factory."""

import asyncio
import hashlib
import json
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from .catalog import LocalCatalog, MatchPolicy, ModelMismatch, production_policy
from .upstream import JPEG_LIMIT, TencentStore, UpstreamError, VisionProvider


def load_users(path):
    with Path(path).open("rb") as token_file:
        raw = token_file.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("凭据文件超过容量上限。")
    users = json.loads(raw)
    if not isinstance(users, dict) or not 1 <= len(users) <= 4096:
        raise ValueError("凭据文件须为非空 JSON 映射，最多 4096 个用户。")
    lookup = {}
    for user, digest in users.items():
        if (not 1 <= len(user) <= 128 or not isinstance(digest, str)
                or not re.fullmatch("[0-9a-f]{64}", digest) or digest in lookup):
            raise ValueError("凭据文件含无效或重复密钥摘要。")
        lookup[digest] = user
    return lookup


def authenticate(request):
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer ") and 16 <= len(auth[7:]) <= 256:
        digest = hashlib.sha256(auth[7:].encode("utf-8")).hexdigest()
        user = request.app.state.users.get(digest)
        if user is not None:
            return user
    raise HTTPException(401, "请配置有效的个人服务令牌。", headers={"WWW-Authenticate": "Bearer"})


class Admission:
    """All counters belong to the one ASGI event loop; never buffer request bodies in the queue."""

    def __init__(self, slots, queue, per_user, burst, per_minute):
        self.semaphore = asyncio.Semaphore(slots)
        self.limit = slots + queue
        self.per_user = per_user
        self.burst = burst
        self.rate = per_minute / 60
        self.pending = 0
        self.active = {}
        self.buckets = {}

    @asynccontextmanager
    async def enter(self, user):
        now = time.monotonic()
        balance, last = self.buckets.get(user, (self.burst, now))
        balance = min(self.burst, balance + (now - last) * self.rate)
        if balance < 1 or self.active.get(user, 0) >= self.per_user:
            delay = max(1, int((1 - balance) / self.rate) + 1)
            raise HTTPException(429, "请求过于频繁，请稍后重试。", headers={"Retry-After": str(delay)})
        if self.pending >= self.limit:
            raise HTTPException(503, "服务繁忙，请稍后重试。", headers={"Retry-After": "1"})
        # Count attempts when admitted. Queue timeouts consume their rate token.
        self.buckets[user] = (balance - 1, now)
        self.pending += 1
        self.active[user] = self.active.get(user, 0) + 1
        try:
            try:
                await asyncio.wait_for(self.semaphore.acquire(), .2)
            except TimeoutError as exc:
                raise HTTPException(503, "服务排队超时。", headers={"Retry-After": "1"}) from exc
            try:
                yield
            finally:
                self.semaphore.release()
        finally:
            self.pending -= 1
            self.active[user] -= 1
            if not self.active[user]:
                del self.active[user]


async def bounded_body(request, expected, limit, seconds):
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != expected:
        raise HTTPException(415, "不支持这个请求格式。")
    if request.headers.get("content-encoding", "identity").lower() != "identity":
        raise HTTPException(415, "请使用未压缩的请求。")
    length = request.headers.get("content-length")
    if length is not None and (not re.fullmatch(r"[0-9]{1,10}", length) or int(length) > limit):
        raise HTTPException(413, "请求超过大小限制。")

    async def collect():
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > limit:
                raise HTTPException(413, "请求超过大小限制。")
            body.extend(chunk)
        return body
    try:
        return await asyncio.wait_for(collect(), seconds)
    except TimeoutError as exc:
        raise HTTPException(408, "读取请求超时。") from exc


def create_app():
    @asynccontextmanager
    async def lifespan(app):
        app.state.users = load_users(os.environ["EYE_ENC_TOKENS_FILE"])
        policy = None
        if "EYE_ENC_MIN_SCORE" in os.environ or "EYE_ENC_MIN_MARGIN" in os.environ:
            policy = MatchPolicy(float(os.getenv("EYE_ENC_MIN_SCORE", MatchPolicy.threshold)),
                                 float(os.getenv("EYE_ENC_MIN_MARGIN", MatchPolicy.margin)))
        limits = httpx.Limits(max_connections=10, max_keepalive_connections=6, keepalive_expiry=5)
        async with httpx.AsyncClient(limits=limits, trust_env=False, follow_redirects=False) as client:
            mode = os.getenv("EYE_ENC_BACKEND", "local")
            if mode == "local":
                default = Path(__file__).resolve().parents[1] / "catalog" / "manifest.jsonl"
                app.state.store = LocalCatalog.load(os.getenv("EYE_ENC_CATALOG_PATH", default), policy)
            elif mode == "tencent":
                app.state.store = TencentStore(client, policy or production_policy())
            else:
                raise ValueError("EYE_ENC_BACKEND 应设置为 local 或 tencent。")
            vlm = [os.getenv("EYE_ENC_VLM_" + field) for field in ("URL", "KEY", "MODEL")]
            if any(vlm) and not all(vlm):
                raise ValueError("VLM 需要完整的 URL、KEY 和 MODEL 配置。")
            app.state.vision = VisionProvider(client) if all(vlm) else None
            app.state.search_gate = Admission(8, 16, 2, 6, 30)
            app.state.vision_gate = Admission(2, 2, 1, 1, 2)
            yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(UpstreamError)
    async def upstream_unavailable(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=503,
                            headers={"Cache-Control": "no-store", "Retry-After": "2"})

    @app.get("/healthz")
    async def get_health():
        return {"status": "ok"}

    @app.post("/v1/encyclopedia/search")
    async def search(request: Request):
        user = authenticate(request)
        async with request.app.state.search_gate.enter(user):
            body = await bounded_body(request, "application/json", 32 * 1024, 3)
            try:
                payload = json.loads(body)
                if not isinstance(payload, dict) or set(payload) != {"model_version", "vector"}:
                    raise ValueError("请只提交向量与模型版本。")
                store = request.app.state.store
                if isinstance(store, LocalCatalog):
                    result = await anyio.to_thread.run_sync(store.search, payload["vector"], payload["model_version"])
                else:
                    result = await store.search(payload["vector"], payload["model_version"])
            except ModelMismatch as exc:
                raise HTTPException(409, str(exc)) from exc
            except (UnicodeError, ValueError, RecursionError) as exc:
                raise HTTPException(422, "无效的特征向量或 JSON 请求。") from exc
            return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/v1/encyclopedia/identify")
    async def identify(request: Request):
        user = authenticate(request)
        if request.headers.get("X-Eye-Image-Consent") != "yes":
            raise HTTPException(403, "请先确认本次向视觉模型发送的图片。")
        if request.app.state.vision is None:
            raise HTTPException(503, "服务尚未启用云端视觉识别。", headers={"Retry-After": "60"})
        async with request.app.state.vision_gate.enter(user):
            body = await bounded_body(request, "image/jpeg", JPEG_LIMIT, 5)
            try:
                result = await request.app.state.vision.identify(body)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
    return app
