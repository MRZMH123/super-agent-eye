"""Offline detection of the largest visible individual head in camera coordinates."""
from pathlib import Path
from typing import NamedTuple


MODEL_PATH = Path(__file__).with_name("models") / "head.onnx"
BODY_CLASS, HEAD_CLASS, FACE_CLASS, EYE_CLASS = 0, 7, 16, 17
INPUT_SIZE = 640
CONTEXT_SIZE = 352  # Second scale for a close head cut off by the sensor boundary.


class _Box(NamedTuple):
    x: float
    y: float
    width: float
    height: float

    @property
    def area(self):
        return self.width * self.height

    def covered_by(self, other):
        width = min(self.x + self.width, other.x + other.width) - max(self.x, other.x)
        height = min(self.y + self.height, other.y + other.height) - max(self.y, other.y)
        return max(0, width) * max(0, height) / self.area


def _owner(feature, regions):
    # Prefer the smaller enclosing person/face in crowded, overlapping detections.
    return min((region for region in regions if feature.covered_by(region) >= .8),
               key=lambda region: region.area, default=None)


def _eye_count(head, heads, faces, eyes):
    own_faces = [face for face in faces if _owner(face, heads) is head]
    if not own_faces:
        return 0
    face = max(own_faces, key=lambda box: box.area)
    centers = []
    for eye in eyes:
        if _owner(eye, faces) is not face or eye.covered_by(head) < .8:
            continue
        x = (eye.x + eye.width / 2 - face.x) / face.width
        y = (eye.y + eye.height / 2 - face.y) / face.height
        if (.03 <= x <= .97 and .1 <= y <= .8 and
                eye.width <= .48 * face.width and eye.height <= .30 * face.height):
            centers.append((x, y))
    # Multiple anchors on the same eye must never earn the two-eye bonus.
    if any(lx < .5 < rx and rx - lx >= .27 and abs(ry - ly) <= .22
           for lx, ly in centers for rx, ry in centers):
        return 2
    return int(bool(centers))


class HeadDetector:
    def __init__(self):
        import cv2
        import numpy as np

        # The memory overload also works when the installation path contains Chinese.
        self.net = cv2.dnn.readNetFromONNX(np.frombuffer(MODEL_PATH.read_bytes(), np.uint8))
        self.net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
        self.net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)

    def _predict(self, bgr, *, context=False):
        import cv2
        import numpy as np

        # The model sees a square tensor; keep head proportions from the camera.
        height, width = bgr.shape[:2]
        scale = (CONTEXT_SIZE if context else INPUT_SIZE) / max(width, height)
        scaled_w, scaled_h = max(1, round(width * scale)), max(1, round(height * scale))
        left, top = (INPUT_SIZE - scaled_w) // 2, (INPUT_SIZE - scaled_h) // 2
        resized = cv2.resize(bgr, (scaled_w, scaled_h), interpolation=cv2.INTER_LINEAR)
        if context:
            resized = cv2.flip(resized, 1)
        padded = cv2.copyMakeBorder(resized, top, INPUT_SIZE - scaled_h - top,
                                    left, INPUT_SIZE - scaled_w - left,
                                    cv2.BORDER_CONSTANT, value=(114, 114, 114))
        blob = cv2.dnn.blobFromImage(padded, scalefactor=1 / 255, swapRB=True)
        self.net.setInput(blob)
        raw = self.net.forward()[0]  # (4 + 34, 8400); coordinates in model pixels.

        def detections(class_id, threshold):
            scores = raw[4 + class_id]
            plausible = scores >= threshold
            boxes = raw[:4, plausible].T.copy()
            if not len(boxes):
                return []
            boxes[:, :2] -= boxes[:, 2:] / 2
            kept = cv2.dnn.NMSBoxes(boxes.tolist(), scores[plausible].tolist(), threshold - .001, .5)
            visible = []
            for index in np.asarray(kept).reshape(-1):
                x, y, w, h = boxes[index].tolist()
                x1, x2 = max(0., (x - left) / scaled_w), min(1., (x + w - left) / scaled_w)
                y1, y2 = max(0., (y - top) / scaled_h), min(1., (y + h - top) / scaled_h)
                if x2 <= x1 or y2 <= y1:
                    continue
                box = _Box(1 - x2 if context else x1, y1, x2 - x1, y2 - y1)
                if class_id != EYE_CLASS or box.area * scaled_w * scaled_h >= .8 * w * h:
                    visible.append(box)
            return visible

        heads = detections(HEAD_CLASS, .5 if context else .45)
        if not heads:
            return None
        faces = detections(FACE_CLASS, .45)
        candidates = heads
        if context:
            # A second-scale head must be a large edge subject with independent
            # evidence for the same person. Never substitute a body for a head.
            bodies = detections(BODY_CLASS, .5)
            candidates = [h for h in heads if h.area >= .08 and
                          min(h.x, h.y, 1 - h.x - h.width, 1 - h.y - h.height) <= .04 and
                          (any(h.covered_by(body) >= .55 for body in bodies) or
                           any(_owner(face, heads) is h for face in faces))]
        head = max(candidates, key=lambda box: box.area, default=None)
        if head is None:
            return None
        return head, _eye_count(head, heads, faces, detections(EYE_CLASS, .4))

    def __call__(self, bgr):
        sample = self._predict(bgr)
        # A tiny background detection can coexist with a missed close-up head.
        if sample is None or sample[0].area < .08:
            close_head = self._predict(bgr, context=True)
            if close_head is not None:
                sample = close_head
        if sample is None:
            return None
        head, eyes = sample
        return {**head._asdict(), "eyeCount": eyes}
