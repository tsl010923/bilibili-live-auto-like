#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
B 站直播间每日自动点赞 —— 图形界面版

双击运行（或打包成 exe）。配置文件与 Cookie 都在用户目录，不会写进项目文件夹：
    %APPDATA%\\bili-live-like\\config.json
    %USERPROFILE%\\.bili-live-like\\cookie.txt

命令行参数：
    --silent    不显示界面，按已保存的配置执行一次（供 Windows 计划任务调用）
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import queue
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict, Optional

import bili_live_like as engine


def _pick_data_dir() -> Path:
    """优先把数据放在 exe 旁边的 data/（便携模式），不可写时退回 APPDATA。"""
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parent
    candidate = base / "data"
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        probe = candidate / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return candidate
    except OSError:
        return Path(os.environ.get("APPDATA") or Path.home()) / "bili-live-like"


DATA_DIR = _pick_data_dir()
CONFIG_PATH = DATA_DIR / "config.json"
COOKIE_PATH = DATA_DIR / "cookie.txt"
engine.COOKIE_FILE = COOKIE_PATH  # 让引擎也读写便携目录里的 Cookie

TASK_NAME = "BiliLiveDailyLike"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

APP_TITLE = "B 站直播间 · 每日自动点赞"


def _migrate_old_data() -> None:
    """从旧位置（%APPDATA% 和用户目录）搬迁配置与 Cookie，尽量无感。"""
    old_cfg = Path(os.environ.get("APPDATA") or "") / "bili-live-like" / "config.json"
    old_cookie = Path.home() / ".bili-live-like" / "cookie.txt"
    try:
        if not CONFIG_PATH.exists() and old_cfg.exists():
            shutil.copyfile(old_cfg, CONFIG_PATH)
        if not COOKIE_PATH.exists() and old_cookie.exists():
            shutil.copyfile(old_cookie, COOKIE_PATH)
    except OSError:
        pass


def resource_path(name: str) -> str:
    base = getattr(sys, "_MEIPASS", None) or str(Path(__file__).resolve().parent)
    return str(Path(base) / name)


# --------------------------------------------------------------------------- #
# 配置读写
# --------------------------------------------------------------------------- #


def default_config() -> Dict[str, Any]:
    cfg = json.loads(json.dumps(engine.DEFAULT_CONFIG))
    cfg.update(
        {
            "cookie": "",
            "rooms": [],
            "skip_offline": True,
            "wait_offline_minutes": 0,
            "daily_at": ["20:30"],
            "log_file": "bili_like.log",
            # GUI 专用：每天想点多少下（30 下 = 1 点亲密度）
            "daily_likes": 30,
        }
    )
    return cfg


def load_config() -> Dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            data = {}
    else:
        data = {}
    cfg = default_config()
    for key, value in data.items():
        if isinstance(value, dict) and isinstance(cfg.get(key), dict):
            cfg[key].update(value)
        else:
            cfg[key] = value
    cfg["_dir"] = str(DATA_DIR)
    return cfg


