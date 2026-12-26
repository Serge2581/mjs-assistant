"""名将杀助手 · 启动器

启动本地服务，用 Edge 的应用模式开一个无地址栏的独立窗口。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser

STUDIO = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(STUDIO)
sys.path.insert(0, STUDIO)
sys.path.insert(0, ROOT)

from server import serve, boot_log  # noqa: E402

WINDOW_TITLE = "名将杀助手"

EDGE_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def _user32():
    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDpiAwarenessContext(-4)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass
    return user32


def find_windows(title: str = WINDOW_TITLE):
    """按标题找可见窗口，返回 hwnd 列表（同一浏览器可能残留多个）。"""
    user32 = _user32()
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if title in buf.value and user32.IsWindowVisible(hwnd):
                # 必须精确同名，且排除资源管理器窗口（文件夹「名将杀助手」的标题也叫这个名字，
                # 否则启动器会把文件夹窗口当助手窗口置前，真正的助手界面永远不弹出来）
                cls = ctypes.create_unicode_buffer(128)
                user32.GetClassNameW(hwnd, cls, 128)
                if cls.value in ("CabinetWClass", "ExploreWClass"):
                    return True
                found.append(hwnd)
        return True

    user32.EnumWindows(cb, 0)
    return found


def _place_window(hwnd) -> None:
    user32 = _user32()
    sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    w = min(1700, int(sw * 0.62))
    h = min(1030, int(sh * 0.80))
    x = max(0, (sw - w) // 2)
    y = max(0, (sh - h) // 2 - 24)
    user32.MoveWindow(hwnd, x, y, w, h, True)
    try:
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass
    _dark_title_bar(hwnd)


def fit_window(title: str = WINDOW_TITLE, timeout: float = 12.0):
    """等窗口出现并摆正；返回 hwnd，失败返回 None。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        found = find_windows(title)
        if found:
            _place_window(found[0])
            return found[0]
        time.sleep(0.4)
    return None


# ---------------------------------------------------------------- 单实例
def _instance_alive(port: int, timeout: float = 1.5) -> bool:
    """8765 上还有活的助手服务？"""
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/bootstrap", timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def _shutdown_instance(port: int) -> None:
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/shutdown",
            data=b"{}",
            headers={"Content-Type": "application/json"},
        )
        opener.open(req, timeout=3).read()
    except Exception:
        pass


def _kill_stale_edge(profile: str) -> None:
    """上一次没退干净的助手窗口会霸占 profile，再启动就会多开一个窗口，先清掉。

    纯 Win32 实现：不再起 PowerShell 子进程（受限环境会拦截 powershell，
    清理静默失败 → 旧 Edge 残留 → 新的 --app= 在旧进程里再开一个窗口）。
    """
    try:
        user32 = _user32()
        kernel32 = ctypes.windll.kernel32
        for hwnd in find_windows():
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if not pid.value:
                continue
            proc = kernel32.OpenProcess(0x0001, False, pid.value)  # PROCESS_TERMINATE
            if proc:
                kernel32.TerminateProcess(proc, 0)
                kernel32.CloseHandle(proc)
    except Exception:
        pass


def _watch_window(hwnd) -> None:
    """用户关掉窗口就整个退出，否则残留的 python 会占着 8765，下次启动就多开一个窗口。

    2026-12-24：窗口消失后先宽限 4 秒、每 0.5 秒复检一次；系统内存抖动导致窗口
    一闪就恢复时不误判成「用户关窗」。确认持续消失才写「窗口消失，服务退出」并退出。
    """
    grace_sec = 4.0
    missing_since = None
    while True:
        time.sleep(0.5)
        try:
            # 只盯「是否还有助手窗口」，不盯某个固定 hwnd：Edge 启动时可能重建窗口，
            # 盯着旧 hwnd 会把刚起来的服务误杀（窗口消失→整个退出）。
            alive = bool(find_windows())
        except Exception:
            alive = True
        if alive:
            missing_since = None
            continue
        now = time.time()
        if missing_since is None:
            missing_since = now
        elif now - missing_since >= grace_sec:
            break
    shutdown_all("窗口消失，服务退出")


def _dark_title_bar(hwnd):
    """让系统标题栏跟随深色界面。"""
    try:
        dwm = ctypes.windll.dwmapi
        value = ctypes.c_int(1)
        for attr in (20, 19):
            if dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                break
    except Exception:
        pass


CACHE_DIRS = (
    "BrowserMetrics",
    "GrShaderCache",
    "ShaderCache",
    "component_crx_cache",
    "Edge Entity Extraction",
    "Default/Cache",
    "Default/Code Cache",
    "Default/GPUCache",
)


def _trim_profile(profile: str):
    """清掉 Edge 的缓存目录，配置目录体积能小一个数量级。"""
    for rel in CACHE_DIRS:
        path = os.path.join(profile, rel.replace("/", os.sep))
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)


def _profile_dir() -> str:
    """Edge 的配置目录放到 %LOCALAPPDATA%，不往程序目录里堆缓存。"""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    path = os.path.join(base, "MingJiangShaHelper", "window")
    os.makedirs(path, exist_ok=True)
    return path


def open_window(url: str):
    profile = _profile_dir()
    _trim_profile(profile)
    # profile 被上一轮的 Edge 占着时，--app 只会在旧浏览器里再开一个窗口，
    # 于是桌面上就出现两个「名将杀助手」，先把残留的助手窗口进程清掉。
    _kill_stale_edge(profile)
    for edge in EDGE_PATHS:
        if not os.path.exists(edge):
            continue
        args = [
            edge,
            f"--app={url}",
            "--window-size=1720,1020",
            "--window-position=60,30",
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-session-crashed-bubble",
            "--hide-crash-restore-bubble",
            "--disable-features=Translate,msEdgeSplitScreen",
            "--disable-sync",
        ]
        try:
            subprocess.Popen(args, close_fds=True)
            return True
        except Exception:
            continue
    webbrowser.open(url)
    return False


