"""MaaFramework 驱动层：控制器 / 资源 / 任务 / Agent 子进程。

不依赖任何 GUI 框架，回调全部通过普通函数传出，方便被 Qt 或命令行复用。
"""

from __future__ import annotations

import glob
import json
import os
import random
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from maa.controller import AdbController  # noqa: E402
from maa.resource import Resource  # noqa: E402
from maa.tasker import Tasker  # noqa: E402
from maa.toolkit import Toolkit  # noqa: E402
from maa.agent_client import AgentClient  # noqa: E402

STATE_IDLE = "idle"
STATE_CONNECTING = "connecting"
STATE_READY = "ready"
STATE_RUNNING = "running"
STATE_STOPPING = "stopping"


def _noop(*_args, **_kwargs):
    pass


def _as_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clamp(value: int, low: int, high: int) -> int:
    return low if value < low else high if value > high else value


class DeviceProfile:
    def __init__(self, adb_path: str, serial: str, screencap: int, input_methods: int, config: dict, name: str = ""):
        self.adb_path = adb_path
        self.serial = serial
        self.screencap = screencap
        self.input_methods = input_methods
        self.config = config
        self.name = name

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "adb_path": self.adb_path,
            "serial": self.serial,
            "screencap": self.screencap,
            "input_methods": self.input_methods,
            "config": self.config,
        }

    @property
    def mumu_path(self) -> str:
        """MuMu 安装目录（extras.mumu.path）。界面「设备设置」里可直接改。"""
        try:
            mumu = ((self.config or {}).get("extras") or {}).get("mumu") or {}
            return str(mumu.get("path") or "")
        except Exception:
            return ""

    @mumu_path.setter
    def mumu_path(self, value: str):
        cfg = self.config if isinstance(self.config, dict) else {}
        extras = cfg.get("extras")
        if not isinstance(extras, dict):
            extras = {}
            cfg["extras"] = extras
        mumu = extras.get("mumu")
        if not isinstance(mumu, dict):
            mumu = {}
            extras["mumu"] = mumu
        mumu["path"] = str(value or "")
        mumu.setdefault("enable", True)
        mumu.setdefault("index", 0)
        self.config = cfg

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "DeviceProfile":
        cfg = d.get("config", {}) or {}
        if isinstance(cfg, str):
            try:
                cfg = json.loads(cfg)
            except Exception:
                cfg = {}
        return DeviceProfile(
            adb_path=d.get("adb_path", ""),
            serial=d.get("serial", ""),
            screencap=int(d.get("screencap", 64) or 64),
            input_methods=_norm_mask(d.get("input_methods", 0)),
            config=cfg,
            name=d.get("name", ""),
        )


def _norm_mask(value: Any) -> int:
    """把 18446744073709551607 这类无符号掩码还原成 -9（MaaAdbInputMethod.Default）。"""
    try:
        v = int(value or 0)
    except Exception:
        return -9
    if v > 2**63:
        v -= 2**64
    return v or -9


