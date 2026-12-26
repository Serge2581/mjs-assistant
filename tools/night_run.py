# -*- coding: utf-8 -*-
"""夜间编排：到点跑「每日日常」→ 接「无尽千里单骑」→ 一直盯着。

设计目标：由 Windows 任务计划器以 pythonw 启动，**独立于任何对话会话**，
所以它能活过整夜；任何一步失败都要自己重试，并把过程写进日志：

    tools/tmp/night_run.log       人看的流水
    tools/tmp/night_run.status.json  给外部查询用的当前状态

用法：
    python.exe tools/night_run.py --at 01:00 --until 10:00
    python.exe tools/night_run.py --dry        # 只体检，不动任何东西
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
TMP = os.path.join(ROOT, "tools", "tmp")
LOG_PATH = os.path.join(TMP, "night_run.log")
STATUS_PATH = os.path.join(TMP, "night_run.status.json")
API = "http://127.0.0.1:8765"

DAILY = "每日日常（建议 WorkBuddy 托管）"
QIANLI = "无尽千里单骑"

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_status = {"phase": "init", "ts": "", "state": "", "note": "", "restarts": 0}


def log(msg: str) -> None:
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        os.makedirs(TMP, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass
    print(line, flush=True)


def save_status(**kw) -> None:
    _status.update(kw)
    _status["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        os.makedirs(TMP, exist_ok=True)
        with open(STATUS_PATH, "w", encoding="utf-8") as fh:
            json.dump(_status, fh, ensure_ascii=False, indent=1)
    except Exception:
        pass


def api(path: str, body=None, timeout: int = 30, method: str = "POST"):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(API + path, data=data, headers=headers, method=method)
    with _OPENER.open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return json.loads(raw) if raw.strip().startswith(("{", "[")) else raw


def bootstrap():
    try:
        return api("/api/bootstrap", None, timeout=10, method="GET")
    except Exception:
        return None


def port_open(port: int) -> bool:
    import socket

    s = socket.socket()
    s.settimeout(0.6)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def load_profile():
    try:
        p = json.load(open(os.path.join(ROOT, "studio", "profile.json"), encoding="utf-8"))
    except Exception:
        p = {}
    dev = p.get("device") or {}
    adb = dev.get("adb_path") or r"D:/Program Files/Netease/MuMu/nx_main/adb.exe"
    return p, dev, adb


def run_hidden(cmd, timeout=120):
    """跑一条命令，窗口隐藏，返回 (rc, 输出)"""
    try:
        r = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = ((r.stdout or "") + (r.stderr or "")).strip().replace("\r", " ")
        return r.returncode, out
    except Exception as exc:  # noqa: BLE001
        return -1, str(exc)


# ------------------------------------------------------------------ 准备环境
def ensure_mumu(adb: str) -> None:
    if port_open(16384):
        log("模拟器 16384 已在监听")
        return
    mgr = os.path.join(os.path.dirname(adb), "MuMuManager.exe")
    if not os.path.exists(mgr):
        log("找不到 MuMuManager.exe，无法拉起模拟器：%s" % mgr)
        return
    log("模拟器没开，拉起实例 0")
    rc, out = run_hidden([mgr, "control", "-v", "0", "launch"], 180)
    log("MuMuManager rc=%s %s" % (rc, out[:120]))
    for _ in range(60):
        if port_open(16384):
            log("模拟器已就绪")
            return
        time.sleep(2)
    log("等了 2 分钟模拟器仍没就绪")


def ensure_studio() -> bool:
    if port_open(8765):
        return True
    pythonw = os.path.join(ROOT, "python", "pythonw.exe")
    main = os.path.join(ROOT, "studio", "main.py")
    if not os.path.exists(pythonw):
        pythonw = sys.executable
    log("studio 未运行 → 拉起 %s" % pythonw)
    flags = 0
    for name in ("DETACHED_PROCESS", "CREATE_NEW_PROCESS_GROUP", "CREATE_BREAKAWAY_FROM_JOB"):
        flags |= getattr(subprocess, name, 0)
    try:
        subprocess.Popen([pythonw, main], cwd=ROOT, creationflags=flags,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except Exception as exc:  # noqa: BLE001
        log("拉起 studio 失败：%s" % exc)
        return False
    for _ in range(60):
        if port_open(8765):
            log("studio 已起来")
            time.sleep(3)
            return True
        time.sleep(1)
    log("studio 60 秒内没起监听")
    return False


def connect_device(adb: str, serial: str, tries: int = 6) -> bool:
    # 已经连着就别再调 /api/connect：backend.connect() 会重建 AdbController 并
    # set_state(CONNECTING)，跑着的任务当场就被打断（12-12 补值守时踩过）。
    bs0 = bootstrap() or {}
    dev0 = bs0.get("device") or {}
    if dev0.get("ok"):
        log("设备已连着（%s），不重连" % dev0.get("text"))
        return True
    for i in range(1, tries + 1):
        run_hidden([adb, "connect", serial], 20)
        try:
            r = api("/api/connect", None, timeout=90)
            ok = bool(r.get("ok"))
        except Exception as exc:  # noqa: BLE001
            ok = False
            log("connect 请求异常：%s" % exc)
        bs = bootstrap() or {}
        dev = bs.get("device") or {}
        if ok and dev.get("ok"):
            log("设备已连接（%s）" % dev.get("text"))
            return True
        log("第 %d 次连接没成（%s）" % (i, dev.get("text")))
        time.sleep(5)
    return False


def start_task(name: str, values) -> bool:
    """起任务：被「已有任务在运行」挡住时，再停一次重试。

    2026-12-12 01:00 就是这里翻车：stop_running 判定成空闲提前返回，
    /api/start 拿到 {'ok': False} 之后脚本直接认命，日常整晚没起来。
    """
    for attempt in range(1, 4):
        try:
            r = api("/api/start", {"task": name, "values": values or {}, "persist": False}, timeout=180)
            log("启动「%s」→ %s%s" % (name, r, "" if r.get("ok") else "（第 %d 次）" % attempt))
            if r.get("ok"):
                return True
        except Exception as exc:  # noqa: BLE001
            log("启动「%s」异常：%s" % (name, exc))
        if attempt < 3:
            log("  可能还有任务占着 → 再停一次（autoRestart 临时关掉）后重试")
            api("/api/settings", {"autoRestart": False}, timeout=15)
            api("/api/stop", {}, timeout=30)
            time.sleep(6)
            api("/api/settings", {"autoRestart": True}, timeout=15)
    return False


def stop_running(wait_sec: int = 90) -> None:
    """把手上正在跑的任务停干净。

    2026-12-11 夜间事故：01:00 直接 /api/start 日常 → 千里（无限任务）一直在跑 →
    返回「已有任务在运行，请先停止」→ 日常根本没起来，日志里还是 {'ok': False}。
    所以起日常之前必须先 settings autoRestart=false → /api/stop → 等 state 归位，
    然后再把 autoRestart 打开（日常自己出错时还要靠它兜）。
    """
    try:
        bs = bootstrap() or {}
        # 2026-12-12 教训：state 在每两个节点之间都会闪成 ready，靠它判断「有没有任务在跑」
        # 会让这里提前 return，紧接着 /api/start 日常就拿到「已有任务在运行」→ {'ok': False}。
        # 所以只要不是「ready 且日志静默 30 秒」这种确定空闲，一律照停（/api/stop 空转无害）。
        logs = bs.get("logs") or []
        last_ts = (logs[-1].get("ts") if logs else "") or ""
        quiet_ok = False
        for fmt in ("%Y-%m-%d %H:%M:%S", "%H:%M:%S"):
            try:
                t = time.mktime(time.strptime(last_ts, fmt))
                if fmt == "%H:%M:%S":
                    t = time.mktime(time.strptime(time.strftime("%Y-%m-%d ") + last_ts,
                                                  "%Y-%m-%d %H:%M:%S"))
                quiet_ok = (time.time() - t) >= 30
                break
            except Exception:
                continue
        if bs.get("state") in ("ready", "idle") and quiet_ok:
            log("已经是空闲（state=%s，日志静默 ≥30s），不用停" % bs.get("state"))
            return
        log("手上还有任务在跑（state=%s），先停掉再开始" % bs.get("state"))
        # 停之前尽量等到「地图：选下一节点」——地图页是千里唯一能干净退出的地方
        # （战斗里退不出去；地图页的 BACK 还会结束本局）。最多等 12 分钟。
        end = time.time() + 720
        while time.time() < end:
            bs = bootstrap() or {}
            logs = bs.get("logs") or []
            tail = (logs[-1].get("text") if logs else "") or ""
            if "地图：选下一节点" in tail:
                log("正好在地图页 → 现在停")
                break
            time.sleep(0.5)
        api("/api/settings", {"autoRestart": False}, timeout=15)
        api("/api/stop", {}, timeout=30)
        end = time.time() + wait_sec
        while time.time() < end:
            bs = bootstrap() or {}
            if bs.get("state") in ("ready", "idle"):
                log("已停干净（state=%s）" % bs.get("state"))
                break
            time.sleep(2)
        else:
            log("停止后 %d 秒还没归位，继续往下走" % wait_sec)
        api("/api/settings", {"autoRestart": True}, timeout=15)
    except Exception as exc:  # noqa: BLE001
        log("停任务出错：%s" % exc)


# ------------------------------------------------------------------ 阶段
def wait_daily_done(max_min: int = 70) -> bool:
    """返回 True = 看到完成标志。"""
    end = time.time() + max_min * 60
    started = time.time()
    seen_running = False
    while time.time() < end:
        bs = bootstrap()
        if not bs:
            log("日常期间 studio 不可达，稍后重试")
            time.sleep(20)
            continue
        state = bs.get("state")
        logs = bs.get("logs") or []
        for it in logs[-8:]:
            t = it.get("text", "")
            if "每日日常完成" in t or "任务结束：全部流程走完" in t:
                log("日常完成：%s" % t[:80])
                return True
        if state == "running":
            seen_running = True
        elif seen_running and state in ("ready", "idle"):
            log("日常已结束（state=%s），按完成处理" % state)
            return True
        if int(time.time() - started) % 300 < 21:
            last = logs[-1]["text"][:60] if logs else "-"
            save_status(phase="daily", state=state, note=last)
        time.sleep(20)
    log("日常等了 %d 分钟仍未看到完成标志，直接接千里" % max_min)
    return False


def monitor(hours_until: str) -> None:
    seen_ts = None
    quiet_from = time.time()
    last_start = 0.0
    while True:
        now = time.strftime("%H:%M")
        if now >= hours_until:
            log("到 %s，夜间编排收工" % hours_until)
            save_status(phase="done", note="到点收工")
            return
        bs = bootstrap()
        if not bs:
            log("studio 不可达 → 尝试重新拉起")
            save_status(phase="recover", note="studio 掉线", restarts=_status.get("restarts", 0) + 1)
            _, _, adb = load_profile()
            if ensure_studio():
                p, _, adb = load_profile()
                connect_device(adb, (p.get("device") or {}).get("serial", "127.0.0.1:16384"))
            time.sleep(30)
            continue
        state = bs.get("state")
        logs = bs.get("logs") or []
        last_ts = logs[-1].get("ts") if logs else ""
        last = (logs[-1].get("text") if logs else "-") or "-"
        save_status(phase="qianli", state=state, note=last[:70])
        if last_ts != seen_ts:
            seen_ts = last_ts
            quiet_from = time.time()
        quiet = time.time() - quiet_from
        # 判「真停」要日志静默 ≥2 分钟：state 在每两个节点之间都会闪成 ready，
        # 只盯 state 就会每 30 秒假重启一次（12-11 夜间空转一整晚就是这么来的）。
        if state in ("ready", "idle") and quiet >= 120 and time.time() - last_start >= 90:
            log("任务停了（state=%s，日志静默 %ds，最后一条：%s）→ 重起千里"
                % (state, int(quiet), last[:60]))
            _status["restarts"] = _status.get("restarts", 0) + 1
            p, _, adb = load_profile()
            dev = bs.get("device") or {}
            if not dev.get("ok"):
                connect_device(adb, (p.get("device") or {}).get("serial", "127.0.0.1:16384"))
            start_task(QIANLI, (p.get("values") or {}).get(QIANLI))
            last_start = time.time()
            quiet_from = time.time()
        time.sleep(30)


def parse_at(s: str) -> float:
    """返回今天/明天该时刻的时间戳（已过去就算明天）。

    `--at now` 直接返回当前时间：手动补跑（比如 01:00 那一轮没跑成）用它，
    不然夜里 01:03 补跑会被算成「明天 01:00」，白等一整天。
    """
    if s.strip().lower() == "now":
        return time.time() - 1
    now = time.localtime()
    hh, mm = [int(x) for x in s.split(":")]
    target = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, hh, mm, 0, 0, 0, -1))
    if target <= time.time():
        target += 86400
    return target


def main() -> int:
    at = "01:00"
    until = "10:00"
    dry = "--dry" in sys.argv
    for i, a in enumerate(sys.argv):
        if a == "--at" and i + 1 < len(sys.argv):
            at = sys.argv[i + 1]
        if a == "--until" and i + 1 < len(sys.argv):
            until = sys.argv[i + 1]

    p, dev, adb = load_profile()
    serial = dev.get("serial") or "127.0.0.1:16384"
    log("=== night_run 启动 at=%s until=%s dry=%s ===" % (at, until, dry))
    log("adb=%s serial=%s" % (adb, serial))

    if dry:
        log("模拟器 16384: %s" % ("开" if port_open(16384) else "关"))
        log("studio 8765: %s" % ("开" if port_open(8765) else "关"))
        bs = bootstrap()
        if bs:
            log("state=%s device=%s" % (bs.get("state"), (bs.get("device") or {}).get("text")))
        log("有日常开关 %d 项 / 千里开关 %d 项"
            % (len((p.get("values") or {}).get(DAILY) or {}),
               len((p.get("values") or {}).get(QIANLI) or {})))
        log("目标时刻 %s" % time.strftime("%Y-%m-%d %H:%M", time.localtime(parse_at(at))))
        save_status(phase="dry", note="体检完成")
        return 0

    save_status(phase="wait", note="等待 %s" % at)
    target = parse_at(at)
    log("等到 %s（%s）" % (at, time.strftime("%Y-%m-%d %H:%M", time.localtime(target))))
    while time.time() < target:
        left = int(target - time.time())
        if left % 300 < 31:
            save_status(phase="wait", note="距开工 %d 分钟" % (left // 60))
        time.sleep(30)

    ensure_mumu(adb)
    if not ensure_studio():
        log("studio 起不来，退出")
        save_status(phase="fail", note="studio 起不来")
        return 2
    if not connect_device(adb, serial):
        log("设备连不上，仍尝试启动实验")

    # --skip-daily：日常已经跑完/正在跑的时候只补值守，别再停一次重跑。
    # 2026-12-12 01:16 值守进程被误杀后就是靠这个把 monitor 补回来的。
    if "--skip-daily" in sys.argv:
        bs = bootstrap() or {}
        if bs.get("state") not in ("running", "starting"):
            log("当前没有任务在跑 → 直接起「%s」" % QIANLI)
            start_task(QIANLI, (p.get("values") or {}).get(QIANLI))
        else:
            log("已在跑（state=%s，最后一条：%s）→ 不打断，直接进值守"
                % (bs.get("state"), ((bs.get("logs") or [{}])[-1].get("text") or "-")[:50]))
        monitor(until)
        return 0

    stop_running()          # 千里是无限的：01:00 做日常之前必须先把它停干净
    start_task(DAILY, (p.get("values") or {}).get(DAILY))
    wait_daily_done()
    log("接「%s」" % QIANLI)
    start_task(QIANLI, (p.get("values") or {}).get(QIANLI))
    monitor(until)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        log("night_run 崩了：%s: %s" % (type(exc).__name__, exc))
        save_status(phase="crash", note=str(exc))
        raise
