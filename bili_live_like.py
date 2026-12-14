#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
B 站直播间「每日自动点赞」小工具
=================================

用法：
    python bili_live_like.py --check              # 检查 Cookie / 房间号是否有效
    python bili_live_like.py                      # 跑一次（默认读同目录 config.json）
    python bili_live_like.py --dry-run            # 演练，不真的发点赞请求
    python bili_live_like.py --room 21452505      # 临时指定房间
    python bili_live_like.py --daemon             # 常驻，按 config 里的 daily_at 每天定时跑

只依赖 Python 标准库，Python 3.8+ 即可。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import logging.handlers
import os
import random
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib import parse, request
from urllib.error import HTTPError, URLError

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
ROOM_INIT_URL = "https://api.live.bilibili.com/room/v1/Room/room_init"
ROOM_INFO_URL = "https://api.live.bilibili.com/xlive/web-room/v1/index/getInfoByRoom"
LIKE_URL = "https://api.live.bilibili.com/xlive/app-ucenter/v1/like_info_v3/like/likeReportV3"

# Cookie 默认存在用户目录，不放进项目文件夹，方便把仓库公开
COOKIE_FILE = Path.home() / ".bili-live-like" / "cookie.txt"

# WBI 签名用的乱序表（B 站前端固定表）
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

DEFAULT_CONFIG: Dict[str, Any] = {
    "cookie": "",
    "rooms": [],
    "like": {
        "times": 1,             # 每个房间发几次点赞请求
        "click_time_min": 3,    # 每次请求模拟的点击次数（B 站前端一次会连点几下）
        "click_time_max": 8,
        "delay_min": 3.0,       # 两次请求之间的间隔（秒）
        "delay_max": 6.0,
    },
    "skip_offline": True,       # 未开播是否跳过
    "wait_offline_minutes": 0,  # 未开播时最多再等多少分钟（每 15 分钟重试一次）
    "daily_at": ["09:30"],      # --daemon 模式下的每日执行时间
    "log_file": "bili_like.log",
}

EXIT_OK = 0
EXIT_PARTIAL = 1
EXIT_CONFIG = 2
EXIT_RISK = 3

# 触发 -412 后自动停多久（小时）
RISK_PAUSE_HOURS = 24


# --------------------------------------------------------------------------- #
# 异常
# --------------------------------------------------------------------------- #


class ConfigError(Exception):
    """配置写错了。"""


class AuthError(Exception):
    """Cookie 无效 / 过期。"""


class BiliError(Exception):
    """接口返回了非 0 的 code，或者网络异常。"""

    def __init__(self, message: str, code: Optional[int] = None):
        super().__init__(message)
        self.code = code


class RiskControlError(Exception):
    """触发 -412 风控：必须立刻停手，等冷却结束再试。"""


# --------------------------------------------------------------------------- #
# 工具函数
# --------------------------------------------------------------------------- #


def setup_logging(log_file: Optional[Path], verbose: bool = False) -> logging.Logger:
    logger = logging.getLogger("bili_like")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.handlers.clear()
    logger.propagate = False

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")

    if sys.stdout is not None:  # pythonw.exe 没有控制台时 sys.stdout 是 None
        stream = logging.StreamHandler(sys.stdout)
        stream.setFormatter(fmt)
        logger.addHandler(stream)

    if log_file:
        try:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            file_handler = logging.handlers.RotatingFileHandler(
                str(log_file), maxBytes=1_000_000, backupCount=3, encoding="utf-8"
            )
            file_handler.setFormatter(fmt)
            logger.addHandler(file_handler)
        except OSError as exc:  # 日志文件写不了不致命
            logger.warning("日志文件不可写(%s)，仅输出到控制台：%s", log_file, exc)

    return logger


