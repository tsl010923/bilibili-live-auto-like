# B 站直播间「每日自动点赞」

一个 Windows 小工具：图形界面里填直播间、Cookie、执行时间和每日点赞次数，点一下「注册每日任务」，之后每天自动点赞。
也保留了命令行版（`bili_live_like.py`，只用 Python 标准库），适合放到服务器 / 云函数。

> **直接用**：双击 `BiliLiveLike.exe`（打包好的图形界面，电脑上不用装 Python）。

---

## 一、先说结论：现成的有没有？

有，但都不太"省心"，所以顺手写了一个更轻的：

| 方案 | 形态 | 能不能每天全自动 | 短板 |
| --- | --- | --- | --- |
| 油猴 / ScriptCat 脚本，如[「B站直播间自动点赞 · 亲密度助手」](https://greasyfork.org/zh-CN/scripts/593888) 、[ScriptCat 2016](https://scriptcat.org/zh-CN/script-show-page/2016) | 浏览器用户脚本 | ❌ 半自动 | 必须一直开着那个直播间页面，关浏览器就停；电脑得常开 |
| [fansMedalHelper](https://github.com/Venus-Yim/fansMedalHelper)（Python） | 命令行 / 云函数 / Docker | ✅ 可以 | 功能很全（粉丝牌每日点赞、弹幕、观看时长），但配置项多，通常要部署到腾讯云/阿里云函数或服务器上定时触发 |
| [BiliLiveAutoInteract](https://github.com/LyzenX/BiliLiveAutoInteract)、[BiLivex](https://github.com/eeeachan27/BiLivex) | 直播增强工具 / 浏览器扩展 | ❌ 半自动 | 主打直播增强，自动点赞只是附带功能，同样依赖浏览器 |
| **本项目 `bili_live_like.py`** | 单文件 Python | ✅ 可以 | 只做"每天点赞"这一件事，配置两个字段就能跑，Windows 计划任务一键注册 |

> B 站官方没有"定时点赞"功能，所有方案本质上都是模拟网页端的点赞请求。现成项目里也是同样的思路
> （`api.live.bilibili.com` 的 `likeReportV3` 接口 + WBI 签名），本工具在此基础上做了精简。

---

## 二、这个工具能干什么

- 每天在指定时间，给 1 个或多个直播间各点一次赞（一次请求模拟 3~8 次点击，可调）
- 自动跳过没开播的直播间；也可以设置"没开播就等一会儿再试"
- Cookie 失效、触发风控（-412 / -352）时给出明确提示，不会闷头乱刷
- 日志写入 `bili_like.log`（自动按 1MB 轮转，保留 3 份）
- 支持 Windows 计划任务（推荐）或 `--daemon` 常驻模式

---

## 三、使用方式

### 方式 A：图形界面（推荐）

双击 `BiliLiveLike.exe`（用源码运行则是 `python bili_live_like_gui.py`），然后：

1. **Cookie**：浏览器 `F12` → 网络 → 复制整行 Cookie → 点「从剪贴板粘贴」→「验证登录」，
   左边变成「已登录：你的昵称」就对了（Cookie 默认打码显示，勾「显示 Cookie」才可见）；
2. **直播间**：填房间号，多个用逗号分隔，也可以直接粘直播间网址；
3. **每日计划**：选执行时间、每天点赞次数（**30 次 = 1 点亲密度**，每天最多 10 点）；
4. 点「保存配置」→「立即点赞测试」（不确定时先勾「演练模式」）→「注册每日任务」。

注册后，Windows 每天定时用 `--silent` 参数调用同一个 exe，不弹窗、不打扰；配置、Cookie、日志都存在
**exe 旁边的 `data\` 文件夹**（便携模式，整个文件夹拷走就能换电脑用），点界面右下角「打开日志」即可查看。

> 如果双击时 Windows 弹出「Microsoft Defender SmartScreen 阻止了无法识别的应用」：
> 点「更多信息」→「仍要运行」即可；或者先运行一次 `unblock.bat`（去掉"从网上下载"的标记），就不会再提示。

![界面截图](docs/screenshot.png)

### 方式 B：命令行 / 批处理（无界面）

1. 双击 **`setup_cookie.bat`**，把整行 Cookie 粘进去、回车 —— 脚本会校验登录，并把 Cookie 存到**用户目录**（`%USERPROFILE%\.bili-live-like\cookie.txt`），项目文件夹里不会留下 Cookie；
2. 校验通过后它会问「现在立刻点一次赞做测试吗？」，直接回车（= 是），日志出现 `点赞成功 ×1` 就说明通了；
3. 双击 **`install_task.bat`** 注册每天定时任务（默认 09:30，改时间用 `install_task.bat -Time 20:30`）。

下面是手工配置方式，适合想自己改配置的人。

### 第 1 步：拿到自己的 Cookie

1. 用 Chrome / Edge 打开 <https://live.bilibili.com>，确认**已经登录**；
2. 按 `F12` 打开开发者工具，切到 **Network（网络）** 面板；
3. 按 `F5` 刷新页面，在请求列表里点任意一个 `api.live.bilibili.com` 开头的请求（比如 `getInfoByRoom`）；
4. 在右侧 **Headers（标头）→ Request Headers（请求标头）** 里找到 `Cookie:` 这一行，**整行复制**（右键 → Copy value）。

它大概长这样（很长，一行就够）：

```
SESSDATA=xxxxxx%2Cxxxxxx%2Cxxxxx%2Cxx; bili_jct=xxxxxxxxxxxxxxxx; DedeUserID=1234567; buvid3=xxxx-xxxx; ...
```

> 只需要里面包含 `SESSDATA` 和 `bili_jct` 两个字段，其它脚本会自动忽略。
> **Cookie 等同于账号密码**，不要发给别人。本项目的 Cookie 默认存在用户目录，不在仓库里。

### 第 2 步：写配置

`setup_cookie.bat` 已经帮你把 Cookie 写好了，项目里只需要 `config.json` 填**房间号**：

```json
{
  "cookie": "",
  "rooms": [21452505, 6],
  ...
}
```

`rooms` 里填直播间号：打开直播间，地址栏 `https://live.bilibili.com/21452505` 里的数字就是。
也可以直接填整个网址（`"https://live.bilibili.com/21452505"`），脚本会自动取数字。

Cookie 的存放位置（按优先级）：

1. `config.json` 里的 `cookie` 字段（留空即可，兼容老版本）；
2. 环境变量 `BILI_COOKIE`；
3. **推荐**：`%USERPROFILE%\.bili-live-like\cookie.txt`，`setup_cookie.bat` 会写到这里。

这样 `config.json` 和整个项目文件夹里都没有敏感信息，可以直接公开。

### 第 3 步：先检查，再定时

双击 `test.bat`（或命令行执行）：

```bat
python bili_live_like.py --check
```

看到 `Cookie 有效：你的昵称（UID xxx）` 和每个直播间的开播状态，就说明配置对了。

再双击 `like_now.bat` 真正点一次，确认日志里出现 `点赞成功 ×1`（这一步会真的给直播间点赞）。

然后注册每天定时任务（**建议挑主播通常开播的时间**，比如晚上 20:30）：

```bat
:: 最简单：双击 install_task.bat（默认 09:30）
:: 或者命令行带参数：
install_task.bat -Time 20:30
```

等价的 PowerShell 写法：

```powershell
powershell -ExecutionPolicy Bypass -File .\install_task.ps1 -Time 20:30
```

搞定。之后每天 20:30，Windows 会在后台静默运行一次，日志写在 `bili_like.log`。

---

## 四、常用命令

```bat
python bili_live_like.py --check              :: 只检查 Cookie / 房间号，不点赞
python bili_live_like.py --dry-run            :: 演练：走完整流程但不发点赞请求
python bili_live_like.py --once               :: 立即执行一次（默认行为）
python bili_live_like.py --room 21452505      :: 临时给某个房间点赞，不读配置里的 rooms
python bili_live_like.py --times 2            :: 每个房间发 2 次点赞请求
python bili_live_like.py --daemon             :: 常驻，按 daily_at 每天定时执行（不想用计划任务时）
python bili_live_like.py --wait-offline 120   :: 没开播时最多等 120 分钟，每 15 分钟重试
```

不想用计划任务的话，`--daemon` 模式也能每天定时跑，但需要那个命令行窗口一直开着（可以配合"开机自启"）。

---

## 五、配置项说明（config.json）

| 字段 | 说明 | 默认 |
| --- | --- | --- |
| `cookie` | 留空即可（Cookie 默认放用户目录，见上文） | `""` |
| `rooms` | 直播间号数组，支持数字或完整网址 | 必填 |
| `like.times` | 每个房间发几次点赞请求 | `1` |
| `like.click_time_min` / `max` | 每次请求模拟点击几下（随机取值） | `3` / `8` |
| `like.delay_min` / `max` | 多次请求之间的间隔秒数 | `3` / `6` |
| `skip_offline` | 没开播是否跳过 | `true` |
| `wait_offline_minutes` | 没开播时最多再等多久（分钟），`0` 表示不等 | `0` |
| `daily_at` | `--daemon` 模式的每日执行时间，可写多个如 `["12:30","20:30"]` | `["09:30"]` |
| `log_file` | 日志文件（相对路径基于 config.json 所在目录） | `bili_like.log` |

> 用 Windows 计划任务时，执行时间以任务本身为准（`install_task.bat -Time 20:30`），`daily_at` 只在 `--daemon` 模式下生效。

### 亲密度是怎么算的（很重要）

- 直播间的「点赞」每日任务：**点满 30 次 = 亲密度 +1**；
- 每天上限 **10 点**，也就是理论上要点 300 次才能拿满；
- 脚本一次请求会带 `click_time` 次点击（默认随机 3~8），所以：
  - `--times 4` ≈ 12~32 次点赞（约 0~1 点亲密度）
  - `--times 10` ≈ 30~80 次点赞（约 1~2 点亲密度）
- 亲密度有刷新延迟，点完要**刷新页面/重进直播间**才看得到。

> 想每天多拿几点，就调大 `like.times`（或 `click_time`），但**别一次拉满 300**：
> 频率太高容易触发风控（-412）。建议从 2~3 点/天开始，稳了再加。

---

## 六、常见问题

| 现象 | 原因 / 解决 |
| --- | --- |
| `Cookie 无效或已过期（-101）` | 重新登录 B 站，按第 1 步重新复制 Cookie（退出登录、改密码都会让旧 Cookie 失效） |
| `code=-412` | 触发风控。程序会**立即停止**并自动暂停 24 小时（记录在 `data\risk_state.json`），期间运行也只会跳过、不会真的点赞。建议停 1~2 天；界面点「解除风控冷却」可提前恢复 |
| `code=-400 请求错误` | Cookie 不完整。请**整行**复制（要带上 `buvid3`、`buvid4`、`DedeUserID` 等），或先在浏览器里手动点一次赞 |
| `code=-352` | 需要人工验证：用浏览器打开该直播间，手动点一次赞，过一会儿再跑 |
| 一直提示"未开播，跳过" | 主播没播。把定时时间改到他开播的时段，或用 `--wait-offline` |
| 计划任务没执行 | `Get-ScheduledTaskInfo -TaskName BiliLiveDailyLike` 看上次结果；默认"仅在用户登录时运行"，笔记本合盖休眠也会错过 |
| 想彻底删掉 | `.\install_task.ps1 -Remove`，再删掉整个文件夹即可 |

---

## 七、它是怎么实现的（给好奇的人）

1. 用 Cookie 调 `api.bilibili.com/x/web-interface/nav` 验证登录，同时拿到 WBI 签名用的 `img_key`/`sub_key`；
2. 查 `room/v1/Room/room_init` 拿到真实房间号、主播 UID、开播状态；
3. 对参数做 WBI 签名（排序 → urlencode → 去掉 `!'()*` → 拼 `mixin_key` 取 MD5 得到 `w_rid`），
   然后 `POST api.live.bilibili.com/xlive/app-ucenter/v1/like_info_v3/like/likeReportV3`；
4. `code=0` 即点赞成功。

WBI 签名和接口参数与目前可用的开源实现（fansMedalHelper）保持一致，B 站若改版可能需要跟着更新。

---

## 八、想发到 GitHub / 分享给别人

这个项目**本身不含任何 Cookie**：Cookie 只存在 `%USERPROFILE%\.bili-live-like\cookie.txt`（用户目录），
`config.json` 里的 `cookie` 字段是空的，日志也已被 `.gitignore` 排除。

可以直接推：

```bat
git init
git add .
git commit -m "feat: bilibili live room daily auto like"
git remote add origin https://github.com/<你的用户名>/<仓库名>.git
git push -u origin main
```

> 上传前最好再确认一下：`config.json`、`bili_like.log`、`__pycache__` 不应该出现在提交里。
> 别人拿到后双击 `setup_cookie.bat` 填自己的 Cookie 即可。
> 建议顺便加一个 `LICENSE`（比如 MIT），方便别人使用。

### 打包成 exe

图形界面用 PyInstaller 打包（`release/BiliLiveLike-win64.zip` 就是打包产物，解压后双击里面的 `BiliLiveLike.exe`）：

```bat
python -m pip install pyinstaller
python -m PyInstaller --noconfirm --onedir --windowed --name BiliLiveLike ^
    --icon app.ico --add-data "app.ico;." bili_live_like_gui.py
```

> 注意用 `--onedir`（一个文件夹），不要用 `--onefile`：onefile 每次启动都要解压到 `%TEMP%`，
> 容易被安全软件拦截，报 `Could not create temporary directory`。
> 打包结果在 `dist/BiliLiveLike/`，整个文件夹压成 zip 发给别人即可。

`dist/`、`build/`、`release/` 都在 `.gitignore` 里，不会进仓库；exe 建议传到 GitHub 的 **Releases**。

---

## 九、图形界面说明

| 控件 | 作用 |
| --- | --- |
| 从剪贴板粘贴 / 验证登录 | 粘贴 Cookie 后先验证，左边显示「已登录：昵称」 |
| 显示 Cookie | 默认打码，勾选后才显示明文（方便截图分享） |
| 房间号 | 多个用逗号分隔，支持直接粘直播间网址 |
| 每天执行时间 | 24 小时制，如 `20:30` |
| 每天点赞次数 | 1~300；按 **30 次 = 1 点亲密度** 自动换算请求次数 |
| 未开播时跳过 / 等待 | 没开播是直接跳过，还是等它开播（可设最多等多少分钟） |
| 保存配置 | 写入 exe 旁边的 `data\config.json` |
| 立即点赞测试 | 按当前设置跑一次；勾「演练模式」则只走流程不真点赞 |
| 注册 / 删除每日任务 | 调用 Windows 计划任务，每天定时以 `--silent` 运行 exe |
| 打开日志 | 打开 `data\bili_like.log` |

---

## 十、注意事项

- 本工具只是把你**手动点赞**这件事自动化，请遵守 B 站用户协议，风险自负；不要拿小号批量刷。
- Cookie 存在用户目录，**不要把它发给别人**；如果误把 `cookie.txt` 拷进了项目文件夹，记得删掉。
- 如果你在多个设备/浏览器登录，Cookie 可能互相顶掉，表现为突然 -101，重新复制即可。
- 点赞数、亲密度最终以 B 站服务器为准，本工具只负责"把请求发出去"。