class MaaBackend:
    def __init__(
        self,
        root: str,
        on_log: Callable[[str, str], None] = _noop,
        on_state: Callable[[str, str], None] = _noop,
        on_device: Callable[[bool, str], None] = _noop,
        on_frame: Callable[[Any], None] = _noop,
        on_focus: Callable[[str], None] = _noop,
    ):
        self.root = root
        self._log = on_log
        self._state_cb = on_state
        self._device_cb = on_device
        self._frame_cb = on_frame
        self._focus_cb = on_focus

        self.controller: Optional[AdbController] = None
        self.resource: Optional[Resource] = None
        self.tasker: Optional[Tasker] = None
        self.agent: Optional[AgentClient] = None
        self.agent_proc: Optional[subprocess.Popen] = None

        self.state = STATE_IDLE
        self.running = False
        self.stopping = False
        self.shutdown_reason = ""   # 关闭来源：窗口看门狗等，用来区分「手动停止」
        self.device_ok = False
        self.resolution = (0, 0)

        # 智能挂机：任务自己断了就重连重开，跑满一轮就把计数清零
        self.auto_restart = True
        self.restart_max = 5
        self.restart_delay = 12
        # 连试 5 次都没走通时不再永久放弃，改成每 restart_long 秒再探一次。
        # 2026-11-09 02:29 实机：卡在「治国之道」面板，5 次重试后彻底停下，空转 6.5 小时没人管。
        self.restart_long = 600
        self.sound_on_done = True
        self.restart_count = 0
        self._restart_times: list = []  # 最近 10 分钟内的重启时间戳（滑动窗口，超时自动清零）
        self.selfheal_enabled = True      # 智能重启失败后是否尝试内置脱困
        self.selfheal_after = 3           # 智能重启累计失败 N 次后尝试一次内置脱困
        self.selfheal_count = 0           # 本轮累计已执行的内置脱困次数（跑通一轮或重启助手后清零）
        self._fail_since_selfheal = 0     # 距上次内置脱困以来又失败的智能重启次数
        self.restart_long_hits = 0
        # 重启助手：不依赖外部值守，达上限 / 画面长期静止时重启整个助手并重挂任务
        self._full_restart_pending = False
        self._full_restart_at = 0.0     # pending 起始时间，用于识别重启器静默失败
        self._frame_anchor = None       # 最近一次「有变化」的缩略帧
        self._frame_static_since = 0.0  # 画面开始静止的时间戳
        self.FROZEN_LIMIT = 300.0       # 画面静止 5 分钟才触发重启，避免慢战斗误杀
        self._frozen_selfheal_hits = 0  # 连续静止时先内置脱困的次数，满 2 次仍无效才硬重启
        self.profile = None
        self._last_entry = ""
        self._last_override: Dict[str, Any] = {}
        self._restart_cancel = threading.Event()
        # 2026-12-01：用户点过「停止」之后，任何兜底都不许再把任务拉起来。
        # 只要不是用户重新点「启动」，就一直保持 True。
        self.manual_stop = False

        self._lock = threading.Lock()
        # 手动「重载动作进程」与「开始任务」共用互斥锁：防止一边重建一边开跑
        self._agent_lock = threading.Lock()
        self.restarting_agent = False
        self._frame_thread: Optional[threading.Thread] = None
        self._frame_stop = threading.Event()
        self._last_focus_node = None
        self._last_focus_text = ""
        self._last_focus_time = 0.0
        # 最近走过的几个节点名：中止时用来说明「卡在哪一步、前面在干什么」，
        # 只靠 _last_focus_text 一条经常正好是空的
        self._recent_nodes: list = []
        # 同一条提示的最近打印时间：托管轮询这类循环节点每 2~3 秒命中一次，
        # 不节流的话日志会一直重复刷屏
        self._focus_seen: Dict[str, float] = {}
        # 已确认进入自动托管、正在等待本场结束时，战斗轮询节点会周期回到
        # 「战斗中，接替操作」。它只是巡检，不改状态也不再刷这条日志。
        self._battle_auto_waiting = False
        self._sink = None

    # ------------------------------------------------------------------ 基础
    def log(self, text: str, level: str = "info"):
        try:
            self._log(level, text)
        except Exception:
            pass

    def set_state(self, state: str, text: str = ""):
        self.state = state
        try:
            self._state_cb(state, text)
        except Exception:
            pass

    # ------------------------------------------------------------- 设备配置
    @staticmethod
    def find_adb(prefer: str = "") -> str:
        """找一个能用的 adb：给定路径 → PATH → 常见 MuMu 安装位置 → 盘符粗扫。

        发布版踩坑：别人把 MuMu 装在 D 盘/自定义目录，默认硬编码路径不存在，
        点「连接设备」只报「adb 路径无效」。这里按顺序找一遍，找不到才报错。
        """
        if prefer and os.path.isfile(prefer):
            return prefer
        found = shutil.which("adb")
        if found:
            return found
        for c in (
            r"D:/Program Files/Netease/MuMu/nx_main/adb.exe",
            r"C:/Program Files/Netease/MuMu/nx_main/adb.exe",
            r"E:/Program Files/Netease/MuMu/nx_main/adb.exe",
            r"D:/Program Files/Netease/MuMu Player 12/shell/adb.exe",
            r"C:/Program Files/Netease/MuMu Player 12/shell/adb.exe",
            r"D:/Program Files/Netease/MuMuPlayer-12.0/shell/adb.exe",
            r"C:/Program Files/Netease/MuMuPlayer-12.0/shell/adb.exe",
        ):
            if os.path.isfile(c):
                return c
        patterns = (
            "Program Files/Netease/MuMu*/nx_main/adb.exe",
            "Program Files/Netease/MuMu*/shell/adb.exe",
            "Program Files*/Netease/MuMu*/nx_main/adb.exe",
            "Program Files*/Netease/MuMu*/shell/adb.exe",
            "Netease/MuMu*/nx_main/adb.exe",
            "Netease/MuMu*/shell/adb.exe",
            "MuMu*/nx_main/adb.exe",
            "MuMu*/shell/adb.exe",
        )
        for drive in ("C:/", "D:/", "E:/", "F:/"):
            for pat in patterns:
                try:
                    hits = glob.glob(drive + pat)
                except Exception:  # noqa: BLE001
                    hits = []
                if hits:
                    return hits[0]
        return ""

    def load_profile(self) -> DeviceProfile:
        """优先读取 MFAAvalonia 保存的实例配置，读不到就用已知的 MuMu 默认值。"""
        candidates = sorted(glob.glob(os.path.join(self.root, "config", "instances", "*.json")))
        for path in candidates:
            if ".bak" in os.path.basename(path) or "merge_bak" in path:
                continue
            try:
                with open(path, "r", encoding="utf-8") as fp:
                    data = json.load(fp)
            except Exception:
                continue
            adb = (data.get("AdbDevice") or {}).get("AdbDevice") or data.get("AdbDevice") or {}
            if isinstance(adb, dict) and adb.get("AdbPath"):
                cfg = adb.get("Config") or {}
                if isinstance(cfg, str):
                    try:
                        cfg = json.loads(cfg)
                    except Exception:
                        cfg = {}
                return DeviceProfile(
                    adb_path=str(adb.get("AdbPath", "")),
                    serial=str(adb.get("AdbSerial", "")),
                    screencap=int(adb.get("ScreencapMethods", 64) or 64),
                    input_methods=_norm_mask(adb.get("InputMethods", 0)),
                    config=cfg,
                    name=str(adb.get("Name", "")),
                )
        return DeviceProfile(
            adb_path="D:/Program Files/Netease/MuMu/nx_main/adb.exe",
            serial="127.0.0.1:16384",
            screencap=64,
            input_methods=-9,
            config={"extras": {"mumu": {"enable": True, "index": 0, "path": "D:/Program Files/Netease/MuMu"}}},
            name="MuMu模拟器",
        )

    # ---------------------------------------------------------------- 连接
    def _sync_mumu_path(self, profile: DeviceProfile):
        """按 adb 的实际位置纠正 extras.mumu.path。

        发布包里的 profile.json 是打包那台机器的路径（D 盘）。别人把 MuMu 装在
        C 盘/别的目录时，adb 路径会自动找到并纠正，但 MuMu 专属通道（截图/点击走
        MuMuManager，比 adb 快）仍按旧的 D 盘初始化，于是出现「命令行 adb 一切正常、
        引擎死活连不上」——2026-12-05 VMware 全新环境踩的就是这个。

        只在「配置里的目录不存在」时纠正：用户在设备设置里手填的路径优先，不覆盖。
        """
        try:
            old = str(profile.mumu_path or "").replace("\\", "/").rstrip("/")
            if old and os.path.isdir(old):
                return
            root = self.mumu_root(profile.adb_path)
            if not root:
                return
            profile.mumu_path = root
            self.log(f"MuMu 路径已纠正：{old or '(空)'} → {root}")
        except Exception:
            pass

    @staticmethod
    def mumu_root(adb_path: str) -> str:
        """从 adb 路径反推 MuMu 安装目录：.../MuMu/nx_main/adb.exe → .../MuMu。"""
        adb = str(adb_path or "").replace("\\", "/")
        for marker in ("/nx_main/", "/shell/"):
            if marker in adb:
                root = adb.split(marker)[0]
                if os.path.isdir(root):
                    return root
        return ""

    @staticmethod
    def detect_mumu() -> Dict[str, str]:
        """扫描本机 MuMu：给界面「自动检测」用，换盘符/换机器靠它一键填好。"""
        adb = MaaBackend.find_adb("")
        root = MaaBackend.mumu_root(adb)
        serial = ""
        mgr = os.path.join(root, "nx_main", "MuMuManager.exe") if root else ""
        if mgr and os.path.isfile(mgr):
            try:
                out = subprocess.run(
                    [mgr, "info", "-v", "all"],
                    capture_output=True, text=True, timeout=20,
                    creationflags=0x08000000,
                ).stdout
                for item in (json.loads(out or "{}") or {}).values():
                    port = (item or {}).get("adb_port") or (item or {}).get("adbPort")
                    if port:
                        serial = f"127.0.0.1:{port}"
                        break
            except Exception:
                pass
        return {
            "adbPath": adb,
            "serial": serial or "127.0.0.1:16384",
            "mumuPath": root,
        }

    def _adb_dial(self, profile: DeviceProfile) -> None:
        """先替 Maa 把 adb 拨号打上。

        MuMu 的 127.0.0.1:16384 是「手动连接」型设备：adb 守护进程一旦被外部重启
        （比如别的程序 kill-server、或进程随会话被回收），这条连接就从 devices 列表里消失，
        而 Maa 的 post_connection 不会自己补 `adb connect` → 报「设备连接失败」。
        这里用同一个 adb 亲自拨一次，守护进程的父进程就变成 studio，能一直活着。
        """
        try:
            r = subprocess.run(
                [profile.adb_path, "connect", profile.serial],
                capture_output=True, text=True, timeout=12,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            out = ((r.stdout or "") + (r.stderr or "")).strip().replace("\r", " ").replace("\n", " ")
            if out and ("connected" in out.lower() or "already" in out.lower()):
                self.log(f"adb 拨号：{out[:120]}")
            elif out:
                self.log(f"adb 拨号返回：{out[:120]}", "warn")
        except Exception as exc:  # noqa: BLE001
            self.log(f"adb 拨号失败（不影响后续重试）：{exc}", "warn")

    def connect(self, profile: DeviceProfile) -> bool:
        self.profile = profile
        self.set_state(STATE_CONNECTING, "正在连接设备…")
        if not profile.adb_path or not os.path.exists(profile.adb_path):
            found = self.find_adb(profile.adb_path)
            if found:
                profile.adb_path = found
                self.log(f"自动找到 adb：{found}")
            else:
                self.log(f"找不到 adb（试过 PATH 和常见 MuMu 目录）：{profile.adb_path}", "error")
                self.log("把 MuMu 装到默认路径，或把 adb 所在目录加进系统 PATH 再重连", "error")
                self.set_state(STATE_IDLE, "未连接")
                self._device_cb(False, "adb 路径无效")
                return False
        self._sync_mumu_path(profile)
        # 重连会新建 AdbController：旧 Tasker 还绑在旧控制器上，post_task 只会报
        # 「Tasker not inited」→ 任务 1 秒即「流程未走通」。必须丢掉旧 Tasker 重建。
        # （2026-12-21 凌晨：设备掉线整夜后重连，界面/设备都正常但任务连试 5 次全秒退）
        self.tasker = None
        try:
            self.controller = AdbController(
                adb_path=profile.adb_path,
                address=profile.serial,
                screencap_methods=profile.screencap or 64,
                input_methods=profile.input_methods or 0,
                config=profile.config or {},
            )
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            self.log(f"创建控制器失败：{msg}", "error")
            # 1114 = DLL 初始化例程失败、126 = 找不到模块：几乎都是缺 VC++ 运行库。
            # 包里已自带 msvcp140/vcruntime140（v3.0.7 起），这两句是最后的兜底提示。
            if "1114" in msg or "126" in msg:
                self.log("缺少系统运行库或 DLL 被拦：先装 vc_redist.x64.exe 再重试；"
                         "老 CPU（不支持 AVX2）或 Win7/8 也报这个", "error")
            self.set_state(STATE_IDLE, "未连接")
            self._device_cb(False, str(exc))
            return False

        self.log(f"连接 {profile.serial}（{profile.adb_path}）"
                 f" screencap={profile.screencap or 64} input={profile.input_methods or 0}")
        self._adb_dial(profile)
        job = self.controller.post_connection()
        job.wait()
        ok = job.succeeded
        if not ok:
            # 模拟器刚启动时第一次 adb 连接经常失败（adbd 还没就绪、旧连接还在断），
            # 隔 1.5 秒再试一次基本都能成；连续两次失败才算真的连不上。
            self.log(f"首次连接未成功（job={job.job_id} status={job.status}），1.5s 后重试", "warn")
            time.sleep(1.5)
            job2 = self.controller.post_connection()
            job2.wait()
            ok = job2.succeeded
            if ok:
                self.log("重试后连接成功")
            else:
                self.log(f"重试仍失败（job={job2.job_id} status={job2.status}）", "error")
        if not ok and profile.screencap:
            # 只配了单一截图方式（如 64=MuMuPlayerExtras）且失效时，回退默认全方式自动测速兜底。
            # A3-1：screencap_methods=0 在 Maa 里是「不启用任何截图方式」，连接虽过但 screencap_ 为 null，
            # 所以这里用默认掩码 -57，且必须真实 post_screencap 成功才算兜底成功（防假连接黑屏）。
            self.log("高速截图通道未就绪，尝试用默认截图方式兜底连接…", "warn")
            for label, fb_sc, fb_cfg in (
                ("默认自动测速", -57, profile.config or {}),
                ("纯 ADB 截图", -57, {"extras": {"mumu": {"enable": False}}}),
            ):
                try:
                    fallback = AdbController(
                        adb_path=profile.adb_path,
                        address=profile.serial,
                        screencap_methods=fb_sc,
                        input_methods=profile.input_methods or -9,
                        config=fb_cfg,
                    )
                    job = fallback.post_connection()
                    job.wait()
                    cap_ok = False
                    if job.succeeded:
                        sj = fallback.post_screencap()
                        sj.wait()
                        cap_ok = bool(sj.succeeded)
                    if job.succeeded and cap_ok:
                        self.controller = fallback
                        ok = True
                        self.log(f"已用{label}方式连接并截图成功（建议稍后重启助手恢复 MuMu 高速通道）", "warn")
                        break
                    self.log(f"{label}兜底连接或截图未通过（conn={job.succeeded}, screencap={cap_ok}）", "warn")
                except Exception as exc:  # noqa: BLE001
                    self.log(f"{label}兜底连接异常：{exc}", "warn")
        if not ok:
            self.log("设备连接失败：请确认模拟器已启动、ADB 端口正确", "error")
            self.set_state(STATE_IDLE, "未连接")
            self._device_cb(False, "连接失败")
            return False

        self.device_ok = True
        try:
            self.resolution = tuple(self.controller.resolution)
        except Exception:
            self.resolution = (0, 0)
        self.log(f"设备已连接（{profile.serial}）", "ok")
        self._device_cb(True, f"{profile.serial}")
        self.set_state(STATE_READY, "就绪")
        self._start_frame_loop()
        return True

    # ---------------------------------------------------------------- 资源
    def load_resource(self) -> bool:
        if self.resource is not None and self.resource.loaded:
            return True
        self.resource = Resource()
        path = os.path.join(self.root, "resource")
        self.log(f"加载资源 {path}")
        job = self.resource.post_bundle(path)
        job.wait()
        if not job.succeeded:
            self.log("资源加载失败（pipeline 可能有重复节点或语法错误）", "error")
            return False
        self.log("资源加载完成", "ok")
        return True

    # ---------------------------------------------------------------- Agent
    def start_agent(self) -> bool:
        """启动自定义动作子进程（agent/main.py），与 MFAAvalonia 的做法一致。"""
        if self.agent_proc and self.agent_proc.poll() is None:
            return True
        if not self.load_resource():
            return False
        try:
            self.agent = AgentClient()
            identifier = self.agent.identifier
            self.agent.bind(self.resource)
        except Exception as exc:  # noqa: BLE001
            self.log(f"创建 AgentClient 失败：{exc}", "error")
            return False

        if not identifier:
            self.log("未能取得 Agent 连接标识", "error")
            return False

        python = os.path.join(self.root, "python", "python.exe")
        script = os.path.join(self.root, "agent", "main.py")
        if not os.path.exists(python):
            python = sys.executable
        cmd = [python, "-u", script, identifier]
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        self.log("启动自定义动作进程 agent/main.py")
        try:
            self.agent_proc = subprocess.Popen(
                cmd,
                cwd=self.root,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                # 服务由 pythonw 拉起时没有控制台，不给 stdin 显式 DEVNULL 时
                # 子进程偶尔起不来（A3-2）
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:  # noqa: BLE001
            self.log(f"启动 agent 失败：{exc}", "error")
            return False

        threading.Thread(target=self._pump_agent_output, daemon=True).start()
        self.log(f"自定义动作进程已拉起（pid={self.agent_proc.pid}）")

        deadline = time.time() + 20
        while time.time() < deadline:
            # agent.connect() 在部分版本会一直阻塞（子进程根本没连上时不返回），
            # 放到子线程里带超时等，主循环才能及时发现子进程已退出。
            box = {"ok": False}

            def _try(box=box):
                try:
                    box["ok"] = bool(self.agent.connect())
                except Exception:
                    box["ok"] = False

            th = threading.Thread(target=_try, daemon=True)
            th.start()
            th.join(1.0)
            if box["ok"]:
                break
            # 子进程要是几秒内就退了（DLL 加载失败、脚本异常等），别在这干等 20 秒
            if self.agent_proc and self.agent_proc.poll() is not None:
                code = self.agent_proc.returncode
                self.log(f"自定义动作进程已退出（退出码 {code}）", "error")
                if code and code < 0:
                    self.log("负退出码一般是 DLL 加载失败（0xC0000135 缺模块 / 0xC0000005 崩溃）", "error")
                break
            time.sleep(0.3)
        alive = self.agent.connected
        if alive:
            self.log("自定义动作已就绪", "ok")
        else:
            self.log("自定义动作连接超时（选将/赠礼等功能可能不可用）", "warn")
        return alive

    def _stop_on_bug(self, msg: str):
        """测试期 fail-fast：新功能出 bug / agent 崩溃 → 停止任务、保留现场、不自动重启。"""
        self.log(msg, "error")
        self._emit_focus("◆ " + msg)
        if self.running and not self.stopping:
            threading.Thread(target=self.stop_task, daemon=True).start()

    def _pump_agent_output(self):
        proc = self.agent_proc
        if not proc or not proc.stdout:
            return
        import re as _re

        stamp = _re.compile(r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\]\s*")
        for line in proc.stdout:
            line = stamp.sub("", line.rstrip())
            if not line:
                continue
            if line.startswith("[STOP_BY_EVENT]"):
                # agent 认到指定事件或新功能出 bug 后请求停止：按手动停止处理
                msg = line[len("[STOP_BY_EVENT]"):].strip() or "遇到指定事件"
                self.log(msg, "warn")
                self._emit_focus("◆ " + msg)
                threading.Thread(target=self.stop_task, daemon=True).start()
                continue
            if line.startswith("Traceback (most recent call last)"):
                self._stop_on_bug("自定义动作抛异常 → 停止任务，请查看日志")
            level = "info"
            if line[:1] in ("◇", "◆", "▶", "⏳"):
                # agent 里想当流程提示说的话，用同样的符号开头即可
                if self._emit_focus(line):
                    continue
                level = "focus"
            elif line.startswith("[PickHero]") or line.startswith("[ShopGate]"):
                level = "custom"
            elif "Error" in line or "Traceback" in line or "error" in line.lower():
                level = "warn"
            self.log(line, level)
        # agent 子进程意外退出时，MaaFramework 会继续空跑，直接停掉保留现场
        if self.running and not self.stopping and proc.poll() is not None:
            self._stop_on_bug(f"自定义动作进程退出（码 {proc.returncode}）→ 停止任务")

    # ---------------------------------------------------------------- 任务
    def ensure_tasker(self) -> bool:
        if self.tasker is not None:
            return True
        if not self.device_ok:
            self.log("设备未连接，无法启动任务", "error")
            return False
        if not self.start_agent():
            return False
        self.tasker = Tasker()
        if not self.tasker.bind(self.resource, self.controller):
            self.log("绑定 Tasker 失败", "error")
            self.tasker = None
            return False
        self._attach_sink()
        return True

    def _attach_sink(self):
        from maa.tasker import TaskerEventSink

        backend = self

        class Sink(TaskerEventSink):
            def on_raw_notification(self, tasker, msg: str, details: dict):
                backend._on_notification(msg, details)

        self._sink = Sink()
        try:
            self.tasker.add_sink(self._sink)
        except Exception as exc:  # noqa: BLE001
            self.log(f"注册事件回调失败：{exc}", "warn")

    def _on_notification(self, msg: str, details: dict):
        try:
            entry = str(details.get("entry") or "")
            if entry in ("MaaTaskerPostStop", "MaaTaskerPostTask"):
                return
            if msg == "Tasker.Task.Starting":
                self.log(f"任务开始：{entry}")
                return
            if msg in ("Tasker.Task.Succeeded", "Tasker.Task.Failed"):
                # 引擎这两个通知只表示「这条 task 收尾了」，不代表真的跑通。
                # 真实结局（走完 / 手动停止 / 半路断链）统一在 _wait_task 里判定并只输出一句，
                # 这里不再打日志，避免结尾出现两条意思重叠的话。
                return
            if not msg.startswith("Node."):
                return
            parts = msg.split(".")
            if len(parts) != 3:
                return
            name = details.get("name") or ""
            focus = details.get("focus") or ""
            node_id = details.get("node_id")
            if focus:
                if node_id != self._last_focus_node:
                    self._last_focus_node = node_id
                    self._emit_focus(focus)
            elif parts[2] == "Starting" and name:
                self._emit_focus(self._node_focus(name) or f"→ {name}", level="node", follow=False)
        except Exception:
            pass

    # ==================== 拟人节奏（防封号） ====================
    # MaaFramework 的 pre_delay / post_delay 只认整数，没有「区间」写法，
    # 所以每轮开跑前现算一份随机 override：每个点击节点的等待时间和落点都不一样，
    # 不会出现「每隔 200ms 精准点一下」这种机器节奏。
    HUMAN_MODE = True
    # PR11：拟人化节奏参数回退旧版 v3.2.18 口径（更保守、更慢），供原作者决定是否接受。
    # 新版 v3.4.1 把节奏调快（PRE 0.65~1.15→0.80~1.55、EXTRA 0~140→0~260、
    # NAP 700~1700→900~2600、WARMUP 0.6~1.6→0.8~2.4 等），这里恢复旧版值。
    HUMAN_PRE = (0.65, 1.15)      # pre_delay 抖动系数
    HUMAN_POST = (0.65, 1.20)     # post_delay 抖动系数
    HUMAN_EXTRA = (0, 140)        # 每次额外随机毫秒
    HUMAN_NAP_HIT = 0.03          # 3% 的节点被塞一次「走神」停顿
    HUMAN_NAP = (700, 1700)       # 走神时长
    HUMAN_OFFSET = 3              # 落点抖动半径（1280x720 画布像素）
    HUMAN_WARMUP = (0.6, 1.6)     # 开跑前的犹豫时间

    def _humanize(self, override: Dict[str, Any]) -> Dict[str, Any]:
        """给这一轮每个动作节点换上一套不重复的节奏和落点。"""
        if not self.HUMAN_MODE or not self.resource:
            return override or {}
        out: Dict[str, Any] = {
            k: (dict(v) if isinstance(v, dict) else v) for k, v in (override or {}).items()
        }
        nodes = list(getattr(self.resource, "node_list", None) or [])
        if not nodes:
            return out
        touched = 0
        for name in nodes:
            try:
                node = self.resource.get_node_data(name) or {}
            except Exception:  # noqa: BLE001
                continue
            action = node.get("action") or {}
            kind = action.get("type") or "DoNothing"
            # 纯路由节点（没有动作）不加延迟，否则会把识别循环拖慢
            if kind == "DoNothing":
                continue
            patch = out.setdefault(name, {})
            if not isinstance(patch, dict):
                continue
            pre = _as_int(node.get("pre_delay"), 200)
            post = _as_int(node.get("post_delay"), 200)
            if "pre_delay" not in patch:
                patch["pre_delay"] = _clamp(
                    int(pre * random.uniform(*self.HUMAN_PRE) + random.uniform(*self.HUMAN_EXTRA)), 60, 6000
                )
            if "post_delay" not in patch:
                new_post = int(post * random.uniform(*self.HUMAN_POST) + random.uniform(*self.HUMAN_EXTRA))
                if random.random() < self.HUMAN_NAP_HIT:
                    new_post += random.randint(*self.HUMAN_NAP)
                patch["post_delay"] = _clamp(new_post, 120, 9000)
            # 落点抖动：target_offset 是在识别框基础上做的偏移，框架会在扩出来的
            # 小矩形里随机挑一点，等于人手每次都差几个像素
            if kind == "Click" and "action" not in patch:
                r = self.HUMAN_OFFSET
                patch["action"] = {
                    "param": {
                        "target_offset": [
                            random.randint(-r, r),
                            random.randint(-r, r),
                            random.randint(0, r * 2),
                            random.randint(0, r * 2),
                        ]
                    }
                }
            touched += 1
        self.log(f"拟人模式：{touched} 个动作节点的间隔/落点已随机化", "info")
        return out

    def _guard_endless_popups(self, override):
        # JumpBack 让原节点重新截图选路，保留各阶段自己的 next 和用户覆盖。
        guard = "千里处理邀请和金兰"
        out = dict(override)
        out[guard] = {
            "recognition": {"type": "Custom", "param": {"custom_recognition": "endless_popup"}},
            "action": {"type": "Custom", "param": {"custom_action": "handle_endless_popup"}},
            "pre_delay": 0, "post_delay": 300,
        }
        for name in self.resource.node_list:
            patch = out.get(name, {})
            node = self.resource.get_node_data(name) or {}
            routes = patch.get("next", node.get("next"))
            if routes:
                out[name] = {**patch, "next": ["[JumpBack]" + guard, *routes]}
        return out

    def run_task(self, entry: str, override: Dict[str, Any]) -> bool:
        if not self._agent_lock.acquire(blocking=False):
            self.log("自定义动作环境正在重建中，请等重载完成后再点开始", "warn")
            return False
        try:
            try:
                if self.restarting_agent:
                    self.log("自定义动作环境正在重建中，请稍候", "warn")
                    return False
                if self.running:
                    self.log("已有任务在运行", "warn")
                    return False
                if not self.ensure_tasker():
                    return False
                self.running = True
            finally:
                self._agent_lock.release()
        except Exception as exc:  # noqa: BLE001
            self.running = False
            self.set_state(STATE_READY, "就绪")
            self.log(f"启动任务失败：{exc}", "error")
            return False
        try:
            self.stopping = False
            self.manual_stop = False
            self._clear_manual_stop()
            self._agent_stop_flag(False)
            self._restart_cancel.clear()
            self._last_focus_node = None
            self._last_focus_text = ""
            self._last_focus_time = 0.0
            self._recent_nodes = []
            self._focus_seen.clear()
            self._battle_auto_waiting = False
            self._last_entry = entry
            self._last_override = dict(override or {})
            override = self._humanize(override)
            if entry == "千里总入口":
                override = self._guard_endless_popups(override)
            self.set_state(STATE_RUNNING, "运行中")
            self.log(f"启动任务 {entry}，覆盖 {len(override)} 个节点")
            if self.HUMAN_MODE:
                time.sleep(random.uniform(*self.HUMAN_WARMUP))
                if self.stopping:
                    self.running = False
                    self.stopping = False
                    self.set_state(STATE_READY, "就绪")
                    self.log("已取消启动", "warn")
                    return False
            job = self.tasker.post_task(entry, override)
            self._task_id = job.job_id
        except Exception as exc:  # noqa: BLE001
            self.running = False
            self.set_state(STATE_READY, "就绪")
            self.log(f"启动任务失败：{exc}", "error")
            return False

        threading.Thread(target=self._watch_nodes, args=(job.job_id,), daemon=True).start()
        threading.Thread(target=self._wait_task, args=(job,), daemon=True).start()
        return True

    def _node_focus(self, name: str) -> str:
        if not self.resource or not name:
            return ""
        try:
            data = self.resource.get_node_data(name) or {}
            return str(data.get("focus") or "")
        except Exception:
            return ""

    # 同一条提示的节流窗口（秒）。托管/等结算这类循环节点 2~3 秒就命中一次，
    # 不节流日志会一直重复刷屏。
    FOCUS_THROTTLE = 20.0
    AUTO_WAIT_FOCUS = "⏳ 等待本场结束"
    BATTLE_POLL_FOCUS = "▶ 战斗中，接替操作"

    def _emit_focus(self, text: str, level: str = "focus", follow: bool = True) -> bool:
        """统一的节点提示出口。

        - pipeline 里把 focus 写成 "-" 表示这个节点纯轮询、不进日志
        - 同一条文案 FOCUS_THROTTLE 秒内只打一次
        - 已输出「⏳ 等待本场结束」后进入自动托管等待态：期间外层巡检反复命中
          「▶ 战斗中，接替操作」或再次报等待都不刷日志、不覆盖当前步骤；只有
          出现别的实质步骤（如结算、取消换手牌、重新开面板）才解除并正常提示
        """
        text = (text or "").strip()
        if not text or text == "-":
            return False
        if text == self.AUTO_WAIT_FOCUS:
            if self._battle_auto_waiting:
                return False
            self._battle_auto_waiting = True
        elif text == self.BATTLE_POLL_FOCUS:
            if self._battle_auto_waiting:
                return False
        elif not text.startswith("→ "):
            # 节点名兜底提示（→ 名称，follow=False）不算实质步骤变化
            self._battle_auto_waiting = False
        now = time.time()
        if now - self._focus_seen.get(text, 0.0) < self.FOCUS_THROTTLE:
            return False
        self._focus_seen[text] = now
        self._last_focus_text = text
        self._last_focus_time = now
        if follow:
            try:
                self._focus_cb(text)
            except Exception:
                pass
        self.log(text, level)
        return True

    def _remember_node(self, name: str):
        """记下最近走过的节点（最多留 8 个），中止时报给用户看。"""
        if not name:
            return
        self._recent_nodes.append(name)
        if len(self._recent_nodes) > 8:
            del self._recent_nodes[:-8]

    def _watch_nodes(self, task_id: int):
        """实时跟随执行节点，把 pipeline 里的 focus 文案推给界面。"""
        seen = 0
        while self.running:
            try:
                detail = self.tasker.get_task_detail(task_id) if self.tasker else None
                ids = list(getattr(detail, "node_id_list", []) or [])
                while seen < len(ids):
                    nd = self.tasker.get_node_detail(ids[seen])
                    seen += 1
                    if nd is None:
                        continue
                    name = getattr(nd, "name", "") or ""
                    focus = self._node_focus(name)
                    if focus:
                        self._remember_node(name)
                        self._emit_focus(focus)
                    elif name.strip():
                        # 空名字的节点（Maa 内部节点）以前也会 emit 成 "→"，
                        # 于是中止时「最后卡在：」后面一片空白
                        self._remember_node(name)
                        self._emit_focus(f"→ {name}", level="node", follow=False)
            except Exception:
                pass
            time.sleep(0.35)

    def _wait_task(self, job):
        ok = False
        stopped = False
        errored = False
        last = ""
        try:
            job.wait()
            ok = job.succeeded
        except Exception as exc:  # noqa: BLE001
            errored = True
            self.log(f"任务异常：{exc}", "error")
        finally:
            # stopping 必须在复位前取值，否则永远判断不出是不是手动停的
            stopped = self.stopping
            last = self._last_focus_text or ""
            self.running = False
            self.stopping = False
            self.set_state(STATE_READY, "就绪")
        if ok:
            self.restart_count = 0
            self._restart_times = []
            self._fail_since_selfheal = 0
            self.selfheal_count = 0
            self.restart_long_hits = 0
            self.log("任务结束：全部流程走完", "ok")
            self._beep()
            return
        if stopped:
            self.log(self.shutdown_reason or "任务已停止（手动）", "warn")
            self.shutdown_reason = ""
            return
        if errored:
            self._schedule_restart("任务异常")
            return
        self.log("任务中止：流程未走通", "warn")
        tail = (last or "").lstrip("▶◆◇⏳→ ")
        trail = " → ".join(self._recent_nodes[-3:]) if self._recent_nodes else ""
        if tail:
            self.log(f"最后卡在：{tail}", "warn")
        elif trail:
            self.log(f"最后卡在：{trail}", "warn")
        else:
            self.log("最后卡在：（没记录到节点名，看上面几条日志）", "warn")
        if trail and tail and trail.split(" → ")[-1] not in tail:
            self.log(f"前几步：{trail}", "warn")
        self._schedule_restart("流程中断")

    def _beep(self):
        """跑完一轮给个响，挂机时不用一直盯着屏幕。"""
        if not self.sound_on_done:
            return
        try:
            import winsound

            winsound.PlaySound("SystemAsterisk", winsound.SND_ALIAS | winsound.SND_ASYNC)
        except Exception:
            pass

    def _wait_cancel(self, seconds: float) -> bool:
        end = time.time() + seconds
        while time.time() < end:
            if self._restart_cancel.is_set():
                return True
            time.sleep(0.2)
        return False

    def _schedule_restart(self, reason: str = ""):
        """挂机兜底：任务自己断了就等一会儿重连重开，跑通一轮后计数清零。"""
        if self.manual_stop:
            self.log("手动停止过 → 不再自动重启", "warn")
            return
        if not self.auto_restart or not self._last_entry:
            return
        # 只累计 10 分钟窗口内的重启：稳定运行超过 10 分钟后旧记录自然过期，计数静默清零
        now = time.time()
        self._restart_times = [t for t in self._restart_times if now - t <= 600.0]
        self.restart_count = len(self._restart_times)
        if self.restart_count >= self.restart_max:
            # 智能重启（含中途穿插的内置脱困后重试）累计达到 restart_max 次仍未走通 → 重启整个助手
            self.log(
                f"智能重启：连试 {self.restart_max} 次仍未走通"
                " → 重启助手并重挂千里",
                "error",
            )
            self.restart_count = 0
            self._restart_times = []
            self._fail_since_selfheal = 0
            self.restart_long_hits += 1
            self._trigger_full_restart(f"智能重启无效（连试 {self.restart_max} 次未走通）"
                                       + (f"：{reason}" if reason else ""))
            return

        # 内置脱困挂在智能重启节奏上：智能重启累计失败满 selfheal_after 次 → 先尝试一次内置脱困再重挂原任务
        # （不占 restartMax 的智能重启名额；跑通一轮后 _fail_since_selfheal 清零重新累计）
        self._fail_since_selfheal += 1
        sh_after = max(1, min(99, int(self.selfheal_after)))
        if self.selfheal_enabled and self._fail_since_selfheal >= sh_after:
            self._fail_since_selfheal = 0
            self.log(
                f"智能重启累计失败 {sh_after} 次 → 先尝试一次「内置脱困」再重挂原任务"
                f"（已占用智能重启 {self.restart_count}/{self.restart_max} 次）",
                "warn",
            )
            threading.Thread(target=self._selfheal_then_resume, daemon=True).start()
            return

        self.restart_count += 1
        self._restart_times.append(now)
        attempt = self.restart_count
        delay = max(3, int(self.restart_delay))
        self.log(f"智能重启：{delay} 秒后第 {attempt}/{self.restart_max} 次重试", "warn")
        # 智能重启计数器从 0 变 1（短时间窗口内第一次触发智能重启）时导出日志与截图
        if attempt == 1:
            threading.Thread(target=self._archive_first_restart,
                             args=(reason or "流程中断",), daemon=True).start()
        def worker():
            if self._wait_cancel(delay):
                self.log("智能重启：已取消", "warn")
                return
            if self.running or self._restart_cancel.is_set():
                return
            if not self.device_ok:
                self.log("智能重启：设备掉线，正在重连…", "warn")
                try:
                    if self.profile and self.connect(self.profile):
                        self.log("智能重启：设备已重连", "ok")
                except Exception as exc:  # noqa: BLE001
                    self.log(f"智能重启：重连异常 {exc}", "error")
                if self.running:
                    return
                if not self.device_ok:
                    self.log("智能重启：设备仍不可用，稍后再试", "warn")
                    self._schedule_restart("重连失败")
                    return
            self.log("智能重启：重新启动任务", "warn")
            self.run_task(self._last_entry, self._last_override)

        threading.Thread(target=worker, daemon=True).start()

    def _archive_first_restart(self, reason: str):
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "self_restart_helper", os.path.join(ROOT, "studio", "self_restart.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            note = mod.archive_stuck_logs(reason, "首次智能重启")
            if note:
                self.log(f"首次智能重启已导出日志与截图：{os.path.dirname(note)}", "warn")
        except Exception as exc:  # noqa: BLE001
            self.log(f"首次智能重启导出日志失败（不影响重启）：{exc}", "warn")

    def _selfheal_then_resume(self):
        """智能重启失败满设定次数后调用：单次跑一遍「内置脱困」，结束后重挂原任务。

        不走 run_task 跑脱困节点本身，避免脱困失败又连锁触发 _schedule_restart；
        用 tasker.post_task 同步等待这一次脱困执行完，再交回原任务入口继续智能重启计数。
        """
        saved_entry, saved_override = self._last_entry, dict(self._last_override or {})
        if self._wait_cancel(2.0) or self.manual_stop or self._restart_cancel.is_set():
            return
        if self.running:
            return
        try:
            if not self.ensure_tasker() or not self.tasker:
                self.log("内置脱困：tasker 不可用，跳过本次脱困直接重挂原任务", "error")
            else:
                self.selfheal_count += 1
                self.running = True
                self.stopping = False
                self.manual_stop = False
                self._agent_stop_flag(False)
                self.set_state(STATE_RUNNING, "内置脱困中")
                self.log("内置脱困：开始识别并尝试处理当前异常面板（单次执行）", "warn")
                job = self.tasker.post_task("通用面板自愈", {"通用面板自愈": {"next": []}})
                job.wait()
                done_ok = bool(job.succeeded)
                self.log(f"内置脱困：本次结束（识别{'已命中并处理' if done_ok else '未命中，当前画面无需脱困'}）", "warn")
        except Exception as exc:  # noqa: BLE001
            self.log(f"内置脱困：执行异常 {exc}（忽略，继续重挂原任务）", "error")
        finally:
            self.running = False
            if not self.manual_stop:
                self.set_state(STATE_READY, "就绪")

        if self.manual_stop or self._restart_cancel.is_set() or self.running:
            return
        time.sleep(2.0)
        if self.manual_stop or self.running:
            return
        self._last_entry, self._last_override = saved_entry, saved_override
        self.log(f"内置脱困后重挂原任务：{saved_entry}（继续累计智能重启失败次数）", "warn")
        self.run_task(saved_entry, saved_override)

    # 2026-12-01：agent 子进程里的 custom action 收到 stop 不会立刻退出
    # （它只是一段普通 Python 函数），标志文件让它在下一个动作间隔就掀桌子。
    AGENT_STOP_FLAG = os.path.join(ROOT, "agent", "_stop.flag")

    def _agent_stop_flag(self, on: bool):
        try:
            if on:
                with open(self.AGENT_STOP_FLAG, "w", encoding="utf-8") as fp:
                    fp.write("stop")
            elif os.path.exists(self.AGENT_STOP_FLAG):
                os.remove(self.AGENT_STOP_FLAG)
        except Exception as exc:  # noqa: BLE001
            self.log(f"停止标志写入失败：{exc}", "warn")

    def stop_task(self):
        self._restart_cancel.set()
        # 手动停止 = 用户意图，之后一律不许自动拉起；同时叫 agent 立刻收手
        self.manual_stop = True
        self._agent_stop_flag(True)
        if not self.tasker:
            return
        if not self.running:
            # 还在智能重启的倒计时里，点停止就只取消重试
            if self.restart_count:
                self.log("已取消智能重启", "warn")
            self.set_state(STATE_READY, "就绪")
            return
        self.stopping = True
        self.set_state(STATE_STOPPING, "正在停止…")
        self.log("请求停止任务", "warn")
        try:
            self.tasker.post_stop()
        except Exception as exc:  # noqa: BLE001
            self.log(f"停止失败：{exc}", "error")

    # ------------------------------------------------------------ 重启助手
    @staticmethod
    def _clean_env():
        """去掉宿主注入的环境变量（否则可能带出多余的浏览器窗口）。"""
        keep = ("SystemRoot", "WINDIR", "TEMP", "TMP", "PATH", "COMSPEC",
                "APPDATA", "LOCALAPPDATA", "USERPROFILE", "ProgramData", "USERNAME")
        env = {k: os.environ[k] for k in keep if k in os.environ}
        sysroot = os.environ.get("SystemRoot", r"C:\Windows")
        env["PATH"] = (sysroot + r"\system32;" + sysroot + r";" + sysroot + r"\System32\Wbem;"
                       + sysroot + r"\System32\WindowsPowerShell\v1.0")
        env["COMSPEC"] = os.path.join(sysroot, "system32", "cmd.exe")
        return env

    def _spawn_restarter(self, task: str) -> bool:
        """拉起独立重启器并短时自检：重启器第一行就会写 self_restart.log。

        2026-12-26 07:58 实机：Popen 没报错但重启器静默没执行，self_restart.log 无新行，
        pending 标记又一直为 True，导致接下来 50 分钟画面静止也不再触发重启助手。
        这里等 3 秒确认日志确实更新，否则由调用方重试 / 复位标记。
        """
        log_path = os.path.join(ROOT, "agent", "logs", "self_restart.log")
        try:
            before = os.path.getmtime(log_path) if os.path.isfile(log_path) else 0.0
        except OSError:
            before = 0.0
        try:
            helper = os.path.join(ROOT, "studio", "self_restart.py")
            flags = 0
            if os.name == "nt":
                # 不用 DETACHED_PROCESS：部分宿主会对脱离进程树的子进程挂起；
                # 独立进程组 + DEVNULL 已足够在 studio 退出后继续存活
                flags = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(
                [os.path.join(ROOT, "python", "python.exe"), "-u", helper, task],
                cwd=ROOT, env=self._clean_env(), creationflags=flags,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception as exc:  # noqa: BLE001
            self.log(f"重启助手：重启器拉起失败 {exc}", "error")
            return False
        for _ in range(12):
            time.sleep(0.25)
            try:
                if os.path.isfile(log_path) and os.path.getmtime(log_path) > before:
                    return True
            except OSError:
                pass
        return False

    def _full_restart_task(self) -> str:
        """_last_entry 是 pipeline 入口（如「千里总入口」），不是 start_daily 的任务名。"""
        task = self._last_entry or "无尽千里单骑"
        if task == "千里总入口":
            return "无尽千里单骑"
        try:
            with open(os.path.join(ROOT, "studio", "profile.json"), encoding="utf-8-sig") as f:
                names = set((json.load(f).get("values") or {}).keys())
            if task in names:
                return task
        except Exception:  # noqa: BLE001
            pass
        return "无尽千里单骑"

    def _trigger_full_restart(self, reason: str):
        """拉起独立重启器：退出助手 -> 重起服务 -> 重连设备 -> 重挂任务。"""
        if self._full_restart_pending or self.manual_stop:
            return
        self._full_restart_pending = True
        self._full_restart_at = time.time()
        self._fail_since_selfheal = 0
        self.selfheal_count = 0
        self.log(f"重启助手：{reason} → 重启并重挂任务", "error")
        # 重启前归档卡住现场日志，方便用户打包提交 bug
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "self_restart_helper", os.path.join(ROOT, "studio", "self_restart.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            note = mod.archive_stuck_logs(reason, "重启助手")
            if note:
                self.log(f"已归档卡住现场日志：{note}", "warn")
        except Exception as exc:  # noqa: BLE001
            self.log(f"卡住现场日志归档失败：{exc}", "warn")
        task = self._full_restart_task()
        if self._spawn_restarter(task):
            return
        self.log("重启助手：重启器 3s 内未写日志（静默失败），重试一次", "error")
        if self._spawn_restarter(task):
            return
        self.log("重启助手：重启器重试仍无响应，复位标记等待下次触发", "error")
        self._full_restart_pending = False

    def _check_frozen(self, img):
        """画面连续 5 分钟无实质变化即触发重启助手（复用已有的截图循环）。"""
        now = time.time()
        if self._full_restart_pending:
            # 重启器已接管：若超过 3 分钟仍没写下第一行日志且无 flag，判定静默失败，允许重新触发
            log_path = os.path.join(ROOT, "agent", "logs", "self_restart.log")
            flag = os.path.join(ROOT, "tools", "tmp", "self_restarting.flag")
            started = False
            try:
                started = (os.path.isfile(log_path)
                           and os.path.getmtime(log_path) >= self._full_restart_at - 1)
            except OSError:
                pass
            if now - self._full_restart_at >= 180 and not started and not os.path.exists(flag):
                self.log("重启助手：上次重启器静默失败，复位并重新触发", "error")
                self._full_restart_pending = False
            else:
                self._frame_anchor = None
                self._frame_static_since = 0.0
                return
        if not self.running or self.manual_stop:
            self._frame_anchor = None
            self._frame_static_since = 0.0
            return
        try:
            small = img[::20, ::20]
            if small.ndim == 3:
                small = small.mean(axis=2)
            sig = small.astype("float32")
        except Exception:
            return
        if self._frame_anchor is None or sig.shape != self._frame_anchor.shape:
            self._frame_anchor = sig
            self._frame_static_since = now
            return
        diff = abs(sig - self._frame_anchor)
        if diff.mean() >= 2.0 or (diff > 16).mean() * 100 >= 2.5:
            self._frame_anchor = sig
            self._frame_static_since = now
            self._frozen_selfheal_hits = 0
            return
        if self._frame_static_since and now - self._frame_static_since >= self.FROZEN_LIMIT:
            if self.selfheal_enabled and self._frozen_selfheal_hits < 2:
                self._frozen_selfheal()
                return
            self._trigger_full_restart(f"画面静止 {int(now - self._frame_static_since)}s")

    def _frozen_selfheal(self):
        """画面静止先走「内置脱困」再重挂原任务，不直接重启助手。

        2026-12-28 复盘：300s 看门狗原来直接 _trigger_full_restart，完全绕过
        selfhealAfter 配置的内置脱困；即使内置了「点击空白处关闭」兜底也永远轮不到执行。
        这里非手动地中止卡住的任务 → 单次跑内置脱困 → 重挂原任务；连续 2 次
        脱困后画面仍静止，才退回重启助手。
        """
        self._frozen_selfheal_hits += 1
        self.log(
            f"画面静止 {int(self.FROZEN_LIMIT)}s → 先执行内置脱困"
            f"（第 {self._frozen_selfheal_hits}/2 次，不直接重启助手）",
            "warn",
        )
        self._frame_anchor = None
        self._frame_static_since = 0.0

        def worker():
            if self.manual_stop or not self.running:
                return
            self.stopping = True
            self.shutdown_reason = "画面静止 → 执行内置脱困"
            self.set_state(STATE_STOPPING, "正在停止卡住的任务…")
            try:
                if self.tasker:
                    self.tasker.post_stop()
            except Exception:  # noqa: BLE001
                pass
            for _ in range(40):
                if not self.running or self.manual_stop:
                    break
                time.sleep(0.25)
            if self.manual_stop or self.running:
                return
            self._selfheal_then_resume()

        threading.Thread(target=worker, daemon=True).start()

    # 2026-12-01：agent 子进程里的 custom action 收到 stop 不会立刻退出
    # （它只是一段普通 Python 函数），标志文件让它在下一个动作间隔就掀桌子。
    AGENT_STOP_FLAG = os.path.join(ROOT, "agent", "_stop.flag")

    def _agent_stop_flag(self, on: bool):
        try:
            if on:
                with open(self.AGENT_STOP_FLAG, "w", encoding="utf-8") as fp:
                    fp.write("stop")
            elif os.path.exists(self.AGENT_STOP_FLAG):
                os.remove(self.AGENT_STOP_FLAG)
        except Exception as exc:  # noqa: BLE001
            self.log(f"停止标志写入失败：{exc}", "warn")

    # 2026-12-15：把「用户手动停止」落一个戳文件，看门狗看到它就不自动拉起任务
    # （12-15 20:37 用户手动停了想自己玩，看门狗 2 分钟后又把千里拉起来抢操作）。
    MANUAL_STOP_FILE = os.path.join(ROOT, "tools", "tmp", "manual_stop.json")

    def _mark_manual_stop(self):
        try:
            os.makedirs(os.path.dirname(self.MANUAL_STOP_FILE), exist_ok=True)
            with open(self.MANUAL_STOP_FILE, "w", encoding="utf-8") as fp:
                json.dump({"ts": time.time(), "entry": self._last_entry or ""}, fp)
        except Exception:
            pass

    def _clear_manual_stop(self):
        try:
            if os.path.exists(self.MANUAL_STOP_FILE):
                os.remove(self.MANUAL_STOP_FILE)
        except Exception:
            pass

    def stop_task(self):
        self._restart_cancel.set()
        # 手动停止 = 用户意图，之后一律不许自动拉起；同时叫 agent 立刻收手
        self.manual_stop = True
        self._mark_manual_stop()
        self._agent_stop_flag(True)
        if not self.tasker:
            return
        if not self.running:
            # 还在智能重启的倒计时里，点停止就只取消重试
            if self.restart_count:
                self.log("已取消智能重启", "warn")
            self.set_state(STATE_READY, "就绪")
            return
        self.stopping = True
        self.set_state(STATE_STOPPING, "正在停止…")
        self.log("请求停止任务", "warn")
        try:
            self.tasker.post_stop()
        except Exception as exc:  # noqa: BLE001
            self.log(f"停止失败：{exc}", "error")

    # -------------------------------------------------------- 手动重载三件套
    def restart_agent_stack(self) -> Dict[str, Any]:
        """仅在空闲时重建 resource + agent + tasker 三件套（方案 C）。

        - 平时「停止 → 开始」完全不走这里，保持常驻复用、零冷启动；
        - 模拟器连接 controller 不动、不重连，MuMu 游戏不受影响；
        - 新 resource 先在局部变量预加载成功后才拆旧三件套：若 pipeline JSON
          有语法错误，旧进程环境原样保留，还能继续跑；
        - 全程持有 _agent_lock（非阻塞抢锁），与 run_task 互斥，杜绝重建途中开跑。
        """
        if not self._agent_lock.acquire(blocking=False):
            return {"ok": False, "msg": "自定义动作环境正在重建或启动中，请稍候"}
        try:
            if self.running or self.stopping or self.state in (STATE_RUNNING, STATE_STOPPING):
                return {"ok": False, "msg": "任务正在运行或停止中，请先停止并等它完全停下"}
            try:
                if self.tasker is not None and self.tasker.running:
                    return {"ok": False, "msg": "任务引擎仍有节点在执行，请等几秒再试"}
            except Exception:
                pass
            if not self.device_ok or self.controller is None:
                return {"ok": False, "msg": "设备未连接，请先连接设备后再重载"}

            self.restarting_agent = True
            t0 = time.time()
            # 取消可能还在倒计时的智能重启，防止重建途中被后台 worker 拉起任务
            self._restart_cancel.set()
            if self.restart_count:
                self.log("已取消待执行的智能重启倒计时", "info")
            self.log("开始重建 resource + agent + tasker（模拟器连接保持不变）…", "warn")

            # 1) 预加载新 resource（失败则不拆旧环境，直接返回）
            new_resource = Resource()
            bundle_job = new_resource.post_bundle(os.path.join(self.root, "resource"))
            bundle_job.wait()
            if not bundle_job.succeeded:
                self.log("新 resource 加载失败（pipeline 可能有语法错误），旧环境已保留未动", "error")
                return {"ok": False, "msg": "资源包加载失败，请检查 pipeline 配置；原环境未受影响，仍可正常使用"}

            # 2) 拆旧 tasker：清掉回调与缓存引用，避免旧通知打进来
            old_tasker = self.tasker
            self.tasker = None
            if old_tasker is not None:
                for fn_name in ("clear_sinks", "clear_context_sinks"):
                    try:
                        getattr(old_tasker, fn_name)()
                    except Exception:
                        pass

            # 3) 拆旧 agent：先断开 client（子线程限时等，防 C++ 调用卡住），再确保子进程退出。
            #    _pump_agent_output 退出循环末尾只在 self.running 为真时才报「进程崩溃」，
            #    此处已确认不在运行态，所以旧进程退出不会触发 _stop_on_bug。
            old_agent = self.agent
            self.agent = None
            if old_agent is not None:
                try:
                    th = threading.Thread(target=old_agent.disconnect, daemon=True)
                    th.start()
                    th.join(5.0)
                except Exception:
                    pass
            old_proc = self.agent_proc
            self.agent_proc = None
            if old_proc is not None and old_proc.poll() is None:
                try:
                    old_proc.wait(timeout=5)
                except Exception:
                    try:
                        old_proc.terminate()
                        old_proc.wait(timeout=5)
                    except Exception:
                        try:
                            old_proc.kill()
                        except Exception:
                            pass
            self.resource = new_resource

            # 4) 建新 agent（复用 start_agent 原流程：新子进程、新 bind、握手）
            if not self.start_agent():
                self.log("新自定义动作进程未能就绪：可再次点击「重载动作」重试，或查看上方报错", "error")
                return {"ok": False, "msg": "新 agent 启动失败，请查看日志（可直接再点一次重载动作）"}

            # 5) 建新 tasker（复用 ensure_tasker：绑新 resource + 当前 controller + sink）
            if not self.ensure_tasker():
                self.log("新 Tasker 创建失败：请查看日志", "error")
                return {"ok": False, "msg": "新 Tasker 创建失败，请查看日志"}

            self._agent_stop_flag(False)
            cost = time.time() - t0
            pid = self.agent_proc.pid if self.agent_proc else None
            self.log(
                f"重建完成（耗时 {cost:.1f}s）：新 agent/main.py 与 pipeline 已加载，"
                f"新进程 pid={pid} 已待命，可直接点开始任务",
                "ok",
            )
            return {"ok": True, "msg": "重建完成", "pid": pid}
        except Exception as exc:  # noqa: BLE001
            self.log(f"重建自定义动作环境异常：{type(exc).__name__}: {exc}", "error")
            return {"ok": False, "msg": f"重建异常：{exc}"}
        finally:
            self.restarting_agent = False
            self._agent_lock.release()

    # ---------------------------------------------------------------- 截图
    def _start_frame_loop(self):
        if self._frame_thread and self._frame_thread.is_alive():
            return
        self._frame_stop.clear()
        self._frame_thread = threading.Thread(target=self._frame_loop, daemon=True)
        self._frame_thread.start()

    def _adb_grab_frame(self):
        """任务运行中给预览用的截图：直接起 adb 进程取图，绕开 Maa AdbController。

        2026-12-30：pythonw 三次原生崩溃（0xc0000409 / ucrtbase，12-27 10:18、12-29 17:23、12-30 14:09）
        全都发生在「进入战斗」后十几秒，正是 tasker 高频截图 + 预览线程每 0.45s 对同一个
        AdbController 并发 post_screencap、并读取 cached_image 的时刻（cached_image 是原生内存，
        被下一次截图重新分配后 cv2.imencode 读到脏内存 → 堆损坏直接 fastfail）。
        所以：任务运行/停止期间不再碰 controller，预览改走独立 adb 进程，两边彻底隔离。
        """
        p = self.profile
        if not p or not p.adb_path or not p.serial:
            return None
        now = time.time()
        if now - getattr(self, "_adb_frame_t", 0.0) < 0.9:
            return None
        self._adb_frame_t = now
        try:
            raw = subprocess.run(
                [p.adb_path, "-s", p.serial, "exec-out", "screencap", "-p"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout
            if not raw:
                return None
            import cv2  # noqa: PLC0415
            import numpy as np  # noqa: PLC0415
            buf = np.frombuffer(raw, dtype=np.uint8)
            if not buf.size:
                return None
            return cv2.imdecode(buf, cv2.IMREAD_COLOR)
        except Exception:
            return None

    def _frame_loop(self):
        while not self._frame_stop.is_set():
            if self.controller and self.device_ok:
                try:
                    img = None
                    if self.running or self.stopping:
                        img = self._adb_grab_frame()
                    else:
                        job = self.controller.post_screencap()
                        job.wait()
                        if job.succeeded:
                            img = self.controller.cached_image
                            if img is not None:
                                img = img.copy()      # 立刻拷走，别留原生内存视图
                    if img is not None:
                        h, w = img.shape[0], img.shape[1]
                        if (w, h) != self.resolution:
                            self.resolution = (w, h)
                            self._device_cb(True, f"{self.controller.uuid or ''} · {w}x{h}")
                        self._frame_cb(img)
                        self._check_frozen(img)
                except Exception:
                    pass
            self._frame_stop.wait(0.45)

    def snapshot(self):
        if not self.controller or not self.device_ok:
            return None
        if self.running or self.stopping:
            return self._adb_grab_frame()
        try:
            job = self.controller.post_screencap()
            job.wait()
            img = self.controller.cached_image
            return img.copy() if img is not None else None
        except Exception:
            return None

    # -------------------------------------------------------------- 关闭
    def shutdown(self, reason: str = ""):
        if reason:
            try:
                self.log(reason, "warn")
            except Exception:
                pass
        self._frame_stop.set()
        try:
            if self.tasker and self.running:
                self.stopping = True
                self.tasker.post_stop()
        except Exception:
            pass
        try:
            if self.agent:
                self.agent.disconnect()
        except Exception:
            pass
        try:
            if self.agent_proc and self.agent_proc.poll() is None:
                self.agent_proc.terminate()
        except Exception:
            pass
