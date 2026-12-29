from __future__ import annotations

import os
import random
import shutil
import subprocess
import time
from pathlib import Path
from typing import List, Optional, Tuple

import cv2
import numpy as np

try:
    import winreg
except ImportError:
    winreg = None

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

COMMON_EMULATOR_PORTS = [16384, 16416, 16448, 16480, 7555, 5555, 5557, 62001]


def _discover_from_registry() -> List[str]:
    found: List[str] = []
    if winreg is None:
        return found

    subkeys = [
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer-12.0",
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayerGlobal-12.0",
        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer-12.0",
        r"SOFTWARE\Netease\MuMuPlayer-12.0",
    ]
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for subkey in subkeys:
            try:
                with winreg.OpenKey(root, subkey) as key:
                    for val_name in ("InstallLocation", "DisplayIcon", "InstallDir"):
                        try:
                            val, _ = winreg.QueryValueEx(key, val_name)
                        except OSError:
                            continue
                        if not isinstance(val, str) or not val.strip():
                            continue
                        raw = val.strip().strip('"').split(",")[0]
                        base = Path(raw)
                        if base.is_file():
                            base = base.parent
                        for cand_dir in (base, base.parent):
                            for rel in ("nx_main/adb.exe", "shell/adb.exe", "adb.exe"):
                                p = cand_dir / rel
                                if p.is_file():
                                    found.append(str(p))
            except OSError:
                continue
    return found


def discover_adb_candidates(preferred: str = "") -> List[str]:
    candidates: List[str] = []

    def add(p: Optional[str]) -> None:
        if p and os.path.isfile(p) and p not in candidates:
            candidates.append(p)

    add(preferred)

    # 1. Detect from running MuMu / emulator / adb processes (works regardless of install drive)
    try:
        ps = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-Process | Where-Object { $_.ProcessName -match 'MuMu|Nemu|adb|dnplayer|HD-Player' -and $_.Path } | Select-Object -ExpandProperty Path) -join \"`n\"",
            ],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=CREATE_NO_WINDOW,
        )
        for line in ps.stdout.splitlines():
            p = Path(line.strip())
            if not p.exists():
                continue
            if p.name.lower() == "adb.exe":
                add(str(p))
                continue
            cur = p.parent
            for _ in range(4):
                add(str(cur / "adb.exe"))
                add(str(cur / "nx_main" / "adb.exe"))
                add(str(cur / "shell" / "adb.exe"))
                if cur.parent == cur:
                    break
                cur = cur.parent
    except Exception:
        pass

    # 2. Detect from Windows registry
    for p in _discover_from_registry():
        add(p)

    # 3. Standard default installation paths across common drives
    for drive in ("C", "D", "E", "F"):
        for rel in (
            r"Program Files\Netease\MuMu Player 12\nx_main\adb.exe",
            r"Program Files\Netease\MuMu Player 12\shell\adb.exe",
            r"Program Files\Netease\MuMuPlayer-12.0\nx_main\adb.exe",
            r"Program Files\Netease\MuMuPlayer-12.0\shell\adb.exe",
            r"Program Files\Netease\MuMuPlayerGlobal-12.0\nx_main\adb.exe",
            r"Program Files\Netease\MuMuPlayerGlobal-12.0\shell\adb.exe",
            r"MuMu Player 12\nx_main\adb.exe",
            r"MuMu Player 12\shell\adb.exe",
        ):
            add(f"{drive}:\\{rel}")

    # 4. System PATH
    add(shutil.which("adb"))
    return candidates


class AdbError(RuntimeError):
    pass


