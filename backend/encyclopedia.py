"""Local encyclopedia bridge. The search transport accepts only an embedding."""
import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from .deepseek import NoRedirect, ProviderError


ROOT = Path(__file__).resolve().parents[1]
JPEG_PREFIX = "data:image/jpeg;base64,"


def read_crop(data_url):
    prefix, _, encoded = data_url.partition(",")
    signature = {"data:image/jpeg;base64": b"\xff\xd8\xff", "data:image/png;base64": b"\x89PNG\r\n\x1a\n"}.get(prefix)
    if signature is None:
        raise ProviderError(422, "请重新框选并提交 JPEG 或 PNG 图片。")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ProviderError(422, "图片编码无效，请重新框选。") from exc
    if len(data) > 6 * 1024 * 1024 or not data.startswith(signature):
        raise ProviderError(422, "图片无效或超过 6 MiB，请缩小选区。")
    return data


def jpeg_url(data):
    return JPEG_PREFIX + base64.b64encode(data).decode("ascii")


class Encyclopedia:
    def __init__(self):
        self.url = os.environ.get("SAE_ENCYCLOPEDIA_URL", "").strip().rstrip("/")
        self.token = os.environ.get("SAE_ENCYCLOPEDIA_TOKEN", "").strip()
        self.catalog = None
        self.signing_key = secrets.token_bytes(32)
        self.search_slot = threading.BoundedSemaphore(1)

    def cloud_request(self, path, body, *, jpeg=False):
        parsed = urlsplit(self.url)
        loopback = parsed.hostname in {"127.0.0.1", "::1", "localhost"}
        if (not self.token or not parsed.hostname or not (parsed.scheme == "https" or (parsed.scheme == "http" and loopback))
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ProviderError(503, "请配置百科服务 HTTPS 地址和本用户的访问令牌。")
        headers = {"Authorization": "Bearer " + self.token,
                   "Content-Type": "image/jpeg" if jpeg else "application/json"}
        if jpeg:
            headers["X-Eye-Image-Consent"] = "yes"
        req = Request(self.url + "/v1/encyclopedia/" + path, headers=headers, data=body)
        try:
            opener = build_opener(ProxyHandler({}), NoRedirect()) if loopback else build_opener(NoRedirect())
            with opener.open(req, timeout=35 if jpeg else 8) as response:
                raw = response.read(64 * 1024 + 1)
                if len(raw) > 64 * 1024:
                    raise ValueError
                result = json.loads(raw)
                valid = {"fallback", "uncertain"} if jpeg else {"matched", "uncertain"}
                if (not isinstance(result, dict) or result.get("status") not in valid
                        or not isinstance(result.get("answer"), str)):
                    raise ValueError
                return {k: result.get(k) for k in ("status", "item_id", "name", "answer", "score", "source")}
        except HTTPError as exc:
            code = exc.code
            retry = exc.headers.get("Retry-After", "")
            exc.close()
            messages = {401: "百科服务令牌无效。", 403: "当前账号没有百科服务权限。",
                        409: "本机与服务的图库模型版本不同，请更新应用。", 429: "百科请求较多，请稍后重试。",
                        503: "百科服务繁忙，请稍后重试。"}
            failure = ProviderError(code if code in messages else 502, messages.get(code, "百科服务请求失败。"))
            if code in (429, 503) and retry.isdecimal():
                failure.retry_after = str(min(3600, int(retry[:5])))
            raise failure from exc
        except (TimeoutError, URLError, OSError) as exc:
            raise ProviderError(503, "百科服务连接失败，请检查网络后重试。") from exc
        except (ValueError, UnicodeError) as exc:
            raise ProviderError(502, "百科服务返回了无效结果。") from exc

    def proof(self, kind, image, expiry):
        digest = hashlib.sha256(image).digest()
        return hmac.digest(self.signing_key, f"{kind}.{expiry}.".encode() + digest, "sha256").hex()

    def ticket(self, kind, image):
        expiry = int(time.time()) + 600
        return f"{expiry}.{self.proof(kind, image, expiry)}"

    def verify(self, ticket, kind, image):
        expiry, _, signature = ticket.partition(".")
        if (not expiry.isascii() or not expiry.isdecimal() or len(expiry) > 12 or int(expiry) <= time.time()
                or not signature.isascii() or not hmac.compare_digest(signature, self.proof(kind, image, int(expiry)))):
            raise ProviderError(409, "这个选区已失效，请重新检索图库。")

    def search(self, data_url):
        from .encyclopedia_encoder import MODEL_VERSION, EncoderError, encode_image

        if not self.search_slot.acquire(blocking=False):
            raise ProviderError(429, "本机正在检索其他选区，请稍后重试。")
        try:
            data = read_crop(data_url)
            vector = encode_image(data)
            if self.url or self.token:
                body = json.dumps({"vector": vector, "model_version": MODEL_VERSION}, allow_nan=False).encode()
                result = self.cloud_request("search", body)
            else:
                from encyclopedia_service.catalog import LocalCatalog
                if self.catalog is None:
                    self.catalog = LocalCatalog.load(ROOT / "catalog" / "manifest.jsonl")
                result = self.catalog.search(vector, MODEL_VERSION)
        except (EncoderError, ProviderError) as exc:
            if exc.status not in (502, 503, 409):
                if isinstance(exc, ProviderError):
                    raise
                raise ProviderError(exc.status, str(exc)) from exc
            result = {"status": "uncertain", "source": "none", "answer": "可继续在线查询。", "catalogIssue": str(exc)}
        except (OSError, ValueError):
            result = {"status": "uncertain", "source": "none", "answer": "可继续在线查询。", "catalogIssue": "本机参考图库暂不可用。"}
        finally:
            self.search_slot.release()
        if result["status"] == "uncertain":
            result = {**result, "reviewTicket": self.ticket("miss", data),
                      "reviewProvider": "service" if self.url or self.token else "deepseek"}
        return result

    def preview(self, data_url, ticket):
        from .encyclopedia_privacy import prepare_preview
        data = read_crop(data_url)
        self.verify(ticket, "miss", data)
        safe = prepare_preview(data)
        return {"image": jpeg_url(safe), "ticket": self.ticket("reviewed", safe)}

    def identify(self, data_url, ticket, masks, answerer, key, use_local_model=False, question=""):
        from .encyclopedia_privacy import mask_preview
        data = read_crop(data_url)
        self.verify(ticket, "reviewed", data)
        safe = mask_preview(data, masks) if masks else data
        question = question.strip()
        if (self.url or self.token) and not use_local_model:
            if question:
                raise ProviderError(422, "独立视觉服务只接受裁剪图。请在预览中确认将图片和问题发送给 DeepSeek Flash。")
            return self.cloud_request("identify", safe, jpeg=True)
        result = answerer("encyclopedia", question or "这是什么？根据可见特征介绍这个实物。", jpeg_url(safe), "flash", key)
        return {"status": "fallback", "source": "vlm", "answer": result["answer"], "model": result["model"]}
