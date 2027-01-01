"""名将杀助手 · 本地服务

只用标准库：HTTP + SSE 推日志、/api/frame 出实时画面。
界面在 studio/web 下，用 Edge 应用模式打开，看起来就是独立客户端。
"""

from __future__ import annotations

import ast
import base64
import binascii
import contextlib
import hashlib
import inspect
import io
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import traceback
import uuid
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOOT_LOG = os.path.join(ROOT, "tools", "tmp", "studio_boot.log")


def boot_log(msg: str) -> None:
    """启动阶段写盘。pythonw 没有控制台，出事时这里是唯一的证据。"""
    try:
        os.makedirs(os.path.dirname(BOOT_LOG), exist_ok=True)
        if os.path.exists(BOOT_LOG) and os.path.getsize(BOOT_LOG) > 512 * 1024:
            os.replace(BOOT_LOG, BOOT_LOG + ".1")
        with open(BOOT_LOG, "a", encoding="utf-8") as fp:
            fp.write("%s [%d] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), os.getpid(), msg))
    except Exception:
        pass


STUDIO = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(STUDIO, "web")
PROFILE_PATH = os.path.join(STUDIO, "profile.json")
PICK_SCRIPT = os.path.join(ROOT, "tools", "overlay_win.py")
WINRATE_SRC = os.path.join(ROOT, "resource", "winrate_src.json")
# 2026-12 官方胜率专题改网页接口版：wr_api.py 直接读 actapi.ztgame.com（几秒钟，不用 OCR）
WR_SCRIPT = os.path.join(ROOT, "tools", "wr_api.py")
WR_SCRIPT_OLD = os.path.join(ROOT, "tools", "wr_update.py")
WR_LOG = os.path.join(ROOT, "tools", "tmp", "wr_update.log")
WINRATE_DEFAULT = {
    "link": "https://mjs.ztgame.com/act/wjsl/",
    "file": "resource/归隐名单及胜率表.xlsx",
}

CREATE_NO_WINDOW = 0x08000000

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if STUDIO not in sys.path:
    sys.path.insert(0, STUDIO)

import cv2  # noqa: E402

from core.backend import MaaBackend, DeviceProfile  # noqa: E402
from core.options import Interface  # noqa: E402
from weights import (  # noqa: E402
    DEFAULT_WEIGHTS, WEIGHTS_META, load_presets, load_weights,
    preset_apply, preset_delete, preset_save, reset_weights, save_weights,
)
import scoreboard as SB  # noqa: E402  （千里选点偏好：读写《赠礼节点选择评分表.xlsx》）
import event_option_prefs as EP  # noqa: E402  （事件选项偏好：预设选项评分=100）


def _now() -> str:
    return time.strftime("%H:%M:%S")


SELFHEAL_RULES_FILE = os.path.join(ROOT, "agent", "selfheal_rules.json")
SELFHEAL_DEFAULT_RULES = [
    {"name": "十常侍蛊惑", "all_of": ["蛊惑"], "action": "handle_ten_reward"},
]


def _selfheal_action_names() -> list:
    try:
        import glob as _glob
        texts = "\n".join(open(fp, encoding="utf-8").read() for fp in _glob.glob(os.path.join(ROOT, "agent", "modules", "*.py")))
        return sorted(set(re.findall(r'@AgentServer\.custom_action\(\s*["\']([A-Za-z0-9_]+)["\']', texts)))
    except Exception:
        return []


def _selfheal_rules_state() -> dict:
    rules = None
    if os.path.isfile(SELFHEAL_RULES_FILE):
        try:
            data = json.loads(open(SELFHEAL_RULES_FILE, encoding="utf-8-sig").read())
            if isinstance(data, dict):
                data = data.get("rules")
            if isinstance(data, list):
                rules = data
        except Exception:
            pass
    if rules is None:
        rules = [dict(r, all_of=list(r["all_of"])) for r in SELFHEAL_DEFAULT_RULES]
    return {"ok": True, "rules": rules, "actions": _selfheal_action_names()}
def _selfheal_rules_save(body: dict) -> dict:
    if body.get("reset"):
        rules = [dict(r, all_of=list(r["all_of"])) for r in SELFHEAL_DEFAULT_RULES]
    else:
        raw = body.get("rules")
        if not isinstance(raw, list):
            raise ValueError("rules 必须是列表")
        if len(raw) > 50:
            raise ValueError("最多 50 条规则")
        rules = []
        for i, it in enumerate(raw, 1):
            if not isinstance(it, dict):
                raise ValueError(f"第 {i} 行格式不正确")
            name = str(it.get("name") or "").strip()
            kws = it.get("all_of") or []
            if isinstance(kws, str):
                kws = re.split(r"[,，、;；]+", kws)
            kws = list(dict.fromkeys(str(k).strip() for k in kws if str(k).strip()))
            action = str(it.get("action") or "").strip()
            if not name and not kws and not action:
                continue  # 整行全空的占位行直接忽略
            if not name or len(name) > 30:
                raise ValueError(f"第 {i} 行面板名为空或超过 30 字")
            if not kws:
                raise ValueError(f"第 {i} 行「{name}」关键词不能为空（多个用逗号分隔）")
            if not action or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", action):
                raise ValueError(f"第 {i} 行「{name}」处理方法要填 custom_action 名（英文标识符，如 handle_ten_reward）")
            rules.append({"name": name, "all_of": kws, "action": action})
    tmp = SELFHEAL_RULES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rules, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, SELFHEAL_RULES_FILE)
    out = _selfheal_rules_state()
    out["rules"] = rules
    return out

class Hub:
    """日志/事件总线：每个 SSE 客户端一个队列。"""

    def __init__(self):
        self.clients: list[queue.Queue] = []
        self.lock = threading.Lock()

    def add(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=600)
        with self.lock:
            self.clients.append(q)
        return q

    def drop(self, q: queue.Queue):
        with self.lock:
            if q in self.clients:
                self.clients.remove(q)

    def push(self, event: str, data: dict):
        payload = (event, data)
        with self.lock:
            for q in list(self.clients):
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    pass


