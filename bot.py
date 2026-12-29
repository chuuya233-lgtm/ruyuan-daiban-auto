from __future__ import annotations

import argparse
import random
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional

from adb_client import AdbClient, AdbError, save_image
from config import BotConfig, DEBUG_DIR
from matcher import TemplateMatcher

try:
    import winsound
except ImportError:
    winsound = None


@dataclass
class RunStats:
    completed: int = 0
    decision: int = 0
    supply: int = 0
    battle: int = 0
    other: int = 0
    started_at: float = 0.0

    @property
    def elapsed(self) -> float:
        return max(0.0, time.time() - self.started_at) if self.started_at else 0.0


class RuyuanBot:
    def __init__(
        self,
        config: BotConfig,
        on_log: Optional[Callable[[str], None]] = None,
        on_state: Optional[Callable[[str], None]] = None,
        on_stats: Optional[Callable[[RunStats], None]] = None,
        on_finish: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.config = config
        self.on_log = on_log or (lambda msg: print(msg, flush=True))
        self.on_state = on_state or (lambda _s: None)
        self.on_stats = on_stats or (lambda _st: None)
        self.on_finish = on_finish or (lambda _reason: None)

        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.stats = RunStats()

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._pause_event.clear()
        self.stats = RunStats(started_at=time.time())
        self._thread = threading.Thread(target=self._run_loop, name="RuyuanBot", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._pause_event.clear()

    def toggle_pause(self) -> bool:
        if self._pause_event.is_set():
            self._pause_event.clear()
            self._log("已恢复运行。")
            return False
        self._pause_event.set()
        self._log("已暂停，等待恢复...")
        self.on_state("已暂停")
        return True

    def _log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.on_log(f"[{ts}] {msg}")

    def _beep(self) -> None:
        if self.config.beep_on_stop and winsound is not None:
            try:
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            except Exception:
                pass

    def _sleep(self, seconds: float) -> bool:
        end = time.time() + max(0.0, seconds)
        while time.time() < end:
            if self._stop_event.is_set():
                return False
            time.sleep(min(0.05, max(0.01, end - time.time())))
        return not self._stop_event.is_set()

    def _wait_if_paused(self) -> bool:
        while self._pause_event.is_set():
            if self._stop_event.is_set():
                return False
            time.sleep(0.1)
        return not self._stop_event.is_set()

    def _action_delay(self) -> float:
        lo = max(0.2, min(self.config.action_delay_min, self.config.action_delay_max))
        hi = max(lo, self.config.action_delay_max)
        return random.uniform(lo, hi)

    def _save_debug(self, prefix: str, img) -> Optional[str]:
        if not self.config.save_debug_on_stop or img is None:
            return None
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = DEBUG_DIR / f"{prefix}_{ts}.png"
        try:
            save_image(path, img)
            return str(path)
        except Exception:
            return None

    def _run_loop(self) -> None:
        finish_reason = "已手动停止"
        last_frame = None
        try:
            adb = AdbClient(self.config.adb_path, self.config.device_serial)
            serial = adb.connect(self.config.device_serial)
            w, h = adb.get_resolution()
            matcher = TemplateMatcher()
            self._log(f"已连接设备 {serial}（分辨率 {w}x{h}），开始自动刷取待办公务...")
            if self.config.target_count > 0:
                self._log(f"本次目标次数：{self.config.target_count} 次")
            else:
                self._log("本次目标次数：不限（直到羽毛耗尽或手动停止）")
            self.on_stats(self.stats)

            th = self.config.thresholds
            last_state = ""
            same_state_taps = 0
            unknown_since: Optional[float] = None
            card_wait_since: Optional[float] = None
            pending_event: Optional[str] = None
            counted_current_reward = False

            while not self._stop_event.is_set():
                if not self._wait_if_paused():
                    break

                frame = adb.screencap()
                last_frame = frame
                norm, sx, sy = matcher.normalize_frame(frame)

                # 1. 获得奖励结算弹窗（最高优先级）
                m_rew = matcher.find_best(norm, "reward_title", th["reward_title"])
                if m_rew is not None:
                    unknown_since = None
                    card_wait_since = None
                    if last_state == "REWARD":
                        same_state_taps += 1
                    else:
                        same_state_taps = 1
                        counted_current_reward = False
                    last_state = "REWARD"

                    if same_state_taps > self.config.max_same_state_taps:
                        saved = self._save_debug("stuck_reward", frame)
                        finish_reason = f"奖励弹窗长时间未能关闭，已自动停止{f'（截图：{saved}）' if saved else ''}"
                        break

                    if not counted_current_reward:
                        self.stats.completed += 1
                        if pending_event == "decision":
                            self.stats.decision += 1
                        elif pending_event == "supply":
                            self.stats.supply += 1
                        elif pending_event == "battle":
                            self.stats.battle += 1
                        else:
                            self.stats.other += 1
                        pending_event = None
                        counted_current_reward = True
                        self.on_stats(self.stats)

                    self.on_state("领取奖励")
                    bx = random.randint(420, 660)
                    by = random.randint(1440, 1580)
                    dx, dy = matcher.to_device_xy(bx, by, sx, sy)
                    adb.tap(dx, dy, jitter_x=0, jitter_y=0)
                    self._log(
                        f"已领取奖励，累计完成 {self.stats.completed} 次"
                        + (f" / {self.config.target_count}" if self.config.target_count > 0 else "")
                    )
                    if not self._sleep(self._action_delay()):
                        break
                    continue

                # 2. 决策事件：点击最上方第 1 个【选择】
                m_xuanze_list = matcher.find_all(norm, "btn_xuanze", th["btn_xuanze"], min_dist=120)
                if m_xuanze_list:
                    unknown_since = None
                    card_wait_since = None
                    m_xuanze_list.sort(key=lambda m: m.cy)
                    top_opt = m_xuanze_list[0]
                    if last_state == "DECISION":
                        same_state_taps += 1
                    else:
                        same_state_taps = 1
                    last_state = "DECISION"
                    if same_state_taps > self.config.max_same_state_taps:
                        saved = self._save_debug("stuck_decision", frame)
                        finish_reason = f"决策事件连续点击未响应，已自动停止{f'（截图：{saved}）' if saved else ''}"
                        break

                    pending_event = "decision"
                    self.on_state("决策事件 → 选1")
                    dx, dy = matcher.to_device_xy(top_opt.cx, top_opt.cy, sx, sy)
                    adb.tap(dx, dy, self.config.jitter_x, self.config.jitter_y)
                    self._log(f"决策事件：选择第 1 项 (score={top_opt.score:.2f})")
                    if not self._sleep(self._action_delay()):
                        break
                    continue

                # 3. 物资支援：点击【提交】
                m_tijiao = matcher.find_best(norm, "btn_tijiao", th["btn_tijiao"])
                if m_tijiao is not None:
                    unknown_since = None
                    card_wait_since = None
                    if last_state == "SUPPLY":
                        same_state_taps += 1
                    else:
                        same_state_taps = 1
                    last_state = "SUPPLY"
                    if same_state_taps > self.config.max_same_state_taps:
                        saved = self._save_debug("stuck_supply", frame)
                        finish_reason = f"物资支援连续点击未响应（请检查物资是否不足），已自动停止{f'（截图：{saved}）' if saved else ''}"
                        break

                    pending_event = "supply"
                    self.on_state("物资支援 → 提交")
                    dx, dy = matcher.to_device_xy(m_tijiao.cx, m_tijiao.cy, sx, sy)
                    adb.tap(dx, dy, self.config.jitter_x, self.config.jitter_y)
                    self._log(f"物资支援：点击提交 (score={m_tijiao.score:.2f})")
                    if not self._sleep(self._action_delay()):
                        break
                    continue

                # 4. 请求出战：点击【扫荡】
                m_saodang = matcher.find_best(norm, "btn_saodang", th["btn_saodang"])
                if m_saodang is not None:
                    unknown_since = None
                    card_wait_since = None
                    if last_state == "BATTLE":
                        same_state_taps += 1
                    else:
                        same_state_taps = 1
                    last_state = "BATTLE"
                    if same_state_taps > self.config.max_same_state_taps:
                        saved = self._save_debug("stuck_battle", frame)
                        finish_reason = f"请求出战连续点击扫荡未响应，已自动停止{f'（截图：{saved}）' if saved else ''}"
                        break

                    pending_event = "battle"
                    self.on_state("请求出战 → 扫荡")
                    dx, dy = matcher.to_device_xy(m_saodang.cx, m_saodang.cy, sx, sy)
                    adb.tap(dx, dy, self.config.jitter_x, self.config.jitter_y)
                    self._log(f"请求出战：点击扫荡 (score={m_saodang.score:.2f})")
                    if not self._sleep(self._action_delay()):
                        break
                    continue

                # 5. 待办公务主列表：检查目标次数 -> 点击可用【前往】
                m_qw_list = matcher.find_all(norm, "btn_qianwang", th["btn_qianwang"], min_dist=140)
                if m_qw_list:
                    unknown_since = None
                    card_wait_since = None
                    if self.config.target_count > 0 and self.stats.completed >= self.config.target_count:
                        finish_reason = f"已达成目标次数：{self.stats.completed} 次！"
                        break

                    if last_state == "MAIN_LIST":
                        same_state_taps += 1
                    else:
                        same_state_taps = 1
                    last_state = "MAIN_LIST"
                    if same_state_taps > self.config.max_same_state_taps:
                        saved = self._save_debug("stuck_main", frame)
                        finish_reason = f"连续点击【前往】未进入事件（可能羽毛已耗尽），已自动停止{f'（截图：{saved}）' if saved else ''}"
                        break

                    # 按从上到下、从左到右排序，选第 1 张可用卡片
                    m_qw_list.sort(key=lambda m: (m.cy // 300, m.cx))
                    target_card = m_qw_list[0]
                    self.on_state("待办公务 → 前往")
                    dx, dy = matcher.to_device_xy(target_card.cx, target_card.cy, sx, sy)
                    adb.tap(dx, dy, self.config.jitter_x, self.config.jitter_y)
                    self._log(
                        f"待办公务：检测到 {len(m_qw_list)} 张卡片，点击【前往】({target_card.cx},{target_card.cy}, score={target_card.score:.2f})"
                    )
                    if not self._sleep(self._action_delay()):
                        break
                    continue

                # 6. 位于待办公务页面但暂时没有可用卡片（新情报抵达刷新中）
                m_title = matcher.find_best(norm, "title_daiban", th["title_daiban"])
                if m_title is not None:
                    unknown_since = None
                    if self.config.target_count > 0 and self.stats.completed >= self.config.target_count:
                        finish_reason = f"已达成目标次数：{self.stats.completed} 次！"
                        break
                    if card_wait_since is None:
                        card_wait_since = time.time()
                        self._log("待办公务卡片刷新中，等待新情报抵达...")
                    self.on_state("等待情报刷新")
                    if time.time() - card_wait_since >= self.config.card_wait_timeout:
                        saved = self._save_debug("no_cards", frame)
                        finish_reason = f"等待超过 {int(self.config.card_wait_timeout)} 秒仍无可用卡片（可能羽毛已耗尽），已停止{f'（截图：{saved}）' if saved else ''}"
                        break
                    if not self._sleep(0.5):
                        break
                    continue

                # 7. 未识别画面（过场动画 / 异常弹窗 / 羽毛不足购买弹窗）——绝不盲点！
                card_wait_since = None
                if unknown_since is None:
                    unknown_since = time.time()
                    scores = matcher.probe_scores(norm)
                    self._log(f"等待界面过渡（未识别画面，匹配分：{scores}）...")
                self.on_state("等待过渡/未知界面")
                if time.time() - unknown_since >= self.config.stuck_timeout:
                    saved = self._save_debug("stuck_unknown", frame)
                    finish_reason = (
                        f"界面停留未知状态超过 {int(self.config.stuck_timeout)} 秒（防误点保护已触发，未点击），"
                        f"请检查模拟器画面{f'（截图：{saved}）' if saved else ''}"
                    )
                    break
                if not self._sleep(self.config.poll_interval):
                    break

        except AdbError as exc:
            finish_reason = f"ADB 异常：{exc}"
        except Exception as exc:
            saved = self._save_debug("error", last_frame)
            finish_reason = f"运行出错：{exc}{f'（截图：{saved}）' if saved else ''}"

        self._log(
            f"结束运行：{finish_reason} | 共完成 {self.stats.completed} 次"
            f"（决策 {self.stats.decision} / 物资 {self.stats.supply} / 扫荡 {self.stats.battle}），"
            f"耗时 {self.stats.elapsed:.1f}s"
        )
        self.on_state("已停止")
        self.on_stats(self.stats)
        self._beep()
        self.on_finish(finish_reason)


def main() -> None:
    parser = argparse.ArgumentParser(description="如鸢待办公务自动刷取工具（命令行模式）")
    parser.add_argument("--count", type=int, default=5, help="目标刷取次数（0 表示不限）")
    parser.add_argument("--serial", type=str, default="", help="ADB 设备序列号")
    parser.add_argument("--speed", choices=list(["极速", "标准", "稳妥"]), default="标准", help="速度档位")
    args = parser.parse_args()

    cfg = BotConfig.load()
    cfg.target_count = args.count
    if args.serial:
        cfg.device_serial = args.serial
    cfg.apply_speed_preset(args.speed)

    done = threading.Event()
    bot = RuyuanBot(cfg, on_finish=lambda _r: done.set())
    bot.start()
    try:
        while not done.is_set():
            time.sleep(0.2)
    except KeyboardInterrupt:
        bot.stop()
        done.wait(timeout=3.0)


if __name__ == "__main__":
    main()
