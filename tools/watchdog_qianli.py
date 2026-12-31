# -*- coding: utf-8 -*-
"""看门狗：盯着 studio + 设备 + 任务，掉了就拉起来。

用户口径（2026-12 起）：
  · 「打开看门狗」= 这个脚本在跑；「关掉看门狗」= 写 tools/tmp/watchdog.stop 再杀进程。
  · 只做副作用，不改任务开关、不碰游戏里的东西。

判定「任务真的停了」必须同时满足（踩过的坑都写在这儿）：
  1. state 是 ready / idle（运行中偶尔也会闪一下 ready，单看它会把指令打乱）；
  2. 最后一条日志的时间戳 **连续 2 分钟没动**（真正在跑的任务每一两秒就出一条）；
  3. 距上次自己的重启尝试 ≥ 90 秒。
  旧版只看 `state not in ("running",)` 就重启，实际每 30 秒打一次 /api/start，
  全是「已有任务在运行」的假重启 —— 2026-12-11 夜间就是这么空转一整晚的。

用法：
    ./python/pythonw.exe tools/watchdog_qianli.py            # 常驻
    ./python/pythonw.exe tools/watchdog_qianli.py --dry       # 只看不动
任务名默认读 tools/tmp/watchdog.task（一行字），没有就用「无尽千里单骑」。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(ROOT, "python", "pythonw.exe")
# 看门狗自己跑在 pythonw 里；以前用 pythonw 拉 studio 会立刻 rc=5 退出且没有任何日志，
# 改成 python.exe + CREATE_NO_WINDOW（和实测能正常起 agent 的方式一致）
PY_CONSOLE = os.path.join(ROOT, "python", "python.exe")
API = "http://127.0.0.1:8765"
TMP = os.path.join(ROOT, "tools", "tmp")
STOP_FILE = os.path.join(TMP, "watchdog.stop")
TASK_FILE = os.path.join(TMP, "watchdog.task")
LOG_FILE = os.path.join(TMP, "watchdog.log")
PROFILE = os.path.join(ROOT, "studio", "profile.json")
NIGHT_STATUS = os.path.join(TMP, "night_run.status.json")
FROZEN_FILE = os.path.join(TMP, "client_frozen.txt")

# ---- 客户端卡死自愈（v3.0.12） ----
# 2026-12-13 13:00 实机：游戏对触摸完全没反应（点地图节点、点背包都不动，但 keyevent 有效），
# 画面一冻 20 分钟。agent 侧 map_stall 只能清拉黑，重启客户端必须由这里做（它还要重启任务）。
GAME_PKG = "com.ztgame.mjs"
GAME_ACT = "com.ztgame.mjs/com.giant.ztgame.GameActivity"
LOGIN_TAP = (941, 771)                  # 登录页「点击登录」（设备 1920x1080 坐标）
POPUP_X = [(1479, 296), (1506, 296), (1514, 277)]   # 主城活动弹窗的 X（实机位置）
FROZEN_FRESH = 1800                     # 标记多久内算「还是这次卡死」
CLIENT_COOLDOWN = 1800                  # 两次重启客户端至少隔 30 分钟

DEFAULT_TASK = "无尽千里单骑"
STILL_SEC = 120          # 日志静默多久算「停了」
COOLDOWN = 90            # 两次重启之间至少隔多久
CHECK = 20
NIGHT_FRESH = 900        # night_run 状态文件多少秒内算「它还活着」

# ---- 用户手动停止 ≠ 进程挂了（v3.0.16）----
# 12-15 20:37 用户手动点停止想自己玩，看门狗 2 分钟后就 /api/start 把千里拉起来抢操作。
# 现在：studio 在手动停止时写 manual_stop.json；老版 studio 至少会在日志里留一行
# 「任务已停止（手动）」。只要最后一次状态变化是手动停止，看门狗就不自动重起（最多 6 小时），
# 用户重新点「开始」（run_task 会删掉戳文件）或等 01:00 night_run 接管后恢复正常看守。
MANUAL_STOP_FILE = os.path.join(TMP, "manual_stop.json")
MANUAL_GRACE = 6 * 3600

_op = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def log(msg: str) -> None:
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 300 * 1024:
            os.replace(LOG_FILE, LOG_FILE + ".1")
    except Exception:
        pass
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as fp:
            fp.write(line + "\n")
    except Exception:
        pass


def api(path: str, body=None, timeout: float = 15.0):
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(API + path, data=data, method="POST" if data is not None else "GET",
                                 headers={"Content-Type": "application/json"})
    with _op.open(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "replace")
    try:
        return json.loads(raw)
    except Exception:
        return {"raw": raw}


def bootstrap():
    try:
        return api("/api/bootstrap")
    except Exception:
        return None


def manual_stop_age(bs=None) -> float:
    """距上次「用户手动停止」过了多少秒；没有/已重新开始过则返回 -1。"""
    # 1) 新版 studio 写的戳文件
    try:
        with open(MANUAL_STOP_FILE, encoding="utf-8") as fp:
            st = json.load(fp)
        age = time.time() - float(st.get("ts") or 0)
        if 0 <= age < 24 * 3600:
            return age
    except Exception:
        pass
    # 2) 兜底：看 bootstrap 的日志窗口里，最后一次状态变化是不是手动停止
    try:
        logs = (bs or {}).get("logs") or []
        last_start = last_manual = -1
        manual_ts = ""
        for i, x in enumerate(logs):
            t = x.get("text") or ""
            if "任务已停止（手动）" in t:
                last_manual, manual_ts = i, x.get("ts") or ""
            elif ("启动任务" in t) or ("任务开始" in t) or ("重新启动任务" in t):
                last_start = i
        if last_manual > last_start and manual_ts:
            h, m, s = [int(v) for v in manual_ts.split(":")[:3]]
            lt = time.localtime()
            d = ((lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec) - (h * 3600 + m * 60 + s)) % 86400
            if 0 <= d < 24 * 3600:
                return float(d)
    except Exception:
        pass
    return -1.0


def task_name() -> str:
    try:
        with open(TASK_FILE, encoding="utf-8") as fp:
            name = fp.read().strip()
        return name or DEFAULT_TASK
    except Exception:
        return DEFAULT_TASK


def profile_values(task: str):
    try:
        with open(PROFILE, encoding="utf-8") as fp:
            prof = json.load(fp)
        return (prof.get("values") or {}).get(task) or {}
    except Exception:
        return {}


def device_serial():
    try:
        with open(PROFILE, encoding="utf-8") as fp:
            prof = json.load(fp)
        return (prof.get("device") or {}).get("serial", "127.0.0.1:16384")
    except Exception:
        return "127.0.0.1:16384"


def adb_dial() -> None:
    """外部 adb 常被回收 → 先自己连一次守护进程，Maa 才不会空转。"""
    try:
        with open(PROFILE, encoding="utf-8") as fp:
            prof = json.load(fp)
        adb = (prof.get("device") or {}).get("adb_path") or ""
        ser = (prof.get("device") or {}).get("serial", "127.0.0.1:16384")
        if adb and os.path.exists(adb):
            subprocess.run([adb, "connect", ser], capture_output=True, timeout=20, creationflags=_NO_WIN)
    except Exception:
        pass


def night_owns_task() -> bool:
    """night_run 正在编排时就别抢任务。

    2026-12-12 夜间：01:00 night_run 要停掉千里换「每日日常」，看门狗 120 秒后
    又把千里抢回来 → 日常起不来，日志里一排 {'ok': False}。所以只要 night_run
    的 status 还在刷新（15 分钟内有心跳）就完全让位，它自己 monitor 会管重启。
    night_run 崩了以后心跳停住，看门狗 15 分钟后自动接管。

    2026-12-14 修：phase="wait"（只是等到 01:00，什么都不做）以前也算「在编排」，
    看门狗整晚躺平 → 20:43 studio 掉了没人管、千里空置 40 分钟。现在 wait 一律
    照常看守，只在 00:50~01:10 这段真正交接的窗口让位（防 01:00 停千里时被抢回来）。
    """
    try:
        if time.time() - os.path.getmtime(NIGHT_STATUS) > NIGHT_FRESH:
            return False
        with open(NIGHT_STATUS, encoding="utf-8") as fp:
            st = json.load(fp)
        phase = st.get("phase") or ""
        if phase in ("init", "daily", "recover", "qianli"):
            return True
        if phase == "wait":
            lt = time.localtime()
            handover = (lt.tm_hour == 0 and lt.tm_min >= 50) or (
                lt.tm_hour == 1 and lt.tm_min <= 10)
            return handover
        return False
    except Exception:
        return False


def _adb_bin():
    try:
        with open(PROFILE, encoding="utf-8") as fp:
            prof = json.load(fp)
        adb = (prof.get("device") or {}).get("adb_path") or ""
        if adb and os.path.exists(adb):
            return adb
    except Exception:
        pass
    cand = os.path.join("D:", os.sep, "Program Files", "Netease", "MuMu", "nx_main", "adb.exe")
    return cand if os.path.exists(cand) else None


def _adb_run(cmd: str, timeout: float = 45.0) -> bool:
    adb = _adb_bin()
    if not adb:
        log("找不到 adb.exe，跳过设备命令")
        return False
    try:
        subprocess.run([adb, "-s", device_serial(), "shell", cmd],
                       capture_output=True, timeout=timeout, creationflags=_NO_WIN)
        return True
    except Exception as exc:
        log("adb 命令失败（%s）：%s" % (cmd[:40], exc))
        return False


def _adb_tap(x: int, y: int) -> None:
    _adb_run("input tap %d %d" % (x, y))


def frozen_marker() -> float:
    """客户端卡死标记的年龄（秒），没有就返回 -1。"""
    try:
        return time.time() - os.path.getmtime(FROZEN_FILE)
    except Exception:
        return -1.0


def clear_frozen() -> None:
    try:
        os.remove(FROZEN_FILE)
    except Exception:
        pass


# ---- 客户端闪退 / 被关掉的自愈（v3.0.11） ----
# 2026-12-20 实机：10:58 游戏在战斗里闪退（libAkSoundEngine 音频初始化崩，模拟器音频输出坏掉），
# 之后模拟器停在桌面。看门狗只盯 studio/任务日志，没看「游戏进程还在不在」，
# 于是每 7 分钟把任务重起一遍、每次都卡在「临时战斗」，空转了 2 小时。
# 现在：每轮都确认游戏进程；没了就拉起来 → 点登录 → 重启任务；
# 拉起后立刻又崩（模拟器音频/渲染坏了）就重启模拟器实例，端口变了同步写回 profile。
GAME_LAUNCH_COOLDOWN = 45               # 两次尝试拉起游戏至少隔多久
EMU_RESTART_COOLDOWN = 600              # 两次重启模拟器至少隔 10 分钟
EMU_LAUNCH_COOLDOWN = 120               # 两次「模拟器没在跑 → launch」至少隔 2 分钟
DEV_RESTART_AFTER = 15                  # 设备连续 ~5 分钟连不上（实例在跑）→ 重启模拟器
_last_emu_restart = 0.0
_last_emu_launch = 0.0
_last_emu_note = 0.0

# 2026-12-21 凌晨事故：20:13 客户端闪退触发「重启模拟器」，shutdown 后没等实例停稳就 launch，
# launch 失败；之后主循环卡在「设备未连接 → adb 拨号」分支里空转 10 小时，从没看过
# MuMu 实例是否还在跑（用户早上自己开模拟器才恢复）。现在设备连不上时每 ~1 分钟查一次
# emu_info：实例不在 → launch（带冷却）；实例在但一直连不上 → 冷却后重启实例；
# 重启/拉起都等实例真的停稳/开机完成（sys.boot_completed=1）再算成功。


def _adb_out(cmd: str, timeout: float = 12.0):
    """跑一条 adb shell，返回 (ok, stdout+stderr)。超时/失败不抛异常。"""
    adb = _adb_bin()
    if not adb:
        return False, "no adb"
    try:
        p = subprocess.run([adb, "-s", device_serial(), "shell", cmd],
                           capture_output=True, timeout=timeout, creationflags=_NO_WIN)
        out = (p.stdout or b"").decode("utf-8", "replace") + (p.stderr or b"").decode("utf-8", "replace")
        return p.returncode == 0, out
    except Exception as exc:
        return False, str(exc)


def game_state():
    """返回 'alive'（游戏进程在）/ 'dead'（不在=闪退或被关）/ 'unknown'（adb 没响应）。"""
    ok, out = _adb_out("ps -A", timeout=10)
    if not ok:
        return "unknown"
    return "alive" if GAME_PKG in out else "dead"


def _mumu_manager():
    adb = _adb_bin()
    if not adb:
        return None
    cand = os.path.join(os.path.dirname(adb), "MuMuManager.exe")
    return cand if os.path.exists(cand) else None


def emu_info() -> dict:
    """MuMuManager info -v 0；实例没起来/报错时返回 {}。"""
    mm = _mumu_manager()
    if not mm:
        return {}
    try:
        p = subprocess.run([mm, "info", "-v", "0"], capture_output=True, timeout=20, creationflags=_NO_WIN)
        return json.loads((p.stdout or b"").decode("utf-8", "replace"))
    except Exception:
        return {}


def current_adb_port() -> int:
    """从 MuMuManager 读当前实例的 adb 端口（重启后可能从 16384 变 16385）。"""
    try:
        return int(emu_info().get("adb_port") or 0)
    except Exception:
        return 0


def sync_device_port() -> None:
    """模拟器重启后端口可能变：把 profile.serial 改成实际端口并 adb connect。"""
    port = current_adb_port()
    if not port:
        return
    ser = "127.0.0.1:%d" % port
    if ser != device_serial():
        log("模拟器 adb 端口变了：%s → %s（同步写回 profile）" % (device_serial(), ser))
        try:
            with open(PROFILE, encoding="utf-8") as fp:
                prof = json.load(fp)
            prof.setdefault("device", {})["serial"] = ser
            with open(PROFILE, "w", encoding="utf-8") as fp:
                json.dump(prof, fp, ensure_ascii=False, indent=2)
        except Exception as exc:
            log("写 profile serial 失败：%s" % exc)
    adb = _adb_bin()
    if adb:
        try:
            subprocess.run([adb, "connect", ser], capture_output=True, timeout=12, creationflags=_NO_WIN)
        except Exception:
            pass


def launch_game() -> bool:
    """游戏进程不在 → am start 拉起 + 等进程出现 + 点「点击登录」。

    am start 用 GameActivity（不是 PrivacyActivity）：用户协议已同意过，直接进登录页。
    """
    log("游戏进程不在（闪退/被关）→ 拉起 %s" % GAME_PKG)
    sync_device_port()
    _adb_run("am start -n %s" % GAME_ACT, timeout=15)
    time.sleep(15)
    st = game_state()
    if st != "alive":
        time.sleep(10)
        st = game_state()
    if st != "alive":
        log("  拉起后游戏进程仍不在（启动即崩，模拟器音频/渲染可能坏了）")
        return False
    log("  点「点击登录」 @%s" % (LOGIN_TAP,))
    _adb_tap(*LOGIN_TAP)
    time.sleep(12)
    log("  游戏已拉起，交给流水线接回")
    return True


def wait_emulator_boot(max_wait: float = 180.0) -> bool:
    """等实例开机完成（sys.boot_completed=1）且 adb 可连，再同步端口并让 studio 重连。"""
    adb = _adb_bin()
    if not adb:
        return False
    deadline = time.time() + max_wait
    while time.time() < deadline:
        time.sleep(5)
        info = emu_info()
        port = int(info.get("adb_port") or 0)
        if not (info.get("is_android_started") and port):
            continue
        ser = "127.0.0.1:%d" % port
        try:
            subprocess.run([adb, "connect", ser], capture_output=True, timeout=10, creationflags=_NO_WIN)
            p = subprocess.run([adb, "-s", ser, "shell", "getprop", "sys.boot_completed"],
                               capture_output=True, timeout=10, creationflags=_NO_WIN)
            booted = p.returncode == 0 and b"1" in (p.stdout or b"")
        except Exception:
            booted = False
        if booted:
            sync_device_port()
            try:
                api("/api/connect", {})
            except Exception:
                pass
            log("  模拟器已就绪（adb 端口 %d）" % port)
            return True
    return False


def launch_emulator() -> bool:
    """模拟器实例根本没在跑（进程不存在/被关）→ MuMuManager launch 拉起并等开机。"""
    mm = _mumu_manager()
    if not mm:
        log("找不到 MuMuManager.exe，无法拉起模拟器")
        return False
    log("模拟器实例不在运行 → MuMuManager control -v 0 launch")
    try:
        subprocess.run([mm, "control", "-v", "0", "launch"], capture_output=True, timeout=60, creationflags=_NO_WIN)
    except Exception as exc:
        log("  launch 异常：%s" % exc)
    if wait_emulator_boot(180):
        return True
    info = emu_info()
    log("  首次拉起 180s 内没起来（state=%s err=%s）→ 再 launch 一次"
        % (info.get("player_state"), info.get("launch_err_msg") or "-"))
    try:
        subprocess.run([mm, "control", "-v", "0", "launch"], capture_output=True, timeout=60, creationflags=_NO_WIN)
    except Exception as exc:
        log("  launch 异常：%s" % exc)
    return wait_emulator_boot(150)


def restart_emulator() -> bool:
    """游戏启动即崩/模拟器卡死 → shutdown，等实例停稳再 launch，等开机后同步端口。"""
    mm = _mumu_manager()
    if not mm:
        log("找不到 MuMuManager.exe，无法重启模拟器")
        return False
    log("重启模拟器实例（MuMuManager control -v 0 shutdown → launch）")
    try:
        subprocess.run([mm, "control", "-v", "0", "shutdown"], capture_output=True, timeout=45, creationflags=_NO_WIN)
    except Exception as exc:
        log("  shutdown 异常：%s" % exc)
    # 等实例真的停掉再 launch（12-20 夜里没等停稳就 launch，失败后整晚没起来）
    stopped = False
    for _ in range(20):
        time.sleep(3)
        if not emu_info().get("is_process_started"):
            stopped = True
            break
    if not stopped:
        log("  shutdown 后 60s 实例仍在运行，仍尝试 launch")
    time.sleep(2)
    try:
        subprocess.run([mm, "control", "-v", "0", "launch"], capture_output=True, timeout=60, creationflags=_NO_WIN)
    except Exception as exc:
        log("  launch 异常：%s" % exc)
    if wait_emulator_boot(180):
        log("  模拟器重启完成")
        return True
    log("  重启后 180s 内没连上 adb → 再 launch 一次")
    try:
        subprocess.run([mm, "control", "-v", "0", "launch"], capture_output=True, timeout=60, creationflags=_NO_WIN)
    except Exception as exc:
        log("  launch 异常：%s" % exc)
    if wait_emulator_boot(150):
        log("  模拟器重启完成（第二次 launch）")
        return True
    info = emu_info()
    log("  模拟器仍起不来（state=%s err=%s）"
        % (info.get("player_state"), info.get("launch_err_msg") or "-"))
    return False


def ensure_emulator(bs, dev_miss: int) -> None:
    """设备连不上时确认 MuMu 实例状态：不在 → launch；在但一直连不上 → 重启。"""
    global _last_emu_restart, _last_emu_launch, _last_emu_note
    ms_age = manual_stop_age(bs)
    if 0 <= ms_age < MANUAL_GRACE:
        if time.time() - _last_emu_note > 600:
            log("  设备未连，但用户手动停过任务（%d 分钟前）→ 不擅自拉起模拟器" % int(ms_age // 60))
            _last_emu_note = time.time()
        return
    info = emu_info()
    if not info.get("is_process_started"):
        if time.time() - _last_emu_launch >= EMU_LAUNCH_COOLDOWN:
            _last_emu_launch = time.time()
            launch_emulator()
        return
    sync_device_port()
    if dev_miss >= DEV_RESTART_AFTER and time.time() - _last_emu_restart >= EMU_RESTART_COOLDOWN:
        _last_emu_restart = time.time()
        log("实例在跑但 %d 次都连不上设备（state=%s android=%s）→ 重启模拟器"
            % (dev_miss, info.get("player_state"), info.get("is_android_started")))
        restart_emulator()


def restart_client() -> bool:
    """地图空转 8 分钟以上 → 重启游戏客户端（保住本局靠「继续挑战」）。

    只做三件能验证的事：强杀 → 重新拉起 → 点登录 → 关主城活动弹窗。
    剩下的「进战役 → 千里单骑 → 继续挑战」由流水线自己做（它认主城卡片）。
    """
    log("客户端疑似卡死 → 重启游戏（%s）" % GAME_PKG)
    sync_device_port()
    _adb_run("am force-stop %s" % GAME_PKG)
    time.sleep(2)
    if not _adb_run("am start -n %s" % GAME_ACT):
        return False
    time.sleep(20)
    log("  点「点击登录」 @%s" % (LOGIN_TAP,))
    _adb_tap(*LOGIN_TAP)
    time.sleep(12)
    for pt in POPUP_X:
        _adb_tap(*pt)
        time.sleep(1.5)
    time.sleep(2)
    log("  客户端已拉起，交给流水线重新进千里")
    return True


def launch_studio() -> bool:
    log("studio 不在 → 重新拉起 studio/main.py")
    spawn_log = os.path.join(TMP, "studio_spawn.log")
    proc = None
    try:
        # --silent：失败时别弹 MessageBox（没人点会把进程挂住，看着就像"起不来"）。
        # 输出重定向到文件的理由：pythonw 没有控制台，崩了以前一个字都留不下。
        with open(spawn_log, "ab") as fp:
            fp.write(("\n==== %s 拉起 studio ====\n" % time.strftime("%Y-%m-%d %H:%M:%S")).encode())
            fp.flush()
            proc = subprocess.Popen(
                [PY_CONSOLE, "-u", os.path.join(ROOT, "studio", "main.py"), "--silent"],
                cwd=ROOT, close_fds=True,
                stdin=subprocess.DEVNULL, stdout=fp, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
    except Exception as exc:
        log("拉起 studio 失败：%s" % exc)
        return False
    for _ in range(40):
        time.sleep(3)
        if bootstrap():
            log("studio 已回来")
            return True
        if proc is not None and proc.poll() is not None:
            log("studio 进程已退出（rc=%r），看 tools/tmp/studio_boot.log" % (proc.returncode,))
            return False
    log("studio 40 次探测都没起来（进程存活=%s）" % (proc is not None and proc.poll() is None,))
    return False


def zombie_studio(bs) -> bool:
    """studio 还在响应但 Maa Tasker 已废：启动任务一两秒就「流程未走通」「没记录到节点名」。

    2026-12-21 凌晨：设备掉线又重连后 Tasker 仍绑在旧控制器上，任务连试 5 次全秒退，
    界面却显示设备已连接。15 分钟内出现 ≥4 次「没记录到节点名」就认定假活。
    """
    try:
        logs = bs.get("logs") or []
        lt = time.localtime()
        now = lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec
        hits = 0
        for x in logs[-60:]:
            if "没记录到节点名" not in (x.get("text") or ""):
                continue
            ts = x.get("ts") or ""
            try:
                h, m, s = [int(v) for v in ts.split(":")[:3]]
            except Exception:
                continue
            age = (now - (h * 3600 + m * 60 + s)) % 86400
            if age <= 900:
                hits += 1
        return hits >= 4
    except Exception:
        return False


def restart_studio() -> bool:
    """把假活的 studio 整个重启（/api/shutdown 会直接退出），再拉起新的。"""
    log("studio 假活（任务连试秒退、没记录到节点名）→ 重启 studio 进程")
    try:
        api("/api/shutdown", {}, timeout=15)
    except Exception:
        pass
    for _ in range(15):
        time.sleep(1)
        if not bootstrap():
            break
    time.sleep(1)
    ok = launch_studio()
    if ok:
        time.sleep(5)
        adb_dial()
        try:
            api("/api/connect", {})
        except Exception:
            pass
    return ok


def main() -> None:
    global _last_emu_restart
    dry = "--dry" in sys.argv
    log("=== 看门狗启动（%s，任务=%s）===" % ("dry" if dry else "live", task_name()))
    last_restart = 0.0
    last_client = 0.0
    last_game_try = 0.0
    game_dead_streak = 0
    dev_miss = 0
    still_since = None
    stop_logged = 0.0
    yield_logged = 0.0
    manual_logged = 0.0
    last_zombie = 0.0
    unreachable = 0
    while True:
        # ---- 1) 用户要求停用
        if os.path.exists(STOP_FILE):
            if time.time() - stop_logged > 300:
                log("看到 tools/tmp/watchdog.stop → 本次不介入（不会拉起任何任务）")
                stop_logged = time.time()
            time.sleep(60)
            continue

        # ---- 2) studio 活着吗
        bs = bootstrap()
        if not bs:
            unreachable += 1
            log("studio 不可达（第 %d 次）" % unreachable)
            if unreachable >= 3 and not dry:
                unreachable = 0
                if launch_studio():
                    time.sleep(8)
                    adb_dial()
                    try:
                        api("/api/connect", {})
                    except Exception:
                        pass
            time.sleep(CHECK)
            continue
        unreachable = 0

        # ---- 3) 设备连着吗
        dev = bs.get("device") or {}
        if not dev.get("ok"):
            dev_miss += 1
            log("设备未连接（第 %d 次）→ 先 adb 拨号再让 studio 连" % dev_miss)
            if not dry:
                adb_dial()
                try:
                    api("/api/connect", {})
                except Exception as exc:
                    log("connect 失败：%s" % exc)
                # 每 3 次（约 1 分钟）看一眼 MuMu 实例还在不在，不在就自己拉起/卡住就重启
                if dev_miss == 1 or dev_miss % 3 == 0:
                    ensure_emulator(bs, dev_miss)
            time.sleep(CHECK)
            continue
        dev_miss = 0

        # ---- 3.2) 游戏进程还在不在（v3.0.11：闪退/被关 → 自动拉起 + 点登录）
        gs = "alive" if dry else game_state()
        if gs == "dead":
            # 用户手动停过任务（自己在玩/关了游戏）→ 别擅自拉起游戏
            ms_age = manual_stop_age(bs)
            if 0 <= ms_age < MANUAL_GRACE:
                if time.time() - manual_logged > 300:
                    log("游戏不在，但用户手动停过任务（%d 分钟前）→ 不自动拉起游戏"
                        % int(ms_age // 60))
                    manual_logged = time.time()
                time.sleep(CHECK)
                continue
            if time.time() - last_game_try >= GAME_LAUNCH_COOLDOWN:
                last_game_try = time.time()
                if launch_game():
                    game_dead_streak = 0
                    last_restart = 0.0     # 允许尽快重起任务接回游戏
                else:
                    game_dead_streak += 1
                    if game_dead_streak >= 2 and time.time() - _last_emu_restart >= EMU_RESTART_COOLDOWN:
                        _last_emu_restart = time.time()
                        game_dead_streak = 0
                        if restart_emulator():
                            last_restart = 0.0
                        adb_dial()
                        try:
                            api("/api/connect", {})
                        except Exception:
                            pass
            time.sleep(CHECK)
            continue
        if gs == "alive":
            game_dead_streak = 0

        # ---- 3.5) 客户端卡死（agent 的 map_stall 留下的标记）
        age = frozen_marker()
        if age > FROZEN_FRESH:
            clear_frozen()          # 太旧的标记直接清掉，别半夜忽然被它触发
            age = -1.0
        if age >= 0 and time.time() - last_client >= CLIENT_COOLDOWN:
            if dry:
                log("[dry] 看到 client_frozen.txt（%ds 前）→ 本来要重启客户端" % int(age))
                last_client = time.time()
            else:
                log("看到 client_frozen.txt（%ds 前）→ 重启客户端" % int(age))
                if restart_client():
                    name = task_name()
                    vals = profile_values(name)
                    try:
                        api("/api/stop", {})
                    except Exception:
                        pass
                    time.sleep(3)
                    adb_dial()
                    try:
                        api("/api/connect", {})
                    except Exception:
                        pass
                    try:
                        r = api("/api/start", {"task": name, "values": vals, "persist": False},
                                timeout=60)
                        log("  重启任务「%s」→ %s" % (name, r))
                    except Exception as exc:
                        log("  重启任务异常：%s" % exc)
                    clear_frozen()
                    last_restart = time.time()
                else:
                    log("  重启客户端失败，30 分钟后再试")
                last_client = time.time()
            time.sleep(CHECK)
            continue

        # ---- 4) night_run 在编排就完全不碰任务（含 01:00 前后的日常切换）
        if night_owns_task():
            if time.time() - yield_logged > 600:
                log("night_run 正在编排 → 看门狗让位，不碰任务")
                yield_logged = time.time()
            still_since = None
            time.sleep(CHECK)
            continue

        # ---- 4.5) studio 假活（Tasker 失效：启动即秒退、没记录到节点名）
        if not dry and zombie_studio(bs):
            if time.time() - last_zombie >= 300:
                last_zombie = time.time()
                if restart_studio():
                    last_restart = 0.0
            time.sleep(CHECK)
            continue

        # ---- 5) 任务真的停了没有（日志静默才是硬证据）
        logs = bs.get("logs") or []
        last_ts = logs[-1].get("ts") if logs else ""
        state = bs.get("state")
        if state in ("ready", "idle"):
            # ---- 4.6) 用户自己按了停止 → 别抢操作（v3.0.16）
            ms_age = manual_stop_age(bs)
            if 0 <= ms_age < MANUAL_GRACE:
                if time.time() - manual_logged > 300:
                    log("用户手动停止过（%d 分钟前）→ 看门狗让位，不自动重启（点开始即恢复看守）"
                        % int(ms_age // 60))
                    manual_logged = time.time()
                still_since = None
                time.sleep(CHECK)
                continue
            if still_since is None or still_since[0] != last_ts:
                still_since = (last_ts, time.time())
            quiet = time.time() - still_since[1]
            if quiet >= STILL_SEC and time.time() - last_restart >= COOLDOWN:
                name = task_name()
                last = (logs[-1].get("text") if logs else "-") or "-"
                if dry:
                    log("[dry] 看起来停了（state=%s，静默 %ds，最后一条：%s）" % (state, int(quiet), last[:60]))
                    last_restart = time.time()
                else:
                    log("任务停了（state=%s，静默 %ds，最后一条：%s）→ 重起「%s」"
                        % (state, int(quiet), last[:60], name))
                    vals = profile_values(name)
                    try:
                        r = api("/api/start", {"task": name, "values": vals, "persist": False}, timeout=60)
                        log("  /api/start → %s" % r)
                    except Exception as exc:
                        log("  /api/start 异常：%s" % exc)
                    last_restart = time.time()
                    still_since = None
        else:
            still_since = None
            if time.time() - last_restart > 7200:
                last_restart = 0.0
        time.sleep(CHECK)


if __name__ == "__main__":
    # 2026-12-12：pythonw 没有控制台，main() 里任何漏网异常都会让进程静默退出
    # （00:56 就死过一次，exit 1，日志一个字都没有）。这里做成自愈循环：
    # 出错写进日志再重来，别让夜里的盯梢凭空消失。
    while True:
        try:
            main()
        except KeyboardInterrupt:
            log("看门狗被 Ctrl-C 停掉")
            break
        except Exception:
            import traceback
            log("看门狗异常退出，30 秒后自愈：%s"
                % traceback.format_exc().replace("\n", " | ")[:500])
            time.sleep(30)
