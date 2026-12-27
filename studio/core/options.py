"""从 interface.json 读取任务与选项定义，并生成 pipeline_override。

设计目标：完全兼容 MaaFramework interface.json 的 option 语义，
这样原来 MFAAvalonia 里的所有任务/开关/输入框都能原样迁移。
"""

from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass
class InputField:
    name: str
    label: str
    default: str = ""
    kind: str = "string"  # string | int
    description: str = ""  # 该输入框自己的说明，优先于 option.description


@dataclass
class Case:
    name: str
    label: str
    pipeline_override: Dict[str, Any] = field(default_factory=dict)


@dataclass
class OptionSpec:
    name: str
    label: str
    description: str
    kind: str  # input | switch | select
    inputs: List[InputField] = field(default_factory=list)
    cases: List[Case] = field(default_factory=list)
    default_case: str = ""
    pipeline_override: Dict[str, Any] = field(default_factory=dict)
    open_file: str = ""     # 非空时前端会显示「打开文件」按钮（相对项目根目录）
    inline_with: str = ""   # 非空时前端把本输入项并进同名开关那一行（如军令状上限并进允许使用军令状）
    hidden: bool = False    # True：不在任务卡设置区显示（仍参与默认值 / pipeline_override 注入，由千里选点偏好页维护）


@dataclass
class TaskSpec:
    name: str
    entry: str
    description: str
    options: List[OptionSpec] = field(default_factory=list)


def _deep_merge(dst: Dict[str, Any], src: Dict[str, Any]) -> Dict[str, Any]:
    for key, val in src.items():
        if isinstance(val, dict) and isinstance(dst.get(key), dict):
            _deep_merge(dst[key], val)
        else:
            dst[key] = copy.deepcopy(val)
    return dst


def _substitute(node: Any, values: Dict[str, str]) -> Any:
    """替换 {占位符}；整体是一个占位符且值为纯数字时转成 int（用于 max_hit 之类）。"""
    if isinstance(node, dict):
        return {k: _substitute(v, values) for k, v in node.items()}
    if isinstance(node, list):
        return [_substitute(v, values) for v in node]
    if isinstance(node, str):
        stripped = node.strip()
        if stripped.startswith("{") and stripped.endswith("}") and stripped.count("{") == 1:
            key = stripped[1:-1]
            if key in values:
                raw = str(values[key]).strip()
                return int(raw) if raw.lstrip("-").isdigit() else raw
        out = node
        for key, val in values.items():
            out = out.replace("{" + key + "}", str(val))
        return out
    return node


class Interface:
    """interface.json 的运行时视图（只关心任务与选项）。"""

    def __init__(self, path: str):
        self.path = path
        with open(path, "r", encoding="utf-8") as fp:
            data = json.load(fp)
        self.raw = data
        self.version = data.get("version", "")
        self.title = data.get("title", "")
        self.agent = data.get("agent", {}) or {}
        self.option_specs: Dict[str, OptionSpec] = {}
        for name, opt in (data.get("option") or {}).items():
            self.option_specs[name] = self._parse_option(name, opt)
        self.tasks: List[TaskSpec] = []
        for task in data.get("task") or []:
            opts = [self.option_specs[n] for n in (task.get("option") or []) if n in self.option_specs]
            self.tasks.append(
                TaskSpec(
                    name=task.get("name", ""),
                    entry=task.get("entry", ""),
                    description=task.get("description", ""),
                    options=opts,
                )
            )
        self.controllers = data.get("controller") or []
        self.resources = data.get("resource") or []

    @staticmethod
    def _parse_option(name: str, opt: dict) -> OptionSpec:
        inputs = [
            InputField(
                name=i.get("name", ""),
                label=i.get("label", i.get("name", "")),
                default=str(i.get("default", "")),
                kind=i.get("pipeline_type", "string") or "string",
                description=i.get("description", "") or "",
            )
            for i in (opt.get("inputs") or [])
        ]
        cases = [
            Case(
                name=c.get("name", ""),
                label=c.get("label", c.get("name", "")),
                pipeline_override=c.get("pipeline_override") or {},
            )
            for c in (opt.get("cases") or [])
        ]
        default_case = str(opt.get("default_case") or "")
        if not default_case and cases:
            default_case = cases[0].name
        return OptionSpec(
            name=name,
            label=opt.get("label", name),
            description=opt.get("description", ""),
            kind=opt.get("type", "input"),
            inputs=inputs,
            cases=cases,
            default_case=default_case,
            pipeline_override=opt.get("pipeline_override") or {},
            open_file=str(opt.get("open") or ""),
            inline_with=str(opt.get("inline_with") or ""),
            hidden=bool(opt.get("hidden")),
        )

    def task(self, name: str) -> TaskSpec | None:
        for t in self.tasks:
            if t.name == name:
                return t
        # 任务名带提示后缀（例：「每日日常（建议 WorkBuddy 托管）」）时，允许用裸名启动，
        # 免得旧脚本、旧习惯、外部调用一律报「找不到任务」。
        if name:
            for t in self.tasks:
                if t.name.startswith(name):
                    return t
        return None

    def default_values(self, task: TaskSpec) -> Dict[str, str]:
        vals: Dict[str, str] = {}
        for opt in task.options:
            if opt.kind in ("switch", "select"):
                vals[opt.name] = opt.default_case
            else:
                for f in opt.inputs:
                    vals[f.name] = f.default
        return vals

    def build_override(self, task: TaskSpec, values: Dict[str, str]) -> Dict[str, Any]:
        """按选项生成最终 pipeline_override。

        **values 缺省必须用 option 的 default 补全**（2026-11-12 血的教训）：
        `/api/start` 只带 `{"task": "千里单骑无尽"}` 时 values 是空的，
        `_substitute` 找不到 key 就把 `{选将}` **原样**留在 pipeline 里 →
        选将逻辑拿「{选将}」当武将名去搜索、去翻名册，永远找不到，
        「千里开局 → 自定义选将」原地循环几十分钟，看起来就是"流程中断"。
        """
        values = dict(values or {})
        for opt in task.options:
            for f in opt.inputs:
                if not str(values.get(f.name, "") or "").strip() and f.default:
                    values[f.name] = f.default
            if opt.kind in ("switch", "select") and not values.get(opt.name):
                values[opt.name] = opt.default_case
        override: Dict[str, Any] = {}
        for opt in task.options:
            if opt.kind in ("switch", "select"):
                chosen = str(values.get(opt.name) or opt.default_case)
                names = [c.name for c in opt.cases]
                if chosen not in names:            # 存了旧值/手改了值 → 回落默认，别把 {x} 漏下去
                    chosen = opt.default_case
                values[opt.name] = chosen
                if opt.kind == "select":
                    # 下拉框的 option 级 override（如「天罚配置」里的伙伴）先铺，再叠选中项
                    _deep_merge(override, opt.pipeline_override)
                for case in opt.cases:
                    if case.name == chosen:
                        _deep_merge(override, case.pipeline_override)
                        break
            else:
                _deep_merge(override, opt.pipeline_override)
        return _substitute(override, values)

    def agent_command(self) -> List[str]:
        exec_path = self.agent.get("child_exec") or ""
        args = self.agent.get("child_args") or []
        return [exec_path] + list(args)


def find_interface(root: str) -> str:
    return os.path.join(root, "interface.json")
