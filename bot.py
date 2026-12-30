from __future__ import annotations

import argparse
import random
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Dict, List, Optional, Set

import numpy as np

from adb_client import AdbClient, AdbError, save_image
from config import BotConfig, DEBUG_DIR, MODE_NAMES
from matcher import TemplateMatcher

try:
    import winsound
except ImportError:
    winsound = None


@dataclass
class RunStats:
    completed: int = 0
    daiban: int = 0
    decision: int = 0
    supply: int = 0
    battle: int = 0
    tufa: int = 0
    chuanwen: int = 0
    refills: int = 0
    started_at: float = 0.0

    def mode_count(self, mode: str) -> int:
        if mode == "daiban":
            return self.daiban
        if mode == "tufa":
            return self.tufa
        if mode == "chuanwen":
            return self.chuanwen
        return 0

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
            enabled_modes: List[str] = self.config.enabled_modes()
            if not enabled_modes:
                raise RuntimeError("请至少勾选一个要刷取的鸢报栏目。")

            adb = AdbClient(self.config.adb_path, self.config.device_serial)
            serial = adb.connect(self.config.device_serial)
            w, h = adb.get_resolution()
            matcher = TemplateMatcher()

            mode_desc = " / ".join(MODE_NAMES[m] for m in enabled_modes)
            refill_desc = "开启（仅吃鸢食，绝不花白金币）" if self.config.auto_refill else "关闭"
            target_desc = f"每项 {self.config.target_count} 次" if self.config.target_count > 0 else "刷完当前气力/鸢食"
            self._log(f"已连接设备 {serial}（分辨率 {w}x{h}）")
            self._log(f"勾选栏目：{mode_desc} | 目标：{target_desc} | 自动吃鸢食：{refill_desc}")
            self.on_stats(self.stats)

            th = self.config.thresholds
            finished_modes: Set[str] = set()
            active_mode: Optional[str] = None
            exiting_to_hub = False

            last_state = ""
            same_state_taps = 0
            unknown_since: Optional[float] = None
            unknown_logged = False
            card_wait_since: Optional[float] = None
            pending_event: Optional[str] = None
            counted_current_reward = False
            mode_finish_reasons: Dict[str, str] = {}

            def next_pending_mode() -> Optional[str]:
                for m in enabled_modes:
                    if m not in finished_modes:
                        return m
                return None

            def mode_reached_target(mode: str) -> bool:
                return self.config.target_count > 0 and self.stats.mode_count(mode) >= self.config.target_count

            def mark_mode_done(mode: Optional[str], reason: str) -> bool:
                """Marks mode finished. Returns True if all enabled modes are done."""
                nonlocal exiting_to_hub, active_mode, same_state_taps, last_state
                if mode and mode in enabled_modes and mode not in finished_modes:
                    finished_modes.add(mode)
                    mode_finish_reasons[mode] = reason
                    self._log(f"【{MODE_NAMES[mode]}】已结束（{reason}，本次完成 {self.stats.mode_count(mode)} 次）")
                active_mode = None
                same_state_taps = 0
                last_state = ""
                if next_pending_mode() is None:
                    return True
                exiting_to_hub = True
                return False

            def is_hub(norm_img) -> bool:
                return (
                    matcher.find_best(norm_img, "hub_tufa", th["hub_tufa"]) is not None
                    or matcher.find_best(norm_img, "hub_chuanwen", th["hub_chuanwen"]) is not None
                )

            def tap_logic(cx: int, cy: int, sx: float, sy: float, jx: Optional[int] = None, jy: Optional[int] = None) -> None:
                dx, dy = matcher.to_device_xy(cx, cy, sx, sy)
                adb.tap(
                    dx,
                    dy,
                    self.config.jitter_x if jx is None else jx,
                    self.config.jitter_y if jy is None else jy,
                )

            while not self._stop_event.is_set():
                if not self._wait_if_paused():
                    break

                frame = adb.screencap()
                last_frame = frame
                norm, sx, sy = matcher.normalize_frame(frame)

                # ============================================================
                # 0. 气力值回复（吃鸢食）弹窗 —— 最高优先级
                # ============================================================
                m_refill = matcher.find_best(norm, "title_refill", th["title_refill"])
                if m_refill is not None:
                    unknown_since = None
                    card_wait_since = None
                    m_close = matcher.find_best(norm, "btn_modal_close", th["btn_modal_close"])
                    close_xy = (m_close.cx, m_close.cy) if m_close else (1007, 465)

                    if exiting_to_hub:
                        self.on_state("返回总界面 → 关闭弹窗")
                        tap_logic(close_xy[0], close_xy[1], sx, sy, 4, 4)
                        if not self._sleep(0.75):
                            break
                        continue

                    if not self.config.auto_refill:
                        self._log("检测到【气力值回复】弹窗（未开启自动吃鸢食），关闭弹窗...")
                        self.on_state("气力耗尽 → 关闭弹窗")
                        tap_logic(close_xy[0], close_xy[1], sx, sy, 4, 4)
                        if not self._sleep(0.85):
                            break
                        if mark_mode_done(active_mode or next_pending_mode(), "气力值已耗尽"):
                            finish_reason = "勾选栏目气力值已全部刷完！"
                            break
                        continue

                    # auto_refill is ON -> run triple safety lock!
                    safe, safety_msg = matcher.check_refill_item_safe(norm, th["tab_use_item_active"])
                    if not safe:
                        self._log(f"防误花白金币安全拦截：{safety_msg}，绝不点击确认，关闭弹窗！")
                        self.on_state("鸢食不足 → 安全拦截")
                        tap_logic(close_xy[0], close_xy[1], sx, sy, 4, 4)
                        if not self._sleep(0.85):
                            break
                        if mark_mode_done(active_mode or next_pending_mode(), f"鸢食耗尽({safety_msg})"):
                            finish_reason = f"鸢食已用尽（{safety_msg}），已安全停止！"
                            break
                        continue

                    m_confirm = matcher.find_best(norm, "btn_refill_confirm", th["btn_refill_confirm"])
                    if m_confirm is None:
                        saved = self._save_debug("refill_no_confirm", frame)
                        finish_reason = f"气力值回复弹窗未识别到确认按钮{f'（截图：{saved}）' if saved else ''}"
                        break

                    # Smart batch: tap +10 once when unlimited or remaining >= 11
                    cur_m = active_mode or next_pending_mode()
                    remaining = (
                        0
                        if self.config.target_count == 0
                        else max(0, self.config.target_count - (self.stats.mode_count(cur_m) if cur_m else 0))
                    )
                    batch_label = "+1"
                    before_patch = matcher.extract_refill_count_patch(norm)
                    if self.config.target_count == 0 or remaining >= 11:
                        m_p10 = matcher.find_best(norm, "btn_refill_plus10", th["btn_refill_plus10"])
                        if m_p10 is not None:
                            tap_logic(m_p10.cx, m_p10.cy, sx, sy, 4, 4)
                            batch_label = "+11"
                            if not self._sleep(0.30):
                                break

                    self.on_state(f"自动吃鸢食 ({batch_label})")
                    tap_logic(m_confirm.cx, m_confirm.cy, sx, sy, 8, 5)
                    if not self._sleep(0.85):
                        break

                    # Verify feather count visually changed before closing dialog
                    verify_frame = adb.screencap()
                    verify_norm, vsx, vsy = matcher.normalize_frame(verify_frame)
                    after_patch = matcher.extract_refill_count_patch(verify_norm)
                    diff = float(np.mean(np.abs(after_patch.astype(np.float32) - before_patch.astype(np.float32))))

                    # Refill modal stays open after confirm -> MUST close with X!
                    m_close2 = matcher.find_best(verify_norm, "btn_modal_close", th["btn_modal_close"])
                    cxy = (m_close2.cx, m_close2.cy) if m_close2 else (1007, 465)
                    tap_logic(cxy[0], cxy[1], vsx, vsy, 4, 4)
                    if not self._sleep(0.75):
                        break

                    if diff < 1.2:
                        self._log("点击确认后气力值无变化（可能鸢食不足或已达上限），结束当前栏目。")
                        if mark_mode_done(cur_m, "鸢食已耗尽"):
                            finish_reason = "鸢食已耗尽，所有勾选栏目已停止！"
                            break
                        continue

                    self.stats.refills += 1
                    self.on_stats(self.stats)
                    same_state_taps = 0
                    last_state = "REFILL_DONE"
                    self._log(f"自动吃鸢食成功（{batch_label}，累计补充 {self.stats.refills} 次），继续刷取...")
                    continue

                # ============================================================
                # 1. 返回总界面过渡模式（切换下一个勾选栏目时）
                # ============================================================
                if exiting_to_hub:
                    unknown_since = None
                    card_wait_since = None
                    if is_hub(norm):
                        exiting_to_hub = False
                        same_state_taps = 0
                        last_state = "HUB"
                        # Fall through immediately to Hub dispatcher below
                    else:
                        if last_state == "EXITING":
                            same_state_taps += 1
                        else:
                            same_state_taps = 1
                        last_state = "EXITING"
                        if same_state_taps > 10:
                            saved = self._save_debug("stuck_exiting", frame)
                            finish_reason = f"返回鸢报总界面超时，已停止{f'（截图：{saved}）' if saved else ''}"
                            break

                        # Unwind any lingering reward/modal before tapping Back
                        if matcher.find_best(norm, "reward_title", th["reward_title"]) is not None:
                            tap_logic(random.randint(420, 660), random.randint(1440, 1580), sx, sy, 0, 0)
                        elif (m_qd := matcher.find_best(norm, "btn_queding", th["btn_queding"])) is not None:
                            tap_logic(m_qd.cx, m_qd.cy, sx, sy)
                        elif (m_mc := matcher.find_best(norm, "btn_modal_close", th["btn_modal_close"])) is not None:
                            self.on_state("返回总界面 → 关闭弹窗")
                            tap_logic(m_mc.cx, m_mc.cy, sx, sy, 4, 4)
                        elif (m_bk := matcher.find_best(norm, "btn_back", th["btn_back"])) is not None:
                            self.on_state("返回鸢报总界面")
                            tap_logic(m_bk.cx, m_bk.cy, sx, sy, 4, 4)
                        else:
                            self.on_state("等待返回总界面")
                        if not self._sleep(0.95):
                            break
                        continue

                # ============================================================
                # 2. 获得奖励结算弹窗（待办公务 & 他的传闻 共用）
                # ============================================================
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
                        if pending_event == "chuanwen" or active_mode == "chuanwen":
                            self.stats.chuanwen += 1
                            cur_label = "他的传闻"
                            cur_cnt = self.stats.chuanwen
                        else:
                            self.stats.daiban += 1
                            if pending_event == "decision":
                                self.stats.decision += 1
                            elif pending_event == "supply":
                                self.stats.supply += 1
                            elif pending_event == "battle":
                                self.stats.battle += 1
                            cur_label = "待办公务"
                            cur_cnt = self.stats.daiban
                        pending_event = None
                        counted_current_reward = True
                        self.on_stats(self.stats)
                        self._log(
                            f"【{cur_label}】已领奖（本栏 {cur_cnt}"
                            + (f"/{self.config.target_count}" if self.config.target_count > 0 else "")
                            + f" | 总计 {self.stats.completed}）"
                        )

                    self.on_state("领取奖励")
                    tap_logic(random.randint(420, 660), random.randint(1440, 1580), sx, sy, 0, 0)
                    if not self._sleep(self._action_delay()):
                        break
                    continue

                # ============================================================
                # 3. 突发情况结算弹窗：【确定】
                # ============================================================
                m_queding = matcher.find_best(norm, "btn_queding", th["btn_queding"])
                if m_queding is not None:
                    unknown_since = None
                    card_wait_since = None
                    active_mode = "tufa"
                    if last_state == "TUFA_RESULT":
                        same_state_taps += 1
                    else:
                        same_state_taps = 1
                        counted_current_reward = False
                    last_state = "TUFA_RESULT"

                    if same_state_taps > self.config.max_same_state_taps:
                        saved = self._save_debug("stuck_tufa_result", frame)
                        finish_reason = f"突发情况结算弹窗连续点击未响应，已自动停止{f'（截图：{saved}）' if saved else ''}"
                        break

                    if not counted_current_reward:
                        self.stats.completed += 1
                        self.stats.tufa += 1
                        counted_current_reward = True
                        self.on_stats(self.stats)
                        self._log(
                            f"【突发情况】完成调查并确认奖励（本栏 {self.stats.tufa}"
                            + (f"/{self.config.target_count}" if self.config.target_count > 0 else "")
                            + f" | 总计 {self.stats.completed}）"
                        )

                    self.on_state("突发情况 → 确定领奖")
                    tap_logic(m_queding.cx, m_queding.cy, sx, sy)
                    if not self._sleep(self._action_delay()):
                        break
                    continue

                # ============================================================
                # 4. 突发情况「预计调查数据」弹窗：【快速调查】
                # ============================================================
                m_kuaisu = matcher.find_best(norm, "btn_kuaisu_diaocha", th["btn_kuaisu_diaocha"])
                if m_kuaisu is not None:
                    unknown_since = None
                    card_wait_since = None
                    active_mode = "tufa"
                    if last_state == "TUFA_CONFIRM":
                        same_state_taps += 1
                    else:
                        same_state_taps = 1
                    last_state = "TUFA_CONFIRM"
                    if same_state_taps > self.config.max_same_state_taps:
                        saved = self._save_debug("stuck_tufa_quick", frame)
                        finish_reason = f"预计调查数据弹窗连续点击快速调查未响应，已自动停止{f'（截图：{saved}）' if saved else ''}"
                        break

                    self.on_state("突发情况 → 快速调查")
                    tap_logic(m_kuaisu.cx, m_kuaisu.cy, sx, sy)
                    self._log(f"突发情况：点击【快速调查】 (score={m_kuaisu.score:.2f})")
                    if not self._sleep(self._action_delay()):
                        break
                    continue

                # ============================================================
                # 5. 待办公务子事件：决策选1 / 物资提交 / 请求出战扫荡
                # ============================================================
                m_xuanze_list = matcher.find_all(norm, "btn_xuanze", th["btn_xuanze"], min_dist=120)
                if m_xuanze_list:
                    unknown_since = None
                    card_wait_since = None
                    active_mode = "daiban"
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
                    self.on_state("待办公务 → 决策选1")
                    tap_logic(top_opt.cx, top_opt.cy, sx, sy)
                    self._log(f"待办公务·决策事件：选择第 1 项 (score={top_opt.score:.2f})")
                    if not self._sleep(self._action_delay()):
                        break
                    continue

                m_tijiao = matcher.find_best(norm, "btn_tijiao", th["btn_tijiao"])
                if m_tijiao is not None:
                    unknown_since = None
                    card_wait_since = None
                    active_mode = "daiban"
                    if last_state == "SUPPLY":
                        same_state_taps += 1
                    else:
                        same_state_taps = 1
                    last_state = "SUPPLY"
                    if same_state_taps > self.config.max_same_state_taps:
                        saved = self._save_debug("stuck_supply", frame)
                        finish_reason = f"物资支援连续点击未响应，已自动停止{f'（截图：{saved}）' if saved else ''}"
                        break

                    pending_event = "supply"
                    self.on_state("待办公务 → 物资提交")
                    tap_logic(m_tijiao.cx, m_tijiao.cy, sx, sy)
                    self._log(f"待办公务·物资支援：点击提交 (score={m_tijiao.score:.2f})")
                    if not self._sleep(self._action_delay()):
                        break
                    continue

                m_saodang = matcher.find_best(norm, "btn_saodang", th["btn_saodang"])
                if m_saodang is not None:
                    unknown_since = None
                    card_wait_since = None
                    active_mode = "daiban"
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
                    self.on_state("待办公务 → 扫荡")
                    tap_logic(m_saodang.cx, m_saodang.cy, sx, sy)
                    self._log(f"待办公务·请求出战：点击扫荡 (score={m_saodang.score:.2f})")
                    if not self._sleep(self._action_delay()):
                        break
                    continue

                # ============================================================
                # 6. 待办公务主列表
                # ============================================================
                m_qw_list = matcher.find_all(norm, "btn_qianwang", th["btn_qianwang"], min_dist=140)
                m_title_db = matcher.find_best(norm, "title_daiban", th["title_daiban"])
                if m_qw_list or m_title_db is not None:
                    unknown_since = None
                    if ("daiban" not in enabled_modes) or ("daiban" in finished_modes) or mode_reached_target("daiban"):
                        reason = "已达目标次数" if mode_reached_target("daiban") else "未勾选或已完成"
                        if mark_mode_done("daiban", reason):
                            finish_reason = "所有勾选栏目已达成目标！"
                            break
                        continue

                    active_mode = "daiban"
                    if m_qw_list:
                        card_wait_since = None
                        if last_state == "DAIBAN_LIST":
                            same_state_taps += 1
                        else:
                            same_state_taps = 1
                        last_state = "DAIBAN_LIST"
                        if same_state_taps > self.config.max_same_state_taps:
                            saved = self._save_debug("stuck_daiban", frame)
                            finish_reason = f"连续点击【前往】未进入事件，已自动停止{f'（截图：{saved}）' if saved else ''}"
                            break

                        m_qw_list.sort(key=lambda m: (m.cy // 300, m.cx))
                        card = m_qw_list[0]
                        self.on_state("待办公务 → 前往")
                        tap_logic(card.cx, card.cy, sx, sy)
                        self._log(f"待办公务：点击【前往】({card.cx},{card.cy}, score={card.score:.2f})")
                        if not self._sleep(self._action_delay()):
                            break
                    else:
                        if card_wait_since is None:
                            card_wait_since = time.time()
                            self._log("待办公务卡片刷新中，等待新情报抵达...")
                        self.on_state("待办公务 → 等待刷新")
                        if time.time() - card_wait_since >= self.config.card_wait_timeout:
                            if mark_mode_done("daiban", "卡片长时间未刷新"):
                                finish_reason = "等待待办公务刷新超时，已停止。"
                                break
                            continue
                        if not self._sleep(0.5):
                            break
                    continue

                # ============================================================
                # 7. 突发情况主列表
                # ============================================================
                m_qwdc_list = matcher.find_all(norm, "btn_qianwang_diaocha", th["btn_qianwang_diaocha"], min_dist=180)
                m_title_tf = matcher.find_best(norm, "title_tufa", th["title_tufa"])
                if m_qwdc_list or m_title_tf is not None:
                    unknown_since = None
                    if ("tufa" not in enabled_modes) or ("tufa" in finished_modes) or mode_reached_target("tufa"):
                        reason = "已达目标次数" if mode_reached_target("tufa") else "未勾选或已完成"
                        if mark_mode_done("tufa", reason):
                            finish_reason = "所有勾选栏目已达成目标！"
                            break
                        continue

                    active_mode = "tufa"
                    # Auto-ensure '快速调查' checkbox at bottom is ticked
                    checked, (chk_x, chk_y) = matcher.is_quick_checked(norm, "tufa")
                    if not checked:
                        self._log("突发情况：检测到底部【快速调查】未勾选，自动勾选...")
                        self.on_state("突发情况 → 勾选快速调查")
                        tap_logic(chk_x, chk_y, sx, sy, 3, 3)
                        if not self._sleep(0.5):
                            break
                        continue

                    if m_qwdc_list:
                        card_wait_since = None
                        if last_state == "TUFA_LIST":
                            same_state_taps += 1
                        else:
                            same_state_taps = 1
                        last_state = "TUFA_LIST"
                        if same_state_taps > self.config.max_same_state_taps:
                            saved = self._save_debug("stuck_tufa_list", frame)
                            finish_reason = f"突发情况连续点击【前往调查】未响应，已停止{f'（截图：{saved}）' if saved else ''}"
                            break

                        m_qwdc_list.sort(key=lambda m: m.cy)
                        card = m_qwdc_list[0]
                        self.on_state("突发情况 → 前往调查")
                        tap_logic(card.cx, card.cy, sx, sy)
                        self._log(f"突发情况：点击【前往调查】({card.cx},{card.cy}, score={card.score:.2f})")
                        if not self._sleep(self._action_delay()):
                            break
                    else:
                        if card_wait_since is None:
                            card_wait_since = time.time()
                            self._log("突发情况卡片冷却中，等待下一份鸢报抵达...")
                        self.on_state("突发情况 → 等待刷新")
                        if time.time() - card_wait_since >= self.config.card_wait_timeout:
                            if mark_mode_done("tufa", "卡片长时间未刷新"):
                                finish_reason = "等待突发情况刷新超时，已停止。"
                                break
                            continue
                        if not self._sleep(0.5):
                            break
                    continue

                # ============================================================
                # 8. 他的传闻主页
                # ============================================================
                m_seal = matcher.find_best(norm, "btn_diaocha_seal", th["btn_diaocha_seal"])
                m_title_cw = matcher.find_best(norm, "title_chuanwen", th["title_chuanwen"])
                if m_seal is not None or m_title_cw is not None:
                    unknown_since = None
                    card_wait_since = None
                    if ("chuanwen" not in enabled_modes) or ("chuanwen" in finished_modes) or mode_reached_target("chuanwen"):
                        reason = "已达目标次数" if mode_reached_target("chuanwen") else "未勾选或已完成"
                        if mark_mode_done("chuanwen", reason):
                            finish_reason = "所有勾选栏目已达成目标！"
                            break
                        continue

                    active_mode = "chuanwen"
                    checked, (chk_x, chk_y) = matcher.is_quick_checked(norm, "chuanwen")
                    if not checked:
                        self._log("他的传闻：检测到右下角【快速调查】未勾选，自动勾选...")
                        self.on_state("他的传闻 → 勾选快速调查")
                        tap_logic(chk_x, chk_y, sx, sy, 3, 3)
                        if not self._sleep(0.5):
                            break
                        continue

                    if m_seal is not None:
                        if last_state == "CHUANWEN_MAIN":
                            same_state_taps += 1
                        else:
                            same_state_taps = 1
                        last_state = "CHUANWEN_MAIN"
                        if same_state_taps > self.config.max_same_state_taps:
                            saved = self._save_debug("stuck_chuanwen", frame)
                            finish_reason = f"他的传闻连续点击【调查】未响应，已停止{f'（截图：{saved}）' if saved else ''}"
                            break

                        pending_event = "chuanwen"
                        self.on_state("他的传闻 → 调查")
                        tap_logic(m_seal.cx, m_seal.cy, sx, sy, 12, 12)
                        self._log(f"他的传闻：点击【调查】 (score={m_seal.score:.2f})")
                        if not self._sleep(self._action_delay()):
                            break
                    else:
                        if not self._sleep(0.4):
                            break
                    continue

                # ============================================================
                # 9. 鸢报总界面（4 只鹰）：自动进入下一个未完成的勾选栏目
                # ============================================================
                if is_hub(norm):
                    unknown_since = None
                    card_wait_since = None
                    nxt = next_pending_mode()
                    if nxt is None:
                        finish_reason = "勾选的鸢报栏目已全部完成！"
                        break

                    if last_state == f"HUB_{nxt}":
                        same_state_taps += 1
                    else:
                        same_state_taps = 1
                    last_state = f"HUB_{nxt}"
                    if same_state_taps > self.config.max_same_state_taps:
                        saved = self._save_debug(f"stuck_hub_{nxt}", frame)
                        finish_reason = f"总界面连续点击【{MODE_NAMES[nxt]}】未能进入，已停止{f'（截图：{saved}）' if saved else ''}"
                        break

                    tpl_name = f"hub_{nxt}"
                    m_entry = matcher.find_best(norm, tpl_name, th[tpl_name])
                    if m_entry is not None:
                        active_mode = nxt
                        self.on_state(f"总界面 → 进入{MODE_NAMES[nxt]}")
                        tap_logic(m_entry.cx, m_entry.cy, sx, sy, 8, 12)
                        self._log(f"鸢报总界面：进入【{MODE_NAMES[nxt]}】 (score={m_entry.score:.2f})")
                        if not self._sleep(max(1.1, self._action_delay())):
                            break
                        continue

                # ============================================================
                # 10. 未识别画面 —— 绝不盲点！
                # ============================================================
                card_wait_since = None
                if unknown_since is None:
                    unknown_since = time.time()
                    unknown_logged = False
                elapsed_unknown = time.time() - unknown_since
                if elapsed_unknown >= 2.0 and not unknown_logged:
                    unknown_logged = True
                    scores = matcher.probe_scores(norm)
                    self._log(f"等待界面过渡（未识别画面，匹配分：{scores}）...")
                self.on_state("等待过渡/未知界面")
                if elapsed_unknown >= self.config.stuck_timeout:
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
            f"（待办 {self.stats.daiban} / 突发 {self.stats.tufa} / 传闻 {self.stats.chuanwen} | 吃鸢食 {self.stats.refills} 次），"
            f"耗时 {self.stats.elapsed:.1f}s"
        )
        self.on_state("已停止")
        self.on_stats(self.stats)
        self._beep()
        self.on_finish(finish_reason)


def main() -> None:
    parser = argparse.ArgumentParser(description="如鸢鸢报自动小工具（命令行模式）")
    parser.add_argument("--modes", type=str, default="daiban,tufa,chuanwen", help="启用栏目，逗号分隔：daiban,tufa,chuanwen")
    parser.add_argument("--count", type=int, default=5, help="每项刷取次数（0 表示刷到耗尽）")
    parser.add_argument("--auto-refill", action="store_true", help="开启自动吃鸢食补充气力值")
    parser.add_argument("--serial", type=str, default="", help="ADB 设备序列号")
    parser.add_argument("--speed", choices=["极速", "标准", "稳妥"], default="标准", help="速度档位")
    args = parser.parse_args()

    cfg = BotConfig.load()
    selected = {x.strip().lower() for x in args.modes.split(",") if x.strip()}
    cfg.enable_daiban = "daiban" in selected
    cfg.enable_tufa = "tufa" in selected
    cfg.enable_chuanwen = "chuanwen" in selected
    cfg.auto_refill = bool(args.auto_refill)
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