class App:
    def __init__(self):
        self.hub = Hub()
        self.itf = Interface(os.path.join(ROOT, "interface.json"))
        self.backend = MaaBackend(
            ROOT,
            on_log=self._on_log,
            on_state=self._on_state,
            on_device=self._on_device,
            on_frame=self._on_frame,
            on_focus=self._on_focus,
        )
        self.profile = self.backend.load_profile()
        self.state = "idle"
        self.state_text = "未连接"
        self.step = "等待启动"
        self.device_ok = False
        self.device_text = "未连接"
        self.logs: deque = deque(maxlen=800)
        self.jpeg: bytes | None = None
        self.frame_seq = 0
        self.started_at = 0.0
        self.last_seen = time.time()      # 最后一次页面 bootstrap 的时间（判刷新 vs 关窗）
        self.current_task = ""
        self._order_params = {}
        self._persist_orders = False
        self.values: dict[str, dict[str, str]] = {}
        self._pick: subprocess.Popen | None = None
        self._pick_log = None
        self._wr: subprocess.Popen | None = None
        self._wr_phase = "idle"        # idle / scan / ready / apply / done / failed
        self._wr_auto = False          # update 模式：识别完自动接着写表
        self._wr_msg = ""
        self._wr_pos = 0
        self._load_profile()
        self.sync_score_table()

    # ------------------------------------------------------------ 持久化
    def score_values(self, task_name: str = SB.TASK_NAME) -> dict:
        """当前任务参数（interface 默认值 + profile 已保存值），供评分表同步/回显用。"""
        task = self.itf.task(task_name)
        vals = dict(self.itf.default_values(task)) if task else {}
        vals.update(self.values.get(task_name) or {})
        return vals

    def sync_score_table(self, values: dict | None = None):
        """把前台参数里的黑名单 / 优先名单 / 朏朏序列同步到评分表；失败只记日志不打断操作。"""
        try:
            vals = self.score_values() if values is None else values
            res = SB.sync_from_values(vals)
            ch = (res or {}).get("changed") or []
            if ch:
                self._on_log("info", "[评分表] 已同步：" + "；".join(ch[:6]) + ("…" if len(ch) > 6 else ""))
            return res
        except Exception as exc:  # noqa: BLE001
            try:
                self._on_log("warn", f"[评分表] 同步失败：{exc}")
            except Exception:
                pass
            return None

    def _load_profile(self):
        try:
            with open(PROFILE_PATH, "r", encoding="utf-8") as fp:
                data = json.load(fp)
        except Exception:
            data = {}
        dev = data.get("device")
        if dev:
            try:
                self.profile = DeviceProfile.from_dict(dev)
            except Exception:
                pass
        self.values = data.get("values", {}) or {}
        self._migrate_value_keys()
        self._apply_settings(data.get("settings") or {})

    # 任务改名、且新旧名字没有前缀关系时，靠这张表把旧键搬过来。
    # （「无尽千里单骑」不以「千里单骑」开头，_migrate_value_keys 的前缀规则认不出来）
    VALUE_ALIAS = {"无尽千里单骑": "千里单骑"}

    def _migrate_value_keys(self):
        """任务名带提示后缀后（如「每日日常（建议 WorkBuddy 托管）」），
        旧 profile 里的裸名键读不到 → 用户已保存的开关全部回落默认值。
        这里把裸名键并到完整任务名下，一次迁移，之后都按完整名读写。
        """
        tasks = getattr(self.itf, "tasks", []) or []
        for t in tasks:
            if t.name in self.values:
                continue
            alias = self.VALUE_ALIAS.get(t.name)
            if alias and alias in self.values:
                self.values[t.name] = self.values.pop(alias)
                continue
            for k in list(self.values.keys()):
                if k and k != t.name and t.name.startswith(k):
                    self.values[t.name] = self.values.pop(k)
                    break

    def _settings_for_save(self) -> dict:
        be = self.backend
        return {
            "autoRestart": bool(be.auto_restart),
            "restartMax": int(be.restart_max),
            "restartDelay": int(be.restart_delay),
            "soundOnDone": bool(be.sound_on_done),
            "selfhealEnabled": bool(getattr(be, "selfheal_enabled", True)),
            "selfhealAfter": int(getattr(be, "selfheal_after", 3)),
        }

    def _apply_settings(self, data: dict):
        be = self.backend
        try:
            if "autoRestart" in data:
                be.auto_restart = bool(data["autoRestart"])
            if "soundOnDone" in data:
                be.sound_on_done = bool(data["soundOnDone"])
            if "restartMax" in data:
                be.restart_max = max(1, min(99, int(data["restartMax"])))
            if "restartDelay" in data:
                be.restart_delay = max(3, min(600, int(data["restartDelay"])))
            if "selfhealEnabled" in data:
                be.selfheal_enabled = bool(data["selfhealEnabled"])
            if "selfhealAfter" in data:
                be.selfheal_after = max(1, min(99, int(data["selfhealAfter"])))
        except Exception:
            pass

    def settings_payload(self) -> dict:
        payload = self._settings_for_save()
        payload["restartCount"] = int(self.backend.restart_count)
        payload["selfhealCount"] = int(getattr(self.backend, "selfheal_count", 0))
        return payload

    def reload_interface(self):
        """重新读一遍 interface.json。改开关/顺序后调用，避免为了一行配置重启整个助手。"""
        try:
            self.itf = Interface(os.path.join(ROOT, "interface.json"))
            return True
        except Exception as e:                       # noqa: BLE001
            try:
                self._on_log("error", f"重载 interface.json 失败：{e}")
            except Exception:
                pass
            return False

    def update_settings(self, data: dict):
        self._apply_settings(data)
        self._save_profile()
        payload = self.settings_payload()
        self.hub.push("settings", payload)
        return payload

    def _save_profile(self):
        try:
            with open(PROFILE_PATH, "w", encoding="utf-8") as fp:
                json.dump(
                    {
                        "device": self.profile.to_dict(),
                        "values": self.values,
                        "settings": self._settings_for_save(),
                    },
                    fp,
                    ensure_ascii=False,
                    indent=2,
                )
        except Exception:
            pass

    # ------------------------------------------------------------ 回调
    def _on_log(self, level: str, text: str):
        # 只接受当前任务的进度。智能重启复用 _last_override 的嵌套参数。
        if text.startswith("[OrderUsage] "):
            parts = text.split()
            params = self._order_params
            if (len(parts) != 3 or parts[1] != params.get("order_run")
                    or not parts[2].isdigit() or not params.get("allow_orders")):
                return
            used = int(parts[2])
            if used < params.get("orders_used", 0):
                return
            params["orders_used"] = used
            limit = params["order_limit"]
            text = f"本次任务军令状已用额度 {used}/{limit} 张"
            if used >= limit:
                params["allow_orders"] = False
                text += "，已自动关闭允许使用军令状"
                level = "focus"
                if self._persist_orders:
                    self.values["无尽千里单骑"]["允许使用军令状"] = "No"
                    self._save_profile()
                    self.hub.push("ordersOff", {"task": "无尽千里单骑"})
        item = {"level": level, "text": text, "ts": _now()}
        self.logs.append(item)
        self.hub.push("log", item)
        # 2026-11-21 加：日志以前只存在内存环形里（120 条），过一夜就查不到
        # 「到底打了几局、每局死在第几层」。落一份每日文件，按天追加。
        try:
            day = time.strftime("%Y%m%d")
            if getattr(self, "_log_day", "") != day:
                self._log_day = day
                os.makedirs(os.path.join(STUDIO, "logs"), exist_ok=True)
            with open(
                os.path.join(STUDIO, "logs", f"run-{day}.log"),
                "a",
                encoding="utf-8",
            ) as fp:
                fp.write(f"[{item['ts']}] {level:<6s} {text}\n")
        except Exception:
            pass

    def _on_state(self, state: str, text: str):
        self.state = state
        if text:
            self.state_text = text
        self.hub.push("state", {"state": state, "text": self.state_text})
        # 状态一变动就把挂机计数带上，界面上的「已重试 N 次」才跟得上
        try:
            self.hub.push("settings", self.settings_payload())
        except Exception:
            pass

    def _on_device(self, ok: bool, text: str):
        self.device_ok = ok
        self.device_text = text
        self.hub.push(
            "device",
            {
                "ok": ok,
                "text": text,
                "resolution": list(self.backend.resolution),
            },
        )

    def _on_focus(self, text: str):
        self.step = text
        self.hub.push("step", {"text": text})

    def _on_frame(self, img):
        try:
            ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 72])
            if ok:
                self.jpeg = buf.tobytes()
                self.frame_seq += 1
        except Exception:
            pass

    # ------------------------------------------------------------ 序列化
    # 界面上想显示成「小分组」的选项（只在网页里画个标题，不影响 Maa 那边）
    # 2026-12-04 用户要求：每日日常按「商店」分区，一个区就是进一扇门做的事情
    UI_GROUPS = {
        ("每日日常（建议 WorkBuddy 托管）", "黄金转盘"): "活动",
        ("每日日常（建议 WorkBuddy 托管）", "高级军需"): "活动",
        ("每日日常（建议 WorkBuddy 托管）", "每日招募"): "主城商店",
        ("每日日常（建议 WorkBuddy 托管）", "主城商店灵犀宝盒"): "主城商店",
        ("每日日常（建议 WorkBuddy 托管）", "购买天命令"): "公会商店",
        ("每日日常（建议 WorkBuddy 托管）", "购买天罚令"): "公会商店",
        ("每日日常（建议 WorkBuddy 托管）", "公会灵犀宝盒"): "公会商店",
        ("每日日常（建议 WorkBuddy 托管）", "战役商店灵犀宝盒"): "战役商店",
        ("每日日常（建议 WorkBuddy 托管）", "青梅商店天命令"): "青梅商店",
        ("每日日常（建议 WorkBuddy 托管）", "青梅商店天罚令"): "青梅商店",
        ("每日日常（建议 WorkBuddy 托管）", "青梅商店灵犀宝盒"): "青梅商店",
        ("每日日常（建议 WorkBuddy 托管）", "丹青月令"): "丹青阁",
        ("每日日常（建议 WorkBuddy 托管）", "每日问对"): "每周轮换活动",
        # 2026-12-16 新增：每天给好友送 100 油菜花（鲜花），好友名在界面上可改
        ("每日日常（建议 WorkBuddy 托管）", "每日送鲜花"): "好友送花",
        ("每日日常（建议 WorkBuddy 托管）", "送花好友"): "好友送花",
    }

    def task_payload(self):
        tasks = []
        for t in self.itf.tasks:
            opts = []
            for o in t.options:
                # hidden：不在任务卡设置区显示（黑名单 / 朏朏设置统一在「千里选点偏好」页维护），
                # 但仍保留在 task.options 里，default_values / build_override 照常注入给 agent。
                if getattr(o, "hidden", False):
                    continue
                opts.append(
                    {
                        "name": o.name,
                        "label": o.label,
                        "description": o.description,
                        "kind": o.kind,
                        "group": self.UI_GROUPS.get((t.name, o.name), ""),
                        "defaultCase": o.default_case,
                        "inputs": [
                            {
                                "name": f.name,
                                "label": f.label,
                                "default": f.default,
                                "kind": f.kind,
                                "description": getattr(f, "description", ""),
                            }
                            for f in o.inputs
                        ],
                        "cases": [{"name": c.name, "label": c.label} for c in o.cases],
                        "open": getattr(o, "open_file", "") or "",
                        "inlineWith": getattr(o, "inline_with", "") or "",
                    }
                )
            saved = self.values.get(t.name) or {}
            defaults = self.itf.default_values(t)
            defaults.update({k: v for k, v in saved.items() if k in defaults})
            tasks.append(
                {
                    "name": t.name,
                    "entry": t.entry,
                    "description": t.description,
                    "options": opts,
                    "values": defaults,
                }
            )
        return tasks

    def bootstrap(self):
        return {
            "version": self.itf.version,
            "engine": self.engine_text(),
            "title": self.itf.title,
            "tasks": self.task_payload(),
            "device": {
                "adbPath": self.profile.adb_path,
                "serial": self.profile.serial,
                "mumuPath": self.profile.mumu_path,
                "name": self.profile.name,
                "ok": self.device_ok,
                "text": self.device_text,
                "resolution": list(self.backend.resolution),
            },
            "state": self.state,
            "stateText": self.state_text,
            "agent": self.agent_payload(),
            "step": self.step,
            "settings": self.settings_payload(),
            "pick": self.pick_state(),
            "winrate": self.winrate_payload(),
            "wr": self.wr_state(),
            "logs": list(self.logs)[-120:],
        }

    @staticmethod
    def engine_text() -> str:
        try:
            from importlib.metadata import version

            return f"MaaFramework {version('MaaFw')}"
        except Exception:
            return "MaaFramework"

    # ------------------------------------------------------------ 动作
    def connect(self):
        ok = self.backend.connect(self.profile)
        self._save_profile()
        return ok

    def device(self, body: dict) -> dict:
        """界面「设备设置」：自动检测 / 保存 adb 路径、连接地址、MuMu 目录。

        以前这三样只有写死在 profile.json 里的默认值，别人把 MuMu 装在
        非 D 盘（或换机器）就只能改文件，属于产品缺陷，这里补成可视化配置。
        """
        if str(body.get("action") or "") == "detect":
            found = MaaBackend.detect_mumu()
            return {"ok": True, **found}
        adb = str(body.get("adbPath") or "").strip()
        serial = str(body.get("serial") or "").strip()
        mumu = str(body.get("mumuPath") or "").strip()
        if adb:
            self.profile.adb_path = adb
        if serial:
            self.profile.serial = serial
        if mumu:
            self.profile.mumu_path = mumu
        self._save_profile()
        return {
            "ok": True,
            "adbPath": self.profile.adb_path,
            "serial": self.profile.serial,
            "mumuPath": self.profile.mumu_path,
        }

    def start(self, task_name: str, values: dict, persist: bool = True):
        task = self.itf.task(task_name)
        if not task:
            self._on_log("error", f"找不到任务 {task_name}")
            return False
        if self.backend.running:
            self._on_log("warn", "已有任务在运行，请先停止")
            return False
        if getattr(self.backend, "restarting_agent", False):
            self._on_log("warn", "自定义动作环境正在重建中，请等重载完成后再点开始")
            return False
        # persist=False 用于脚本/自动化临时跑一轮：只作用于本次，不覆盖界面上保存的设置。
        # （以前无论谁调 /api/start 都会写回 profile.json，调试脚本把用户名单冲掉过）
        if persist:
            self.values[task.name] = dict(values)
            self._save_profile()
        # 2026-12-27：脚本/API 直接调用 /api/start 时若传空或部分 values，
        # 先用界面保存值补齐，避免未传的开关静默回落 interface.json 的 default_case
        # （曾导致界面「黄金转盘=关」，但空 values 启动时按默认「开」抽了转盘）。
        saved = self.values.get(task.name) or {}
        if saved:
            values = {**saved, **(values or {})}
        if task.name == SB.TASK_NAME:
            full = self.score_values(task.name)
            full.update(values or {})
            self.sync_score_table(full)
        override = self.itf.build_override(task, values)
        self._remind_xinwu_lib_half()
        self._order_params = {}
        if task.name == "无尽千里单骑":
            try:
                params = override["战斗日常"]["action"]["param"]["custom_action_param"]
                limit = params.get("order_limit")
                params["order_limit"] = max(0, limit) if type(limit) is int else 0
                params["order_run"] = uuid.uuid4().hex
                self._order_params = params
                self._persist_orders = persist
            except Exception as exc:  # noqa: BLE001
                boot_log(f"order params init failed: {exc}")
        self.current_task = task.name
        self.started_at = time.time()
        self.step = "正在启动…"
        self.hub.push("step", {"text": self.step})
        return self.backend.run_task(task.entry, override)

    def _remind_xinwu_lib_half(self):
        """信物图标库收录过半时，在每次点击「开始任务」的运行日志里提醒。

        2026-12-25 用户定稿：不加关闭开关、不自动切换逻辑——一直提醒到用户看到后
        让助手修改补扫逻辑为止。
        """
        try:
            import ast
            main_py = os.path.join(ROOT, "agent", "main.py")
            mtime = os.path.getmtime(main_py)
            cache = getattr(self, "_xinwu_owner_ast_cache", None)
            if not cache or cache[0] != mtime:
                tree = ast.parse(open(main_py, encoding="utf-8").read())
                keys = []
                for node in tree.body:
                    if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "XINWU_OWNER":
                        keys = list(ast.literal_eval(node.value).keys())
                        break
                cache = (mtime, keys)
                self._xinwu_owner_ast_cache = cache
            keys = cache[1]
            if not keys:
                return
            tpl_dir = os.path.join(ROOT, "resource", "xinwu_tpl")
            files = [f[:-4] for f in os.listdir(tpl_dir) if f.endswith(".png")]
            valid = set(keys)
            cnt = sum(1 for n in files if n in valid)
            total = len(keys)
            half = (total + 1) // 2
            if cnt >= half:
                self._on_log(
                    "warn",
                    f"[信物库提醒] 信物图标库已收录 {cnt}/{total} 件（已过半，过半线 {half} 件），"
                    f"目前仍在执行「每前进10层扫描背包和仓库未入库信物」。"
                    f"如需切换为「当获取未录入信物时再扫描」或调整补库逻辑，请直接告诉助手修改。",
                )
        except Exception as exc:  # noqa: BLE001
            boot_log(f"xinwu lib remind failed: {exc}")

    def stop(self):
        self.backend.stop_task()

    def agent_payload(self) -> dict:
        be = self.backend
        proc = getattr(be, "agent_proc", None)
        return {
            "reloading": bool(getattr(be, "restarting_agent", False)),
            "agentAlive": bool(getattr(be.agent, "connected", False)) if be.agent else False,
            "agentPid": proc.pid if proc and proc.poll() is None else None,
        }

    def restart_agent(self) -> dict:
        """「重载动作」按钮入口：空闲时同步重建 resource + agent + tasker 并广播状态。"""
        be = self.backend
        if getattr(be, "restarting_agent", False):
            return {"ok": False, "msg": "正在重建中，请稍候", **self.agent_payload(), "reloading": True}
        if be.running or be.stopping or self.state in ("running", "stopping"):
            return {"ok": False, "msg": "任务正在运行或停止中，请先停止并等它完全停下"}
        self.hub.push("agent", {"reloading": True})
        res = be.restart_agent_stack()
        payload = {**res, **self.agent_payload(), "reloading": False}
        self.hub.push("agent", payload)
        return payload

    # ------------------------------------------------------------ 胜率表链接
    def winrate_payload(self) -> dict:
        """顶栏「胜率表」：公众号文章链接 + 本地表格路径（resource/winrate_src.json）。

        公众号两周一换，链接不能写死在网页里；右键那个链接改，改完立刻生效。
        """
        data = dict(WINRATE_DEFAULT)
        try:
            with open(WINRATE_SRC, encoding="utf-8") as fp:
                raw = json.load(fp)
            if isinstance(raw, dict):
                for k in ("link", "file"):
                    v = str(raw.get(k) or "").strip()
                    if v:
                        data[k] = v
        except Exception:
            pass
        # 表格改过名（2026-12-03 guixiang.xlsx → 归隐名单及胜率表.xlsx）：
        # 配置里存的是旧名、文件又不在，就回落默认，别让「打开表格」一直弹错。
        f = str(data.get("file") or "")
        if f and not os.path.exists(f if os.path.isabs(f) else os.path.join(ROOT, f)):
            data["file"] = WINRATE_DEFAULT["file"]
        return data

    def set_winrate(self, link: str) -> dict:
        link = (link or "").strip()
        if link and not link.lower().startswith(("http://", "https://")):
            return {"ok": False, "error": "链接要以 http:// 或 https:// 开头", **self.winrate_payload()}
        data = self.winrate_payload()
        if link:
            data["link"] = link
        try:
            with open(WINRATE_SRC, "w", encoding="utf-8") as fp:
                json.dump({"_note": "顶栏「胜率表」指向的公众号文章 + 表格文件", **data}, fp, ensure_ascii=False, indent=1)
        except Exception as exc:
            return {"ok": False, "error": f"存不下来：{exc}", **data}
        self._on_log("info", "胜率表链接已更新")
        return {"ok": True, **data}

    # ------------------------------------------------------------ 更新胜率表
    def _pump_wr(self):
        """子进程日志增量灌进运行日志，界面上能看见进度。"""
        if not os.path.isfile(WR_LOG):
            return
        try:
            with open(WR_LOG, "r", encoding="utf-8", errors="ignore") as fp:
                fp.seek(self._wr_pos)
                data = fp.read()
                self._wr_pos = fp.tell()
        except Exception:
            return
        for line in data.splitlines():
            line = line.strip()
            if line:
                self._on_log("info", line[:180])

    def wr_state(self) -> dict:
        alive = bool(self._wr is not None and self._wr.poll() is None)
        if self._wr is not None and not alive:
            code = self._wr.returncode
            self._wr = None
            self._pump_wr()
            if self._wr_phase == "scan":
                if code == 0:
                    # ★ v2.9.66：用户口径「点一个按钮就是更新+写入」——
                    #   识别成功后不再停在 ready 等人点第二下，直接接着写表。
                    if self._wr_auto:
                        self._wr_phase = "ready"
                        self._on_log("focus", "◆ 识别完成，正在写入表…")
                        self.set_wr("apply", keep_log=True)
                        return self.wr_state()
                    self._wr_phase = "ready"
                    self._wr_msg = "识别完了，核对日志摘要，没问题点「写入表」"
                    self._on_log("focus", "◆ 胜率表识别完成，待写入")
                elif code == 3:
                    self._wr_phase = "failed"
                    self._wr_msg = "有模式没认出来，表格没动"
                    self._on_log("error", "胜率表：有模式没认出来，没写表")
                else:
                    self._wr_phase = "failed"
                    self._wr_msg = "识别失败，看日志"
                    self._on_log("error", "胜率表：识别失败")
            elif self._wr_phase == "apply":
                if code == 0:
                    self._wr_phase = "done"
                    self._wr_msg = "表格已更新"
                    self._on_log("focus", "◆ 胜率表已更新")
                else:
                    self._wr_phase = "failed"
                    self._wr_msg = "写入失败，看日志"
                    self._on_log("error", "胜率表：写入失败")
        return {"phase": self._wr_phase, "alive": alive, "msg": self._wr_msg}

    def set_wr(self, action: str, keep_log: bool = False) -> dict:
        """action: update（识别＋写表，一次点完，默认） / scan（只识别） / apply（只写表）。"""
        if self._wr is not None and self._wr.poll() is None:
            return {"ok": False, "error": "正在跑，等它跑完", **self.wr_state()}
        if not os.path.isfile(WR_SCRIPT):
            return {"ok": False, "error": "找不到 tools/wr_api.py", **self.wr_state()}
        api_mode = os.path.basename(WR_SCRIPT) == "wr_api.py"
        args = [sys.executable, "-u", WR_SCRIPT]
        if not api_mode:                 # 老公众号长图那套才需要传链接
            link = self.winrate_payload()["link"]
            if not link.startswith("http"):
                return {"ok": False, "error": "先填胜率表链接", **self.wr_state()}
            args.append(link)
        if action == "apply":
            if self._wr_phase != "ready":
                return {"ok": False, "error": "还没识别完，先点「更新表」", **self.wr_state()}
            args.append("--apply")
            if not api_mode:
                args.append("--cached")  # 用刚才识别好的结果，不再重抓一遍
            self._wr_phase = "apply"
        else:
            self._wr_auto = action != "scan"   # update = 识别完自动写表
            self._wr_phase = "scan"
        self._wr_msg = ""
        self._wr_pos = 0
        os.makedirs(os.path.dirname(WR_LOG), exist_ok=True)
        if not keep_log:
            open(WR_LOG, "w", encoding="utf-8").close()
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        logf = open(WR_LOG, "a", encoding="utf-8", buffering=1)
        self._wr = subprocess.Popen(
            args,
            cwd=ROOT,
            creationflags=CREATE_NO_WINDOW,
            stdout=logf,
            stderr=subprocess.STDOUT,
            env=env,
        )
        tail = " → 自动写表" if (action != "apply" and self._wr_auto) else ""
        self._on_log("info", ("开始读官方胜率专题接口 → 算名单（几秒）" if api_mode
                              else "开始更新胜率表：抓公众号图 → OCR → 算名单（几分钟）") + tail)
        return {"ok": True, **self.wr_state()}

    # ------------------------------------------------------------ 选将胜率浮层
    def pick_state(self) -> dict:
        alive = bool(self._pick is not None and self._pick.poll() is None)
        return {"on": alive, "alive": alive}

    def set_pick(self, on: bool) -> dict:
        """开/关「选将胜率」浮层（独立进程，抓模拟器窗口截图做 OCR，不占 adb）。"""
        alive = bool(self._pick is not None and self._pick.poll() is None)
        if on:
            if alive:
                return {"ok": True, **self.pick_state()}
            if not os.path.isfile(PICK_SCRIPT):
                return {"ok": False, "error": "找不到 tools/overlay_win.py", **self.pick_state()}
            exe = os.path.join(ROOT, "python", "pythonw.exe")
            if not os.path.isfile(exe):
                exe = sys.executable
            try:
                # 日志落到 tools/tmp/overlay.log：pythonw 没控制台，出问题要能查
                log_path = os.path.join(ROOT, "tools", "tmp", "overlay.log")
                os.makedirs(os.path.dirname(log_path), exist_ok=True)
                logf = open(log_path, "a", encoding="utf-8", buffering=1)
                env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
                self._pick = subprocess.Popen(
                    [exe, PICK_SCRIPT, "--live"],
                    cwd=ROOT,
                    creationflags=CREATE_NO_WINDOW,
                    stdout=logf,
                    stderr=subprocess.STDOUT,
                    env=env,
                )
                self._pick_log = logf
            except Exception as exc:
                return {"ok": False, "error": str(exc), **self.pick_state()}
            time.sleep(1.2)
            st = self.pick_state()
            if not st["alive"]:
                # 秒退的情况多半是没找到模拟器窗口（浮层会自己弹提示框）
                return {"ok": False, "error": "浮层没起来：确认模拟器是窗口化、没最小化", **st}
            self._on_log("info", "选将胜率浮层已打开（右键面板可设置显示哪些模式）")
            return {"ok": True, **st}

        if self._pick is not None:
            try:
                self._pick.terminate()
                self._pick.wait(timeout=3)
            except Exception:
                try:
                    self._pick.kill()
                except Exception:
                    pass
            self._pick = None
            if self._pick_log is not None:
                try:
                    self._pick_log.close()
                except Exception:
                    pass
                self._pick_log = None
            self._on_log("info", "选将胜率浮层已关闭")
        return {"ok": True, **self.pick_state()}