def parse_cookie(raw: Any) -> Dict[str, str]:
    """把 'a=1; b=2' 或 {'a': '1'} 统一成 dict。"""
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items() if v is not None}
    if not isinstance(raw, str):
        raise ConfigError("config 里的 cookie 必须是字符串（整行 Cookie）或对象")
    cookies: Dict[str, str] = {}
    for part in raw.replace("\n", ";").split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        key, _, value = part.partition("=")
        key, value = key.strip(), value.strip()
        if key:
            cookies[key] = value
    return cookies


def load_cookie(cfg: Dict[str, Any]) -> Dict[str, str]:
    """读取 Cookie，优先级：config.json > 环境变量 BILI_COOKIE > 用户目录下的 cookie.txt。

    默认把 Cookie 放在用户目录（不在项目文件夹里），这样仓库可以放心公开。
    """
    raw = str(cfg.get("cookie") or "").strip()
    source = "config.json"
    if not raw:
        raw = os.environ.get("BILI_COOKIE", "").strip()
        source = "环境变量 BILI_COOKIE"
    if not raw and COOKIE_FILE.exists():
        try:
            raw = COOKIE_FILE.read_text(encoding="utf-8").strip()
            source = str(COOKIE_FILE)
        except OSError:
            raw = ""
    if not raw:
        raise ConfigError(
            "还没有 Cookie。请双击 setup_cookie.bat 粘贴一次，"
            f"或手动把整行 Cookie 写入 {COOKIE_FILE}"
        )

    cookies = parse_cookie(raw)
    missing = [k for k in ("SESSDATA", "bili_jct") if not cookies.get(k)]
    if missing:
        raise ConfigError(f"Cookie 缺少必需字段：{'、'.join(missing)}（来源：{source}）")
    return cookies


def parse_room_id(value: Any) -> int:
    """接受 123、'123'、'https://live.bilibili.com/123' 等形式。"""
    if isinstance(value, int):
        return value
    text = str(value).strip()
    match = re.search(r"(\d+)", text)
    if not match:
        raise ConfigError(f"看不懂的房间号：{value!r}")
    return int(match.group(1))


