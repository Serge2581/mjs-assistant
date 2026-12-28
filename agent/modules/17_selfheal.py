"""通用事件面板自愈模块（内置脱困第二层）。

由 agent/main.py 的 _load_agent_modules() 按文件名顺序加载进 main 命名空间，
提供 custom_recognition("selfheal_panel") 与 custom_action("selfheal_handle")，
对应 resource/pipeline/临时战斗.json 的「通用面板自愈」节点。
外置规则 agent/selfheal_rules.json 按 mtime 热加载，改完保存即生效无需重启。
"""

import json
import os
import re
import time

# 弹窗守卫（本模块自带，独立于主线其它模块）
_ACQUIRE_CLOSE_WORDS = ("点击空白", "空白处关闭", "点击任意", "点击其他处")
_ACQUIRE_ROI = (320, 440, 640, 210)


def _acquire_popup_box(context, img=None, page=None):
    if page is None:
        page = _all_ocr(context, _ACQUIRE_ROI, image=img)
    for t, b in page:
        st = (t or "").replace(" ", "")
        if any(w in st for w in _ACQUIRE_CLOSE_WORDS) and len(st) <= 22:
            return b
    return None


def _dismiss_acquire(context, img=None, tries=3):
    closed = False
    for _ in range(tries):
        if _stopping():
            break
        b = _acquire_popup_box(context, img)
        if b is None:
            break
        cx, cy = _click_box(context, b)
        print(f"[ModalGuard] 关闭提示弹窗 @({cx},{cy})")
        time.sleep(_jitter(0.9))
        img = _me_snap(context)
        if _acquire_popup_box(context, img) is None:
            closed = True
            break
    return closed


# ==================== 通用事件面板自愈模块 ====================
# 目标：以后新增专属面板只需在 _SELFHEAL_PANEL_RULES 里加一行字典，不用改任何 pipeline 节点：
#   - 已有 custom_action 时直接写 "action": "动作名"（无需新写函数）；
#   - 复杂逻辑才用 "handler": 函数(context)。
# 未登记的「请选择…」模态面板自动走内置通用兜底选择，也不需要加函数。
# pipeline 里只有唯一节点「通用面板自愈」（custom_recognition=selfheal_panel / action=selfheal_handle）。

_SELFHEAL_PANEL_RULES = [
    {
        "name": "十常侍蛊惑",
        "all_of": ("蛊惑",),                 # 整屏 OCR 同时包含这些词即交给该动作
        "action": "handle_ten_reward",      # 直接复用已有 custom_action 名
    },
]
# 外置规则表：studio 界面「自愈规则编辑」写这个文件，本进程按 mtime 热加载，改完保存即生效无需重启。
# 文件不存在/损坏时回退上面的内置 _SELFHEAL_PANEL_RULES；文件存在（含空列表 []）则以文件为准。
_SELFHEAL_RULES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "selfheal_rules.json")
_selfheal_ext_rules_cache = {"mtime": None, "rules": None}


def _selfheal_rules():
    path = _SELFHEAL_RULES_FILE
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        _selfheal_ext_rules_cache["mtime"] = None
        _selfheal_ext_rules_cache["rules"] = None
        return _SELFHEAL_PANEL_RULES
    if _selfheal_ext_rules_cache["mtime"] == mtime and _selfheal_ext_rules_cache["rules"] is not None:
        return _selfheal_ext_rules_cache["rules"]
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data = data.get("rules")
        if not isinstance(data, list):
            raise ValueError("rules 不是列表")
        rules = []
        for it in data:
            if not isinstance(it, dict):
                continue
            name = str(it.get("name") or "").strip()
            kws = it.get("all_of") or ()
            if isinstance(kws, str):
                kws = re.split(r"[,，、;；]+", kws)
            kws = tuple(dict.fromkeys(str(k).strip() for k in kws if str(k).strip()))
            action = str(it.get("action") or "").strip()
            if name and kws and action:
                rules.append({"name": name, "all_of": kws, "action": action})
        _selfheal_ext_rules_cache["mtime"] = mtime
        _selfheal_ext_rules_cache["rules"] = rules
        print(f"[SelfHeal] 已加载外置自愈规则 {len(rules)} 条：{path}")
        return rules
    except Exception as e:
        print(f"[SelfHeal] 读取外置规则失败，用内置规则兜底：{e}")
        return _SELFHEAL_PANEL_RULES