XINWU_OWNER_JSON = os.path.join(ROOT, "resource", "xinwu_owner.json")

_XW_DOC = [
    "信物对照表（信物名 -> 归属武将标准名）。可在界面「信物对照表」二级页或直接改本文件，保存后约 2~3 秒自动生效，无需重启。",
    "以 _ 开头的键是说明/别名配置；值为 null 表示删除该内置映射。",
]


def _builtin_xinwu_tables():
    """从 agent/modules 静态解析内置 XINWU_OWNER / HERO_ALIAS（只读 AST，不 import 避免副作用）。"""
    out = {"xinwu": {}, "alias": {}}
    srcs = [
        (os.path.join(ROOT, "agent", "modules", "03_feifei_ocr_bag.py"), "XINWU_OWNER", "xinwu"),
        (os.path.join(ROOT, "agent", "modules", "01_core_gift_stash.py"), "HERO_ALIAS", "alias"),
    ]
    for p, var, key in srcs:
        try:
            with open(p, encoding="utf-8") as f:
                tree = ast.parse(f.read())
        except Exception:
            continue
        for node in tree.body:
            target, val = None, None
            if isinstance(node, ast.AnnAssign):
                target, val = node.target, node.value
            elif isinstance(node, ast.Assign) and node.targets:
                target, val = node.targets[0], node.value
            if getattr(target, "id", "") == var and val is not None:
                try:
                    d = ast.literal_eval(val)
                except Exception:
                    continue
                if isinstance(d, dict):
                    out[key] = {str(k): str(v) for k, v in d.items()}
    return out