class AdbClient:
    def __init__(self, adb_path: str = "", serial: str = "127.0.0.1:16384") -> None:
        self.adb_path = self._resolve_adb_path(adb_path)
        self.serial = serial
        self._screen_size: Optional[Tuple[int, int]] = None

    @staticmethod
    def _resolve_adb_path(preferred: str) -> str:
        cands = discover_adb_candidates(preferred)
        if cands:
            return cands[0]
        return preferred or "adb"

    def _run(
        self,
        args: List[str],
        timeout: float = 10.0,
        binary: bool = False,
        with_serial: bool = True,
    ) -> subprocess.CompletedProcess:
        cmd = [self.adb_path]
        if with_serial and self.serial:
            cmd.extend(["-s", self.serial])
        cmd.extend(args)
        try:
            return subprocess.run(
                cmd,
                capture_output=True,
                text=not binary,
                timeout=timeout,
                creationflags=CREATE_NO_WINDOW,
            )
        except FileNotFoundError as exc:
            raise AdbError(
                f"找不到 adb.exe（当前：{self.adb_path}）。请确认已启动 MuMu 模拟器，或在界面中手动选择模拟器目录下的 adb.exe。"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise AdbError(f"ADB 命令超时：{' '.join(args)}") from exc

    def list_devices(self) -> List[str]:
        proc = self._run(["devices"], timeout=6.0, with_serial=False)
        devices: List[str] = []
        for line in proc.stdout.splitlines()[1:]:
            parts = line.strip().split()
            if len(parts) >= 2 and parts[1] == "device":
                devices.append(parts[0])
        devices.sort(key=lambda s: (0 if s.startswith("127.0.0.1:") else 1, s))
        return devices

    def connect(self, serial: Optional[str] = None) -> str:
        target = serial or self.serial
        if target and ":" in target:
            self._run(["connect", target], timeout=6.0, with_serial=False)
        devices = self.list_devices()
        if target in devices:
            self.serial = target
            self._screen_size = None
            return target

        for port in COMMON_EMULATOR_PORTS:
            cand = f"127.0.0.1:{port}"
            if cand == target:
                continue
            proc = self._run(["connect", cand], timeout=3.0, with_serial=False)
            if "connected" in (proc.stdout or "").lower():
                devices = self.list_devices()
                if cand in devices:
                    self.serial = cand
                    self._screen_size = None
                    return cand

        if devices:
            self.serial = devices[0]
            self._screen_size = None
            return self.serial

        raise AdbError(
            "未检测到在线的模拟器设备，请确认 MuMu 12 已启动且未关闭 ADB 调试。"
        )

    def get_resolution(self) -> Tuple[int, int]:
        if self._screen_size is not None:
            return self._screen_size
        proc = self._run(["shell", "wm", "size"], timeout=5.0)
        text = proc.stdout or ""
        w, h = 1080, 1920
        for line in text.splitlines():
            if ":" in line and "x" in line:
                size_part = line.split(":")[-1].strip()
                parts = size_part.lower().split("x")
                if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                    w, h = int(parts[0]), int(parts[1])
        self._screen_size = (w, h)
        return self._screen_size

    def screencap(self, retries: int = 2) -> np.ndarray:
        last_err: Optional[Exception] = None
        for attempt in range(retries + 1):
            try:
                proc = self._run(["exec-out", "screencap", "-p"], timeout=8.0, binary=True)
                raw = proc.stdout
                if proc.returncode != 0 or not raw or len(raw) < 1000:
                    raise AdbError(f"截屏数据异常 (code={proc.returncode}, bytes={len(raw) if raw else 0})")
                img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
                if img is None:
                    raise AdbError("PNG 图像解码失败")
                h, w = img.shape[:2]
                self._screen_size = (w, h)
                return img
            except Exception as exc:
                last_err = exc
                if attempt < retries:
                    time.sleep(0.25)
        raise AdbError(f"ADB 截屏失败：{last_err}")

    def tap(
        self,
        x: int,
        y: int,
        jitter_x: int = 8,
        jitter_y: int = 5,
    ) -> Tuple[int, int]:
        w, h = self._screen_size or (1080, 1920)
        tx = x + (random.randint(-jitter_x, jitter_x) if jitter_x > 0 else 0)
        ty = y + (random.randint(-jitter_y, jitter_y) if jitter_y > 0 else 0)
        tx = max(2, min(w - 3, int(tx)))
        ty = max(2, min(h - 3, int(ty)))
        proc = self._run(["shell", "input", "tap", str(tx), str(ty)], timeout=5.0)
        if proc.returncode != 0:
            raise AdbError(f"点击失败 ({tx}, {ty}): {proc.stderr.strip()}")
        return tx, ty


def save_image(path: Path, img: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError(f"编码图片失败：{path}")
    buf.tofile(str(path))


def load_image(path: Path) -> np.ndarray:
    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(f"读取图片失败：{path}")
    return img
