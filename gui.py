from __future__ import annotations

import ctypes
import os
import queue
import threading
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Optional

from adb_client import AdbClient, save_image
from bot import RunStats, RuyuanBot
from config import BotConfig, DEBUG_DIR
from matcher import TemplateMatcher

# High-DPI sharpness on Windows
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass


SPEED_LABELS = {
    "极速": "极速 (0.55~0.85s)",
    "标准": "标准 (0.80~1.15s)",
    "稳妥": "稳妥 (1.15~1.60s)",
}
LABEL_TO_SPEED = {v: k for k, v in SPEED_LABELS.items()}


class AppWindow:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.cfg = BotConfig.load()
        self.bot: Optional[RuyuanBot] = None
        self.ui_queue: "queue.Queue[tuple]" = queue.Queue()

        self.root.title("如鸢 · 鸢报自动小工具 v2.0")
        self.root.geometry("535x750")
        self.root.minsize(495, 660)
        self.root.configure(bg="#F5F6FA")
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._setup_style()
        self._build_ui()
        self._apply_topmost()

        self.root.after(80, self._poll_queue)
        self.root.after(400, self._update_timer_tick)
        self.root.after(200, self._check_adb_async)

    def _setup_style(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("vista")
        except Exception:
            pass
        style.configure("Card.TLabelframe", background="#FFFFFF", padding=10)
        style.configure(
            "Card.TLabelframe.Label",
            background="#F5F6FA",
            font=("Microsoft YaHei UI", 9, "bold"),
            foreground="#2C3E50",
        )
        style.configure("TLabel", background="#FFFFFF", font=("Microsoft YaHei UI", 9))
        style.configure("Muted.TLabel", background="#FFFFFF", foreground="#667085", font=("Microsoft YaHei UI", 8))
        style.configure("StatNum.TLabel", background="#F8F9FC", foreground="#1D4ED8", font=("Microsoft YaHei UI", 13, "bold"))
        style.configure("StatCap.TLabel", background="#F8F9FC", foreground="#667085", font=("Microsoft YaHei UI", 8))
        style.configure("TCheckbutton", background="#FFFFFF", font=("Microsoft YaHei UI", 9))
        style.configure("Refill.TCheckbutton", background="#FFF7ED", foreground="#9A3412", font=("Microsoft YaHei UI", 9, "bold"))
        style.configure("TButton", font=("Microsoft YaHei UI", 9))

    def _build_ui(self) -> None:
        container = tk.Frame(self.root, bg="#F5F6FA")
        container.pack(fill="both", expand=True, padx=12, pady=10)

        # 1. ADB Connection
        frm_adb = ttk.LabelFrame(container, text="1. 模拟器连接（后台运行不抢鼠标）", style="Card.TLabelframe")
        frm_adb.pack(fill="x", pady=(0, 8))

        row1 = tk.Frame(frm_adb, bg="#FFFFFF")
        row1.pack(fill="x", pady=(0, 6))
        ttk.Label(row1, text="设备地址：").pack(side="left")
        self.var_serial = tk.StringVar(value=self.cfg.device_serial)
        self.cmb_serial = ttk.Combobox(row1, textvariable=self.var_serial, width=20, values=[self.cfg.device_serial])
        self.cmb_serial.pack(side="left", padx=(4, 8))
        self.btn_detect = ttk.Button(row1, text="检测连接", command=self._check_adb_async)
        self.btn_detect.pack(side="left")
        self.lbl_conn = tk.Label(row1, text="检测中...", bg="#FFFFFF", fg="#667085", font=("Microsoft YaHei UI", 9))
        self.lbl_conn.pack(side="right")

        row_adb = tk.Frame(frm_adb, bg="#FFFFFF")
        row_adb.pack(fill="x")
        ttk.Label(row_adb, text="ADB 路径：").pack(side="left")
        self.var_adb_path = tk.StringVar(value=self.cfg.adb_path)
        self.ent_adb = ttk.Entry(row_adb, textvariable=self.var_adb_path)
        self.ent_adb.pack(side="left", fill="x", expand=True, padx=(4, 6))
        self.btn_browse_adb = ttk.Button(row_adb, text="浏览...", width=7, command=self._browse_adb)
        self.btn_browse_adb.pack(side="left")

        # 2. Settings
        frm_cfg = ttk.LabelFrame(container, text="2. 鸢报栏目与策略设置", style="Card.TLabelframe")
        frm_cfg.pack(fill="x", pady=(0, 8))

        row_modes = tk.Frame(frm_cfg, bg="#FFFFFF")
        row_modes.pack(fill="x", pady=(0, 6))
        ttk.Label(row_modes, text="刷取栏目：").pack(side="left")
        self.var_daiban = tk.BooleanVar(value=self.cfg.enable_daiban)
        self.var_tufa = tk.BooleanVar(value=self.cfg.enable_tufa)
        self.var_chuanwen = tk.BooleanVar(value=self.cfg.enable_chuanwen)
        self.chk_daiban = ttk.Checkbutton(row_modes, text="待办公务", variable=self.var_daiban)
        self.chk_tufa = ttk.Checkbutton(row_modes, text="突发情况", variable=self.var_tufa)
        self.chk_chuanwen = ttk.Checkbutton(row_modes, text="他的传闻", variable=self.var_chuanwen)
        self.chk_daiban.pack(side="left", padx=(4, 10))
        self.chk_tufa.pack(side="left", padx=(0, 10))
        self.chk_chuanwen.pack(side="left", padx=(0, 6))

        row_cnt = tk.Frame(frm_cfg, bg="#FFFFFF")
        row_cnt.pack(fill="x", pady=(0, 6))
        ttk.Label(row_cnt, text="每项次数：").pack(side="left")
        self.var_count = tk.StringVar(value=str(self.cfg.target_count))
        self.spn_count = ttk.Spinbox(row_cnt, from_=0, to=9999, textvariable=self.var_count, width=7)
        self.spn_count.pack(side="left", padx=(4, 6))
        ttk.Label(row_cnt, text="(0=刷完)", style="Muted.TLabel").pack(side="left", padx=(0, 8))

        for label, val in [("5次", 5), ("20次", 20), ("50次", 50), ("刷完(0)", 0)]:
            ttk.Button(
                row_cnt,
                text=label,
                width=6,
                command=lambda v=val: self.var_count.set(str(v)),
            ).pack(side="left", padx=2)

        row_spd = tk.Frame(frm_cfg, bg="#FFFFFF")
        row_spd.pack(fill="x", pady=(0, 6))
        ttk.Label(row_spd, text="运行速度：").pack(side="left")
        init_spd = SPEED_LABELS.get(self.cfg.speed_preset, SPEED_LABELS["标准"])
        self.var_speed = tk.StringVar(value=init_spd)
        self.cmb_speed = ttk.Combobox(
            row_spd,
            textvariable=self.var_speed,
            state="readonly",
            width=19,
            values=list(SPEED_LABELS.values()),
        )
        self.cmb_speed.pack(side="left", padx=(4, 12))

        self.var_topmost = tk.BooleanVar(value=self.cfg.always_on_top)
        ttk.Checkbutton(row_spd, text="窗口置顶", variable=self.var_topmost, command=self._apply_topmost).pack(side="left", padx=(0, 8))

        self.var_beep = tk.BooleanVar(value=self.cfg.beep_on_stop)
        ttk.Checkbutton(row_spd, text="结束提示音", variable=self.var_beep).pack(side="left")

        # Highlighted Auto-Refill toggle box
        refill_box = tk.Frame(frm_cfg, bg="#FFF7ED", highlightbackground="#FED7AA", highlightthickness=1, padx=8, pady=5)
        refill_box.pack(fill="x", pady=(2, 6))
        self.var_auto_refill = tk.BooleanVar(value=self.cfg.auto_refill)
        self.chk_refill = ttk.Checkbutton(
            refill_box,
            text="自动补充次数（吃鸢食）— 严格仅消耗道具，三重防误花白金币保护",
            variable=self.var_auto_refill,
            style="Refill.TCheckbutton",
        )
        self.chk_refill.pack(anchor="w")

        ttk.Label(
            frm_cfg,
            text="支持停在【鸢报总界面】一键依次连刷，或直接停在单个栏目里直刷；突发/传闻自动启用快速调查。",
            style="Muted.TLabel",
        ).pack(anchor="w")

        # 3. Controls
        frm_ctrl = tk.Frame(container, bg="#F5F6FA")
        frm_ctrl.pack(fill="x", pady=(0, 8))

        self.btn_start = tk.Button(
            frm_ctrl,
            text="▶  开始刷取",
            bg="#2563EB",
            fg="#FFFFFF",
            activebackground="#1D4ED8",
            activeforeground="#FFFFFF",
            relief="flat",
            font=("Microsoft YaHei UI", 10, "bold"),
            cursor="hand2",
            height=2,
            command=self._start_bot,
        )
        self.btn_start.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.btn_pause = tk.Button(
            frm_ctrl,
            text="⏸  暂停",
            bg="#E2E8F0",
            fg="#334155",
            relief="flat",
            font=("Microsoft YaHei UI", 10),
            cursor="hand2",
            height=2,
            width=10,
            state="disabled",
            command=self._toggle_pause,
        )
        self.btn_pause.pack(side="left", padx=(0, 6))

        self.btn_stop = tk.Button(
            frm_ctrl,
            text="■  停止",
            bg="#FEE2E2",
            fg="#B91C1C",
            activebackground="#FECACA",
            relief="flat",
            font=("Microsoft YaHei UI", 10, "bold"),
            cursor="hand2",
            height=2,
            width=10,
            state="disabled",
            command=self._stop_bot,
        )
        self.btn_stop.pack(side="left")

        # 4. Status & Stats
        frm_stat = ttk.LabelFrame(container, text="3. 实时状态与统计", style="Card.TLabelframe")
        frm_stat.pack(fill="x", pady=(0, 8))

        top_st = tk.Frame(frm_stat, bg="#FFFFFF")
        top_st.pack(fill="x", pady=(0, 8))
        ttk.Label(top_st, text="当前状态：").pack(side="left")
        self.lbl_state = tk.Label(
            top_st,
            text="待机中",
            bg="#EEF2FF",
            fg="#3730A3",
            font=("Microsoft YaHei UI", 9, "bold"),
            padx=8,
            pady=2,
        )
        self.lbl_state.pack(side="left")
        self.lbl_elapsed = tk.Label(
            top_st,
            text="耗时 00:00  |  速率 -- 次/分",
            bg="#FFFFFF",
            fg="#667085",
            font=("Microsoft YaHei UI", 8),
        )
        self.lbl_elapsed.pack(side="right")

        grid = tk.Frame(frm_stat, bg="#FFFFFF")
        grid.pack(fill="x")
        self.stat_labels = {}
        stat_defs = [
            ("completed", "总完成"),
            ("daiban", "待办公务"),
            ("tufa", "突发情况"),
            ("chuanwen", "他的传闻"),
            ("refills", "吃鸢食"),
        ]
        for idx, (key, title) in enumerate(stat_defs):
            box = tk.Frame(grid, bg="#F8F9FC", highlightbackground="#E5E7EB", highlightthickness=1, padx=6, pady=6)
            box.grid(row=0, column=idx, sticky="nsew", padx=2)
            grid.columnconfigure(idx, weight=1)
            lbl_num = ttk.Label(box, text="0", style="StatNum.TLabel")
            lbl_num.pack()
            ttk.Label(box, text=title, style="StatCap.TLabel").pack()
            self.stat_labels[key] = lbl_num

        # 5. Log viewer
        frm_log = ttk.LabelFrame(container, text="4. 运行日志", style="Card.TLabelframe")
        frm_log.pack(fill="both", expand=True)

        self.txt_log = scrolledtext.ScrolledText(
            frm_log,
            height=9,
            font=("Consolas", 9),
            bg="#0F172A",
            fg="#E2E8F0",
            insertbackground="#FFFFFF",
            relief="flat",
            state="disabled",
            wrap="word",
        )
        self.txt_log.pack(fill="both", expand=True, pady=(0, 6))

        bar = tk.Frame(frm_log, bg="#FFFFFF")
        bar.pack(fill="x")
        ttk.Button(bar, text="保存当前画面", command=self._capture_debug_async).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="打开截图目录", command=self._open_debug_dir).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="清空日志", command=self._clear_log).pack(side="right")

    def _apply_topmost(self) -> None:
        self.root.attributes("-topmost", bool(self.var_topmost.get()))

    def _append_log(self, text: str) -> None:
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", text + "\n")
        line_count = int(self.txt_log.index("end-1c").split(".")[0])
        if line_count > 500:
            self.txt_log.delete("1.0", f"{line_count - 500}.0")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def _clear_log(self) -> None:
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.configure(state="disabled")

    def _collect_config(self) -> Optional[BotConfig]:
        try:
            cnt = int(self.var_count.get().strip())
            if cnt < 0:
                raise ValueError
        except ValueError:
            messagebox.showwarning("参数错误", "每项次数请输入 >= 0 的整数（0 表示刷到耗尽）。")
            return None

        if not (self.var_daiban.get() or self.var_tufa.get() or self.var_chuanwen.get()):
            messagebox.showwarning("未选择栏目", "请至少勾选一个要刷取的鸢报栏目。")
            return None

        self.cfg.adb_path = self.var_adb_path.get().strip()
        self.cfg.device_serial = self.var_serial.get().strip() or "127.0.0.1:16384"
        self.cfg.enable_daiban = bool(self.var_daiban.get())
        self.cfg.enable_tufa = bool(self.var_tufa.get())
        self.cfg.enable_chuanwen = bool(self.var_chuanwen.get())
        self.cfg.auto_refill = bool(self.var_auto_refill.get())
        self.cfg.target_count = cnt
        spd_key = LABEL_TO_SPEED.get(self.var_speed.get(), "标准")
        self.cfg.apply_speed_preset(spd_key)
        self.cfg.always_on_top = bool(self.var_topmost.get())
        self.cfg.beep_on_stop = bool(self.var_beep.get())
        self.cfg.save()
        return self.cfg

    def _browse_adb(self) -> None:
        path = filedialog.askopenfilename(
            title="选择模拟器目录下的 adb.exe",
            filetypes=[("ADB 可执行文件", "adb.exe"), ("可执行文件", "*.exe"), ("所有文件", "*.*")],
        )
        if path:
            self.var_adb_path.set(path)
            self.cfg.adb_path = path
            self._check_adb_async()

    def _check_adb_async(self) -> None:
        self.lbl_conn.configure(text="检测中...", fg="#667085")
        serial_input = self.var_serial.get().strip()
        adb_input = self.var_adb_path.get().strip()

        def worker() -> None:
            try:
                adb = AdbClient(adb_input, serial_input)
                serial = adb.connect(serial_input)
                devices = adb.list_devices()
                w, h = adb.get_resolution()
                self.cfg.adb_path = adb.adb_path
                self.ui_queue.put(("adb_ok", serial, devices, w, h, adb.adb_path))
            except Exception as exc:
                self.ui_queue.put(("adb_err", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _capture_debug_async(self) -> None:
        serial_input = self.var_serial.get().strip()
        adb_input = self.var_adb_path.get().strip()

        def worker() -> None:
            try:
                adb = AdbClient(adb_input, serial_input)
                adb.connect(serial_input)
                frame = adb.screencap()
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                out = DEBUG_DIR / f"manual_{ts}.png"
                save_image(out, frame)
                matcher = TemplateMatcher()
                norm, _, _ = matcher.normalize_frame(frame)
                scores = matcher.probe_scores(norm)
                self.ui_queue.put(("log", f"[{datetime.now().strftime('%H:%M:%S')}] 已保存当前截图：{out.name} | 匹配分：{scores}"))
            except Exception as exc:
                self.ui_queue.put(("log", f"[{datetime.now().strftime('%H:%M:%S')}] 截图失败：{exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def _open_debug_dir(self) -> None:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        os.startfile(str(DEBUG_DIR))

    def _start_bot(self) -> None:
        if self.bot and self.bot.is_running:
            return
        cfg = self._collect_config()
        if cfg is None:
            return

        self.bot = RuyuanBot(
            cfg,
            on_log=lambda m: self.ui_queue.put(("log", m)),
            on_state=lambda s: self.ui_queue.put(("state", s)),
            on_stats=lambda st: self.ui_queue.put(("stats", st)),
            on_finish=lambda r: self.ui_queue.put(("finish", r)),
        )
        self._set_running_ui(True)
        self.bot.start()

    def _toggle_pause(self) -> None:
        if not self.bot or not self.bot.is_running:
            return
        paused = self.bot.toggle_pause()
        self.btn_pause.configure(text="▶  继续" if paused else "⏸  暂停")

    def _stop_bot(self) -> None:
        if self.bot and self.bot.is_running:
            self.bot.stop()
            self.lbl_state.configure(text="正在停止...", bg="#FEF3C7", fg="#92400E")

    def _set_running_ui(self, running: bool) -> None:
        state_norm = "disabled" if running else "normal"
        self.btn_start.configure(state=state_norm, bg="#93C5FD" if running else "#2563EB")
        self.btn_pause.configure(state="normal" if running else "disabled", text="⏸  暂停")
        self.btn_stop.configure(state="normal" if running else "disabled")
        for widget in (
            self.cmb_serial,
            self.ent_adb,
            self.btn_browse_adb,
            self.spn_count,
            self.btn_detect,
            self.chk_daiban,
            self.chk_tufa,
            self.chk_chuanwen,
            self.chk_refill,
        ):
            widget.configure(state=state_norm)
        self.cmb_speed.configure(state="disabled" if running else "readonly")

    def _update_stats_ui(self, st: RunStats) -> None:
        self.stat_labels["completed"].configure(text=str(st.completed))
        self.stat_labels["daiban"].configure(text=str(st.daiban))
        self.stat_labels["tufa"].configure(text=str(st.tufa))
        self.stat_labels["chuanwen"].configure(text=str(st.chuanwen))
        self.stat_labels["refills"].configure(text=str(st.refills))
        elapsed = st.elapsed
        mm, ss = divmod(int(elapsed), 60)
        rate = f"{(st.completed / elapsed) * 60:.1f}" if elapsed >= 3 and st.completed > 0 else "--"
        self.lbl_elapsed.configure(text=f"耗时 {mm:02d}:{ss:02d}  |  速率 {rate} 次/分")

    def _update_timer_tick(self) -> None:
        if self.bot and self.bot.is_running:
            self._update_stats_ui(self.bot.stats)
        self.root.after(500, self._update_timer_tick)

    def _poll_queue(self) -> None:
        while True:
            try:
                item = self.ui_queue.get_nowait()
            except queue.Empty:
                break
            kind = item[0]
            if kind == "log":
                self._append_log(item[1])
            elif kind == "state":
                text = item[1]
                bg, fg = "#DBEAFE", "#1E40AF"
                if "停" in text:
                    bg, fg = "#F1F5F9", "#475569"
                elif "未知" in text or "等待" in text or "拦截" in text or "耗尽" in text:
                    bg, fg = "#FEF3C7", "#92400E"
                elif "吃鸢食" in text:
                    bg, fg = "#FFEDD5", "#9A3412"
                elif "奖励" in text or "领奖" in text:
                    bg, fg = "#DCFCE7", "#166534"
                self.lbl_state.configure(text=text, bg=bg, fg=fg)
            elif kind == "stats":
                self._update_stats_ui(item[1])
            elif kind == "finish":
                self._set_running_ui(False)
                self.lbl_state.configure(text="已停止", bg="#F1F5F9", fg="#475569")
            elif kind == "adb_ok":
                _, serial, devices, w, h, adb_path = item
                self.cmb_serial["values"] = devices or [serial]
                self.var_serial.set(serial)
                if adb_path and os.path.isfile(adb_path):
                    self.var_adb_path.set(adb_path)
                self.lbl_conn.configure(text=f"已连接 ({w}x{h})", fg="#15803D")
                self._append_log(f"[{datetime.now().strftime('%H:%M:%S')}] ADB 已就绪：{serial} ({w}x{h})")
            elif kind == "adb_err":
                self.lbl_conn.configure(text="未连接", fg="#DC2626")
                self._append_log(f"[{datetime.now().strftime('%H:%M:%S')}] 连接检测失败：{item[1]}")
        self.root.after(80, self._poll_queue)

    def _on_close(self) -> None:
        if self.bot and self.bot.is_running:
            self.bot.stop()
        try:
            self.cfg.adb_path = self.var_adb_path.get().strip()
            self.cfg.device_serial = self.var_serial.get().strip() or self.cfg.device_serial
            self.cfg.enable_daiban = bool(self.var_daiban.get())
            self.cfg.enable_tufa = bool(self.var_tufa.get())
            self.cfg.enable_chuanwen = bool(self.var_chuanwen.get())
            self.cfg.auto_refill = bool(self.var_auto_refill.get())
            self.cfg.always_on_top = bool(self.var_topmost.get())
            self.cfg.beep_on_stop = bool(self.var_beep.get())
            self.cfg.save()
        except Exception:
            pass
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    AppWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