# ============================================================
# 评分表扩展 sheet（《赠礼节点选择评分表.xlsx》= 唯一数据源）
#   信物：武将赠礼（A 武将 / B 信物）+ 信物补充
#   宠物：宠物表          事件选项偏好：事件选项偏好
# json 只是给 agent 的镜像缓存：改表/前台保存后自动重写
# ============================================================
XW_MAIN_SHEET = "武将赠礼"
XW_SUPP_SHEET = "信物补充"
XW_SUPP_HEAD = ["信物名", "归属武将", "图标路径", "说明"]
PET_SHEET = "宠物表"
PET_SHEET_HEAD = ["宠物名", "技能名（官方）", "头像文件", "备注"]
EP_PREF_SHEET = "事件选项偏好"
EP_PREF_HEAD = ["事件", "类型", "第1轮选项", "第2轮选项", "第3轮选项", "备注"]


def _xw_table_main():
    """「武将赠礼」sheet：A 列武将 / B 列信物 → {信物(去空格): 武将}（保序）"""
    out = {}
    try:
        grid = SB.read_sheet_grid(XW_MAIN_SHEET)
    except Exception:
        return out
    for _, row in grid:
        hero = str(row.get("A") or "").strip()
        xw = str(row.get("B") or "").replace(" ", "").strip()
        if xw and hero and xw not in out:
            out[xw] = hero
    return out


def _xw_table_supp():
    """「信物补充」sheet → [(信物, 武将, 图标, 说明)]"""
    try:
        rows = SB.read_sheet_table(XW_SUPP_SHEET, 4)
    except Exception:
        return []
    out = []
    for r in rows:
        r = list(r) + [""] * (4 - len(r))
        item = str(r[0]).replace(" ", "").strip()
        hero = str(r[1]).strip()
        if item and hero:
            out.append((item, hero, str(r[2]).strip(), str(r[3]).strip()))
    return out


def _xw_table_icon_parts():
    """「武将赠礼」sheet 每行嵌入的信物图片：{信物名(去空格): xlsx 部件路径（xl/media/imageN.png）}"""
    out = {}
    try:
        imgs = SB.sheet_images(XW_MAIN_SHEET) or {}
        grid = SB.read_sheet_grid(XW_MAIN_SHEET)
    except Exception:
        return out
    for r, row in grid:
        item = str(row.get("B") or "").replace(" ", "").strip()
        if not item or item in out:
            continue
        im = imgs.get(r)
        if im and im.get("part"):
            out[item] = im["part"]
    return out


def _xinwu_owner_state():
    """信物对照表状态：以评分表为准 ——「武将赠礼」sheet（信物↔武将）+「信物补充」sheet。
    json 只留 _别名 / _图标（自学习、界面配置）以及给 agent 的镜像。"""
    tables = _builtin_xinwu_tables()
    base_alias = tables["alias"]
    raw = {}
    if os.path.isfile(XINWU_OWNER_JSON):
        try:
            with open(XINWU_OWNER_JSON, encoding="utf-8-sig") as f:
                raw = json.load(f) or {}
        except Exception:
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
    custom_alias = {}
    raw_alias = raw.get("_别名")
    if isinstance(raw_alias, dict):
        for ak, av in raw_alias.items():
            if isinstance(ak, str) and isinstance(av, str) and ak.strip() and av.strip():
                custom_alias[ak.strip()] = av.strip()
    icons = {}
    raw_icons = raw.get("_图标")
    if isinstance(raw_icons, dict):
        for ik, iv in raw_icons.items():
            if isinstance(ik, str) and isinstance(iv, str) and ik.strip() and not ik.startswith("_"):
                icons[ik.replace(" ", "").strip()] = iv.strip()

    main = _xw_table_main()
    main_imgs = _xw_table_icon_parts()
    items = []
    seen = {}
    for k, v in main.items():
        items.append({"item": k, "hero": base_alias.get(v, v), "source": "评分表",
                      "tableIcon": bool(main_imgs.get(k))})
        seen[k] = len(items) - 1
    for k, v, icon, _note in _xw_table_supp():
        hero = base_alias.get(v, v)
        if k in seen:
            items[seen[k]]["hero"] = hero
            items[seen[k]]["source"] = "补充"
        else:
            items.append({"item": k, "hero": hero, "source": "补充", "tableIcon": False})
            seen[k] = len(items) - 1
        if icon:
            icons[k] = icon
    return {
        "ok": True,
        "items": items,
        "builtin": {k: base_alias.get(v, v) for k, v in main.items()},
        "aliases": custom_alias,
        "icons": {k: v for k, v in icons.items() if k in seen},
        "path": "resource/赠礼节点选择评分表.xlsx（武将赠礼 + 信物补充）",
        "main_count": len(main),
        "supp_count": max(0, len(items) - len(main)),
        "table_icon_count": len(main_imgs),
        "icon_version": str((SB.table_sig() or (0, 0))[0]),
    }


def _sync_xinwu_json_from_table(force=False):
    """把评分表的信物映射写成 resource/xinwu_owner.json（agent 19 模块读的镜像）。"""
    st = _xinwu_owner_state()
    payload = {"_说明": _XW_DOC, "_别名": st["aliases"], "_图标": st["icons"]}
    for it in st["items"]:
        payload[it["item"]] = it["hero"]
    if not force:
        try:
            with open(XINWU_OWNER_JSON, encoding="utf-8-sig") as f:
                if json.load(f) == payload:
                    return st
        except Exception:
            pass
    _write_xinwu_owner_payload(payload)
    return st


def _write_xinwu_owner_payload(payload: dict):
    tmp = XINWU_OWNER_JSON + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, XINWU_OWNER_JSON)

XINWU_TPL_DIR = os.path.join(ROOT, "resource", "xinwu_tpl")


def _import_openpyxl():
    pylibs = os.path.join(ROOT, "tools", "pylibs")
    if os.path.isdir(pylibs) and pylibs not in sys.path:
        sys.path.insert(0, pylibs)
    import openpyxl
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.styles import Font, PatternFill, Alignment
    from PIL import Image as PILImage
    return openpyxl, XLImage, Font, PatternFill, Alignment, PILImage


def _safe_icon_stem(item: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', "_", str(item or "").strip()).strip("_")
    return s or "icon"


def _pil_from_bytes(raw_bytes: bytes):
    """校验图片字节并完整读入内存（不持有临时 BytesIO 句柄）。"""
    openpyxl, _, _, _, _, PILImage = _import_openpyxl()
    im = PILImage.open(io.BytesIO(raw_bytes))
    im.load()
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
    if im.width < 8 or im.height < 8:
        raise ValueError(f"图片太小（{im.width}×{im.height}），不像有效的信物图标")
    if max(im.width, im.height) > 256:
        # 防止误把整张截图当图标：等比缩到 256 以内
        im = im.copy()
        im.thumbnail((256, 256))
    return im


def _write_icon_pil_to_tpl(im, item: str) -> str:
    os.makedirs(XINWU_TPL_DIR, exist_ok=True)
    stem = _safe_icon_stem(item)
    final_p = os.path.abspath(os.path.join(XINWU_TPL_DIR, f"{stem}.png"))
    tmp_p = final_p + ".tmp.png"
    im.save(tmp_p, format="PNG")
    os.replace(tmp_p, final_p)
    if os.path.splitdrive(final_p)[0].lower() == os.path.splitdrive(os.path.abspath(ROOT))[0].lower():
        return os.path.relpath(final_p, os.path.abspath(ROOT)).replace("\\", "/")
    return final_p.replace("\\", "/")


def _icon_pil_thumbnail_bytes(im, max_side=64):
    im2 = im.copy()
    im2.thumbnail((max_side, max_side))
    bio = io.BytesIO()
    im2.save(bio, format="PNG")
    bio.seek(0)
    return bio


def _build_xinwu_xlsx() -> bytes:
    openpyxl, XLImage, Font, PatternFill, Alignment, PILImage = _import_openpyxl()
    st = _xinwu_owner_state()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "信物对照表"
    headers = ["信物名", "归属武将", "图标文件", "图标预览", "来源"]
    ws.append(headers)
    for c in range(1, 6):
        cell = ws.cell(1, c)
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="FCE8C8")
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 24
    widths = {1: 20, 2: 18, 3: 38, 4: 14, 5: 10}
    for col, w in widths.items():
        ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = w
    ws.freeze_panes = "A2"

    icons = st.get("icons") or {}
    builtin = st.get("builtin") or {}
    bufs = []   # 保持图片流存活到 save 完成
    meta_rows = []  # [(item, 嵌入预览图md5, C列路径)]，导入时用来区分“旧预览”和“用户新贴图”
    for idx, row in enumerate(st["items"], start=2):
        item, hero = row["item"], row["hero"]
        icon_rel = icons.get(item, "")
        src = "新增" if item not in builtin else ("内置" if builtin[item] == hero else "已改内置")
        full = ""
        if icon_rel:
            full = icon_rel if os.path.isabs(icon_rel) else os.path.normpath(os.path.join(ROOT, icon_rel))
        c_path = icon_rel
        if full and os.path.isfile(full) and os.path.normcase(os.path.abspath(full)).startswith(os.path.normcase(os.path.abspath(ROOT) + os.sep)):
            c_path = os.path.relpath(os.path.abspath(full), os.path.abspath(ROOT)).replace("\\", "/")
        ws.append([item, hero, c_path or "", "", src])
        ws.row_dimensions[idx].height = 20
        for c in (1, 2, 5):
            ws.cell(idx, c).alignment = Alignment(vertical="center")
        if full and os.path.isfile(full):
            try:
                im = _pil_from_bytes(open(full, "rb").read())
                bio = _icon_pil_thumbnail_bytes(im, 96)
                bufs.append(bio)
                from PIL import Image as _P
                tmp_im = _P.open(io.BytesIO(bio.getvalue()))
                ws.row_dimensions[idx].height = max(24, tmp_im.height * 0.75 + 6)
                emb_md5 = hashlib.md5(bio.getvalue()).hexdigest()
                meta_rows.append([item, emb_md5, c_path or ""])
                xl_img = XLImage(bio)
                xl_img.anchor = f"D{idx}"
                ws.add_image(xl_img)
            except Exception:
                pass

    ws2 = wb.create_sheet("武将别名")
    ws2.append(["别名或OCR错名", "标准武将名"])
    ws2.cell(1, 1).font = Font(bold=True)
    ws2.cell(1, 2).font = Font(bold=True)
    ws2.column_dimensions["A"].width = 24
    ws2.column_dimensions["B"].width = 24
    for ak, av in (st.get("aliases") or {}).items():
        ws2.append([ak, av])

    ws_m = wb.create_sheet("_xw_meta")
    ws_m.append(["item", "preview_md5", "c_path"])
    for mr in meta_rows:
        ws_m.append(mr)
    ws_m.sheet_state = "hidden"

    ws3 = wb.create_sheet("填写说明")
    notes = [
        "信物对照表 Excel 填写说明",
        "1. 主表「信物对照表」：A 列信物名（游戏内名称，最多 6 个字），B 列归属武将标准名（必填）。",
        "2. 图标对照（可选）：",
        "   换图标方法一：直接在这行的 D 列「图标预览」上粘贴新图标图片（新贴的图最优先，C 列不用动）；",
        "   换图标方法二：把 C 列「图标文件」改成新图片的路径（相对助手目录或绝对路径均可）。",
        "   取消这行的图标：清空 C 列路径即可（导出自带的旧预览图会被自动忽略，不会误当成新图）。",
        "   提示：只贴信物图标本身，别截整张屏幕（超大图片会自动缩到 256px 内）。",
        "   导入时图标会统一复制/转换成 resource/xinwu_tpl/<信物名>.png，换电脑或打包也不怕路径失效。",
        "3. 导入规则：合并模式——Excel 里出现的信物会新增或覆盖（归属和图标以 Excel 为准）；",
        "   Excel 里没出现的现有信物保持不变。导出后 C 列会自动填好路径，所以原样导回图标完全不变。",
        "4. 武将别名写在第二个 sheet「武将别名」：把左边错名统一成右边标准名。",
        "5. 保存 xlsx 后回到助手二级页面点「导入 Excel」；导入成功后运行中的助手约 2~3 秒自动生效，无需重启。",
        "6. 想让某信物优先购买、留背包，记得还要在任务设置的「信物武将」名单里加上对应武将名。",
    ]
    for n in notes:
        ws3.append([n])
    ws3.column_dimensions["A"].width = 110

    out = io.BytesIO()
    wb.save(out)
    _ = bufs  # 保持引用到保存结束
    return out.getvalue()


