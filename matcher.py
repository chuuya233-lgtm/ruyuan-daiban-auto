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
    # Common & Daiban
    "reward_title": (200, 360, 880, 680),
    "btn_xuanze": (580, 580, 1040, 1520),
    "btn_tijiao": (580, 740, 1040, 1560),
    "btn_saodang": (60, 1580, 600, 1910),
    "title_daiban": (260, 90, 820, 360),
    "btn_qianwang": (80, 880, 1000, 1910),
    # Tufa (突发情况)
    "title_tufa": (260, 90, 820, 360),
    "btn_qianwang_diaocha": (220, 880, 860, 1840),
    "btn_kuaisu_diaocha": (500, 1040, 1020, 1280),
    "btn_queding": (240, 1180, 840, 1450),
    # Chuanwen (他的传闻)
    "title_chuanwen": (260, 80, 820, 340),
    "btn_diaocha_seal": (700, 1520, 1060, 1850),
    # Refill dialog (气力值回复 / 吃鸢食)
    "title_refill": (280, 480, 800, 660),
    "tab_use_item_active": (120, 730, 545, 860),
    "btn_refill_confirm": (280, 1250, 800, 1460),
    "btn_refill_plus10": (640, 1150, 890, 1320),
    "btn_modal_close": (920, 260, 1075, 580),
    # Hub (鸢报总界面) & Navigation
    "hub_tufa": (70, 880, 270, 1360),
    "hub_chuanwen": (520, 1140, 720, 1600),
    "hub_daiban": (730, 600, 1010, 1080),
    "btn_back": (20, 30, 180, 180),
}

REQUIRED_TEMPLATES = tuple(DEFAULT_ROIS.keys())

# Quick-investigate green checkmark boxes & tap points in logical 1080x1920 space
QUICK_CHECK_BOXES: Dict[str, Tuple[int, int, int, int, int, int]] = {
    # (x1, y1, x2, y2, tap_x, tap_y)
    "tufa": (440, 1830, 520, 1900, 484, 1867),
    "chuanwen": (810, 1815, 890, 1885, 852, 1846),
}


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

    @staticmethod
    def is_quick_checked(norm_img: np.ndarray, mode: str) -> Tuple[bool, Tuple[int, int]]:
        x1, y1, x2, y2, tap_x, tap_y = QUICK_CHECK_BOXES[mode]
        roi = norm_img[y1:y2, x1:x2]
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        green = cv2.inRange(hsv, np.array([35, 100, 100]), np.array([85, 255, 255]))
        green_px = int((green > 0).sum())
        return green_px >= 120, (tap_x, tap_y)

    def check_refill_item_safe(
        self,
        norm_img: np.ndarray,
        tab_threshold: float = 0.85,
    ) -> Tuple[bool, str]:
        """Triple safety lock ensuring we ONLY consume 鸢食 (item) and NEVER 白金币."""
        # Lock 1: Left tab '用道具回复' must match its active template
        m_tab = self.find_best(norm_img, "tab_use_item_active", tab_threshold)
        if m_tab is None:
            return False, "当前未选中【用道具回复】页签"

        # Lock 2: Matched left tab must be highlighted warm orange (>= 65% pixels)
        tab_patch = norm_img[m_tab.y : m_tab.y + m_tab.h, m_tab.x : m_tab.x + m_tab.w]
        thsv = cv2.cvtColor(tab_patch, cv2.COLOR_BGR2HSV)
        orange_ratio = float(
            ((thsv[:, :, 0] >= 8) & (thsv[:, :, 0] <= 28) & (thsv[:, :, 1] > 90)).mean()
        )
        if orange_ratio < 0.65:
            return False, f"【用道具回复】页签非高亮选中态（orange={orange_ratio:.2f}）"

        # Lock 3: First item card slot must contain a colored 鸢食 icon (not blank)
        slot = norm_img[870:1080, 125:315]
        shsv = cv2.cvtColor(slot, cv2.COLOR_BGR2HSV)
        sat_px = int((shsv[:, :, 1] > 55).sum())
        if sat_px < 2500:
            return False, f"鸢食道具栏为空（sat_px={sat_px}）"

        return True, "OK"

    @staticmethod
    def extract_refill_count_patch(norm_img: np.ndarray) -> np.ndarray:
        """Left feather counter region in 气力值回复 dialog for before/after change check."""
        return norm_img[640:745, 280:470].copy()

    def probe_scores(self, norm_img: np.ndarray) -> Dict[str, float]:
        keys = (
            "title_refill",
            "reward_title",
            "btn_qianwang",
            "btn_qianwang_diaocha",
            "btn_kuaisu_diaocha",
            "btn_queding",
            "btn_diaocha_seal",
            "hub_tufa",
            "hub_chuanwen",
        )
        out: Dict[str, float] = {}
        for name in keys:
            res, *_ = self._match_map(norm_img, name, use_roi=True)
            out[name] = round(float(res.max()), 3)
        return out
