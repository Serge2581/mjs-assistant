"""助手重启器（重启助手并重挂任务，不依赖 WorkBuddy 或任何外部值守）。

由 studio/core/backend.py 在「智能重启达上限」或「画面静止超过 5 分钟」时拉起，
作为独立进程运行，不受 studio 退出影响：

1. 写 tools/tmp/self_restarting.flag，告知值守「重启助手已接管」
2. /api/shutdown 退出旧助手，等 8765 端口释放（必要时清理残留 studio/agent 进程）
3. 用干净环境重新拉起「启动名将杀助手.bat」
4. /api/connect 重连设备
5. 按界面保存配置重新挂上任务（默认「无尽千里单骑」）
6. 清掉标记，写 agent/logs/self_restart.log

用法：python/python.exe studio/self_restart.py [任务名]
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = os.path.join(ROOT, "tools", "tmp")
BAT = os.path.join(ROOT, "启动名将杀助手.bat")
PY_EXE = os.path.join(ROOT, "python", "python.exe")
START_DAILY = os.path.join(ROOT, "tools", "start_daily.py")
API = "http://127.0.0.1:8765"
FLAG = os.path.join(TMP, "self_restarting.flag")
LOG = os.path.join(ROOT, "agent", "logs", "self_restart.log")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def archive_stuck_logs(reason: str, tag: str = "自动重启") -> str:
    """重启前把卡住现场的运行日志、状态说明和截图归档到 agent/logs/<重启时间>/。

    每次重启单独一个文件夹（用重启时间命名），不再把各次日志堆在 agent/logs 顶层。
    供用户打包提交 bug；归档失败不影响重启流程。
    """
    logs_dir = os.path.join(ROOT, "studio", "logs")
    base_dir = os.path.join(ROOT, "agent", "logs")
    stamp = time.strftime("%Y年%m月%d日%H时%M分")
    safe = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", str(reason or ""))[:40].strip("_")
    prefix = f"{stamp}_{tag}"
    saved = []
    try:
        os.makedirs(base_dir, exist_ok=True)
        # 每次重启一个独立文件夹，文件夹名就是重启时间；同秒冲突时加序号
        out_dir = os.path.join(base_dir, stamp)
        n = 2
        while os.path.exists(out_dir):
            out_dir = os.path.join(base_dir, f"{stamp}_{n}")
            n += 1
        os.makedirs(out_dir, exist_ok=True)
        # 取正在写的那份 run-*.log；仅当另一份与它修改时间相差 5 分钟内
        # （确实跨零点连续写入）才一起带，避免每次都重复拷贝前一晚的旧日志
        recent = [p for p in glob.glob(os.path.join(logs_dir, "run-*.log"))
                  if time.time() - os.path.getmtime(p) <= 6 * 3600]
        recent.sort(key=os.path.getmtime, reverse=True)
        pick = recent[:1]
        if len(recent) > 1 and abs(os.path.getmtime(recent[0]) - os.path.getmtime(recent[1])) <= 300:
            pick = recent[:2]
        for i, src in enumerate(pick):
            dst = os.path.join(out_dir, os.path.basename(src))
            shutil.copy2(src, dst)
            saved.append(os.path.basename(dst))
        # 重启记录快照（累计文件仍在顶层 self_restart.log，这里留一份当次快照方便单独打包）
        restart_log = os.path.join(base_dir, "self_restart.log")
        if os.path.isfile(restart_log):
            try:
                shutil.copy2(restart_log, os.path.join(out_dir, "self_restart.log"))
                saved.append("self_restart.log")
            except Exception:
                pass
        # 现场截图（失败可忽略）
        try:
            with OPENER.open(API + "/api/frame", timeout=4) as r:
                frame = r.read()
            if frame:
                shot = os.path.join(out_dir, "现场.jpg")
                with open(shot, "wb") as f:
                    f.write(frame)
                saved.append(os.path.basename(shot))
        except Exception:
            pass
        # 状态说明：触发原因、当前状态、层数、关键设置
        info = [
            f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"触发来源：{tag}",
            f"触发原因：{reason}",
            f"归档文件：{', '.join(saved) or '无'}",
        ]
        try:
            state = api("/api/bootstrap", timeout=3)
            info.append(f"运行状态：{state.get('state')} / 设备连接={state.get('device', {}).get('ok')}"
                        f" / 设置={json.dumps(state.get('settings', {}), ensure_ascii=False)}")
        except Exception:
            pass
        try:
            with open(os.path.join(TMP, "floor_state.json"), encoding="utf-8") as f:
                info.append(f"层数：{f.read().strip()}")
        except Exception:
            pass
        note = os.path.join(out_dir, "说明.txt")
        with open(note, "w", encoding="utf-8") as f:
            f.write("\n".join(info) + "\n")
        return note
    except Exception as e:
        log(f"现场日志归档失败（不影响重启）：{str(e)[:120]}")
        return ""


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    print(line, flush=True)


def api(path, data=None, timeout=5):
    body = json.dumps(data).encode("utf-8") if data is not None else None
    req = urllib.request.Request(
        API + path, data=body, method="POST" if body is not None else "GET",
        headers={"Content-Type": "application/json"},
    )
    with OPENER.open(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "replace")
    try:
        return json.loads(raw)
    except Exception:
        return {"raw": raw[:200]}


def alive():
    try:
        with OPENER.open(API + "/api/bootstrap", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def clean_env():
    keep = ("SystemRoot", "WINDIR", "TEMP", "TMP", "PATH", "COMSPEC",
            "APPDATA", "LOCALAPPDATA", "USERPROFILE", "ProgramData", "USERNAME")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    sysroot = os.environ.get("SystemRoot", r"C:\Windows")
    env["PATH"] = (sysroot + r"\system32;" + sysroot + r";" + sysroot + r"\System32\Wbem;"
                   + sysroot + r"\System32\WindowsPowerShell\v1.0")
    env["COMSPEC"] = os.path.join(sysroot, "system32", "cmd.exe")
    return env


def _powershell_exe():
    sysroot = os.environ.get("SystemRoot", r"C:\Windows")
    for rel in (r"System32\WindowsPowerShell\v1.0\powershell.exe",
                r"SysWOW64\WindowsPowerShell\v1.0\powershell.exe"):
        p = os.path.join(sysroot, rel)
        if os.path.isfile(p):
            return p
    return "powershell"


def kill_old():
    """强杀残留的 studio / agent 进程；任何异常都不允许中断重启器。

    2026-12-28 复盘：重启器由 backend 用 _clean_env() 拉起，PATH 被裁成
    C:\\Windows\\system32;C:\\Windows;C:\\Windows\\System32\\Wbem，不含
    WindowsPowerShell\\v1.0，裸 "powershell" 直接 FileNotFoundError；而本函数
    此前无异常保护，异常冒泡导致重启器崩溃、flag 被 finally 清掉，旧服务没杀掉、
    新服务也没拉起，页面卡住陷入死循环。这里改用绝对路径 + 全程兜底。
    """
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\" | "
        "Where-Object { $_.CommandLine -like '*studio\\main.py*' -or "
        "$_.CommandLine -like '*studio/main.py*' -or "
        "$_.CommandLine -like '*agent\\main.py*' -or "
        "$_.CommandLine -like '*agent/main.py*' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    try:
        r = subprocess.run(
            [_powershell_exe(), "-NoProfile", "-Command", ps],
            capture_output=True, timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        log(f"kill_old: powershell rc={r.returncode}")
    except Exception as e:  # noqa: BLE001
        log(f"kill_old: powershell 异常 {type(e).__name__}: {str(e)[:120]}")

    # 兜底：若 8765 仍被监听，按端口找 PID 用绝对路径 taskkill 强杀
    if alive():
        try:
            sysroot = os.environ.get("SystemRoot", r"C:\Windows")
            tk = os.path.join(sysroot, "System32", "taskkill.exe")
            ns = subprocess.run(
                [os.path.join(sysroot, "System32", "netstat.exe"), "-ano", "-p", "TCP"],
                capture_output=True, text=True, encoding="gbk", errors="replace", timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            pids = set()
            for line in ns.stdout.splitlines():
                if ":8765" in line and "LISTENING" in line:
                    parts = line.split()
                    if parts and parts[-1].isdigit():
                        pids.add(int(parts[-1]))
            for pid in pids:
                if pid == os.getpid():
                    continue
                subprocess.run(
                    [tk, "/F", "/PID", str(pid)], capture_output=True, timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                log(f"kill_old: taskkill /F /PID {pid}")
        except Exception as e:  # noqa: BLE001
            log(f"kill_old: taskkill 兜底异常 {type(e).__name__}: {str(e)[:120]}")
    time.sleep(1.5)


def main():
    task = sys.argv[1] if len(sys.argv) > 1 else "无尽千里单骑"
    # 兼容后端误把 pipeline 入口（如「千里总入口」）当任务名传进来
    try:
        boot = api("/api/bootstrap", timeout=3)
        names = {t.get("name") for t in boot.get("tasks", []) if t.get("name")}
    except Exception:
        names = set()
    if not names:
        try:
            with open(os.path.join(ROOT, "studio", "profile.json"), encoding="utf-8-sig") as f:
                names = set((json.load(f).get("values") or {}).keys())
        except Exception:
            names = set()
    if names and task not in names:
        log(f"收到非注册任务名「{task}」，回退到「无尽千里单骑」")
        task = "无尽千里单骑"
    os.makedirs(TMP, exist_ok=True)
    try:
        with open(FLAG, "w", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {task}")
    except Exception:
        pass
    log(f"重启助手开始，任务={task}")
    try:
        # 1) 退出旧助手服务
        try:
            api("/api/shutdown", {}, timeout=5)
        except Exception:
            pass
        for _ in range(20):
            time.sleep(0.5)
            if not alive():
                break
        else:
            log("旧服务 10s 内未退出，强制清理残留进程")
            kill_old()
        if alive():
            kill_old()

        # 2) 固定经桌面 explorer.exe 代拉起助手（脱离 WorkBuddy 进程树，避免被注入 tsbx.dll 导致 adb rc=5）
        pyw = os.path.join(ROOT, "python", "pythonw.exe")
        launch_bat = os.path.join(TMP, "_self_restart_launch.bat")
        if os.path.isfile(pyw):
            body = '@echo off\r\ncd /d "{}"\r\nstart "" "{}" -u "{}"\r\n'.format(ROOT, pyw, os.path.join(ROOT, "studio", "main.py"))
        else:
            body = '@echo off\r\ncd /d "{}"\r\nstart "" cmd /c "{}"\r\n'.format(ROOT, BAT)
        with open(launch_bat, "w", encoding="gbk") as f:
            f.write(body)
        subprocess.Popen(["explorer.exe", launch_bat])
        for i in range(30):
            time.sleep(2)
            if alive():
                log(f"助手服务已重新起来（等待 {2*(i+1)}s）")
                break
        else:
            log("失败：服务未能在 60s 内起来")
            return

        # 3) 重连设备
        try:
            r = api("/api/connect", {}, timeout=30)
            log(f"设备连接：{r}")
        except Exception as e:
            log(f"设备连接异常：{str(e)[:120]}")

        # 4) 按界面保存配置重新挂任务
        time.sleep(1)
        r = subprocess.run(
            [PY_EXE, "-u", START_DAILY, task],
            cwd=ROOT, env=clean_env(), capture_output=True, timeout=40,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        def dec(raw):
            raw = raw or b""
            try:
                return raw.decode("utf-8").strip()
            except UnicodeDecodeError:
                return raw.decode("gbk", "replace").strip()
        out = dec(r.stdout)
        err = dec(r.stderr)
        ok = ('"ok": true' in out) or ("[start] 任务=" in out)
        log(f"重挂任务：{'成功' if ok else '异常'} {out[:160]}")
        if err:
            log(f"stderr：{err[:160]}")
        log("重启助手完成")
    finally:
        try:
            if os.path.exists(FLAG):
                os.remove(FLAG)
        except Exception:
            pass


if __name__ == "__main__":
    main()
