"""
赠礼选择 Agent — 状态管理
=======================
全局变量：
  _claimed_cat1: set[str]   — 已拿到信物并排除的武将名
  _claimed_cat2: set[str]   — 已拿到"驰援"并排除的武将名
"""

from datetime import datetime
import base64
import difflib
import glob
import hashlib
import json
import math
import os
import random
import re
import subprocess
import sys
import threading
import time

import numpy as np

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.context import Context
from maa.pipeline import JRecognitionType, JOCR
import cv2

from maa.tasker import Tasker

# 2026-12-26：事件选项评分权重改由 studio/weights.json 提供，
# load_weights() 按文件修改时间自动重载，用户在二级页面改完立即生效（无需重启/停任务）。
_STUDIO_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "studio"))
if _STUDIO_DIR not in sys.path:
    sys.path.insert(0, _STUDIO_DIR)
from weights import load_weights as _load_weights  # noqa: E402

# ============================================================
# 版本（2026-12-27）：agent/main.py 只保留核心调度，功能拆到 agent/modules/
#   · 仅增量 / 补丁更新 → 3.3.x（末位 +1，不动 main.py 核心）
#   · 改动 main.py 核心调度 → 3.4.x（第二位 +1）
# 约定：modules/ 下文件按文件名顺序加载进 main 的命名空间（同一 globals），
#       所以模块之间可直接互相调用、共享全局变量，无需 import；
#       新增功能 = 新增一个 NN_xxx.py，不改老文件 → 协作者只提交增量文件，
#       Release 也只发补丁包（用到哪个文件改哪个）。
# ============================================================
AGENT_VERSION = "3.4.4"


def _load_agent_modules():
    """按文件名顺序把 modules/*.py 全部执行进本模块的 globals（核心调度）。"""
    import glob as _glob
    here = os.path.dirname(os.path.abspath(__file__))
    mod_dir = os.path.join(here, "modules")
    files = sorted(_glob.glob(os.path.join(mod_dir, "[0-9][0-9]_*.py")))
    if not files:
        raise RuntimeError("agent/modules 为空：请检查安装包是否完整（补丁包漏发模块文件？）")
    g = globals()
    prev_name = g.get("__name__")
    for fp in files:
        with open(fp, encoding="utf-8") as f:
            code = f.read()
        # 模块是被 exec 进 __main__ 的 globals：先改掉 __name__，
        # 防止模块里残留的 `if __name__ == "__main__"` 提前执行（会阻塞后续模块加载）
        g["__name__"] = "mjs_agent_module"
        try:
            exec(compile(code, fp, "exec"), g, g)
        finally:
            g["__name__"] = prev_name


_load_agent_modules()

if __name__ == "__main__":
    main()