def launch_ui(url: str):
    """优先用 Qt 无边框窗口；没有 WebEngine 就退回 Edge 应用窗口。"""
    screen_w = 3440
    screen_h = 1440
    try:
        user32 = ctypes.windll.user32
        screen_w, screen_h = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    except Exception:
        pass
    width = min(1700, int(screen_w * 0.62))
    height = min(1030, int(screen_h * 0.80))

    try:
        import window_qt  # noqa: WPS433

        window_qt.run(url, width, height,
                      on_close=lambda: shutdown_all("窗口消失，服务退出"))
        return True
    except Exception:
        pass

    open_window(url)
    try:
        return fit_window()
    except Exception:
        return None


def shutdown_all(reason: str = ""):
    import server

    app = getattr(server, "APP", None)
    if app is not None:
        try:
            app.backend.shutdown(reason)
        except Exception:
            pass
    os._exit(0)


def main():
    port = 8765
    for arg in sys.argv[1:]:
        if arg.startswith("--port="):
            port = int(arg.split("=", 1)[1])

    boot_log("main.py 启动 argv=%r cwd=%r" % (sys.argv[1:], os.getcwd()))

    # 单实例：已经有一个助手在跑就直接把它的窗口叫到前面，不再开第二个
    if "--no-window" not in sys.argv and _instance_alive(port):
        hwnd = find_windows()
        if hwnd:
            boot_log("已有实例在跑，窗口已存在 → 把窗口叫到前面，本进程退出（rc=0）")
            _place_window(hwnd[-1])
            return 0
        # 服务还活着但窗口没了（上次关窗没退干净），先让它退出再重开
        boot_log("已有实例在跑但没有窗口 → 让它退出后接管")
        _shutdown_instance(port)
        time.sleep(1.5)

    # App() 里要读 interface.json / profile / 加载 Maa 后端，偶尔会因为设备或
    # 文件被占用卡住或抛异常；以前一失败就静默退出，外面（看门狗）只能看到
    # 「40 次探测都没起来」。现在重试三次并把原因写进 studio_boot.log。
    httpd = None
    for attempt in range(3):
        try:
            httpd = serve(port)
            break
        except SystemExit as exc:
            boot_log("第 %d 次启动失败（端口）：%s" % (attempt + 1, exc))
        except BaseException as exc:        # noqa: BLE001
            import traceback
            boot_log("第 %d 次启动失败：%s\n%s" % (attempt + 1, exc, traceback.format_exc()))
        time.sleep(4 * (attempt + 1))
    if httpd is None:
        boot_log("连续 3 次都没起来，退出")
        return 1

    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    if "--no-window" not in sys.argv:
        hwnd = launch_ui(url)
        if hwnd is not True and hwnd:
            threading.Thread(target=_watch_window, args=(hwnd,), daemon=True).start()
        else:
            boot_log("没拿到窗口句柄（hwnd=%r），服务继续跑，不做关窗退出" % (hwnd,))

    try:
        while True:
            time.sleep(0.6)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            httpd.server_close()
        except Exception:
            pass


def _capture_std() -> None:
    """pythonw 没有控制台：sys.stdout/stderr 可能是 None，任何 print 都会把线程打断，
    而且出错连一行痕迹都不留。统一接到 studio_boot.log，后台自愈时才查得动。"""
    import traceback

    try:
        if not sys.stdout or not getattr(sys.stdout, "write", None) or \
                not sys.stderr or not getattr(sys.stderr, "write", None):
            fp = open(os.path.join(ROOT, "tools", "tmp", "studio_boot.log"), "a",
                      encoding="utf-8", buffering=1)
            if not sys.stdout or not getattr(sys.stdout, "write", None):
                sys.stdout = fp
            if not sys.stderr or not getattr(sys.stderr, "write", None):
                sys.stderr = fp
    except Exception:
        pass

    def _hook(exc_type, exc, tb):
        try:
            boot_log("未捕获异常：\n" + "".join(traceback.format_exception(exc_type, exc, tb)))
        except Exception:
            pass

    sys.excepthook = _hook
    try:
        threading.excepthook = lambda a: _hook(a.exc_type, a.exc_value, a.exc_traceback)
    except Exception:
        pass


def _report_crash(exc: BaseException) -> None:
    """pythonw 没有控制台，启动失败要留痕并弹窗，不然只能看到窗口一闪。"""
    import traceback

    boot_log("启动失败：\n" + "".join(
        traceback.format_exception(type(exc), exc, exc.__traceback__)))
    try:
        logs = os.path.join(STUDIO, "logs")
        os.makedirs(logs, exist_ok=True)
        with open(os.path.join(logs, "error.log"), "a", encoding="utf-8") as fp:
            fp.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}]\n")
            traceback.print_exception(type(exc), exc, exc.__traceback__, file=fp)
    except Exception:
        pass
    if "--silent" in sys.argv:
        return          # 看门狗拉起来的：弹窗没人点，会把进程卡住
    try:
        ctypes.windll.user32.MessageBoxW(
            None,
            f"启动失败：{exc}\n\n详细信息：studio\\logs\\error.log",
            WINDOW_TITLE,
            0x10,
        )
    except Exception:
        pass


if __name__ == "__main__":
    _capture_std()
    try:
        sys.exit(main() or 0)
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001
        _report_crash(exc)
        raise
