from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List

IS_FROZEN = bool(getattr(sys, "frozen", False))

# Writable directory: next to the .exe when frozen, or repo root when running from source
APP_DIR = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent
# Read-only bundled resource directory inside PyInstaller package
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR)) if IS_FROZEN else APP_DIR

TEMPLATES_DIR = RESOURCE_DIR / "templates"
EXTERNAL_TEMPLATES_DIR = APP_DIR / "templates"
DEBUG_DIR = APP_DIR / "debug"
CONFIG_PATH = APP_DIR / "config.json"

SPEED_PRESETS = {
    "极速": (0.55, 0.85),
    "标准": (0.80, 1.15),
    "稳妥": (1.15, 1.60),
}

MODE_NAMES = {
    "daiban": "待办公务",
    "tufa": "突发情况",
    "chuanwen": "他的传闻",
}


def resolve_templates_dir() -> Path:
    """Prefer external templates/ next to the exe if present, otherwise use bundled templates."""
    if EXTERNAL_TEMPLATES_DIR.is_dir() and any(EXTERNAL_TEMPLATES_DIR.glob("*.png")):
        return EXTERNAL_TEMPLATES_DIR
    return TEMPLATES_DIR


@dataclass
class BotConfig:
    adb_path: str = ""  # 留空时自动检测 MuMu 12 / 系统 ADB
    device_serial: str = "127.0.0.1:16384"
    enable_daiban: bool = True
    enable_tufa: bool = True
    enable_chuanwen: bool = True
    auto_refill: bool = False  # 自动吃鸢食补充气力值（三重防误花白金币保护）
    target_count: int = 10  # 每项刷取次数；0 表示不限，直到气力/鸢食耗尽或手动停止
    speed_preset: str = "标准"
    action_delay_min: float = 0.80
    action_delay_max: float = 1.15
    poll_interval: float = 0.35
    jitter_x: int = 10
    jitter_y: int = 6
    stuck_timeout: float = 15.0
    card_wait_timeout: float = 18.0
    max_same_state_taps: int = 6
    save_debug_on_stop: bool = True
    beep_on_stop: bool = True
    always_on_top: bool = False
    thresholds: Dict[str, float] = field(
        default_factory=lambda: {
            "reward_title": 0.75,
            "btn_xuanze": 0.78,
            "btn_tijiao": 0.78,
            "btn_saodang": 0.78,
            "btn_qianwang": 0.74,
            "title_daiban": 0.90,
            "title_tufa": 0.90,
            "btn_qianwang_diaocha": 0.78,
            "btn_kuaisu_diaocha": 0.78,
            "btn_queding": 0.78,
            "title_chuanwen": 0.82,
            "btn_diaocha_seal": 0.75,
            "title_refill": 0.80,
            "tab_use_item_active": 0.85,
            "btn_refill_confirm": 0.78,
            "btn_refill_plus10": 0.78,
            "btn_modal_close": 0.64,
            "hub_tufa": 0.82,
            "hub_chuanwen": 0.82,
            "hub_daiban": 0.85,
            "btn_back": 0.78,
        }
    )

    def enabled_modes(self) -> List[str]:
        modes: List[str] = []
        if self.enable_daiban:
            modes.append("daiban")
        if self.enable_tufa:
            modes.append("tufa")
        if self.enable_chuanwen:
            modes.append("chuanwen")
        return modes

    def apply_speed_preset(self, preset: str) -> None:
        if preset in SPEED_PRESETS:
            self.speed_preset = preset
            self.action_delay_min, self.action_delay_max = SPEED_PRESETS[preset]

    def save(self, path: Path = CONFIG_PATH) -> None:
        path.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> "BotConfig":
        cfg = cls()
        if not path.exists():
            return cfg
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return cfg
        default_thresholds = dict(cfg.thresholds)
        for key, value in raw.items():
            if key == "thresholds" and isinstance(value, dict):
                default_thresholds.update({k: float(v) for k, v in value.items()})
                cfg.thresholds = default_thresholds
            elif hasattr(cfg, key):
                setattr(cfg, key, value)
        return cfg