def _import_xinwu_xlsx(raw_bytes: bytes) -> dict:
    openpyxl, _, _, _, _, _ = _import_openpyxl()
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True, keep_links=False)
    except Exception as e:
        raise ValueError(f"Excel 文件打不开（请确认是 .xlsx 格式）：{e}")

    ws = wb["信物对照表"] if "信物对照表" in wb.sheetnames else wb.worksheets[0]
    max_col = ws.max_column or 2

    def _h(row_vals, *keys):
        for idx, v in enumerate(row_vals):
            s = str(v or "").strip()
            if s and any(k in s for k in keys):
                return idx + 1
        return None

    first_vals = [ws.cell(1, c).value for c in range(1, max_col + 1)]
    is_header = any("信物" in str(v or "") for v in first_vals[:2]) or any("武将" in str(v or "") for v in first_vals[:3])
    if is_header:
        col_item = _h(first_vals, "信物名") or _h(first_vals, "信物") or 1
        col_hero = _h(first_vals, "归属武将", "武将名") or _h(first_vals, "武将") or 2
        col_icon = _h(first_vals, "图标文件", "图标路径")
        start_row = 2
    else:
        col_item, col_hero, col_icon, start_row = 1, 2, (3 if max_col >= 3 else None), 1

    manifest_md5 = {}
    manifest_cpath_md5 = {}
    if "_xw_meta" in wb.sheetnames:
        wm = wb["_xw_meta"]
        for mr in range(2, (wm.max_row or 1) + 1):
            it_m = str(wm.cell(mr, 1).value or "").strip()
            md_m = str(wm.cell(mr, 2).value or "").strip()
            cp_m = str(wm.cell(mr, 3).value or "").replace("/", "\\").strip()
            if it_m and md_m:
                manifest_md5[it_m] = md_m
            if cp_m and md_m:
                manifest_cpath_md5[cp_m.lower()] = md_m

    # 提取嵌入图片（优先 D 列，其次同一行里的任意图片；同列多张图时后一张（最上层）生效），按 Excel 行号索引
    embedded_by_row = {}
    embedded_first_col = {}
    for im_obj in (getattr(ws, "_images", []) or []):
        try:
            anc = im_obj.anchor
            frm = getattr(anc, "_from", None)
            if frm is None:
                continue
            r_excel = int(frm.row) + 1
            c_excel = int(frm.col) + 1
            data = im_obj._data()
        except Exception:
            continue
        if not data:
            continue
        # D 列（第 4 列）图片优先；D 列已有图片时不被别的列覆盖
        if r_excel not in embedded_by_row or c_excel == 4 or embedded_first_col.get(r_excel) != 4:
            embedded_by_row[r_excel] = data
            embedded_first_col[r_excel] = c_excel

    errors = []
    staged = []       # [(row_excel, item, hero, pil_img_or_None, clear_icon_bool)]
    seen_items = set()
    for r in range(start_row, (ws.max_row or start_row) + 1):
        raw_item = ws.cell(r, col_item).value if col_item else None
        raw_hero = ws.cell(r, col_hero).value if col_hero else None
        raw_icon = ws.cell(r, col_icon).value if col_icon else None
        item = str(raw_item or "").replace(" ", "").strip()
        hero = str(raw_hero or "").strip()
        icon_txt = str(raw_icon or "").strip()
        has_emb = r in embedded_by_row
        if not item and not hero and not icon_txt and not has_emb:
            continue
        row_no = f"第 {r} 行"
        if not item:
            errors.append(f"{row_no}：没填信物名（归属武将：{hero or '空'}）")
            continue
        if len(item) > 6:
            errors.append(f"{row_no}：信物「{item}」超过 6 个字（目前只支持最多 6 字）")
            continue
        if not hero:
            errors.append(f"{row_no}：信物「{item}」没填归属武将")
            continue
        if item in seen_items:
            errors.append(f"{row_no}：信物「{item}」在 Excel 里重复出现")
            continue
        seen_items.add(item)

        pil_im = None
        clear_icon = False
        try:
            emb_md5 = hashlib.md5(embedded_by_row[r]).hexdigest() if has_emb else ""
            cp_key = icon_txt.replace("/", "\\").strip().lower() if icon_txt else ""
            is_old_preview = has_emb and (
                (item in manifest_md5 and manifest_md5[item] == emb_md5)
                or (cp_key and manifest_cpath_md5.get(cp_key) == emb_md5)
            )
            # 规则：
            # 1) 用户在 D 列新贴/换过图（嵌入图哈希与导出预览不同）→ 新图最优先；
            # 2) 否则 C 列有路径 → 按 C 列路径读原图（保留清晰度）；
            # 3) C 列被清空且 D 列只是导出旧预览（或无图）→ 取消该信物的图标配置。
            if has_emb and not is_old_preview:
                pil_im = _pil_from_bytes(embedded_by_row[r])
            elif icon_txt:
                full = icon_txt if os.path.isabs(icon_txt) else os.path.normpath(os.path.join(ROOT, icon_txt))
                if not os.path.isfile(full):
                    errors.append(f"{row_no}：信物「{item}」的图标文件不存在：{icon_txt}")
                    continue
                pil_im = _pil_from_bytes(open(full, "rb").read())
            else:
                clear_icon = True
        except Exception as e:
            errors.append(f"{row_no}：信物「{item}」的图标图片读取失败（{e}）")
            continue
        staged.append((r, item, hero, pil_im, clear_icon))

    # 解析「武将别名」sheet（可选）
    alias_rows = []
    if "武将别名" in wb.sheetnames:
        wa = wb["武将别名"]
        for r in range(1, (wa.max_row or 0) + 1):
            ak = str(wa.cell(r, 1).value or "").strip()
            av = str(wa.cell(r, 2).value or "").strip()
            if r == 1 and ("别名" in ak or "错名" in ak):
                continue
            if not ak and not av:
                continue
            if not ak or not av:
                errors.append(f"「武将别名」第 {r} 行：别名和标准武将名要成对填写")
                continue
            alias_rows.append((ak, av))

    if errors:
        raise ValueError("Excel 里有问题，本次未做任何修改：\n" + "\n".join(errors[:25])
                         + (f"\n……共 {len(errors)} 处问题" if len(errors) > 25 else ""))

    # 校验全部通过后才写文件
    cur = _xinwu_owner_state()
    merged = {row["item"]: row["hero"] for row in cur["items"]}
    icons = dict(cur.get("icons") or {})
    builtin = tables_builtin = cur.get("builtin") or {}
    old_keys = set(merged)
    new_cnt = 0
    icon_cnt = 0
    for _r, item, hero, pil_im, clear_icon in staged:
        if item not in merged:
            new_cnt += 1
        merged[item] = hero
        if pil_im is not None:
            icons[item] = _write_icon_pil_to_tpl(pil_im, item)
            icon_cnt += 1
        elif clear_icon:
            icons.pop(item, None)
    icons = {k: v for k, v in icons.items() if k in merged}

    aliases = dict(cur.get("aliases") or {})
    for ak, av in alias_rows:
        aliases[ak] = av

    # 评分表「武将赠礼」里的信物只读（归属以表为准）；其余信物写回「信物补充」sheet
    main_tbl = _xw_table_main()
    supp_rows = [[it, h, icons.get(it, ""), "评分表「武将赠礼」里没有的信物（补充）"]
                 for it, h in merged.items() if it not in main_tbl]
    SB.write_sheet_grid(XW_SUPP_SHEET, [XW_SUPP_HEAD] + supp_rows, 4)
    _write_xinwu_owner_payload({"_说明": _XW_DOC, "_别名": aliases, "_图标": icons})
    _sync_xinwu_json_from_table(force=True)
    updated = len(staged) - new_cnt
    return {"ok": True, "total": len(merged), "added": new_cnt, "updated": updated, "icons": icon_cnt}

PET_SKILL_JSON = os.path.join(ROOT, "resource", "pet_skill.json")
PET_ICON_DIR = os.path.join(ROOT, "resource", "pet")
PET_LEARNED_DIR = os.path.join(ROOT, "agent", "learned_pets")

