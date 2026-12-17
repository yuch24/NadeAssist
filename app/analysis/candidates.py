"""自动剪辑候选（分层，第一、二级可用；后续级别明确标记未实现）。

诚实边界（文档 7.3 / 13.2）：
* 第一级：章节 / 用户录入时间点 / 字幕关键词 → 候选区间。
* 第二级：PySceneDetect 镜头切分（可选依赖，未安装时报告缺失）。
* 第三/四级（阶段检测、多模态）第一版**不实现**，不谎称可用。
* 所有候选一律进入待审核队列，绝不自动发布。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from ..context import AppContext
from ..domain.errors import DependencyMissingError, InvalidInputError
from ..domain.models import ClipCandidate
from ..version import ANALYZER_ALGORITHM_VERSION

#: 常见的道具教学关键词（中文为主，英文补充）。
DEFAULT_KEYWORDS: tuple[str, ...] = (
    "烟", "闪光", "闪", "火", "燃烧", "手雷", "雷",
    "站位", "瞄准", "投掷", "跳投", "跑投", "左键", "右键",
    "落点", "生效", "点位",
    "smoke", "flash", "molly", "molotov", "lineup", "aim", "throw",
)

_TIMESTAMP = re.compile(r"(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?")


@dataclass(slots=True)
class TextCandidateSource:
    text: str
    label: str = "字幕"


def available_backends() -> dict[str, bool]:
    backends = {"text": True, "scene": False, "ocr": False, "speech": False, "vlm": False}
    try:  # pragma: no cover - 可选依赖
        import scenedetect  # noqa: F401

        backends["scene"] = True
    except Exception:
        pass
    try:  # pragma: no cover
        import cv2  # noqa: F401

        backends["ocr"] = True
    except Exception:
        pass
    return backends


def parse_timestamp(text: str) -> int | None:
    """把 ``mm:ss`` / ``h:mm:ss`` / ``ss.sss`` 解析为毫秒。"""
    if text is None:
        return None
    raw = str(text).strip()
    if not raw:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", raw):
        return int(round(float(raw) * 1000))
    match = _TIMESTAMP.fullmatch(raw)
    if not match:
        return None
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2))
    seconds = int(match.group(3))
    millis = int((match.group(4) or "0").ljust(3, "0"))
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis


class CandidateService:
    """生成候选区间；不做真值判定。"""

    algorithm_version = ANALYZER_ALGORITHM_VERSION

    def __init__(self, ctx: AppContext | None = None) -> None:
        self.ctx = ctx

    def from_keywords(
        self,
        text: str,
        *,
        keywords: Sequence[str] = DEFAULT_KEYWORDS,
        duration_ms: int,
        window_ms: int = 12_000,
        gap_ms: int = 2_000,
        min_confidence: float = 0.3,
    ) -> list[ClipCandidate]:
        """在字幕/笔记文本中定位关键词，围绕命中点生成候选区间。"""
        if not text or not text.strip():
            raise InvalidInputError("文本为空，无法生成候选")
        if duration_ms <= 0:
            raise InvalidInputError("缺少媒体时长，无法生成候选")
        hits: list[tuple[int, list[str]]] = []
        for line in text.splitlines():
            for stamp in re.finditer(r"\[?((?:\d{1,2}:)?\d{1,2}:\d{2}(?:[.,]\d{1,3})?)\]?", line):
                ms = parse_timestamp(stamp.group(1))
                if ms is None:
                    continue
                matched = [kw for kw in keywords if kw.lower() in line.lower()]
                if matched:
                    hits.append((ms, matched))
        if not hits:
            return []
        hits.sort(key=lambda h: h[0])
        candidates: list[ClipCandidate] = []
        cluster_start, cluster_hits = hits[0][0], [hits[0]]
        for ms, matched in hits[1:]:
            if ms - cluster_hits[-1][0] <= gap_ms:
                cluster_hits.append((ms, matched))
            else:
                candidates.append(self._build(cluster_hits, duration_ms, window_ms))
                cluster_start, cluster_hits = ms, [(ms, matched)]
        candidates.append(self._build(cluster_hits, duration_ms, window_ms))
        return [c for c in candidates if c.confidence >= min_confidence]

    @staticmethod
    def _build(cluster: list[tuple[int, list[str]]], duration_ms: int, window_ms: int) -> ClipCandidate:
        start = max(0, min(ms for ms, _ in cluster) - 3_000)
        end = min(duration_ms, max(ms for ms, _ in cluster) + window_ms)
        keywords: list[str] = []
        for _, matched in cluster:
            keywords.extend(matched)
        unique = sorted(set(keywords))
        confidence = min(0.95, 0.2 + 0.15 * len(cluster) + 0.05 * len(unique))
        return ClipCandidate(
            start_ms=start,
            end_ms=max(start + 500, end),
            confidence=confidence,
            reason="文本关键词：" + "、".join(unique[:6]),
            phases={},
        )

    def scene_candidates(self, asset_id: str, *, threshold: float = 27.0) -> list[ClipCandidate]:
        """第二级：镜头切分。未安装 PySceneDetect 时明确报缺失，不返回假结果。"""
        try:  # pragma: no cover - 可选依赖
            from scenedetect import ContentDetector, SceneManager, open_video
        except Exception as exc:  # noqa: BLE001
            raise DependencyMissingError(
                "未安装 PySceneDetect，镜头切分不可用（不影响手动剪辑）",
                detail=str(exc),
            ) from exc
        if self.ctx is None:
            raise InvalidInputError("缺少应用上下文")
        from ..services.clip_service import ClipService

        clip = ClipService(self.ctx)
        path = clip.asset_path(asset_id)
        video = open_video(str(path))
        manager = SceneManager()
        manager.add_detector(ContentDetector(threshold=threshold))
        manager.detect_scenes(video, show_progress=False)
        candidates: list[ClipCandidate] = []
        for start, end in manager.get_scene_list():
            candidates.append(
                ClipCandidate(
                    start_ms=int(round(start.get_seconds() * 1000)),
                    end_ms=int(round(end.get_seconds() * 1000)),
                    confidence=0.2,
                    reason="镜头切分（仅候选，不代表一个道具）",
                )
            )
        return candidates
