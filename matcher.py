from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

from adb_client import load_image
from config import resolve_templates_dir

BASE_W = 1080
BASE_H = 1920

# Generous ROI boxes in logical 1080x1920 space: (x1, y1, x2, y2)
DEFAULT_ROIS: Dict[str, Tuple[int, int, int, int]] = {
    "reward_title": (200, 360, 880, 680),
    "btn_xuanze": (580, 580, 1040, 1520),
    "btn_tijiao": (580, 740, 1040, 1560),
    "btn_saodang": (60, 1580, 600, 1910),
    "title_daiban": (260, 90, 820, 360),
    "btn_qianwang": (80, 880, 1000, 1910),
}

REQUIRED_TEMPLATES = (
    "reward_title",
    "btn_xuanze",
    "btn_tijiao",
    "btn_saodang",
    "btn_qianwang",
    "title_daiban",
)


@dataclass
class Match:
    name: str
    cx: int  # logical 1080x1920 center x
    cy: int  # logical 1080x1920 center y
    score: float
    x: int
    y: int
    w: int
    h: int


class TemplateMatcher:
    def __init__(self, templates_dir: Optional[Path] = None) -> None:
        self.templates_dir = templates_dir or resolve_templates_dir()
        self.templates: Dict[str, np.ndarray] = {}
        self.reload()

    def reload(self) -> None:
        self.templates.clear()
        if not self.templates_dir.exists():
            raise FileNotFoundError(f"模板目录不存在：{self.templates_dir}")
        for png in sorted(self.templates_dir.glob("*.png")):
            self.templates[png.stem] = load_image(png)
        missing = [t for t in REQUIRED_TEMPLATES if t not in self.templates]
        if missing:
            raise FileNotFoundError(f"缺少必要模板文件：{', '.join(missing)}")

    @staticmethod
    def normalize_frame(img: np.ndarray) -> Tuple[np.ndarray, float, float]:
        h, w = img.shape[:2]
        if w == BASE_W and h == BASE_H:
            return img, 1.0, 1.0
        resized = cv2.resize(img, (BASE_W, BASE_H), interpolation=cv2.INTER_AREA)
        return resized, w / float(BASE_W), h / float(BASE_H)

    @staticmethod
    def to_device_xy(cx: int, cy: int, scale_x: float, scale_y: float) -> Tuple[int, int]:
        return int(round(cx * scale_x)), int(round(cy * scale_y))

    def _match_map(
        self,
        norm_img: np.ndarray,
        name: str,
        use_roi: bool = True,
    ) -> Tuple[np.ndarray, int, int, int, int]:
        tpl = self.templates[name]
        th, tw = tpl.shape[:2]
        if use_roi and name in DEFAULT_ROIS:
            x1, y1, x2, y2 = DEFAULT_ROIS[name]
            region = norm_img[y1:y2, x1:x2]
            ox, oy = x1, y1
        else:
            region = norm_img
            ox, oy = 0, 0
        res = cv2.matchTemplate(region, tpl, cv2.TM_CCOEFF_NORMED)
        return res, ox, oy, tw, th

    def find_best(
        self,
        norm_img: np.ndarray,
        name: str,
        threshold: float,
        use_roi: bool = True,
    ) -> Optional[Match]:
        res, ox, oy, tw, th = self._match_map(norm_img, name, use_roi=use_roi)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        if max_val < threshold:
            return None
        x = ox + int(max_loc[0])
        y = oy + int(max_loc[1])
        return Match(
            name=name,
            cx=x + tw // 2,
            cy=y + th // 2,
            score=float(max_val),
            x=x,
            y=y,
            w=tw,
            h=th,
        )

    def find_all(
        self,
        norm_img: np.ndarray,
        name: str,
        threshold: float,
        min_dist: int = 80,
        use_roi: bool = True,
    ) -> List[Match]:
        res, ox, oy, tw, th = self._match_map(norm_img, name, use_roi=use_roi)
        ys, xs = np.where(res >= threshold)
        if len(xs) == 0:
            return []
        scores = res[ys, xs]
        order = np.argsort(-scores)
        matches: List[Match] = []
        min_dist_sq = min_dist * min_dist
        for idx in order:
            px = ox + int(xs[idx])
            py = oy + int(ys[idx])
            cx = px + tw // 2
            cy = py + th // 2
            if all((cx - m.cx) ** 2 + (cy - m.cy) ** 2 >= min_dist_sq for m in matches):
                matches.append(
                    Match(
                        name=name,
                        cx=cx,
                        cy=cy,
                        score=float(scores[idx]),
                        x=px,
                        y=py,
                        w=tw,
                        h=th,
                    )
                )
        return matches

    def probe_scores(self, norm_img: np.ndarray) -> Dict[str, float]:
        out: Dict[str, float] = {}
        for name in REQUIRED_TEMPLATES:
            res, *_ = self._match_map(norm_img, name, use_roi=True)
            out[name] = round(float(res.max()), 3)
        return out
