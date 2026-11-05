#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
交互式写入 Cookie：双击 setup_cookie.bat 运行。

Cookie 保存在用户目录（~/.bili-live-like/cookie.txt），不会写进项目文件夹，
所以整个项目可以放心上传到 GitHub。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import bili_live_like as m  # noqa: E402

CFG = HERE / "config.json"
EXAMPLE = HERE / "config.example.json"


def load_config() -> dict:
    for path in (CFG, EXAMPLE):
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8-sig"))
    return {"cookie": "", "rooms": []}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("=" * 66)
    print(" B 站直播间自动点赞 —— 写入 Cookie")
    print("=" * 66)
    print("第 1 步：浏览器打开 https://live.bilibili.com ，确认已经登录")
    print("第 2 步：按 F12 → Network(网络) → F5 刷新")
    print("第 3 步：点任意一个 api.live.bilibili.com 开头的请求")
    print("第 4 步：Headers(标头) → Request Headers → 找到 Cookie，整行复制")
    print()
    print("Cookie 会存到（不在项目文件夹里，上传仓库不会泄露）：")
    print(f"  {m.COOKIE_FILE}")
    print()

    cfg = load_config()
    print(f"当前要点赞的直播间：{cfg.get('rooms') or '（还没配置）'}")
    if m.COOKIE_FILE.exists():
        print("（检测到已保存过 Cookie，继续粘贴会覆盖它）")
    print()

    while True:
        try:
            raw = input("把整行 Cookie 粘贴到这里，然后按回车：\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。")
            return 1

        if raw.lower().startswith("cookie:"):
            raw = raw[7:].strip()
        if not raw:
            print("没有读到内容，请重新复制整行 Cookie。\n")
            continue

        cookies = m.parse_cookie(raw)
        missing = [k for k in ("SESSDATA", "bili_jct") if not cookies.get(k)]
        if missing:
            print(f"[失败] Cookie 里缺少 {'、'.join(missing)}，请确认复制的是 Request Headers 里的整行 Cookie。\n")
            continue

        client = m.BiliClient(cookies)
        try:
            uid, uname = client.login()
        except m.AuthError as exc:
            print(f"[失败] {exc}\n")
            continue
        except m.BiliError as exc:
            print(f"[失败] 网络或接口错误：{exc}\n")
            continue
        break

    try:
        m.COOKIE_FILE.parent.mkdir(parents=True, exist_ok=True)
        m.COOKIE_FILE.write_text(raw + "\n", encoding="utf-8")
        try:
            m.COOKIE_FILE.chmod(0o600)
        except OSError:
            pass
    except OSError as exc:
        print(f"[失败] 写不进 {m.COOKIE_FILE}：{exc}")
        return 1

    # config.json 里不再保存 Cookie，保证项目文件夹干净
    cfg["cookie"] = ""
    cfg.setdefault("rooms", [])
    CFG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n[成功] Cookie 已保存：{m.COOKIE_FILE}")
    print(f"       登录账号：{uname}（UID {uid}）")
    print("       项目文件夹内不含 Cookie，可以放心上传 GitHub。\n")

    try:
        answer = input("现在立刻给直播间点一次赞做测试吗？[Y/n] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        answer = "n"

    if answer in ("", "y", "yes"):
        print("\n开始测试……\n")
        return m.main(["--config", str(CFG), "--once"])

    print("已跳过。之后可以双击 like_now.bat 手动测试，或双击 install_task.bat 设置每天定时。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
