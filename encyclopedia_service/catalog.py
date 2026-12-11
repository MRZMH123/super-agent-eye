"""Read-only, exact cosine search for small catalogs. No model is loaded here."""

import heapq
import json
import math
import operator
import re
from array import array
from dataclasses import dataclass
from pathlib import Path

MODEL_VERSION = "clip-vit-b32-xenova-6b7c523-q8-v1"
DIMENSIONS = 512
TOP_K = 10
MAX_LOCAL_ROWS = 2048
MAX_LOCAL_BYTES = 32 * 1024 * 1024
MAX_ROW_BYTES = 48 * 1024
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")


def _dot(a, b):
    # Python 3.11 remains supported by the desktop development launcher.
    if hasattr(math, "sumprod"):
        return math.sumprod(a, b)
    return sum(map(operator.mul, a, b))


class ModelMismatch(ValueError):
    pass


def normalize(values, model_version):
    if model_version != MODEL_VERSION:
        raise ModelMismatch("向量模型版本与图库不匹配，请更新客户端或图库。")
    if not isinstance(values, (list, tuple, array)) or len(values) != DIMENSIONS:
        raise ValueError("特征向量须包含 512 个数值。")
    if any(type(x) not in (int, float) or not -1e30 <= x <= 1e30 for x in values):
        raise ValueError("向量含有无效数值。")
    norm = math.hypot(*values)
    if norm < 1e-12:
        raise ValueError("特征向量的长度过小。")
    return array("f", (x / norm for x in values))


def manifest_rows(path):
    with Path(path).open("rb") as stream:
        line_no = 0
        while raw := stream.readline(MAX_ROW_BYTES + 1):
            line_no += 1
            try:
                if len(raw) > MAX_ROW_BYTES:
                    raise ValueError("单条图库数据过大")
                row = json.loads(raw)
                if not isinstance(row, dict):
                    raise ValueError("需要 JSON 对象")
                for field in ("image_id", "object_id"):
                    if not isinstance(row.get(field), str) or not IDENTIFIER.fullmatch(row[field]):
                        raise ValueError(f"{field} 无效")
                if not isinstance(row.get("name_zh"), str) or not 1 <= len(row["name_zh"].strip()) <= 120:
                    raise ValueError("缺少有效中文名称")
                row["vector"] = normalize(row["vector"], row["model_version"])
            except (ValueError, KeyError, TypeError, RecursionError) as exc:
                raise ValueError(f"图库第 {line_no} 行无效：{exc}") from exc
            yield row


@dataclass(frozen=True)
class MatchPolicy:
    """Original three-view decision used to replay the first catalog release."""
    threshold: float = .81
    margin: float = .10

    def __post_init__(self):
        if not 0 <= self.threshold <= 1 or not 0 <= self.margin <= 1:
            raise ValueError("匹配阈值和领先分差必须在 [0,1] 内。")

    def decide(self, candidates):
        """Require three observed views and a lead over every competitor's possible mean."""
        ranked = sorted(candidates, key=lambda item: item[0], reverse=True)[:TOP_K]
        result = dict(status="uncertain", item_id=None, name=None,
                      answer="图库中的参考照片不足以确认这个物品。", score=None, source="none")
        cutoff = ranked[-1][0] if len(ranked) == TOP_K else -1.
        views, names, seen = {}, {}, set()
        for similarity, image_id, object_id, name in ranked:
            if image_id in seen:
                continue
            seen.add(image_id)
            scores = views.setdefault(object_id, [])
            if len(scores) < 3:
                scores.append(similarity)
            names[object_id] = name
        # Missing views can score at most the last returned image. With a
        # complete catalog of fewer than ten images there are no hidden views.
        bounds = {oid: (sum(scores) + (3 - len(scores)) * cutoff) / 3
                  for oid, scores in views.items()}
        supported = [oid for oid, scores in views.items() if len(scores) == 3]
        if not supported:
            return result
        object_id = max(supported, key=bounds.get)
        score = max(-1., min(1., bounds[object_id]))
        result["score"] = score
        if score < self.threshold:
            return result
        rival_ceiling = max([cutoff] + [bound for oid, bound in bounds.items() if oid != object_id])
        if score <= rival_ceiling or score - rival_ceiling < self.margin:
            return result
        name = names[object_id]
        return dict(status="matched", item_id=object_id, name=name, answer=f"参考图库识别为{name}。",
                    score=score, source="catalog")


class ConsensusPolicy:
    """Score the closest class using independent supporting photographs and its strongest rival."""

    def decide(self, candidates):
        ranked = sorted(candidates, reverse=True)[:TOP_K]
        result = dict(status="uncertain", item_id=None, name=None,
                      answer="图库中的参考照片不足以确认这个物品。", score=None, source="none")
        if (not ranked or len({hit[1] for hit in ranked}) != len(ranked)
                or any(not math.isfinite(hit[0]) for hit in ranked)):
            return result
        _, _, winner, name = ranked[0]
        support = [score for score, _, oid, _ in ranked if oid == winner]
        if len(support) < 5:
            return result
        score = (support[0] + support[1]) / 2
        result["score"] = score
        hidden_bound = ranked[-1][0] if len(ranked) == TOP_K else -1.0
        rival = max((s for s, _, oid, _ in ranked if oid != winner), default=hidden_bound)
        if score < .81 or score - rival < .085:
            return result
        return dict(status="matched", item_id=winner, name=name, answer=f"参考图库识别为{name}。",
                    score=score, source="catalog")


def production_policy():
    return ConsensusPolicy()


class LocalCatalog:
    def __init__(self, rows, policy):
        self.rows = rows
        self.policy = policy
        try:
            import numpy as np
        except ImportError:
            self._matrix = None  # Keep the standard-library development path usable.
        else:
            self._matrix = np.asarray([row[0] for row in rows], dtype=np.float64)
            self._matrix.flags.writeable = False

    @classmethod
    def load(cls, path, policy=None):
        if Path(path).stat().st_size > MAX_LOCAL_BYTES:
            raise ValueError("本地图库超过 32 MiB，请使用托管向量数据库。")
        rows = []
        ids = set()
        for row in manifest_rows(path):
            if len(rows) >= MAX_LOCAL_ROWS:
                raise ValueError("本地图库最多支持 2048 张参考图。")
            if row["image_id"] in ids:
                raise ValueError("图库参考图 ID 重复。")
            ids.add(row["image_id"])
            rows.append((row["vector"], row["image_id"], row["object_id"], row["name_zh"]))
        if not rows:
            raise ValueError("图库为空。")
        if policy is None:
            policy = production_policy() if len(rows) >= TOP_K else MatchPolicy()
        return cls(rows, policy)

    def search(self, vector, model_version):
        query = normalize(vector, model_version)
        candidates = self.rows
        if self._matrix is not None and len(self.rows) > TOP_K:
            import numpy as np

            # The native loop releases the GIL without starting a BLAS worker pool.
            scores = np.einsum("ij,j->i", self._matrix, query, optimize=False)
            cutoff = np.partition(scores, -TOP_K)[-TOP_K]
            # Include numerical ties at the boundary. Unit vectors with 512 terms
            # have a float64 accumulation error below 1e-12. Re-score shortlisted
            # rows with the canonical dot product and original tuple tie breaker.
            indices = np.flatnonzero(scores >= cutoff - 1e-12)
            candidates = (self.rows[i] for i in indices)
        scored = ((_dot(query, ref), image_id, oid, name) for ref, image_id, oid, name in candidates)
        return self.policy.decide(heapq.nlargest(TOP_K, scored))
