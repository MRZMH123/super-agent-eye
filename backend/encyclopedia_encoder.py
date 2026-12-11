"""Device-side CLIP image encoder shared by the desktop and reference importer."""
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import threading

from encyclopedia_service.catalog import MODEL_VERSION
MODEL = Path(__file__).resolve().parents[1] / "vendor/clip/vision_model_quantized.onnx"
MEAN = (0.48145466, 0.4578275, 0.40821073)
STD = (0.26862954, 0.26130258, 0.27577711)
SIZE = 224
_SLOT = threading.BoundedSemaphore(1)


class EncoderError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


@lru_cache(maxsize=1)
def _session():
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.enable_cpu_mem_arena = False
    return ort.InferenceSession(str(MODEL), sess_options=options,
                                providers=["CPUExecutionProvider"])


def _pixels(data):
    import numpy as np
    from PIL import Image, ImageOps, UnidentifiedImageError

    if not data or len(data) > 6 * 1024 * 1024:
        raise EncoderError(422, "请选择不超过 6 MiB 的图片。")
    try:
        with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
            if source.width * source.height > 12_000_000:
                raise EncoderError(422, "选区像素过多，请缩小后重试。")
            rgb = ImageOps.exif_transpose(source).convert("RGB")
            w, h = rgb.size
            # Calculate the center crop on the virtual short-edge resize. Passing
            # the source box avoids allocating a huge image for panoramic inputs.
            rw, rh = SIZE * w // min(w, h), SIZE * h // min(w, h)
            x, y = (rw - SIZE) // 2, (rh - SIZE) // 2
            box = (x * w / rw, y * h / rh, (x + SIZE) * w / rw, (y + SIZE) * h / rh)
            tile = rgb.resize((SIZE, SIZE), Image.Resampling.BICUBIC, box=box)
            pixels = np.asarray(tile, dtype=np.float32) / np.float32(255)
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise EncoderError(422, "图片无法解码，请重新框选物体。") from exc
    pixels -= np.asarray(MEAN, dtype=np.float32)
    pixels /= np.asarray(STD, dtype=np.float32)
    return np.ascontiguousarray(pixels.transpose(2, 0, 1)[None, ...])


def encode_image(data: bytes) -> list[float]:
    """Return 512 unit-length CLIP projection coordinates, without network access."""
    if not _SLOT.acquire(blocking=False):
        raise EncoderError(429, "本机正在编码上一张图片，请稍后重试。")
    try:
        import numpy as np
        pixels = _pixels(data)
        values = _session().run(["image_embeds"], {"pixel_values": pixels})[0][0]
        length = np.linalg.norm(values)
        if values.shape != (512,) or not np.isfinite(length) or length <= 0:
            raise EncoderError(503, "本地编码结果无效，请检查模型。")
        return (values / length).tolist()
    except EncoderError:
        raise
    except Exception as exc:
        raise EncoderError(503, "本地百科编码器不可用，请检查应用模型和运行时。") from exc
    finally:
        _SLOT.release()