def load_config(path: Path) -> Dict[str, Any]:
    if not path.exists():
        hint = "（可先复制 config.example.json 为 config.json）" if path.name == "config.json" else ""
        raise ConfigError(f"找不到配置文件：{path}{hint}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"配置文件不是合法 JSON（第 {exc.lineno} 行第 {exc.colno} 列）：{exc.msg}") from exc
    if not isinstance(data, dict):
        raise ConfigError("配置文件顶层必须是一个对象 { ... }")

    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # 深拷贝
    for key, value in data.items():
        if isinstance(value, dict) and isinstance(cfg.get(key), dict):
            cfg[key].update(value)
        else:
            cfg[key] = value
    cfg["_dir"] = path.parent
    return cfg


def resolve_path(cfg: Dict[str, Any], name: str) -> Optional[Path]:
    value = cfg.get(name)
    if not value:
        return None
    p = Path(str(value)).expanduser()
    return p if p.is_absolute() else Path(cfg["_dir"]) / p


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------------------- #
# 风控冷却（触发 -412 后自动暂停一段时间，避免继续撞枪口）
# --------------------------------------------------------------------------- #


def risk_state_path(cfg: Dict[str, Any]) -> Path:
    return Path(cfg["_dir"]) / "risk_state.json"


def get_risk_pause(cfg: Dict[str, Any]) -> Optional[datetime]:
    """还在冷却期内则返回恢复时间，否则 None。"""
    try:
        data = json.loads(risk_state_path(cfg).read_text(encoding="utf-8"))
        until = float(data.get("until") or 0)
    except (OSError, ValueError, json.JSONDecodeError, TypeError):
        return None
    return datetime.fromtimestamp(until) if until > time.time() else None


def set_risk_pause(cfg: Dict[str, Any], hours: float = RISK_PAUSE_HOURS) -> Optional[datetime]:
    until = time.time() + hours * 3600
    try:
        risk_state_path(cfg).write_text(
            json.dumps({"until": until, "reason": "-412", "set_at": now_str()}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        return None
    return datetime.fromtimestamp(until)


def clear_risk_pause(cfg: Dict[str, Any]) -> None:
    try:
        risk_state_path(cfg).unlink()
    except OSError:
        pass


# --------------------------------------------------------------------------- #
# B 站客户端
# --------------------------------------------------------------------------- #


class BiliClient:
    def __init__(self, cookies: Dict[str, str], timeout: float = 20.0, dry_run: bool = False):
        self.cookies = cookies
        self.timeout = timeout
        self.dry_run = dry_run
        self.uid: str = cookies.get("DedeUserID", "")
        self.uname: str = ""
        self.csrf: str = cookies.get("bili_jct", "")
        self.mixin_key: Optional[str] = None

    # -- 底层请求 ---------------------------------------------------------- #

    def _cookie_header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self.cookies.items())

    def _request(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        body: Optional[bytes] = None,
        referer: str = "https://live.bilibili.com/",
        extra_headers: Optional[Dict[str, str]] = None,
        method: Optional[str] = None,
    ) -> Dict[str, Any]:
        if params:
            query = parse.urlencode({k: str(v) for k, v in params.items()})
            url = f"{url}{'&' if '?' in url else '?'}{query}"

        headers = {
            "User-Agent": UA,
            "Referer": referer,
            "Origin": "https://" + parse.urlsplit(referer).netloc,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Cookie": self._cookie_header(),
        }
        if extra_headers:
            headers.update(extra_headers)

        req = request.Request(
            url, data=body, headers=headers, method=method or ("POST" if body is not None else "GET")
        )

        try:
            with request.urlopen(req, timeout=self.timeout) as resp:
                status = resp.status
                raw = resp.read()
        except HTTPError as exc:
            status = exc.code
            raw = exc.read()
        except URLError as exc:
            raise BiliError(f"网络错误：{exc.reason}") from exc
        except OSError as exc:
            raise BiliError(f"网络错误：{exc}") from exc

        text = raw.decode("utf-8", "replace").strip()
        if not text.startswith("{"):
            raise BiliError(f"HTTP {status} 返回了非 JSON 内容：{text[:120]!r}")
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise BiliError(f"响应不是合法 JSON：{text[:120]!r}") from exc
        if not isinstance(payload, dict):
            raise BiliError(f"响应格式异常：{text[:120]!r}")
        return payload

    # -- 登录 / 签名 ------------------------------------------------------- #

    def login(self) -> Tuple[str, str]:
        payload = self._request(
            NAV_URL, {"wts": int(time.time())}, referer="https://www.bilibili.com/"
        )
        code = payload.get("code")
        if code != 0:
            if code == -101:
                raise AuthError("Cookie 无效或已过期（-101 账号未登录），请重新从浏览器复制。")
            raise AuthError(f"登录检查失败：code={code} {payload.get('message')}")

        data = payload.get("data") or {}
        if not data.get("isLogin"):
            raise AuthError("Cookie 里没有有效的登录态（isLogin=false），请重新复制整行 Cookie。")

        self.uid = str(data.get("mid") or self.uid)
        self.uname = str(data.get("uname") or "")
        wbi = data.get("wbi_img") or {}
        if not wbi.get("img_url") or not wbi.get("sub_url"):
            raise AuthError("拿不到 WBI 签名密钥，B 站接口可能改版了。")

        img_key = str(wbi["img_url"]).rsplit("/", 1)[-1].split(".")[0]
        sub_key = str(wbi["sub_url"]).rsplit("/", 1)[-1].split(".")[0]
        merged = img_key + sub_key
        self.mixin_key = "".join(merged[i] for i in MIXIN_KEY_ENC_TAB)[:32]
        self.ensure_buvid()
        return self.uid, self.uname

    def ensure_buvid(self) -> None:
        """Cookie 里没有 buvid3 时向 B 站要一个，降低被风控的概率。"""
        if self.cookies.get("buvid3"):
            return
        try:
            payload = self._request(
                "https://api.bilibili.com/x/frontend/finger/spi",
                referer="https://www.bilibili.com/",
            )
            data = payload.get("data") or {}
            if data.get("b_3"):
                self.cookies["buvid3"] = str(data["b_3"])
            if data.get("b_4"):
                self.cookies["buvid4"] = str(data["b_4"])
        except BiliError:
            pass

    def sign(self, params: Dict[str, Any]) -> Tuple[Dict[str, str], str]:
        """WBI 签名：排序 -> urlencode -> 去掉 !'()* -> md5(query + mixin_key)。"""
        if not self.mixin_key:
            raise BiliError("尚未获取 WBI 密钥，无法签名")
        signed = {k: str(v) for k, v in params.items()}
        signed["wts"] = str(int(time.time()))
        signed = dict(sorted(signed.items()))
        query = parse.urlencode(signed)
        query = re.sub(r"[!'()*]", "", query)
        w_rid = hashlib.md5((query + self.mixin_key).encode("utf-8")).hexdigest()
        signed["w_rid"] = w_rid
        return signed, w_rid

    # -- 直播间 ------------------------------------------------------------ #

    def room_init(self, room_id: int) -> Dict[str, Any]:
        payload = self._request(ROOM_INIT_URL, {"id": room_id})
        if payload.get("code") != 0:
            raise BiliError(
                f"找不到直播间 {room_id}：code={payload.get('code')} {payload.get('message')}"
            )
        data = payload.get("data") or {}
        return {
            "room_id": int(data.get("room_id") or room_id),
            "uid": str(data.get("uid") or ""),
            "live_status": int(data.get("live_status") or 0),
        }

    def room_extra(self, real_room_id: int) -> Tuple[str, str]:
        """返回 (标题, 主播昵称)，失败不影响主流程。"""
        try:
            params: Dict[str, Any] = {"room_id": real_room_id}
            if self.mixin_key:
                params, _ = self.sign(params)  # 该接口现在也校验 WBI 签名
            payload = self._request(ROOM_INFO_URL, params, referer=f"https://live.bilibili.com/{real_room_id}")
            if payload.get("code") != 0:
                return "", ""
            data = payload.get("data") or {}
            room_info = data.get("room_info") or {}
            anchor = (data.get("anchor_info") or {}).get("base_info") or {}
            return str(room_info.get("title") or ""), str(anchor.get("uname") or "")
        except BiliError:
            return "", ""

    def like(self, room_id: int, anchor_uid: str, click_time: int) -> Dict[str, Any]:
        """给直播间点一次赞（一次请求里带 click_time 次点击）。"""
        params = {
            "click_time": click_time,
            "room_id": room_id,
            "uid": self.uid,
            "anchor_id": anchor_uid,
            "web_location": "444.8",
            "csrf": self.csrf,
        }
        signed, w_rid = self.sign(params)
        if self.dry_run:
            return {"code": 0, "message": "dry-run（未发请求）"}
        return self._request(
            LIKE_URL,
            signed,
            body=b"",
            referer=f"https://live.bilibili.com/{room_id}",
            extra_headers={"x-client-sign": w_rid},
        )


# --------------------------------------------------------------------------- #
# 核心流程
# --------------------------------------------------------------------------- #


def decide_like(cfg: Dict[str, Any], args: argparse.Namespace) -> Dict[str, Any]:
    like_cfg = dict(DEFAULT_CONFIG["like"])
    like_cfg.update(cfg.get("like") or {})
    if args.times is not None:
        like_cfg["times"] = args.times
    like_cfg["times"] = max(1, int(like_cfg["times"]))
    low = max(1, int(like_cfg["click_time_min"]))
    high = max(low, int(like_cfg["click_time_max"]))
    like_cfg["click_time_min"], like_cfg["click_time_max"] = low, high
    like_cfg["delay_min"] = max(0.0, float(like_cfg["delay_min"]))
    like_cfg["delay_max"] = max(like_cfg["delay_min"], float(like_cfg["delay_max"]))
    return like_cfg


def _like_once(
    client: BiliClient,
    real_id: int,
    anchor_uid: str,
    like_cfg: Dict[str, Any],
    label: str,
    logger: logging.Logger,
) -> Tuple[bool, str]:
    """发一次点赞请求，返回 (是否成功, 错误描述)。"""
    click_time = random.randint(like_cfg["click_time_min"], like_cfg["click_time_max"])
    try:
        payload = client.like(real_id, anchor_uid, click_time)
    except BiliError as exc:
        return False, str(exc)

    code = payload.get("code")
    if code == 0:
        return True, ""
    if code == -101:
        raise AuthError("点赞时提示未登录，Cookie 可能已在别处失效。")

    message = str(payload.get("message") or "")
    if code == -412:
        # 风控拦截：立刻停手，不再重试（重试只会加重风控）
        raise RiskControlError(
            f"{label} 触发风控（-412），已立即停止本次运行"
        )
    if code == -352:
        return False, "-352 风控校验失败（可能需要在浏览器里手动点一次验证码）"
    if code == -400:
        return False, (
            "-400 请求错误：多半是 Cookie 不完整。请整行复制 Cookie，"
            "确保包含 SESSDATA、bili_jct、DedeUserID、buvid3 等字段；"
            "也可以先在浏览器里手动点一次赞，再运行本脚本。"
        )
    return False, f"code={code} {message}"


def like_one_room(
    client: BiliClient,
    room_input: int,
    like_cfg: Dict[str, Any],
    skip_offline: bool,
    logger: logging.Logger,
) -> str:
    """给一个房间点赞，返回 'ok' / 'offline' / 'failed'。"""
    info = client.room_init(room_input)
    real_id, anchor_uid, live_status = info["room_id"], info["uid"], info["live_status"]
    title, uname = client.room_extra(real_id)
    label = f"房间 {real_id}" + (f"（{uname}）" if uname else "")
    if title:
        label += f"「{title[:24]}」"

    if live_status != 1:
        if skip_offline:
            logger.info("%s 未开播，跳过", label)
            return "offline"
        logger.info("%s 未开播，仍按配置尝试点赞", label)

    successes = 0
    last_error = ""
    for attempt in range(1, like_cfg["times"] + 1):
        ok, error = _like_once(client, real_id, anchor_uid, like_cfg, label, logger)
        if ok:
            successes += 1
            logger.debug("%s 第 %d/%d 次点赞成功", label, attempt, like_cfg["times"])
        else:
            last_error = error
            break
        if attempt < like_cfg["times"]:
            time.sleep(random.uniform(like_cfg["delay_min"], like_cfg["delay_max"]))

    if successes:
        logger.info("%s 点赞成功 ×%d%s", label, successes,
                    f"（部分失败：{last_error}）" if last_error else "")
        return "ok"

    logger.error("%s 点赞失败：%s", label, last_error or "未知错误")
    return "failed"


def run_once(cfg: Dict[str, Any], args: argparse.Namespace, logger: logging.Logger) -> int:
    pause_until = get_risk_pause(cfg)
    if pause_until and not args.dry_run:
        logger.warning(
            "上次触发了 -412 风控，冷却中（到 %s 自动恢复），本次跳过。"
            "需要提前解除可以在界面点「解除风控冷却」。",
            pause_until.strftime("%m-%d %H:%M"),
        )
        return EXIT_OK

    cookies = load_cookie(cfg)

    rooms_raw: Iterable[Any] = args.room.split(",") if args.room else (cfg.get("rooms") or [])
    rooms: List[int] = []
    for item in rooms_raw:
        if str(item).strip():
            rid = parse_room_id(item)
            if rid not in rooms:
                rooms.append(rid)
    if not rooms:
        raise ConfigError("没有要点赞的直播间：请在 config.json 的 rooms 里填房间号，或用 --room 指定。")

    client = BiliClient(cookies, dry_run=args.dry_run)
    uid, uname = client.login()
    logger.info("登录成功：%s（UID %s）", uname or "未知昵称", uid)
    if args.dry_run:
        logger.info("当前是演练模式，不会真的发送点赞请求")

    like_cfg = decide_like(cfg, args)
    skip_offline = bool(cfg.get("skip_offline", True))
    wait_minutes = int(cfg.get("wait_offline_minutes", 0) or 0)

    stats = {"ok": 0, "skipped": 0, "failed": 0}
    pending = list(rooms)
    deadline = time.time() + wait_minutes * 60

    while True:
        offline: List[int] = []
        for room_id in pending:
            try:
                result = like_one_room(client, room_id, like_cfg, skip_offline, logger)
            except RiskControlError as exc:
                until = set_risk_pause(cfg)
                logger.error("%s", exc)
                logger.error(
                    "已自动暂停 %d 小时%s。建议这 1~2 天不要再手动运行，"
                    "期间正常看直播、在网页上手动点一次赞即可。",
                    RISK_PAUSE_HOURS,
                    f"（到 {until.strftime('%m-%d %H:%M')} 恢复）" if until else "",
                )
                return EXIT_RISK
            except AuthError:
                raise
            except BiliError as exc:
                logger.error("房间 %s 处理失败：%s", room_id, exc)
                stats["failed"] += 1
                continue

            if result == "ok":
                stats["ok"] += 1
            elif result == "failed":
                stats["failed"] += 1
            else:
                stats["skipped"] += 1
                offline.append(room_id)

        if not offline or time.time() >= deadline:
            break
        sleep_seconds = min(15 * 60, max(1, deadline - time.time()))
        logger.info("还有 %d 个房间未开播，%.0f 分钟后再试", len(offline), sleep_seconds / 60)
        time.sleep(sleep_seconds)
        pending = offline

    logger.info("本次完成：成功 %d，跳过 %d，失败 %d", stats["ok"], stats["skipped"], stats["failed"])
    if stats["failed"]:
        return EXIT_PARTIAL
    return EXIT_OK


def normalize_times(value: Any) -> List[str]:
    items = [value] if isinstance(value, str) else list(value or [])
    result: List[str] = []
    for item in items:
        text = str(item).strip()
        if not re.fullmatch(r"\d{1,2}:\d{2}", text):
            raise ConfigError(f"daily_at 里的时间格式应为 HH:MM，收到：{item!r}")
        hour, minute = (int(x) for x in text.split(":"))
        if hour > 23 or minute > 59:
            raise ConfigError(f"daily_at 里的时间不合法：{item!r}")
        result.append(f"{hour:02d}:{minute:02d}")
    if not result:
        raise ConfigError("daily_at 不能为空")
    return sorted(set(result))


def next_run_at(times: List[str], now: Optional[datetime] = None) -> datetime:
    now = now or datetime.now()
    candidates = []
    for item in times:
        hour, minute = (int(x) for x in item.split(":"))
        candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=1)
        candidates.append(candidate)
    return min(candidates)


def run_daemon(cfg: Dict[str, Any], args: argparse.Namespace, logger: logging.Logger) -> int:
    times = normalize_times(cfg.get("daily_at") or ["09:30"])
    logger.info("守护模式启动，每日执行时间：%s", "、".join(times))
    while True:
        target = next_run_at(times)
        logger.info("下次执行：%s", target.strftime("%Y-%m-%d %H:%M:%S"))
        while True:
            remaining = (target - datetime.now()).total_seconds()
            if remaining <= 0:
                break
            time.sleep(min(remaining, 60))
        try:
            run_once(cfg, args, logger)
        except (ConfigError, AuthError) as exc:
            logger.error("执行失败：%s", exc)
        except Exception as exc:  # noqa: BLE001 守护进程不能因为一次异常就退出
            logger.exception("未预期的错误：%s", exc)


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="B 站直播间每日自动点赞（单文件、无第三方依赖）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python bili_live_like.py --check\n"
            "  python bili_live_like.py --dry-run\n"
            "  python bili_live_like.py --room 21452505 --times 2\n"
            "  python bili_live_like.py --daemon\n"
        ),
    )
    parser.add_argument("-c", "--config", default=None, help="配置文件路径（默认：脚本同目录 config.json）")
    parser.add_argument("--room", default=None, help="临时指定直播间，多个用逗号分隔，如 6,21452505")
    parser.add_argument("--times", type=int, default=None, help="每个房间发几次点赞请求（默认读配置，1）")
    parser.add_argument("--check", action="store_true", help="只检查 Cookie 和房间号，不点赞")
    parser.add_argument("--once", action="store_true", help="跑一次就退出（默认行为，便于计划任务书写）")
    parser.add_argument("--dry-run", action="store_true", help="演练：走完流程但不发送点赞请求")
    parser.add_argument("--daemon", action="store_true", help="常驻进程，每天按 daily_at 定时执行")
    parser.add_argument("--wait-offline", type=int, default=None, metavar="MIN",
                        help="房间未开播时最多等待多少分钟（覆盖配置）")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            pass

    args = build_parser().parse_args(argv)
    script_dir = Path(__file__).resolve().parent
    config_path = Path(args.config).expanduser() if args.config else script_dir / "config.json"

    try:
        cfg = load_config(config_path)
    except ConfigError as exc:
        print(f"[配置错误] {exc}", file=sys.stderr)
        return EXIT_CONFIG

    if args.wait_offline is not None:
        cfg["wait_offline_minutes"] = args.wait_offline

    logger = setup_logging(resolve_path(cfg, "log_file"), verbose=args.verbose)

    try:
        if args.check:
            cookies = load_cookie(cfg)
            client = BiliClient(cookies)
            uid, uname = client.login()
            logger.info("Cookie 有效：%s（UID %s）", uname or "未知昵称", uid)
            rooms_raw = args.room.split(",") if args.room else (cfg.get("rooms") or [])
            if not rooms_raw:
                logger.warning("还没配置直播间（config.json → rooms）")
            for item in rooms_raw:
                if not str(item).strip():
                    continue
                rid = parse_room_id(item)
                info = client.room_init(rid)
                title, anchor = client.room_extra(info["room_id"])
                logger.info(
                    "直播间 %s → 真实房间号 %s，主播 %s，状态：%s",
                    rid, info["room_id"], anchor or info["uid"],
                    "直播中" if info["live_status"] == 1 else "未开播",
                )
                if title:
                    logger.info("    标题：%s", title)
            return EXIT_OK

        if args.daemon:
            return run_daemon(cfg, args, logger)

        return run_once(cfg, args, logger)

    except ConfigError as exc:
        logger.error("配置错误：%s", exc)
        return EXIT_CONFIG
    except AuthError as exc:
        logger.error("登录失败：%s", exc)
        return EXIT_CONFIG
    except RiskControlError as exc:
        until = set_risk_pause(cfg)
        logger.error("%s", exc)
        logger.error("已自动暂停 %d 小时%s", RISK_PAUSE_HOURS,
                     f"（到 {until.strftime('%m-%d %H:%M')} 恢复）" if until else "")
        return EXIT_RISK
    except BiliError as exc:
        logger.error("请求失败：%s", exc)
        return EXIT_PARTIAL
    except KeyboardInterrupt:
        logger.info("已手动中断")
        return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