_selfheal_log_at = [0.0, ""]
_selfheal_generic_tries = {}                 # prompt -> (次数, 首次时间戳)


def _selfheal_excluded(context, page, text, img=None):
    """自愈模块不抢的界面：朏朏专属面板、伙伴界面、战斗手牌区、主城、地图主界面。"""
    if "技能触发概率" in text:
        return "伙伴/概率界面"
    if img is not None and _is_feifei_panel(context, _canvas(img), text):
        return "朏朏面板"
    if sum(1 for k in ("结束回合", "本回合", "离开中") if k in text) >= 1:
        return "战斗界面"
    if sum(1 for k in ("竞技", "房间", "煮酒", "招募") if k in text) >= 2:
        return "主城界面"
    return ""


def _selfheal_find_prompt(page):
    """找底部/中部提示词「请选择…」（长度限制避免长段描述误判）。"""
    cands = []
    for t, b in page:
        if "请选择" in t and len(t) <= 18 and 90 <= b[1] <= 665:
            cands.append((t, b))
    cands.sort(key=lambda tb: tb[1][1])
    return cands[0] if cands else None


def _selfheal_detect(context, page, img=None):
    """返回 (rule_dict 或 None, prompt_tuple 或 None, 排除原因)。"""
    if not page:
        return None, None, "无 OCR 文字"
    # 内置通用契约优先于外置规则与页面排除：任何「点击空白处关闭」类提示弹窗
    # 都可能叠在战斗/伙伴/地图之上，永远先关掉，不再依赖用户逐条维护关键词。
    if any(any(w in (t or "").replace(" ", "") for w in _ACQUIRE_CLOSE_WORDS)
           and len((t or "").replace(" ", "")) <= 22 for t, _ in page):
        return {"name": "通用提示弹窗", "all_of": (), "action": "dismiss_acquire"}, None, ""
    text = " ".join(t for t, _ in page)
    why = _selfheal_excluded(context, page, text, img)
    if why:
        return None, None, why
    for rule in _selfheal_rules():
        if all(k in text for k in rule["all_of"]):
            return rule, None, ""
    prompt = _selfheal_find_prompt(page)
    if prompt is not None:
        if "当前挑战" in text or "千里单骑" in text:
            return None, None, "地图主界面"
        return None, prompt, ""
    return None, None, ""


@AgentServer.custom_recognition("selfheal_panel")
class SelfhealPanel(CustomRecognition):
    """通用模态面板识别：命中注册表专属特征或通用「请选择…」提示。"""

    def analyze(self, context, argv):
        img = getattr(argv, "image", None)
        page = _all_ocr(context, image=img)
        rule, prompt, _why = _selfheal_detect(context, page, img)
        now = time.time()
        if rule is not None:
            if now - _selfheal_log_at[0] > 5 or _selfheal_log_at[1] != rule["name"]:
                _selfheal_log_at[:] = [now, rule["name"]]
                print(f"[SelfHeal] 识别到专属面板「{rule['name']}」→ 交给已注册处理器")
            return [0, 0, 1280, 720]
        if prompt is not None:
            sig = prompt[0]
            if now - _selfheal_log_at[0] > 5 or _selfheal_log_at[1] != sig:
                _selfheal_log_at[:] = [now, sig]
                print(f"[SelfHeal] 识别到未登记的「{prompt[0]}」面板 → 走通用兜底")
            return list(prompt[1])
        return None