def _builtin_pet_skills():
    """从 agent/modules/20_pet_learn.py 静态解析权威内置 SwitchPet.PET_SKILL（只读 AST，避免副作用）。"""
    try:
        with open(os.path.join(ROOT, "agent", "modules", "20_pet_learn.py"), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == "SwitchPet":
                for st in node.body:
                    if isinstance(st, ast.Assign) and any(getattr(t, "id", "") == "PET_SKILL" for t in st.targets):
                        d = ast.literal_eval(st.value)
                        if isinstance(d, dict):
                            return {str(k): str(v) for k, v in d.items()}
    except Exception:  # noqa: BLE001
        pass
    return {}


def _pet_icon_path(name):
    """按宠物标准名找头像：主图 resource/pet/<名>.png，其次自学习样本。"""
    safe = os.path.basename(str(name or "").strip())
    if not safe or safe in (".", ".."):
        return ""
    main = os.path.join(PET_ICON_DIR, safe + ".png")
    if os.path.isfile(main):
        return os.path.relpath(main, ROOT).replace("\\", "/")
    try:
        with open(os.path.join(PET_LEARNED_DIR, "manifest.json"), encoding="utf-8") as f:
            samples = (json.load(f) or {}).get("samples") or []
        for it in samples:
            if it.get("key") == safe and os.path.basename(str(it.get("file") or "")) == it.get("file"):
                p = os.path.join(PET_LEARNED_DIR, it["file"])
                if os.path.isfile(p):
                    return os.path.relpath(p, ROOT).replace("\\", "/")
    except Exception:  # noqa: BLE001
        pass
    return ""


def _pet_table_rows():
    """「宠物表」sheet → [(宠物名, 技能名, 头像文件)]；没有这个 sheet 返回 None。"""
    try:
        if not SB.sheet_exists(PET_SHEET):
            return None
        rows = SB.read_sheet_table(PET_SHEET, 4)
    except Exception:
        return None
    out = []
    for r in rows:
        r = list(r) + [""] * (4 - len(r))
        name = str(r[0]).strip()
        skill = str(r[1]).strip()
        if name and skill:
            out.append((name, skill, str(r[2]).strip()))
    return out


def _pet_skill_state():
    """宠物对照表状态：以评分表「宠物表」sheet 为准；rows=[{name, skill, icon}]。"""
    builtin = _builtin_pet_skills()
    rows = _pet_table_rows()
    if rows is None:
        # 表里没有「宠物表」sheet（旧文件/被删）：退回 json 镜像
        try:
            with open(PET_SKILL_JSON, encoding="utf-8") as f:
                data = json.load(f) or {}
        except Exception:  # noqa: BLE001
            data = {}
        skills = data.get("skills") if isinstance(data, dict) else None
        if not isinstance(skills, dict):
            skills = dict(builtin)
        rows = [(str(k), str(v), "") for k, v in skills.items() if isinstance(v, str) and v.strip()]
    out = [{"name": n, "skill": s, "icon": _pet_icon_path(n)} for n, s, _ic in rows]
    return {"ok": True, "path": "resource/赠礼节点选择评分表.xlsx（宠物表）", "rows": out, "builtin": builtin}


def _sync_pet_json_from_table(force=False):
    """把「宠物表」sheet 写成 resource/pet_skill.json（agent 20 模块读的镜像）。"""
    rows = _pet_table_rows()
    if rows is None:
        return
    try:
        with open(PET_SKILL_JSON, encoding="utf-8") as f:
            old = json.load(f) or {}
    except Exception:  # noqa: BLE001
        old = {}
    pending = old.get("pending") if isinstance(old, dict) else {}
    skills = {}
    for name, skill, _ic in rows:
        skills[name] = skill
    # 被删掉的内置宠物写 null 墓碑（agent 热加载会把内置表补回来）
    for bk in _builtin_pet_skills():
        if bk not in skills:
            skills[bk] = None
    payload = {"version": 1, "skills": skills, "pending": pending}
    if not force:
        try:
            with open(PET_SKILL_JSON, encoding="utf-8") as f:
                if json.load(f) == payload:
                    return
        except Exception:
            pass
    _write_pet_skill_payload(payload)


def _write_pet_skill_payload(payload):
    tmp = PET_SKILL_JSON + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    os.replace(tmp, PET_SKILL_JSON)

# ============================================================
# 事件选项偏好 ↔ 评分表（「福袋事件」读数 + 「事件选项偏好」sheet）
# ============================================================
def _fubai_score_events():
    """解析「福袋事件」sheet → {事件短名: {"full": 全名, "levels": {"r1": [{title, desc, score}], ...}}}"""
    out = {}
    try:
        grid = SB.read_sheet_grid("福袋事件")
    except Exception:
        return out
    cur = None
    for _, row in grid:
        a = str(row.get("A") or "").strip()
        if a:
            lines = [ln.strip() for ln in a.split("\n") if ln.strip()]
            short = lines[-1] if lines else a
            cur = {"full": " ".join(lines), "name": short,
                   "levels": {"r1": [], "r2": [], "r3": []}}
            out[short] = cur
        if cur is None:
            continue
        for lvl, tc, sc in (("r1", "B", "C"), ("r2", "E", "F"), ("r3", "H", "I")):
            raw = str(row.get(tc) or "").strip()
            if not raw:
                continue
            score = str(row.get(sc) or "").strip()
            m = re.match(r"^【(.+?)】\s*[：:]?\s*(.*)$", raw)
            title = (m.group(1).strip() if m else raw)
            desc = (m.group(2).strip() if m else "")
            cur["levels"][lvl].append({"title": title, "desc": desc, "score": score})
    return out


def _ep_prefs_from_sheet():
    """「事件选项偏好」sheet → (single, tree)"""
    single, tree = {}, {}
    try:
        rows = SB.read_sheet_table(EP_PREF_SHEET, 6)
    except Exception:
        return single, tree
    for r in rows:
        r = list(r) + [""] * (6 - len(r))
        ev = str(r[0]).strip()
        typ = str(r[1]).strip()
        if not ev:
            continue
        if "树" in typ:
            cfg = {}
            for i, k in enumerate(("r1", "r2", "r3")):
                v = str(r[2 + i]).strip()
                if v:
                    cfg[k] = v
            if cfg:
                tree[ev] = cfg
        else:
            pick = str(r[2]).strip()
            if pick:
                single[ev] = pick
    return single, tree


def _ep_write_sheet(single, tree):
    """把当前偏好写回「事件选项偏好」sheet（一行一个事件）。"""
    rows = []
    for ev, pick in (single or {}).items():
        rows.append([ev, "单次", pick, "", "", ""])
    for ev, cfg in (tree or {}).items():
        if isinstance(cfg, dict):
            rows.append([ev, "树状", cfg.get("r1", ""), cfg.get("r2", ""), cfg.get("r3", ""), ""])
    SB.write_sheet_grid(EP_PREF_SHEET, [EP_PREF_HEAD] + rows, 6)


def _sync_ep_json_from_sheet(force=False):
    """「事件选项偏好」sheet → studio/event_option_prefs.json（agent 22 模块读的镜像；presets 留在 json）。"""
    single, tree = _ep_prefs_from_sheet()
    try:
        with open(EP.PREFS_PATH, encoding="utf-8-sig") as f:
            old = json.load(f) or {}
    except Exception:
        old = {}
    presets = old.get("presets") if isinstance(old, dict) and isinstance(old.get("presets"), dict) else {}
    data = {"single": single, "tree": tree, "presets": presets}
    if not force and isinstance(old, dict) and old.get("single") == single and old.get("tree") == tree:
        return
    tmp = EP.PREFS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, EP.PREFS_PATH)


def _sync_all_from_table():
    """评分表变化后，把三份镜像 json 重新写一遍（agent 侧热加载）。"""
    for fn in (_sync_xinwu_json_from_table, _sync_pet_json_from_table, _sync_ep_json_from_sheet):
        try:
            fn()
        except Exception:
            pass


def _table_watch_loop():
    """后台盯评分表 mtime：用户直接用 Excel 改表也能 2~3 秒内同步给 agent。"""
    try:
        # 启动时顺手修一次 workbook.xml.rels 里重复的 rId（否则 Excel/WPS 打开看不到新加的 sheet）
        SB.repair_workbook_rels()
    except Exception:
        pass
    last = None
    while True:
        try:
            sig = SB.table_sig()
            if sig is not None and sig != last:
                _sync_all_from_table()
                last = sig
        except Exception:
            pass
        time.sleep(2.5)


APP: "App | None" = None