def save_config(cfg: Dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    data = {k: v for k, v in cfg.items() if not k.startswith("_")}
    text = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        CONFIG_PATH.write_text(text, encoding="utf-8")
    except PermissionError:
        os.chmod(CONFIG_PATH, 0o666)  # 只读属性时尝试解除后重写
        CONFIG_PATH.write_text(text, encoding="utf-8")


def plan_likes(total: int) -> Dict[str, Any]:
    """把「每天点赞 N 次」换算成请求次数和每次点击数（单次最多 8 下）。"""
    total = max(1, min(300, int(total)))
    times = math.ceil(total / 8)
    per = max(1, math.ceil(total / times))
    return {
        "times": times,
        "click_time_min": per,
        "click_time_max": per,
        "delay_min": 3.0,
        "delay_max": 6.0,
    }


def read_cookie_text() -> str:
    try:
        if engine.COOKIE_FILE.exists():
            return engine.COOKIE_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        pass
    return ""


def write_cookie_text(raw: str) -> None:
    raw = raw.strip()
    if raw.lower().startswith("cookie:"):
        raw = raw[7:].strip()
    engine.COOKIE_FILE.parent.mkdir(parents=True, exist_ok=True)
    try:
        engine.COOKIE_FILE.write_text(raw + "\n", encoding="utf-8")
    except PermissionError:
        os.chmod(engine.COOKIE_FILE, 0o666)  # 只读属性时尝试解除后重写
        engine.COOKIE_FILE.write_text(raw + "\n", encoding="utf-8")


def run_powershell(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
    )


def task_action() -> tuple[str, str, str]:
    """返回计划任务要执行的 (程序, 参数, 工作目录)。"""
    if getattr(sys, "frozen", False):  # PyInstaller 打包后
        exe = sys.executable
        return exe, "--silent", str(Path(exe).parent)
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = str(pythonw if pythonw.exists() else Path(sys.executable))
    script = str(Path(__file__).resolve())
    return exe, f'"{script}" --silent', str(Path(script).parent)


# --------------------------------------------------------------------------- #
# 静默模式（给计划任务用）
# --------------------------------------------------------------------------- #


def run_silent() -> int:
    cfg = load_config()
    log_path = engine.resolve_path(cfg, "log_file")
    logger = engine.setup_logging(log_path, verbose=False)
    logger.info("静默模式启动（计划任务）")
    args = argparse.Namespace(
        room=None, times=None, dry_run="--dry-run" in sys.argv, check=False, daemon=False,
        wait_offline=None, verbose=False, config=str(CONFIG_PATH),
    )
    try:
        return engine.run_once(cfg, args, logger)
    except Exception as exc:  # noqa: BLE001
        logger.exception("静默执行失败：%s", exc)
        return 1


# --------------------------------------------------------------------------- #
# 图形界面
# --------------------------------------------------------------------------- #

import tkinter as tk  # noqa: E402  (静默模式不需要，放在后面导入)
from tkinter import messagebox, scrolledtext, ttk  # noqa: E402


class QueueHandler(logging.Handler):
    def __init__(self, sink: "queue.Queue[tuple]"):
        super().__init__()
        self.sink = sink

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.sink.put((self.format(record), record.levelname))
        except Exception:  # noqa: BLE001
            pass


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.palette = {
            "bg": "#F4F5F9",
            "card": "#FFFFFF",
            "border": "#E5E8F0",
            "text": "#1F2329",
            "muted": "#8A9099",
            "accent": "#FB7299",
            "accent_dark": "#E85D8B",
            "accent_soft": "#FFF1F5",
            "success": "#16A34A",
            "danger": "#E5484D",
        }
        self.title(APP_TITLE)
        self.geometry("900x890")
        self.minsize(820, 760)
        try:
            self.iconbitmap(resource_path("app.ico"))
        except Exception:  # noqa: BLE001
            pass
        self.cfg = load_config()
        self.msg_queue: "queue.Queue[tuple]" = queue.Queue()
        self.busy = False
        self.logger = logging.getLogger("bili_like_gui")
        self._cookie_value = ""

        self._setup_style()
        self._build_ui()
        self._load_values()
        self._poll_queue()
        self._refresh_estimate()
        self._refresh_task_status()
        self._refresh_risk_state()
        self._log("就绪。步骤：粘贴 Cookie → 验证登录 → 填房间号和时间 → 保存配置 → 立即测试 → 注册每日任务。")
        self._log("提示：不确定时先勾选「演练模式」跑一遍，不会真的点赞。")
        pause = engine.get_risk_pause(load_config())
        if pause:
            self._log(f"注意：上次触发了 -412 风控，冷却中（{pause:%m-%d %H:%M} 前不会真的点赞）。", "WARNING")

    # -- 样式 ------------------------------------------------------------- #

    def _setup_style(self) -> None:
        palette = self.palette
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        self.configure(bg=palette["bg"])

        font = ("Microsoft YaHei UI", 10)
        bold = ("Microsoft YaHei UI", 10, "bold")
        small = ("Microsoft YaHei UI", 9)

        style.configure(".", font=font)
        style.configure("Title.TLabel", background=palette["card"], foreground=palette["text"],
                        font=("Microsoft YaHei UI", 18, "bold"))
        style.configure("Sub.TLabel", background=palette["card"], foreground=palette["muted"], font=small)
        style.configure("Hint.TLabel", background=palette["card"], foreground=palette["muted"], font=small)
        style.configure("Card.TLabel", background=palette["card"], foreground=palette["text"], font=font)
        style.configure("CardBold.TLabel", background=palette["card"], foreground=palette["text"], font=bold)
        style.configure("Neutral.TLabel", background=palette["card"], foreground=palette["muted"], font=font)
        style.configure("Good.TLabel", background=palette["card"], foreground=palette["success"], font=bold)
        style.configure("Bad.TLabel", background=palette["card"], foreground=palette["danger"], font=bold)
        style.configure("Status.TLabel", background=palette["bg"], foreground=palette["muted"], font=small)

        style.configure("TButton", font=font, padding=(14, 7), borderwidth=0, relief="flat",
                        background=palette["card"], foreground=palette["text"])
        style.map(
            "TButton",
            background=[("disabled", "#F1F2F6"), ("pressed", "#E9EBF2"), ("active", "#F2F3F8")],
            foreground=[("disabled", "#B0B5BF")],
        )
        style.configure("Primary.TButton", font=bold, padding=(16, 7), borderwidth=0,
                        background=palette["accent"], foreground="#FFFFFF")
        style.map(
            "Primary.TButton",
            background=[("disabled", "#F7C3D4"), ("pressed", palette["accent_dark"]),
                        ("active", palette["accent_dark"])],
            foreground=[("disabled", "#FFFFFF")],
        )
        style.configure("Secondary.TButton", font=font, padding=(14, 7), borderwidth=1,
                        bordercolor=palette["border"], lightcolor=palette["border"],
                        darkcolor=palette["border"], background=palette["card"], foreground=palette["text"])
        style.map(
            "Secondary.TButton",
            background=[("disabled", "#F1F2F6"), ("pressed", "#EDEFF5"), ("active", "#F7F8FB")],
            foreground=[("disabled", "#B0B5BF")],
        )
        style.configure("Ghost.TButton", font=font, padding=(10, 7), borderwidth=0,
                        background=palette["card"], foreground=palette["muted"])
        style.map(
            "Ghost.TButton",
            background=[("pressed", "#F2F3F8"), ("active", "#F2F3F8")],
            foreground=[("active", palette["text"]), ("disabled", "#C0C4CC")],
        )

        style.configure("TEntry", fieldbackground="#FAFBFD", foreground=palette["text"],
                        padding=(10, 7), borderwidth=1, bordercolor=palette["border"],
                        lightcolor=palette["border"], darkcolor=palette["border"])
        style.map("TEntry", bordercolor=[("focus", palette["accent"])],
                  lightcolor=[("focus", palette["accent"])], darkcolor=[("focus", palette["accent"])])
        style.configure("TSpinbox", fieldbackground="#FAFBFD", foreground=palette["text"],
                        padding=(8, 6), borderwidth=1, bordercolor=palette["border"],
                        lightcolor=palette["border"], darkcolor=palette["border"], arrowsize=13)
        style.map("TSpinbox", bordercolor=[("focus", palette["accent"])],
                  lightcolor=[("focus", palette["accent"])], darkcolor=[("focus", palette["accent"])])

        style.configure("Card.TCheckbutton", background=palette["card"], foreground=palette["text"],
                        font=font, focuscolor=palette["card"])
        style.map("Card.TCheckbutton", background=[("active", palette["card"])],
                  foreground=[("active", palette["text"])])

    def _card(self, parent: tk.Widget, step: str, title: str):
        """生成一张带边框的白色卡片，返回 (卡片, 内容区, 标题栏)。"""
        palette = self.palette
        card = tk.Frame(parent, bg=palette["card"], highlightbackground=palette["border"],
                        highlightthickness=1, bd=0)
        card.pack(fill="x", pady=(0, 8))
        body = tk.Frame(card, bg=palette["card"])
        body.pack(fill="x", padx=18, pady=(10, 12))
        head = tk.Frame(body, bg=palette["card"])
        head.pack(fill="x", pady=(0, 6))
        tk.Label(head, text=step, bg=palette["accent_soft"], fg=palette["accent_dark"],
                 font=("Microsoft YaHei UI", 9, "bold"), width=3, pady=2).pack(side="left")
        tk.Label(head, text=title, bg=palette["card"], fg=palette["text"],
                 font=("Microsoft YaHei UI", 11, "bold")).pack(side="left", padx=(8, 0))
        return card, body, head

    # -- 界面 ------------------------------------------------------------- #

    def _build_ui(self) -> None:
        palette = self.palette
        root = tk.Frame(self, bg=palette["bg"])
        root.pack(fill="both", expand=True, padx=20, pady=(12, 8))

        # 顶部标题
        header = tk.Frame(root, bg=palette["card"], highlightbackground=palette["border"],
                          highlightthickness=1)
        header.pack(fill="x", pady=(0, 12))
        tk.Frame(header, bg=palette["accent"], width=5).pack(side="left", fill="y")
        tk.Label(header, text="Windows · 自动定时", bg=palette["accent_soft"],
                 fg=palette["accent_dark"], font=("Microsoft YaHei UI", 9), padx=10, pady=4).pack(
            side="right", padx=16)
        hbody = tk.Frame(header, bg=palette["card"])
        hbody.pack(side="left", fill="x", expand=True, padx=16, pady=10)
        tk.Label(hbody, text="B 站直播间 · 每日自动点赞", bg=palette["card"], fg=palette["text"],
                 font=("Microsoft YaHei UI", 17, "bold")).pack(anchor="w")
        tk.Label(hbody, text="每天到点自动点赞，安静地帮你攒亲密度。",
                 bg=palette["card"], fg=palette["muted"],
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(4, 0))

        # 1. 账号
        _, acc, head = self._card(root, "1", "账号 Cookie")
        self.status_var = tk.StringVar(value="未验证")
        self.status_label = tk.Label(head, textvariable=self.status_var, bg="#F3F4F6",
                                     fg=palette["muted"], font=("Microsoft YaHei UI", 9, "bold"),
                                     padx=10, pady=3)
        self.status_label.pack(side="right")

        tk.Label(
            acc,
            text="浏览器登录 B 站 → F12 → 网络 → 点开任意 api.live.bilibili.com 请求 → 复制整行 Cookie",
            bg=palette["card"], fg=palette["muted"], font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w", pady=(0, 6))

        self.cookie_text = tk.Text(
            acc, height=2, wrap="char", relief="flat", borderwidth=0,
            highlightbackground=palette["border"], highlightcolor=palette["accent"],
            highlightthickness=1, font=("Consolas", 9), bg="#FAFBFD",
            fg=palette["text"], padx=10, pady=8, insertbackground=palette["text"],
        )
        self.cookie_text.pack(fill="x")

        row = tk.Frame(acc, bg=palette["card"])
        row.pack(fill="x", pady=(10, 0))
        ttk.Button(row, text="从剪贴板粘贴", style="Secondary.TButton",
                   command=self._paste_cookie).pack(side="left")
        ttk.Button(row, text="验证登录", style="Primary.TButton",
                   command=self._verify_login).pack(side="left", padx=(8, 0))
        ttk.Button(row, text="清空", style="Ghost.TButton",
                   command=lambda: self.cookie_text.delete("1.0", "end")).pack(side="left", padx=(4, 0))
        self.show_cookie = tk.BooleanVar(value=False)
        ttk.Checkbutton(row, text="显示 Cookie", variable=self.show_cookie, style="Card.TCheckbutton",
                        command=self._toggle_cookie_visibility).pack(side="right")

        # 2. 直播间
        _, room, _ = self._card(root, "2", "要点赞的直播间")
        rrow = tk.Frame(room, bg=palette["card"])
        rrow.pack(fill="x")
        tk.Label(rrow, text="房间号", bg=palette["card"], fg=palette["text"],
                 font=("Microsoft YaHei UI", 10)).pack(side="left")
        self.rooms_var = tk.StringVar()
        ttk.Entry(rrow, textvariable=self.rooms_var).pack(side="left", fill="x", expand=True, padx=(12, 0))
        tk.Label(room, text="多个用逗号或空格分隔，例如 27628019, 6；也可以直接粘直播间网址",
                 bg=palette["card"], fg=palette["muted"],
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(4, 0))

        # 3. 每日计划
        _, plan, _ = self._card(root, "3", "每日计划")
        prow = tk.Frame(plan, bg=palette["card"])
        prow.pack(fill="x")

        tf = tk.Frame(prow, bg=palette["card"])
        tf.pack(side="left")
        tk.Label(tf, text="每天执行时间", bg=palette["card"], fg=palette["muted"],
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        self.time_var = tk.StringVar(value="20:30")
        ttk.Entry(tf, textvariable=self.time_var, width=9).pack(anchor="w", pady=(3, 0))

        lf = tk.Frame(prow, bg=palette["card"])
        lf.pack(side="left", padx=(18, 0))
        tk.Label(lf, text="每天点赞次数", bg=palette["card"], fg=palette["muted"],
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        self.likes_var = tk.StringVar(value="30")
        spin = ttk.Spinbox(lf, from_=1, to=300, textvariable=self.likes_var, width=7,
                           command=self._refresh_estimate)
        spin.pack(anchor="w", pady=(3, 0))
        spin.bind("<KeyRelease>", lambda _e: self._refresh_estimate())

        self.estimate_var = tk.StringVar()
        tk.Label(prow, textvariable=self.estimate_var, bg=palette["accent_soft"],
                 fg=palette["accent_dark"], font=("Microsoft YaHei UI", 9, "bold"),
                 padx=12, pady=6).pack(side="right", anchor="s")

        tk.Label(plan, text="直播间点赞任务：每点满 30 次 = 亲密度 +1，每天最多 10 点（即 300 次）。",
                 bg=palette["card"], fg=palette["muted"],
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(6, 0))

        opts = tk.Frame(plan, bg=palette["card"])
        opts.pack(fill="x", pady=(8, 0))
        self.skip_offline = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text="未开播时跳过", variable=self.skip_offline,
                        style="Card.TCheckbutton").pack(side="left")
        self.wait_offline = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text="未开播时等待", variable=self.wait_offline,
                        style="Card.TCheckbutton").pack(side="left", padx=(16, 6))
        self.wait_minutes = tk.StringVar(value="60")
        ttk.Spinbox(opts, from_=10, to=720, increment=10, textvariable=self.wait_minutes,
                    width=5).pack(side="left")
        tk.Label(opts, text="分钟", bg=palette["card"], fg=palette["muted"],
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(6, 0))

        # 操作区
        act_card = tk.Frame(root, bg=palette["card"], highlightbackground=palette["border"],
                            highlightthickness=1)
        act_card.pack(fill="x", pady=(0, 10))
        act = tk.Frame(act_card, bg=palette["card"])
        act.pack(fill="x", padx=18, pady=10)
        self.btn_save = ttk.Button(act, text="保存配置", style="Primary.TButton", command=self._save)
        self.btn_test = ttk.Button(act, text="立即点赞测试", style="Secondary.TButton", command=self._test_like)
        self.btn_task = ttk.Button(act, text="注册每日任务", style="Secondary.TButton", command=self._register_task)
        self.btn_untask = ttk.Button(act, text="删除任务", style="Ghost.TButton", command=self._remove_task)
        self.btn_log = ttk.Button(act, text="打开日志", style="Ghost.TButton", command=self._open_log)
        self.btn_unpause = ttk.Button(act, text="解除风控冷却", style="Ghost.TButton",
                                      command=self._clear_risk_pause)
        for i, b in enumerate([self.btn_save, self.btn_test, self.btn_task,
                               self.btn_untask, self.btn_log, self.btn_unpause]):
            b.grid(row=0, column=i, padx=(0, 8), sticky="w")

        self.dry_run = tk.BooleanVar(value=False)
        ttk.Checkbutton(act, text="演练模式（不真的点赞）", variable=self.dry_run,
                        style="Card.TCheckbutton").grid(row=0, column=6, padx=(8, 0), sticky="e")
        act.columnconfigure(6, weight=1)

        status_row = tk.Frame(act, bg=palette["card"])
        status_row.grid(row=1, column=0, columnspan=7, sticky="ew", pady=(8, 0))
        self.task_var = tk.StringVar(value="每日任务：检查中……")
        ttk.Label(status_row, textvariable=self.task_var, style="Hint.TLabel").pack(side="left")
        self.risk_var = tk.StringVar(value="")
        self.risk_label = ttk.Label(status_row, textvariable=self.risk_var, style="Bad.TLabel")
        self.risk_label.pack(side="right")

        # 日志
        log_card = tk.Frame(root, bg=palette["card"], highlightbackground=palette["border"],
                            highlightthickness=1)
        log_card.pack(fill="both", expand=True)
        lbody = tk.Frame(log_card, bg=palette["card"])
        lbody.pack(fill="both", expand=True, padx=18, pady=(10, 12))
        lhead = tk.Frame(lbody, bg=palette["card"])
        lhead.pack(fill="x", pady=(0, 6))
        tk.Label(lhead, text="运行日志", bg=palette["card"], fg=palette["text"],
                 font=("Microsoft YaHei UI", 11, "bold")).pack(side="left")
        self.statusbar = tk.StringVar(value="就绪")
        tk.Label(lhead, textvariable=self.statusbar, bg=palette["card"], fg=palette["muted"],
                 font=("Microsoft YaHei UI", 9)).pack(side="right")

        self.log_box = scrolledtext.ScrolledText(
            lbody, height=6, state="disabled", wrap="word", font=("Consolas", 9),
            background="#0F172A", foreground="#E2E8F0", insertbackground="#E2E8F0",
            relief="flat", borderwidth=0, padx=12, pady=10, highlightthickness=0,
        )
        self.log_box.pack(fill="both", expand=True)
        self.log_box.tag_config("INFO", foreground="#E2E8F0")
        self.log_box.tag_config("DEBUG", foreground="#7C8BA1")
        self.log_box.tag_config("WARNING", foreground="#FBBF24")
        self.log_box.tag_config("ERROR", foreground="#F87171")
        self.log_box.tag_config("SUCCESS", foreground="#34D399")

    # -- 值 <-> 界面 ------------------------------------------------------ #

    def _load_values(self) -> None:
        cfg = self.cfg
        self.rooms_var.set(", ".join(str(r) for r in cfg.get("rooms") or []))
        daily_at = cfg.get("daily_at") or ["20:30"]
        self.time_var.set(daily_at[0])
        self.likes_var.set(str(cfg.get("daily_likes") or 30))
        self.skip_offline.set(bool(cfg.get("skip_offline", True)))
        wait = int(cfg.get("wait_offline_minutes") or 0)
        self.wait_offline.set(wait > 0)
        self.wait_minutes.set(str(wait or 60))
        self.cookie_text.insert("1.0", "")
        self._cookie_value = read_cookie_text()
        self._render_cookie()

    def _collect(self) -> Optional[Dict[str, Any]]:
        """把界面值收进 config；有错就弹窗并返回 None。"""
        rooms = []
        for item in self.rooms_var.get().replace("，", ",").replace("；", ",").split(","):
            for token in item.split():
                if token.strip():
                    try:
                        rid = engine.parse_room_id(token)
                    except engine.ConfigError as exc:
                        messagebox.showerror("房间号有误", str(exc))
                        return None
                    if rid not in rooms:
                        rooms.append(rid)
        if not rooms:
            messagebox.showerror("缺少直播间", "请先填写至少一个直播间房间号。")
            return None

        hhmm = self.time_var.get().strip()
        try:
            hour, minute = (int(x) for x in hhmm.split(":"))
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                raise ValueError
        except ValueError:
            messagebox.showerror("时间格式不对", "每天执行时间请写成 20:30 这种格式。")
            return None

        try:
            likes = int(self.likes_var.get())
            if not 1 <= likes <= 300:
                raise ValueError
        except ValueError:
            messagebox.showerror("点赞次数不对", "每天点赞次数请填 1~300 之间的整数。")
            return None

        wait_minutes = 0
        if self.wait_offline.get():
            try:
                wait_minutes = int(self.wait_minutes.get())
            except ValueError:
                messagebox.showerror("等待时间不对", "等待分钟数请填整数。")
                return None

        cookie = self.current_cookie()
        if not cookie:
            messagebox.showwarning(
                "还没有填写 Cookie",
                "第 1 步「账号 Cookie」还是空的，先按下面的步骤拿一次 Cookie：\n\n"
                "1. 浏览器打开 https://live.bilibili.com 并确认已登录\n"
                "2. 按 F12 → Network（网络）→ 按 F5 刷新\n"
                "3. 点任意一个 api.live.bilibili.com 开头的请求\n"
                "4. 在 Headers（标头）→ Request Headers 里找到 Cookie，整行复制\n"
                "5. 回到本窗口点「从剪贴板粘贴」，再点「验证登录」\n\n"
                "看到「已登录：你的昵称」之后，再点「保存配置」。\n"
                "（输入框上方那行灰色文字就是这几个步骤）",
            )
            return None

        cookies = engine.parse_cookie(cookie)
        missing = [k for k in ("SESSDATA", "bili_jct") if not cookies.get(k)]
        if missing:
            messagebox.showerror(
                "Cookie 不完整",
                "Cookie 里缺少：" + "、".join(missing) + "\n\n"
                "多半是复制的时候没复制全。请回到浏览器，在 Request Headers 里\n"
                "右键 Cookie → Copy value，复制整行后再点「从剪贴板粘贴」。",
            )
            return None

        cfg = self.cfg
        cfg["cookie"] = ""
        cfg["rooms"] = rooms
        cfg["daily_at"] = [f"{hour:02d}:{minute:02d}"]
        cfg["daily_likes"] = likes
        cfg["like"] = plan_likes(likes)
        cfg["skip_offline"] = bool(self.skip_offline.get())
        cfg["wait_offline_minutes"] = wait_minutes
        return cfg

    def _refresh_estimate(self) -> None:
        try:
            likes = int(self.likes_var.get())
        except ValueError:
            self.estimate_var.set("")
            return
        plan = plan_likes(likes)
        total = plan["times"] * plan["click_time_max"]
        points = likes // 30
        self.estimate_var.set(
            f"预计每天点 {total} 下（{plan['times']} 次请求 × {plan['click_time_max']} 下），约 {points} 点亲密度"
        )

    # -- 日志 ------------------------------------------------------------- #

    def _log(self, message: str, level: str = "INFO") -> None:
        self.log_box.configure(state="normal")
        self.log_box.insert("end", message + "\n", level)
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _attach_logger(self) -> logging.Logger:
        cfg = self.cfg
        logger = engine.setup_logging(engine.resolve_path(cfg, "log_file"), verbose=True)
        logger.addHandler(QueueHandler(self.msg_queue))
        return logger

    def _ui(self, func) -> None:
        """从后台线程安全地更新界面（窗口已关闭时忽略）。"""
        try:
            if self.winfo_exists():
                self.after(0, func)
        except (tk.TclError, RuntimeError):
            pass

    def _poll_queue(self) -> None:
        try:
            while True:
                text, level = self.msg_queue.get_nowait()
                if text == "__DONE__":
                    self._set_busy(False)
                    continue
                self._log(text, level)
        except queue.Empty:
            pass
        self.after(120, self._poll_queue)

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        for btn in (self.btn_save, self.btn_test, self.btn_task, self.btn_untask):
            btn.configure(state=state)
        self.statusbar.set("运行中……" if busy else "就绪")

    def _run_in_thread(self, func) -> None:
        if self.busy:
            return
        self._set_busy(True)
        threading.Thread(target=func, daemon=True).start()

    # -- 动作 ------------------------------------------------------------- #

    def _paste_cookie(self) -> None:
        try:
            text = self.clipboard_get()
        except tk.TclError:
            messagebox.showwarning("剪贴板为空", "剪贴板里没有文本。")
            return
        self._cookie_value = text.strip()
        self._render_cookie()
        self.statusbar.set("Cookie 已从剪贴板粘贴，记得点「保存配置」")

    def _render_cookie(self) -> None:
        """按「显示 Cookie」勾选状态渲染：隐藏时用圆点遮挡。"""
        self.cookie_text.configure(state="normal")
        self.cookie_text.delete("1.0", "end")
        if self.show_cookie.get():
            self.cookie_text.insert("1.0", self._cookie_value)
            self.cookie_text.configure(foreground="#1a1a1a")
        else:
            if self._cookie_value:
                masked = "●" * min(len(self._cookie_value), 90)
                self.cookie_text.insert(
                    "1.0",
                    masked + f"\n（已保存 {len(self._cookie_value)} 个字符；勾选右下角「显示 Cookie」可查看或编辑）",
                )
            else:
                self.cookie_text.insert("1.0", "（还没有 Cookie：点「从剪贴板粘贴」，或勾选「显示 Cookie」后手动输入）")
            self.cookie_text.configure(foreground="#8a8a8a")
        self.cookie_text.configure(state="normal" if self.show_cookie.get() else "disabled")

    def _toggle_cookie_visibility(self) -> None:
        if self.show_cookie.get():
            self._render_cookie()
        else:
            self._cookie_value = self.cookie_text.get("1.0", "end").strip()
            self._render_cookie()

    def current_cookie(self) -> str:
        if self.show_cookie.get():
            return self.cookie_text.get("1.0", "end").strip()
        return self._cookie_value.strip()

    def _verify_login(self) -> None:
        raw = self.current_cookie()
        cookies = engine.parse_cookie(raw) if raw else {}
        missing = [k for k in ("SESSDATA", "bili_jct") if not cookies.get(k)]
        if missing:
            messagebox.showerror("Cookie 不完整", "Cookie 里缺少：" + "、".join(missing))
            return

        def work() -> None:
            logger = self._attach_logger()
            logger.info("正在验证登录……")
            try:
                uid, uname = engine.BiliClient(cookies).login()
            except Exception as exc:  # noqa: BLE001
                logger.error("验证失败：%s", exc)
                self.msg_queue.put(("__DONE__", ""))
                return
            def show_ok() -> None:
                self.status_var.set(f"已登录：{uname}（UID {uid}）")
                self.status_label.configure(fg=self.palette["success"], bg="#EAF7EF")

            self._ui(show_ok)
            logger.info("登录成功：%s（UID %s）", uname, uid)
            self.msg_queue.put(("__DONE__", ""))

        self._run_in_thread(work)

    def _save(self) -> bool:
        cfg = self._collect()
        if cfg is None:
            return False

        cookie = self.current_cookie()
        try:
            write_cookie_text(cookie)
        except PermissionError:
            messagebox.showerror(
                "Cookie 保存失败：没有写入权限",
                f"写不进这个文件：\n{engine.COOKIE_FILE}\n\n"
                "常见原因：\n"
                "· 还有一个旧窗口开着，占用了该文件（先关掉其它窗口）\n"
                "· 被杀毒软件 / 安全软件拦截\n"
                "· 当前账户对该文件没有权限\n\n"
                "可以试试：关掉其它窗口重试、以管理员身份运行、"
                "或手动删除上面这个文件后再保存。",
            )
            return False
        except OSError as exc:
            messagebox.showerror("Cookie 保存失败", f"写入 {engine.COOKIE_FILE} 失败：{exc}")
            return False

        try:
            save_config(cfg)
        except PermissionError:
            messagebox.showerror(
                "配置保存失败：没有写入权限",
                f"写不进这个文件：\n{CONFIG_PATH}\n\n"
                "可以试试以管理员身份运行，或手动删除该文件后重试。",
            )
            return False
        except OSError as exc:
            messagebox.showerror("配置保存失败", f"写入 {CONFIG_PATH} 失败：{exc}")
            return False
        self._log(f"配置已保存：{', '.join(map(str, cfg['rooms']))}，每天 {cfg['daily_at'][0]}，"
                  f"{cfg['daily_likes']} 次点赞", "SUCCESS")
        self.statusbar.set("配置已保存")
        self._refresh_estimate()
        return True

    def _test_like(self) -> None:
        if not self._save():
            return
        dry = self.dry_run.get()

        def work() -> None:
            logger = self._attach_logger()
            logger.info("开始测试%s……", "（演练模式）" if dry else "")
            args = argparse.Namespace(
                room=None, times=None, dry_run=dry, check=False, daemon=False,
                wait_offline=None, verbose=True, config=str(CONFIG_PATH),
            )
            try:
                code = engine.run_once(load_config(), args, logger)
                logger.info("测试结束，退出码 %s", code)
                if code == engine.EXIT_RISK:
                    self._ui(self._on_risk_detected)
                else:
                    self._ui(self._refresh_risk_state)
            except Exception as exc:  # noqa: BLE001
                logger.exception("测试失败：%s", exc)
            finally:
                self.msg_queue.put(("__DONE__", ""))

        self._run_in_thread(work)

    def _refresh_risk_state(self) -> None:
        pause = engine.get_risk_pause(load_config())
        if pause:
            self.risk_var.set(f"风控冷却中，{pause:%m-%d %H:%M} 自动恢复")
        else:
            self.risk_var.set("")

    def _clear_risk_pause(self) -> None:
        cfg = load_config()
        if not engine.get_risk_pause(cfg):
            messagebox.showinfo("没有冷却", "当前没有风控冷却，不需要解除。")
            return
        engine.clear_risk_pause(cfg)
        self._refresh_risk_state()
        self._log("已解除风控冷却。建议先勾「演练模式」跑一遍，再真正点赞；如果很快又 -412，就再停两天。", "WARNING")

    def _on_risk_detected(self) -> None:
        self._refresh_risk_state()
        messagebox.showwarning(
            "触发风控（-412）",
            "B 站拦截了这次点赞请求，程序已立即停止，并自动暂停 24 小时。\n\n"
            "建议：\n"
            "· 这 1~2 天别再运行，也别反复手动重试；\n"
            "· 去网页正常看直播，手动点一次赞；\n"
            "· 恢复后把「每天点赞次数」调回 30 左右，别一上来就拉满。\n\n"
            "如果确认是误判，可以点「解除风控冷却」提前恢复。",
        )

    def _register_task(self) -> None:
        if not self._save():
            return
        hour = int(self.time_var.get().split(":")[0])
        minute = int(self.time_var.get().split(":")[1])
        at = f"{hour:02d}:{minute:02d}"
        exe, argument, workdir = task_action()

        def q(value: str) -> str:
            return value.replace("'", "''")

        script = (
            f"$a = New-ScheduledTaskAction -Execute '{q(exe)}' -Argument '{q(argument)}' -WorkingDirectory '{q(workdir)}';"
            f"$t = New-ScheduledTaskTrigger -Daily -At '{at}';"
            "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries;"
            f"Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $a -Trigger $t -Settings $s "
            "-Description 'B站直播间每日自动点赞' -Force | Out-Null;"
            "Write-Output 'OK'"
        )

        def work() -> None:
            logger = self._attach_logger()
            logger.info("正在注册每天 %s 的计划任务……", at)
            result = run_powershell(script)
            output = (result.stdout or "").strip()
            if result.returncode == 0 and "OK" in output:
                logger.info("计划任务已注册：每天 %s 自动运行（%s）", at, exe)
                logger.info("提示：任务默认「仅在用户登录时运行」，关机/注销时不会执行。")
                self._ui(self._refresh_task_status)
            else:
                logger.error("注册失败：%s %s", output, (result.stderr or "").strip())
            self.msg_queue.put(("__DONE__", ""))

        self._run_in_thread(work)

    def _refresh_task_status(self) -> None:
        def work() -> None:
            try:
                result = subprocess.run(
                    ["schtasks", "/query", "/tn", TASK_NAME],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    creationflags=CREATE_NO_WINDOW,
                )
                registered = result.returncode == 0
            except Exception:  # noqa: BLE001
                registered = False
            self._ui(lambda: self.task_var.set(
                "每日任务：已注册（每天定时自动运行）" if registered else "每日任务：未注册（点「注册每日任务」）"
            ))

        threading.Thread(target=work, daemon=True).start()

    def _remove_task(self) -> None:
        def work() -> None:
            logger = self._attach_logger()
            result = run_powershell(
                f"Unregister-ScheduledTask -TaskName '{TASK_NAME}' -Confirm:$false; Write-Output 'OK'"
            )
            if result.returncode == 0 and "OK" in (result.stdout or ""):
                logger.info("已删除计划任务：%s", TASK_NAME)
                self._ui(self._refresh_task_status)
            else:
                logger.warning("没有删除成功（可能本来就不存在）：%s", (result.stderr or "").strip())
            self.msg_queue.put(("__DONE__", ""))

        self._run_in_thread(work)

    def _open_log(self) -> None:
        cfg = load_config()
        path = engine.resolve_path(cfg, "log_file")
        if not path or not path.exists():
            messagebox.showinfo("还没有日志", "运行一次之后才会生成日志文件。")
            return
        os.startfile(str(path))  # type: ignore[attr-defined]


def main() -> int:
    _migrate_old_data()
    if os.name == "nt":
        try:  # 高分屏下让文字不发虚
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Bili.LiveLike")
        except Exception:  # noqa: BLE001
            pass
    if "--silent" in sys.argv:
        try:
            return run_silent()
        except BaseException:  # noqa: BLE001  无窗口时把崩溃写进文件，方便排查
            import traceback

            try:
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                (DATA_DIR / "silent_error.log").write_text(traceback.format_exc(), encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass
            return 1
    app = App()
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