def _selfheal_generic_choose(context, page, prompt):
    """未登记的「请选择…」面板通用兜底：找选项行，挑负面代价最小的一行点标题，再点确认。"""
    ptext, pbox = prompt
    py = pbox[1]
    # 收集面板中部候选文字（排除提示词、底部按钮、过短噪声），按 y 聚成行
    skip_words = ("取消", "关闭", "返回", "确定", "确认", "退出")
    rows = []
    for t, b in page:
        t = t.strip()
        if len(t) < 2 or "请选择" in t or any(w in t for w in skip_words):
            continue
        if not (110 <= b[1] <= 630):
            continue
        placed = False
        for row in rows:
            if abs(row["y"] - b[1]) <= 24:
                row["items"].append((t, b))
                placed = True
                break
        if not placed:
            rows.append({"y": b[1], "items": [(t, b)]})
    if not rows:
        print(f"[SelfHeal] 「{ptext}」未找到可点选项文字，交回 pipeline")
        return True

    # 每行取最左侧文字当标题，并用下方描述带算 EVENT_BAD 负面代价分
    scored_rows = []
    for row in sorted(rows, key=lambda r: r["y"]):
        items = sorted(row["items"], key=lambda tb: tb[1][0])
        t0, b0 = items[0]
        ry = row["y"]
        band = "".join(t for t, b in page if ry - 8 <= b[1] <= ry + 85 and "请选择" not in t)
        bad = sum(w for k, w in EVENT_BAD if k in band)
        scored_rows.append((bad, ry, t0, b0))

    # 同一面板最多自动尝试 6 次，防点不动时死循环；每次失败后轮换候选行
    now = time.time()
    cnt, ts = _selfheal_generic_tries.get(ptext, (0, now))
    if now - ts > 180:
        cnt, ts = 0, now
    cnt += 1
    _selfheal_generic_tries[ptext] = (cnt, ts)
    if cnt > 6:
        print(f"[SelfHeal] 「{ptext}」已尝试 {cnt - 1} 次仍未关闭，本轮不再盲点，交回 pipeline")
        return True

    scored_rows.sort(key=lambda r: (r[0], r[1]))
    pick_row = scored_rows[(cnt - 1) % min(len(scored_rows), 3)] if cnt > 2 else scored_rows[0]
    bad, ry, t0, b0 = pick_row
    cx, cy = _click_box(context, b0)
    print(f"[SelfHeal] 通用兜底选「{t0}」（负面分 {bad}，第 {cnt} 次尝试）@({cx},{cy})")
    time.sleep(_jitter(1.3))

    for _ in range(2):
        cur = _all_ocr(context)
        hit = next(((t2, b2) for t2, b2 in cur
                    if t2.strip() in ("确定", "确认") and len(t2.strip()) <= 3), None)
        if not hit:
            break
        cx2, cy2 = _click_box(context, hit[1])
        print(f"[SelfHeal] 点确认「{hit[0]}」@({cx2},{cy2})")
        time.sleep(_jitter(1.2))
    return True


def _selfheal_run_rule(context, rule):
    """执行注册表规则：优先按已有 custom_action 名直接调起（不写新函数），否则调用 handler 函数。"""
    act_name = rule.get("action")
    if act_name:
        res = context.run_action(
            "_selfheal_invoke",
            box=(0, 0, 1280, 720),
            pipeline_override={
                "_selfheal_invoke": {
                    "recognition": {"type": "DirectHit"},
                    "action": {"type": "Custom", "param": {"custom_action": act_name}},
                }
            },
        )
        return res is not None
    fn = rule.get("handler")
    return bool(fn(context)) if callable(fn) else False


@AgentServer.custom_action("dismiss_acquire")
class DismissAcquire(CustomAction):
    """统一关闭「点击空白处关闭」类纯提示弹窗（供自愈注册表与 pipeline 调用）。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            _dismiss_acquire(context)
        except Exception as e:
            print(f"[ModalGuard] 关闭提示弹窗异常: {e}")
        return True


@AgentServer.custom_action("selfheal_handle")
class SelfhealHandle(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            if _stopping():
                return True
            img = _me_snap(context)
            page = _all_ocr(context, image=img)
            rule, prompt, why = _selfheal_detect(context, page, img)
            if rule is not None:
                return _selfheal_run_rule(context, rule)
            if prompt is not None:
                return _selfheal_generic_choose(context, page, prompt)
            print(f"[SelfHeal] 面板已不在当前画面（{why}），不点击")
            return True
        except Exception as e:
            print(f"[SelfHeal] 异常: {e}")
            return True