class Handler(BaseHTTPRequestHandler):
    app: App = None  # type: ignore
    server_version = "MJSStudio/1.0"

    def log_message(self, fmt, *args):  # 静音访问日志
        pass

    # -------------------------------------------------------- 基础响应
    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8", extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            return json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return {}

    # -------------------------------------------------------- 千里选点偏好（评分表联动）
    def _score_get(self):
        try:
            vals = self.app.score_values()
            self.app.sync_score_table(vals)
            return self._json(SB.score_payload(vals))
        except SB.ScoreTableError as e:
            return self._json({"ok": False, "error": str(e)}, 409)
        except Exception as e:  # noqa: BLE001
            return self._json({"ok": False, "error": str(e)}, 500)

    def _score_post(self, body: dict):
        try:
            if body.get("preset"):
                p = body["preset"]
                action = p.get("action", "save")
                slot = p.get("slot")
                if action == "save":
                    rows = SB.preset_save(slot, p.get("name"), p.get("weights"))
                elif action == "apply":
                    rows = SB.preset_apply(slot)
                elif action == "delete":
                    rows = SB.preset_delete(slot)
                else:
                    raise ValueError("未知预设操作：" + str(action))
                return self._json({"ok": True, "presets": rows, "weights": SB.read_weights()})
            w = SB.reset_weights() if body.get("reset") else SB.save_weights(body.get("weights") or {})
            return self._json({"ok": True, "weights": w, "presets": SB.load_presets()})
        except ValueError as e:
            return self._json({"ok": False, "error": str(e)}, 400)
        except SB.ScoreTableError as e:
            return self._json({"ok": False, "error": str(e)}, 409)
        except Exception as e:  # noqa: BLE001
            return self._json({"ok": False, "error": str(e)}, 500)

    def _event_prefs_post(self, body: dict):
        try:
            if body.get("preset"):
                p = body["preset"]
                res = EP.preset_op(
                    p.get("action", "save"), p.get("slot"), p.get("name"),
                    p.get("single"), p.get("tree"),
                )
                try:
                    cur0 = res.get("prefs") or EP.load_prefs()
                    _ep_write_sheet(cur0.get("single"), cur0.get("tree"))
                except Exception:
                    pass
                return self._json({"ok": True, **res})
            cur = EP.save_prefs(body.get("single"), body.get("tree"), body.get("presets"))
            try:
                _ep_write_sheet(cur.get("single"), cur.get("tree"))
            except Exception:
                pass
            return self._json({"ok": True, "prefs": cur, "presets": EP.preset_list()})
        except ValueError as e:
            return self._json({"ok": False, "error": str(e)}, 400)
        except Exception as e:  # noqa: BLE001
            return self._json({"ok": False, "error": str(e)}, 500)

    # -------------------------------------------------------- 路由
    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path == "/api/bootstrap":
            self.app.last_seen = time.time()   # 页面还在（刷新/重连）就看这个
            return self._json(self.app.bootstrap())
        if path in ("/api/weights", "/api/score"):
            return self._score_get()
        if path == "/api/event_option_prefs":
            d = EP.payload()
            try:
                d["score_events"] = _fubai_score_events()
            except Exception:
                d["score_events"] = {}
            return self._json(d)
        if path == "/api/score/feifei":
            try:
                vals = self.app.score_values()
                boost = SB._normalize_boost(vals.get("node_feifei_boost"))
                return self._json({"ok": True, "boost": boost, "feifei": {"boost": boost}})
            except Exception as e:  # noqa: BLE001
                return self._json({"ok": False, "error": str(e)}, 400)
        if path == "/api/score/blacklist":
            vals = self.app.score_values()
            return self._json({"ok": True, "blacklist": {
                k: str(vals.get(k, "") or "")
                for k in ("block_xinwu", "block_chiyuan", "block_zizhu",
                          "block_manu_skills", "block_battle_heroes")
            }})
        if path == "/api/pick":
            return self._json(self.app.pick_state())
        if path == "/api/wr":
            return self._json(self.app.wr_state())
        if path == "/api/frame":
            jpeg = self.app.jpeg
            if not jpeg:
                return self._send(204, b"", "image/jpeg")
            return self._send(200, jpeg, "image/jpeg", {"X-Frame-Seq": str(self.app.frame_seq)})
        if path == "/api/events":
            return self._sse()
        if path == "/api/pet_skill":
            try:
                st = _pet_skill_state()
                try:
                    _sync_pet_json_from_table()
                except Exception:
                    pass
                return self._json(st)
            except Exception as e:
                return self._json({"ok": False, "error": f"读取宠物对照表失败：{e}"}, 500)
        if path == "/api/pet_skill/icon":
            try:
                name = (parse_qs(urlparse(self.path).query).get("name") or [""])[0].strip()
                rel = _pet_icon_path(name)
                full = os.path.abspath(os.path.join(ROOT, rel)) if rel else ""
                if not full.startswith(os.path.abspath(ROOT) + os.sep) or not os.path.isfile(full):
                    return self._send(404, b"", "image/png")
                return self._send(200, open(full, "rb").read(), "image/png")
            except Exception:
                return self._send(404, b"", "image/png")
        if path == "/api/xinwu_owner":
            try:
                return self._json(_xinwu_owner_state())
            except Exception as e:
                return self._json({"ok": False, "error": f"读取对照表失败：{e}"}, 500)
        if path == "/api/xinwu_owner/table_icon":
            # 评分表「武将赠礼」sheet 里每个信物自带的图片（锚在 C 列对应行），按信物名取
            try:
                item = (parse_qs(urlparse(self.path).query).get("item") or [""])[0]
                item = item.replace(" ", "").strip()
                part = _xw_table_icon_parts().get(item)
                data = SB.read_part_bytes(part) if part else b""
                if not data:
                    return self._send(404, b"", "image/png")
                return self._send(200, data, "image/png")
            except Exception:
                return self._send(404, b"", "image/png")
        if path == "/api/xinwu_owner/export":
            try:
                data = _build_xinwu_xlsx()
                fname = f"信物对照表_{time.strftime('%Y%m%d_%H%M')}.xlsx"
                return self._send(
                    200, data,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    {"Content-Disposition": f"attachment; filename=xinwu_owner.xlsx; filename*=UTF-8''{quote(fname)}"},
                )
            except Exception as e:
                return self._json({"ok": False, "error": f"导出 Excel 失败：{e}"}, 500)
        if path == "/api/xinwu_owner/icon_preview":
            try:
                rel = (parse_qs(urlparse(self.path).query).get("path") or [""])[0].strip()
                full = os.path.abspath(rel if os.path.isabs(rel) else os.path.join(ROOT, rel))
                root_abs = os.path.abspath(ROOT) + os.sep
                ext = os.path.splitext(full)[1].lower()
                if not full.startswith(root_abs) or ext not in (".png", ".jpg", ".jpeg", ".webp", ".bmp") or not os.path.isfile(full):
                    return self._send(404, b"", "image/png")
                mime = "image/png" if ext == ".png" else ("image/jpeg" if ext in (".jpg", ".jpeg") else "image/" + ext[1:])
                return self._send(200, open(full, "rb").read(), mime)
            except Exception:
                return self._send(404, b"", "image/png")
        if path == "/api/selfheal_rules":
            return self._json(_selfheal_rules_state())
        if path == "/api/console_menu":
            return self._json(self._console_menu())
        if path.startswith("/static/"):
            return self._static(path[len("/static/"):])
        return self._send(404, b"not found", "text/plain")

    def do_POST(self):
        path = urlparse(self.path).path
        body = self._body()
        if path == "/api/connect":
            ok = self.app.connect()
            return self._json({"ok": ok})
        if path == "/api/device":
            return self._json(self.app.device(body))
        if path == "/api/open":
            rel = str(body.get("path") or "").strip()
            full = os.path.abspath(os.path.join(ROOT, rel)) if rel else ""
            if not full or not full.startswith(os.path.abspath(ROOT) + os.sep) or not os.path.exists(full):
                return self._json({"ok": False, "error": "文件不存在或路径不合法"})
            try:
                os.startfile(full)      # Windows：用默认程序打开（xlsx 走 Excel/WPS）
                return self._json({"ok": True})
            except Exception as e:
                return self._json({"ok": False, "error": str(e)})
        if path == "/api/start":
            ok = self.app.start(
                body.get("task", ""),
                body.get("values", {}) or {},
                persist=bool(body.get("persist", True)),
            )
            return self._json({"ok": ok})
        if path == "/api/stop":
            self.app.stop()
            return self._json({"ok": True})
        if path == "/api/restart_agent":
            return self._json(self.app.restart_agent())
        if path in ("/api/weights", "/api/score"):
            return self._score_post(body)
        if path == "/api/event_option_prefs":
            return self._event_prefs_post(body)
        if path == "/api/score/feifei":
            try:
                cur_vals = self.app.score_values()
                boost = (SB._normalize_boost(body.get("boost"))
                         if "boost" in body else SB._normalize_boost(cur_vals.get("node_feifei_boost")))
                # 先写表格说明，再写 profile；表格被占用时不改 profile。拿取顺序固定 先战斗后商店（N=0 即 战斗→商店）
                SB.write_feifei_note(boost)
                tv = self.app.values.setdefault(SB.TASK_NAME, {})
                tv["node_feifei_seq"] = SB._FEIFEI_SEQ_FIXED
                tv["node_feifei_boost"] = str(boost)
                self.app._save_profile()
                return self._json({"ok": True, "boost": boost, "feifei": {"boost": boost}})
            except (ValueError, SB.ScoreTableError) as e:
                return self._json({"ok": False, "error": str(e)}, 409 if isinstance(e, SB.ScoreTableError) else 400)
            except Exception as e:  # noqa: BLE001
                return self._json({"ok": False, "error": str(e)}, 500)
        if path == "/api/score/blacklist":
            allowed = ("block_xinwu", "block_chiyuan", "block_zizhu",
                       "block_manu_skills", "block_battle_heroes")
            patch = {k: str(body.get(k, "") or "") for k in allowed if k in body}
            vals = self.app.score_values()
            try:
                # 先把表格同步成功，再落 profile；表格被占用时不让两处不一致
                merged = dict(vals)
                merged.update(patch)
                res = SB.sync_from_values(merged)
                self.app.values.setdefault(SB.TASK_NAME, {}).update(patch)
                self.app._save_profile()
                return self._json({"ok": True, "blacklist": {k: str(merged.get(k, "") or "") for k in allowed},
                                   "changed": (res or {}).get("changed") or []})
            except SB.ScoreTableError as e:
                return self._json({"ok": False, "error": str(e)}, 409)
            except Exception as e:  # noqa: BLE001
                return self._json({"ok": False, "error": str(e)}, 500)
        if path == "/api/save":
            task = body.get("task", "")
            values = body.get("values")
            # 空对象不写盘：宁可保持原样，也不能把用户设置清空
            if task and isinstance(values, dict) and values:
                self.app.values[task] = dict(values)
                if task == SB.TASK_NAME:
                    self.app.sync_score_table(self.app.score_values(task))
                try:
                    self.app._save_profile()
                except Exception as e:          # noqa: BLE001
                    # 写盘失败（profile 被别的实例占着、磁盘满…）要如实告诉前端，
                    # 不能像以前那样一律 ok:true —— 界面会以为存上了，其实没落盘。
                    self.app._on_log("error", f"保存设置失败：{e}")
                    return self._json({"ok": False, "error": str(e), "retry": True})
            return self._json({"ok": True, "saved": bool(task and values)})
        if path == "/api/settings":
            return self._json({"ok": True, **self.app.update_settings(body)})
        if path == "/api/reload":
            # 改了 interface.json（加开关/调顺序）后不用重启 studio，
            # 也不会打断正在跑的任务；前端刷新一下页面就能看到新开关
            return self._json({"ok": self.app.reload_interface()})
        if path == "/api/pick":
            return self._json(self.app.set_pick(bool(body.get("on"))))
        if path == "/api/winrate":
            return self._json(self.app.set_winrate(str(body.get("link") or "")))
        if path == "/api/wr":
            return self._json(self.app.set_wr(str(body.get("action") or "update")))
        if path == "/api/shutdown":
            # 关窗口才退出；但 F5 刷新/页面重连也会走 beacon，以前一律 os._exit，
            # 结果刷一下就整个助手没了（正在跑的任务也一起丢）。
            # 现在等 2.5 秒：期间页面若重新拉过 bootstrap 就认为是刷新，取消退出。
            threading.Thread(target=self._shutdown, args=(time.time(),), daemon=True).start()
            return self._json({"ok": True})
        if path == "/api/pet_skill":
            try:
                if body.get("action") == "reset":
                    builtin = _builtin_pet_skills()
                    rows = [[n, s, _pet_icon_path(n), ""] for n, s in builtin.items()]
                    SB.write_sheet_grid(PET_SHEET, [PET_SHEET_HEAD] + rows, 4)
                    _sync_pet_json_from_table(force=True)
                    return self._json({"ok": True, "count": len(builtin), "reset": True})
                raw_rows = body.get("rows")
                if not isinstance(raw_rows, list):
                    return self._json({"ok": False, "error": "参数 rows 格式不正确"}, 400)
                clean = {}
                for r in raw_rows:
                    if not isinstance(r, dict):
                        continue
                    name = str(r.get("name") or "").strip()
                    skill = str(r.get("skill") or "").strip()
                    if not name and not skill:
                        continue
                    if not name:
                        return self._json({"ok": False, "error": "存在只填了技能名、没填宠物名字的行"}, 400)
                    if not skill:
                        return self._json({"ok": False, "error": f"宠物「{name}」还没填技能名"}, 400)
                    if not re.fullmatch(r"[\u4e00-\u9fff]{1,5}", skill):
                        return self._json({"ok": False, "error": f"「{name}」技能名「{skill}」需为 1~5 个汉字"}, 400)
                    if name in clean:
                        return self._json({"ok": False, "error": f"宠物「{name}」重复了，请合并或删掉重复行"}, 400)
                    clean[name] = skill
                seen_skill = {}
                for name, skill in clean.items():
                    if skill in seen_skill:
                        return self._json({"ok": False, "error": f"技能「{skill}」同时填给了「{seen_skill[skill]}」和「{name}」，会导致技能反查认错人"}, 400)
                    seen_skill[skill] = name
                for up in (body.get("icon_uploads") or []):
                    if not isinstance(up, dict):
                        continue
                    nm = str(up.get("name") or "").strip()
                    if nm not in clean or not up.get("data_b64"):
                        continue
                    raw = base64.b64decode(str(up["data_b64"]).split(",", 1)[-1])
                    im = _pil_from_bytes(raw)
                    from PIL import Image as _PILImage
                    im = im.resize((56, 56), _PILImage.LANCZOS)
                    os.makedirs(PET_ICON_DIR, exist_ok=True)
                    im.save(os.path.join(PET_ICON_DIR, nm + ".png"))
                rows = [[name, skill, _pet_icon_path(name), ""] for name, skill in clean.items()]
                SB.write_sheet_grid(PET_SHEET, [PET_SHEET_HEAD] + rows, 4)
                _sync_pet_json_from_table(force=True)
                return self._json({"ok": True, "count": len(clean)})
            except Exception as e:
                return self._json({"ok": False, "error": f"保存宠物对照表失败：{e}"}, 500)
        if path == "/api/xinwu_owner":
            try:
                if body.get("action") == "reset":
                    # 信物映射以评分表为准（不动表）；只清掉 json 里的别名/图标配置
                    _write_xinwu_owner_payload({"_说明": _XW_DOC, "_别名": {}, "_图标": {}})
                    st = _sync_xinwu_json_from_table(force=True)
                    return self._json({"ok": True, "count": len(st["items"]), "reset": True})

                raw_items = body.get("items")
                if not isinstance(raw_items, list):
                    return self._json({"ok": False, "error": "参数 items 格式不正确"}, 400)
                main = _xw_table_main()
                clean_items = {}
                for row in raw_items:
                    if not isinstance(row, dict):
                        return self._json({"ok": False, "error": "存在格式不正确的行"}, 400)
                    item = str(row.get("item") or "").replace(" ", "").strip()
                    hero = str(row.get("hero") or "").strip()
                    src = str(row.get("source") or "").strip()
                    if not item and not hero:
                        continue
                    if not item:
                        return self._json({"ok": False, "error": f"存在未填写信物名的行（武将：{hero or '空'}）"}, 400)
                    if len(item) > 6:
                        return self._json({"ok": False, "error": f"信物「{item}」超过 6 个字，识别器目前只支持最多 6 字信物名"}, 400)
                    if not hero:
                        return self._json({"ok": False, "error": f"信物「{item}」还没填归属武将名"}, 400)
                    if item in clean_items:
                        return self._json({"ok": False, "error": f"信物「{item}」重复了，请合并或删掉重复行"}, 400)
                    if item in main or src == "评分表":
                        # 评分表「武将赠礼」里的信物只读（要改请直接改那张表）；这里不改它
                        continue
                    clean_items[item] = hero

                clean_alias = {}
                raw_alias = body.get("aliases") or {}
                if isinstance(raw_alias, dict):
                    for ak, av in raw_alias.items():
                        ak_s, av_s = str(ak or "").strip(), str(av or "").strip()
                        if ak_s and av_s and not ak_s.startswith("_"):
                            clean_alias[ak_s] = av_s

                all_items = set(main) | set(clean_items)
                # 图标：先用上传的新图片（data_b64）落盘到 resource/xinwu_tpl/，再合并路径配置
                staged_uploads = []
                for up in (body.get("icon_uploads") or []):
                    if not isinstance(up, dict):
                        continue
                    uitem = str(up.get("item") or "").replace(" ", "").strip()
                    b64 = str(up.get("data_b64") or "")
                    if not uitem or uitem not in all_items or not b64:
                        continue
                    if b64.startswith("data:") and "," in b64:
                        b64 = b64.split(",", 1)[1]
                    try:
                        raw_img = base64.b64decode(b64, validate=True)
                    except (binascii.Error, ValueError) as e:
                        return self._json({"ok": False, "error": f"信物「{uitem}」上传的图标 base64 无效：{e}"}, 400)
                    try:
                        staged_uploads.append((uitem, _pil_from_bytes(raw_img)))
                    except Exception as e:
                        return self._json({"ok": False, "error": f"信物「{uitem}」的图标文件不是有效图片：{e}"}, 400)

                cur_icons = {}
                try:
                    cur_icons = (_xinwu_owner_state().get("icons") or {})
                except Exception:
                    pass
                clean_icons = dict(cur_icons)
                if isinstance(body.get("icons"), dict):
                    clean_icons = {}
                    for ik, iv in body["icons"].items():
                        k_s = str(ik or "").replace(" ", "").strip()
                        v_s = str(iv or "").strip()
                        if k_s in all_items and v_s:
                            clean_icons[k_s] = v_s
                for uitem, pil_im in staged_uploads:
                    clean_icons[uitem] = _write_icon_pil_to_tpl(pil_im, uitem)
                clean_icons = {k: v for k, v in clean_icons.items() if k in all_items}

                # 补充信物写回评分表「信物补充」sheet
                rows = [[item, hero, clean_icons.get(item, ""), "评分表「武将赠礼」里没有的信物（补充）"]
                        for item, hero in clean_items.items()]
                SB.write_sheet_grid(XW_SUPP_SHEET, [XW_SUPP_HEAD] + rows, 4)

                _write_xinwu_owner_payload({"_说明": _XW_DOC, "_别名": clean_alias, "_图标": clean_icons})
                _sync_xinwu_json_from_table(force=True)
                return self._json({"ok": True, "count": len(all_items)})
            except Exception as e:
                return self._json({"ok": False, "error": f"保存对照表失败：{e}"}, 500)
        if path == "/api/xinwu_owner/import":
            try:
                b64 = str(body.get("data_b64") or "")
                if b64.startswith("data:") and "," in b64:
                    b64 = b64.split(",", 1)[1]
                if not b64:
                    return self._json({"ok": False, "error": "没有收到 Excel 文件内容"}, 400)
                if len(b64) > 50 * 1024 * 1024:
                    return self._json({"ok": False, "error": "Excel 文件过大（超过 35MB）"}, 400)
                raw_xlsx = base64.b64decode(b64)
                res = _import_xinwu_xlsx(raw_xlsx)
                return self._json(res)
            except ValueError as e:
                return self._json({"ok": False, "error": str(e)}, 400)
            except Exception as e:
                return self._json({"ok": False, "error": f"导入 Excel 异常：{e}"}, 500)
        if path == "/api/selfheal_rules":
            try:
                return self._json(_selfheal_rules_save(body))
            except ValueError as e:
                return self._json({"ok": False, "error": str(e)}, 400)
            except Exception as e:
                return self._json({"ok": False, "error": f"保存自愈规则失败：{e}"}, 500)
        if path == "/api/console":
            return self._json(self._console_exec(body))
        return self._send(404, b"not found", "text/plain")

    @staticmethod
    def _fn_params(fn) -> str:
        """取可调用对象的参数签名（去 self），用于生成可直接复制的调用模板。"""
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            return "..."
        parts = []
        for p in sig.parameters.values():
            if p.name in ("self", "cls"):
                continue
            if p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
                continue
            parts.append(p.name if p.default is inspect.Parameter.empty else f"{p.name}=...")
        return ", ".join(parts)

    def _console_menu(self) -> dict:
        """反射运行时可用函数，生成控制台菜单。

        新加到 app/backend/tasker 的方法、以及已加载 agent/core 模块的顶层函数，
        都会被自动收录，无需手动登记；另外合并外置 studio/console_menu.json 里的自定义片段。
        """
        groups = []
        seen = set()
        for obj_name, label, obj in [
            ("app", "app（服务 App）", self.app),
            ("backend", "backend（引擎 MaaBackend）", self.app.backend),
            ("tasker", "tasker（Maa 任务器）", getattr(self.app.backend, "tasker", None)),
        ]:
            if obj is None:
                continue
            items = []
            for name in dir(obj):
                if name.startswith("__"):
                    continue
                try:
                    fn = getattr(obj, name)
                except Exception:
                    continue
                if not callable(fn):
                    continue
                key = (obj_name, name)
                if key in seen:
                    continue
                seen.add(key)
                doc = (inspect.getdoc(fn) or "").strip().splitlines()
                items.append({
                    "name": name,
                    "call": f"{obj_name}.{name}({self._fn_params(fn)})",
                    "doc": doc[0].strip() if doc else "",
                })
            items.sort(key=lambda it: (it["name"].startswith("_"), it["name"].lower()))
            if items:
                groups.append({"label": label, "items": items})

        # 已加载的 agent / core 模块里的顶层函数（新写的自由函数默认进来）
        mod_items = {}
        for mname, mod in list(sys.modules.items()):
            if not getattr(mod, "__file__", None):
                continue
            if not (mname.startswith("agent.") or mname.startswith("core.")):
                continue
            for name, fn in list(vars(mod).items()):
                if name.startswith("__") or not callable(fn):
                    continue
                if getattr(fn, "__module__", None) != mname:
                    continue
                key = (mname, name)
                if key in seen:
                    continue
                seen.add(key)
                doc = (inspect.getdoc(fn) or "").strip().splitlines()
                mod_items[f"{mname}.{name}"] = {
                    "name": f"{mname}.{name}",
                    "call": f"{mname}.{name}({self._fn_params(fn)})",
                    "doc": doc[0].strip() if doc else "",
                }
        if mod_items:
            groups.append({
                "label": "已加载模块函数（自动收录）",
                "items": [mod_items[k] for k in sorted(mod_items)],
            })

        # 外置自定义片段：studio/console_menu.json，可放任意常用调用/自由函数，实时读取
        custom_path = os.path.join(STUDIO, "console_menu.json")
        custom_items = []
        if os.path.isfile(custom_path):
            try:
                with open(custom_path, "r", encoding="utf-8") as fp:
                    data = json.load(fp)
                if isinstance(data, list):
                    for it in data:
                        if isinstance(it, dict) and it.get("call"):
                            custom_items.append({
                                "name": str(it.get("name") or it["call"]),
                                "call": str(it["call"]),
                                "doc": str(it.get("doc") or ""),
                            })
            except Exception as exc:
                custom_items.append({"name": "读取自定义菜单失败", "call": "", "doc": str(exc)})
        if custom_items:
            groups.insert(0, {"label": "自定义片段（console_menu.json）", "items": custom_items})

        return {"groups": groups, "customPath": "studio/console_menu.json"}

    def _console_exec(self, body: dict) -> dict:
        """本地调试控制台：在助手进程内执行 Python 代码，方便随时测试新代码。

        仅监听 127.0.0.1，注入 app/backend/tasker 等运行时对象；捕获 stdout/stderr
        与最后一条表达式的值，任何异常都回传而不影响服务继续运行。
        """
        code = body.get("code", "")
        if not isinstance(code, str) or not code.strip():
            return {"ok": True, "out": ""}
        ns = {
            "__name__": "__console__",
            "app": self.app,
            "backend": self.app.backend,
            "tasker": getattr(self.app.backend, "tasker", None),
            "ROOT": ROOT,
            "STUDIO": STUDIO,
            "os": os, "sys": sys, "json": json, "re": re,
            "time": time, "threading": threading,
        }
        buf = io.StringIO()
        ok = True
        try:
            tree = ast.parse(code, "<console>")
            last = tree.body[-1] if tree.body else None
            head = tree.body[:-1] if isinstance(last, ast.Expr) else tree.body
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                if head:
                    exec(compile(ast.Module(body=head, type_ignores=[]), "<console>", "exec"), ns)
                if isinstance(last, ast.Expr):
                    val = eval(compile(ast.Expression(last.value), "<console>", "eval"), ns)
                    if val is not None:
                        print(repr(val))
        except Exception:
            ok = False
            buf.write(traceback.format_exc())
        return {"ok": ok, "out": buf.getvalue()}

    def _shutdown(self, requested_at: float = 0.0):
        # v3.0.12：这个接口现在只由「退出」按钮和 main.py 的关窗监听调用，都是真退出。
        # 之前为了「F5 刷新别把助手关掉」加的 2.5 秒取消逻辑反而把真退出也取消了
        # （页面每 5 秒一次心跳，永远判定成「刷新」→ 退出按钮点了没反应、重启流程卡住）。
        # 现在：刷新不再发这个请求（前端已去掉 beforeunload 里的 beacon），这里直接退。
        time.sleep(0.6)
        try:
            self.app.set_pick(False)      # 关掉选将胜率浮层，别留孤儿进程
        except Exception:
            pass
        try:
            if self.app._wr is not None and self.app._wr.poll() is None:
                self.app._wr.kill()      # 别留个 OCR 进程在后台
        except Exception:
            pass
        try:
            self.app.backend.shutdown()
        finally:
            os._exit(0)

    # -------------------------------------------------------- 静态文件
    def _static(self, rel: str):
        rel = rel.replace("\\", "/").lstrip("/")
        full = os.path.normpath(os.path.join(WEB, rel))
        if not full.startswith(WEB) or not os.path.isfile(full):
            return self._send(404, b"not found", "text/plain")
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
        }.get(os.path.splitext(full)[1].lower(), "application/octet-stream")
        with open(full, "rb") as fp:
            data = fp.read()
        return self._send(200, data, ctype)

    # -------------------------------------------------------- SSE
    def _sse(self):
        q = self.app.hub.add()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        def send(event: str, data: dict):
            chunk = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
            self.wfile.write(chunk.encode("utf-8"))
            self.wfile.flush()

        try:
            send("hello", {"state": self.app.state, "text": self.app.state_text, "step": self.app.step})
            last_ping = time.time()
            while True:
                try:
                    event, data = q.get(timeout=1.0)
                    send(event, data)
                except queue.Empty:
                    if time.time() - last_ping > 12:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        last_ping = time.time()
        except Exception:
            pass
        finally:
            self.app.hub.drop(q)


def serve(port: int = 8765) -> ThreadingHTTPServer:
    global APP
    boot_log("serve(port=%d) 开始，先构造 App（读 interface.json / profile / Maa 后端）" % port)
    t0 = time.time()
    try:
        app = App()
    except BaseException as exc:            # noqa: BLE001
        import traceback
        boot_log("App 构造失败：%s\n%s" % (exc, traceback.format_exc()))
        raise
    boot_log("App 构造完成，用时 %.2fs" % (time.time() - t0))
    APP = app
    Handler.app = app
    threading.Thread(target=_table_watch_loop, daemon=True).start()
    httpd = None
    for candidate in range(port, port + 12):
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", candidate), Handler)
            httpd.daemon_threads = True
            boot_log("监听 127.0.0.1:%d（%s）" % (candidate, "首选端口" if candidate == port else "首选被占用，顺延"))
            break
        except OSError as exc:
            boot_log("端口 %d 绑定失败：%s" % (candidate, exc))
            continue
    if httpd is None:
        boot_log("8765~8776 全部不可绑定，放弃")
        raise SystemExit("找不到可用端口")
    return httpd


if __name__ == "__main__":
    srv = serve()
    print(f"listening on {srv.server_address}")
    srv.serve_forever()
