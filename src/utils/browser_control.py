"""浏览器进程检测与最小化启动。

opencli 的扩展必须依附于一个正在运行的 Chrome/Chromium 系浏览器进程；
本机实际使用的是 Edge。doctor 报 "extension is not connected" 时，
先确认浏览器在跑，没有就最小化拉起一个，再重试自检。

只依赖标准库，Windows 为主，POSIX 给出等价兜底。
"""

import os
import shutil
import subprocess

# 检测覆盖 Edge / Chrome / Chromium（opencli 扩展支持这几类内核）
_BROWSER_PROCESS_NAMES = ("msedge.exe", "chrome.exe", "chromium.exe")
_BROWSER_COMMAND_NAMES = ("msedge", "chrome", "chromium")

# Windows: 让 start 通过 App Paths 解析 msedge，避免硬编码安装路径
_EDGE_LAUNCH_TOKEN = "msedge"

# Windows 分离启动 flag：不挂到当前终端，CLI 退出后浏览器仍存活
_DETACHED_PROCESS = 0x00000008
_CREATE_NEW_PROCESS_GROUP = 0x00000200


def _is_windows() -> bool:
    return os.name == "nt"


def is_browser_running(timeout: float = 5.0) -> bool:
    """是否已有受支持的浏览器进程在运行。

    检测本身失败（命令缺失/超时）按"未运行"处理，让上层尝试拉起，
    拉起动作是幂等的，重复拉起一个已运行的 Edge 不会有副作用。
    """
    if _is_windows():
        return _is_running_windows(timeout)
    return _is_running_posix(timeout)


def _is_running_windows(timeout: float) -> bool:
    try:
        r = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    out = (r.stdout or "").lower()
    return any(name in out for name in _BROWSER_PROCESS_NAMES)


def _is_running_posix(timeout: float) -> bool:
    try:
        r = subprocess.run(
            ["ps", "-eo", "comm"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    out = (r.stdout or "").lower()
    return any(name in out for name in _BROWSER_COMMAND_NAMES)


def launch_edge_minimized() -> bool:
    """最小化启动 Edge。

    返回是否成功发出启动命令；这不代表扩展已经连接上——
    扩展握手由后续的 opencli doctor 重试来确认。
    """
    if _is_windows():
        return _launch_windows()
    return _launch_posix()


def _launch_windows() -> bool:
    # cmd 的 start：第一个空串是窗口标题，/min 最小化，msedge 交给 App Paths 解析
    cmd = ["cmd", "/c", "start", "", "/min", _EDGE_LAUNCH_TOKEN]
    try:
        subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _launch_posix() -> bool:
    exe = None
    for name in (
        "microsoft-edge",
        "microsoft-edge-stable",
        "google-chrome",
        "chromium",
    ):
        exe = shutil.which(name)
        if exe:
            break
    if not exe:
        return False
    try:
        subprocess.Popen(
            [exe],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False
