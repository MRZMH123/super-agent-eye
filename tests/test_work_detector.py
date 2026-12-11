"""Geometry, per-person eye ownership, and corroboration of edge detections."""
import unittest

import numpy as np

from worktime.detector import BODY_CLASS, CONTEXT_SIZE, EYE_CLASS, FACE_CLASS, HEAD_CLASS, HeadDetector


def predictions(detections, *, context=False):
    # Test image is 640x360. The second pass sees a smaller mirrored image.
    width = CONTEXT_SIZE if context else 640
    height = round(width * 360 / 640)
    left, top = (640 - width) // 2, (640 - height) // 2
    raw = np.zeros((1, 38, max(1, len(detections))), dtype=np.float32)
    for i, (class_id, x, y, w, h) in enumerate(detections):
        cx = x + w / 2
        raw[0, :4, i] = (left + width * (1 - cx if context else cx), top + height * (y + h / 2),
                         width * w, height * h)
        raw[0, 4 + class_id, i] = .9
    return raw


def sample(primary, secondary=()):
    class Predictions:
        def __init__(self):
            self.responses = iter((predictions(primary), predictions(secondary, context=True)))
        def setInput(self, _blob):
            pass
        def forward(self):
            return next(self.responses)
    detector = HeadDetector.__new__(HeadDetector)
    detector.net = Predictions()
    return detector(np.zeros((360, 640, 3), np.uint8))


class EyeDetectionTests(unittest.TestCase):
    head = (HEAD_CLASS, .2, .2, .55, .7)
    face = (FACE_CLASS, .25, .32, .45, .5)
    left = (EYE_CLASS, .33, .52, .065, .06)
    right = (EYE_CLASS, .54, .52, .07, .06)

    def test_eye_counts_require_distinct_visible_detections_on_the_same_face(self):
        left_brow_duplicate = (EYE_CLASS, .34, .45, .06, .05)
        for eyes, expected in [([], 0), ([self.left], 1), ([self.left, left_brow_duplicate], 1),
                               ([self.left, self.right], 2)]:
            with self.subTest(eyes=eyes):
                self.assertEqual(sample([self.head, self.face, *eyes])["eyeCount"], expected)
        self.assertEqual(sample([self.head, self.left, self.right])["eyeCount"], 0)

    def test_eyes_on_an_overlapping_smaller_person_do_not_count_for_the_largest_head(self):
        smaller = (HEAD_CLASS, .26, .34, .23, .27)
        other_face = (FACE_CLASS, .28, .36, .16, .21)
        other_eye = (EYE_CLASS, .30, .42, .045, .045)
        self.assertEqual(sample([self.head, smaller, other_face, other_eye])["eyeCount"], 0)

    def test_closeup_rescue_needs_a_model_head_and_matching_body_or_face_at_an_edge(self):
        offscreen_head = (HEAD_CLASS, .4, .32, .48, .78)
        body = (BODY_CLASS, .39, .4, .56, .66)
        unrelated_body = (BODY_CLASS, .0, .4, .2, .6)
        self.assertIsNone(sample([], [offscreen_head, unrelated_body]))
        self.assertIsNone(sample([], [body]))
        self.assertIsNone(sample([], [self.head, self.face]))
        found = sample([], [offscreen_head, body])
        self.assertEqual(found["eyeCount"], 0)
        np.testing.assert_allclose([found[k] for k in ("x", "y", "width", "height")],
                                   [.4, .32, .48, .68], atol=1e-6)
