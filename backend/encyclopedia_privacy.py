"""Produce the exact local preview used by the explicitly consented image path."""
from io import BytesIO
from pathlib import Path

from .deepseek import ProviderError


def _read(data):
    from PIL import Image, UnidentifiedImageError
    try:
        with Image.open(BytesIO(data), formats=("JPEG", "PNG")) as image:
            if max(image.size) > 1600:
                raise ProviderError(422, "请重新截取 1600 像素以内的选区。")
            result = image.convert("RGB")
            result.thumbnail((512, 512), Image.Resampling.LANCZOS)
            result.info.clear()
            return result
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise ProviderError(422, "选区无法读取，请重新拍摄。") from exc


def _jpeg(image):
    out = BytesIO()
    image.save(out, format="JPEG", quality=83)
    return out.getvalue()


def prepare_preview(data):
    import cv2
    import numpy as np
    from PIL import ImageDraw

    image = _read(data)
    gray = cv2.equalizeHist(cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY))
    draw = ImageDraw.Draw(image)
    try:
        for name in ("frontalface_default", "profileface"):
            path = Path(cv2.data.haarcascades) / f"haarcascade_{name}.xml"
            # Read from memory to support installation paths outside the system code page.
            xml = cv2.FileStorage(path.read_text(encoding="utf-8"), cv2.FILE_STORAGE_READ | cv2.FILE_STORAGE_MEMORY)
            try:
                detector = cv2.CascadeClassifier()
                if not detector.read(xml.getFirstTopLevelNode()) or detector.empty():
                    raise ValueError
            finally:
                xml.release()
            for mirror in ((False, True) if name == "profileface" else (False,)):
                frame = cv2.flip(gray, 1) if mirror else gray
                for x, y, w, h in detector.detectMultiScale(frame, scaleFactor=1.1, minNeighbors=3, minSize=(18, 18)):
                    if mirror:
                        x = image.width - x - w
                    draw.rectangle((x - w // 4, y - h // 3, x + w + w // 4, y + h + h // 3), fill="black")
    except (OSError, ValueError, cv2.error) as exc:
        raise ProviderError(503, "人脸遮盖工具无法运行，请检查本机安装后重试。") from exc
    return _jpeg(image)


def mask_preview(data, masks):
    from PIL import ImageDraw
    image = _read(data)
    draw = ImageDraw.Draw(image)
    for box in masks:
        if not (0 <= box.left < box.right <= image.width and 0 <= box.top < box.bottom <= image.height):
            raise ProviderError(422, "遮盖范围无效，请重新预览。")
        draw.rectangle((box.left, box.top, box.right - 1, box.bottom - 1), fill="black")
    return _jpeg(image)
