# 注册 / 删除 Windows 计划任务：每天定时运行 B 站直播间自动点赞
#
# 用法（在 PowerShell 里执行）：
#   .\install_task.ps1                 # 每天 09:30 运行
#   .\install_task.ps1 -Time 21:15     # 自定义时间
#   .\install_task.ps1 -Remove         # 删除任务
#
# 提示：如果提示"无法加载文件，因为在此系统上禁止运行脚本"，先用这条命令放开当前窗口：
#   Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass

[CmdletBinding()]
param(
    [string]$Time = "09:30",
    [string]$TaskName = "BiliLiveDailyLike",
    [switch]$Remove
)

$ErrorActionPreference = "Stop"

if ($Remove) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "已删除计划任务：$TaskName" -ForegroundColor Green
    } else {
        Write-Host "没有找到计划任务：$TaskName" -ForegroundColor Yellow
    }
    return
}

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $here "bili_live_like.py"
if (-not (Test-Path $script)) {
    throw "找不到脚本：$script"
}

if (-not (Test-Path (Join-Path $here "config.json"))) {
    Write-Host "警告：还没有 config.json，请先复制 config.example.json 并填好 Cookie。" -ForegroundColor Yellow
}

$pythonw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $pythonw) {
    $python = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
    if (-not $python) {
        throw "找不到 Python，请先安装 Python 3.8+ 并勾选 Add python.exe to PATH"
    }
    $pythonw = $python
    Write-Host "没找到 pythonw.exe，改用 python.exe（到点可能会闪一下黑窗口）。" -ForegroundColor Yellow
}

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$script`" --once" -WorkingDirectory $here
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 8)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "B站直播间每日自动点赞（bili_live_like.py）" -Force | Out-Null

Write-Host "已创建计划任务：$TaskName" -ForegroundColor Green
Write-Host ("  每天 {0} 运行：{1} `"{2}`" --once" -f $Time, $pythonw, $script)
Write-Host  "  立即手动跑一次：Start-ScheduledTask -TaskName $TaskName"
Write-Host  "  查看运行结果：Get-ScheduledTaskInfo -TaskName $TaskName"
Write-Host  "  删除任务：.\install_task.ps1 -Remove"
