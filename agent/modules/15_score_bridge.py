"""agent 模块 15_score_bridge — 把评分表引擎（14_score_table）接到现有评分入口。

为什么单独一个文件：遵循「只提交增量文件」约定 —— 不改 01/03/06/08/09/12/13 里
已经跑熟的旧逻辑，只在最后（文件名排序 15 在 14 之后）对现有入口做一层包装。

总开关（可随时回退旧逻辑，不用改代码）：
  环境变量 MJS_SCORE_ENGINE=table（默认）  → 用评分表 ±100 标尺
  环境变量 MJS_SCORE_ENGINE=legacy         → 完全退回旧 weights.json / 旧静态分
  也可写 MJS_SCORE_ENGINE=old / off / 0 视为 legacy。

被接管的 5 个入口（其余旧函数原样保留，作为 legacy 兜底）：
  1) _option_score            → st_option_score（事件三选一 / 火堆 / 墨家制造）
  2) _reward_prio / _hero_prio→ st_gift_score（赠礼选人、页内奖励顺序）
  3) _load_weights            → 覆盖 node_* 节点分（地图特殊地点池 / 人像跳过 / 商店门限）
  4) 朏朏 _feifei_pick_choice  → st_feifei_next（先拿 N 次伙伴概率，再战斗→商店；N=0 即 战斗→商店）
  5) 福袋 FUBAI_EVENTS[*].pick→ 表内福袋事件分（每次表改了自动重建；严格禁选同步）

注意：
  · 评分表路径 / 解析 / 缓存都由 14_score_table 负责（改表即时生效）。
  · 旧常量 PRIO_* 不改：评分表分数映射成旧优先级（100→5、95→8、90→10、…、30→70），
    这样 02/11 里 `== PRIO_TOP_CHIYUAN`、`!= PRIO_XINWU_UNRECORDED` 等既有判断照常成立，
    回退 legacy 时也不会被改坏的常量拖累。
  · 李斯驰援「首轮 100 / 过后 -100」：首轮按当前地图层数 ≤ 1 判定（读不到层数按首轮算）。
  · 朏朏拿取序列：由「先拿几次伙伴概率」N 决定（伙伴×N → 战斗 → 商店，N=0 为 战斗 → 商店）；
    环境变量 MJS_FEIFEI_SEQ 仅测试/临时覆盖用。
"""

import re

_SCORE_TABLE_ENABLED_ENV = "MJS_SCORE_ENGINE"
_BR_FUBAI_SIG = [None]
_BR_FUBAI_ORIG_PICK = {}
_BR_FEIFEI_HISTORY = {"partner": 0, "encounter": 0, "shop": 0}
_BR_FEIFEI_LAST_EFFECT = [""]
_BR_WARNED = {}

_FEIFEI_EFF_TO_KEY = {
    "partner_skill": "partner",
    "encounter_down": "encounter",
    "shop_discount": "shop",
}
_FEIFEI_KEY_TO_EFF = {v: k for k, v in _FEIFEI_EFF_TO_KEY.items()}
_FEIFEI_EFF_MAX = {"partner_skill": 3, "encounter_down": 1, "shop_discount": 1}


def _br_log_once(tag, msg):
    if _BR_WARNED.get(tag):
        return
    _BR_WARNED[tag] = True
    print(f"[ScoreBridge] {msg}")


def _score_table_on():
    """当前是否走评分表：默认开；MJS_SCORE_ENGINE=legacy/old/off/0 关。"""
    raw = str(os.environ.get(_SCORE_TABLE_ENABLED_ENV, "table") or "table").strip().lower()
    return raw not in ("legacy", "old", "off", "0", "false", "no")


# ============================================================
# 1) _option_score：直接走评分表引擎（查表 → 兜底关键字引擎）
# ============================================================
_ORIG_OPTION_SCORE = _option_score


def _option_score(text, green=False):
    if not _score_table_on():
        return _ORIG_OPTION_SCORE(text, green=green)
    try:
        # 规则表里没有「绿字」条目；green_bonus 传 0（与第 1 步对齐口径一致）
        return int(st_option_score(text, green=green, green_bonus=0))
    except Exception as exc:  # noqa: BLE001
        _br_log_once("opt", f"评分表读取失败，本次回退旧 _option_score：{type(exc).__name__}: {exc}")
        return _ORIG_OPTION_SCORE(text, green=green)


# ============================================================
# 2) _reward_prio：赠礼按评分表给优先级（保留旧 PRIO_* 语义与哨兵值）
# ============================================================
_ORIG_REWARD_PRIO = _reward_prio


def _br_first_round():
    """李斯驰援「首轮」判定：当前地图层数 ≤ 1；读不到层数按首轮宽松处理。"""
    try:
        fl = _map_floor_cache.get("floor") if "_map_floor_cache" in globals() else None
        if fl is None:
            return True
        return int(fl) <= 1
    except Exception:  # noqa: BLE001
        return True


def _br_score_to_prio(sc):
    """评分表分（越高越好）→ 旧优先级（越小越好），保持 PRIO_TOP_CHIYUAN=8 可比较。"""
    sc = int(sc)
    if sc >= 100:
        return 5
    if sc >= 95:
        return 8
    if sc <= -100:
        return PRIO_BLOCKED
    return 100 - sc


def _br_reward_prio(name, reward, cat1_list=None, cat2_list=None, blocked=None, tidy_on=None):
    clean = _hero_alias(name)
    if not clean or reward not in REWARD_ORDER:
        return PRIO_TAKEN
    got = _taken_of(clean)
    if reward in got:
        return PRIO_TAKEN

    ctx = _gift_ctx_get()
    blk = ctx["blocked"] if blocked is None else blocked
    # 李斯的资助仍沿用「本局还没拿过任何资助 → 全盘第一个」口径（表内 100 分同义）
    if reward == "资助" and clean in GIFT_ZIZHU_FIRST:
        return 5 if not _zizhu_taken() else PRIO_TAKEN
    if _gift_blocked(clean, reward, blk):
        return PRIO_BLOCKED

    state = {"first_round": _br_first_round()}
    sc = st_gift_score(clean, reward, state=state, blocked=None)
    if sc is None:
        # 表里没有这个武将：退回旧逻辑（例如尚未录入的新武将）
        return _ORIG_REWARD_PRIO(clean, reward, cat1_list, cat2_list, blocked, tidy_on)
    # 龙且：表里静态 55（范增未到手）；范增驰援到手后按表内「特殊说明」升到 95
    if clean == "龙且" and reward == "驰援" and "驰援" in _taken_of("范增"):
        sc = 95
    if int(sc) <= -100:
        return PRIO_BLOCKED
    # 未录入归属信物：沿用旧档（优先级 25，在普通驰援 30 之前），
    # 11_liuhe_legacy 的 _unrecorded_xinwu_hits 靠这个哨兵值识别
    if reward == "信物" and _xinwu_owner_unrecorded(clean):
        return PRIO_XINWU_UNRECORDED
    return _br_score_to_prio(sc)


def _reward_prio(name, reward, cat1_list=None, cat2_list=None, blocked=None, tidy_on=None):
    if not _score_table_on():
        return _ORIG_REWARD_PRIO(name, reward, cat1_list, cat2_list, blocked, tidy_on)
    try:
        return _br_reward_prio(name, reward, cat1_list, cat2_list, blocked, tidy_on)
    except Exception as exc:  # noqa: BLE001
        _br_log_once("gift", f"赠礼评分表读取失败，本次回退旧 _reward_prio：{type(exc).__name__}: {exc}")
        return _ORIG_REWARD_PRIO(name, reward, cat1_list, cat2_list, blocked, tidy_on)


# ============================================================
# 3) _load_weights：节点选点分改由评分表提供（其余键同步成新标尺，供日志/旧辅助用）
# ============================================================
_ORIG_LOAD_WEIGHTS = _load_weights


def _br_apply_weights(w):
    """把评分表里的节点分与兜底权重覆盖进旧权重字典（不改旧 JSON 文件）。"""
    tab = st_table()
    nodes = st_node_weights()
    for k, v in nodes.items():
        if k in w:
            w[k] = int(v)
    # 朏朏：初次/再次已合并为 node_feifei（表内 10）；表里读不到时按 10 兜底
    w["node_feifei"] = int(nodes.get("node_feifei", 10))
    w.pop("node_feifei_first", None)
    wt = tab["weights"]
    w["option_green_bonus"] = 0
    w["option_money_gain"] = int(wt["money_gain"])
    w["option_money_loss"] = int(wt["money_loss"])
    w["option_money_all_loss"] = int(wt["money_all"])
    w["option_money_half_loss"] = int(wt["money_half"])
    w["option_money_double"] = int(wt["money_double"])
    w["option_hero_card_score"] = int(wt["hero_card"])
    w["option_veto_score"] = int(wt["veto"])
    for k, v in wt["add"].items():
        w[f"attr_{k}_add"] = int(v)
    for k, v in wt["sub"].items():
        w[f"attr_{k}_sub"] = int(v)
    for k, v in wt["deck"].items():
        old_k = "xingdong" if k == "action" else k
        w[f"deck_{old_k}_score"] = int(v)
    return w


def _load_weights(verbose=False):
    w = _ORIG_LOAD_WEIGHTS(verbose)
    if not _score_table_on():
        return w
    try:
        return _br_apply_weights(w)
    except Exception as exc:  # noqa: BLE001
        _br_log_once("weights", f"评分表读取失败，本次回退旧 weights：{type(exc).__name__}: {exc}")
        return w


# ============================================================
# 4) 朏朏：按拿取序列选效果（st_feifei_next）
# ============================================================
_ORIG_FEIFEI_PICK_CHOICE = _feifei_pick_choice


def _br_feifei_seq():
    """拿取顺序（先战斗后商店）：由「先拿几次伙伴概率」N 决定 = 伙伴×N → 战斗 → 商店。

    N=0 不提权 → 直接 战斗 → 商店（之后补满剩余伙伴）。MJS_FEIFEI_SEQ 仅测试/临时覆盖用。
    """
    raw = os.environ.get("MJS_FEIFEI_SEQ", "").strip()
    if raw:
        return st_feifei_parse_seq(raw)
    n = 0
    try:
        n = int(_feifei_boost_n()) if "_feifei_boost_n" in globals() else 0
    except Exception:  # noqa: BLE001
        n = 0
    n = max(0, min(3, n))
    return tuple(["partner"] * n + ["encounter", "shop"])


def _feifei_pick_choice(found, rows):
    if not _score_table_on():
        return _ORIG_FEIFEI_PICK_CHOICE(found, rows)
    try:
        candidates = [r for r in (rows or [])
                      if r.get("name") in found and r.get("effect") in _FEIFEI_EFFECT_PRIORITY]
        if not candidates:
            return None, None, "未识别到任何效果描述，本帧不猜"
        want = st_feifei_next(_BR_FEIFEI_HISTORY, _br_feifei_seq())
        want_eff = _FEIFEI_KEY_TO_EFF.get(want, want)
        pick = next((r for r in candidates if r.get("effect") == want_eff), None)
        if pick is None:
            # 序列想拿的那项本帧没识别到：在可用项里按表内分值从高到低兜底
            scores = st_feifei_scores()
            candidates.sort(key=lambda r: (-int(scores.get(_FEIFEI_EFF_TO_KEY.get(r["effect"], ""), 0)),
                                           r["box"][1]))
            pick = candidates[0]
        effect = pick["effect"]
        _BR_FEIFEI_LAST_EFFECT[0] = effect
        chosen = pick["name"]
        name_cn = _FEIFEI_EFFECT_NAMES.get(effect, effect)
        hist = "/".join(f"{k}:{v}" for k, v in _BR_FEIFEI_HISTORY.items() if v)
        tag = (f"按评分表序列选「{name_cn}」（已拿 {hist or '无'}，本次应拿 {want}）"
               f"｜描述：{pick['description']}")
        return chosen, found[chosen], tag
    except Exception as exc:  # noqa: BLE001
        _br_log_once("feifei", f"朏朏评分表读取失败，本次回退旧逻辑：{type(exc).__name__}: {exc}")
        return _ORIG_FEIFEI_PICK_CHOICE(found, rows)


# 选完并确认面板关闭后，把本次效果记进拿取次数（拿了几次一目了然）
_ORIG_FEIFEI_PICK_RUN = FeifeiPick.run


def _feifei_pick_run(self, context, argv):
    if not _score_table_on():
        return _ORIG_FEIFEI_PICK_RUN(self, context, argv)
    before = _feifei_chosen[0]
    ok = _ORIG_FEIFEI_PICK_RUN(self, context, argv)
    if before and not _feifei_chosen[0]:
        eff = _BR_FEIFEI_LAST_EFFECT[0]
        key = _FEIFEI_EFF_TO_KEY.get(eff)
        if key:
            mx = _FEIFEI_EFF_MAX.get(eff, 3)
            _BR_FEIFEI_HISTORY[key] = min(mx, int(_BR_FEIFEI_HISTORY.get(key, 0)) + 1)
            picked = int(_feifei_pick_count[0]) if "_feifei_pick_count" in globals() else 0
            boost = min(3, int(_feifei_boost_n())) if "_feifei_boost_n" in globals() else 0
            pt = int(_BR_FEIFEI_HISTORY.get("partner", 0) or 0)
            extra = (f"，先拿 {boost} 次伙伴概率还剩 {max(0, boost - pt)} 次" if boost else "，未设提权")
            print(f"[Feifei] 本局已拿次数：{dict(_BR_FEIFEI_HISTORY)}（共 {picked} 次{extra}）")
    return ok


FeifeiPick.run = _feifei_pick_run

_ORIG_RESET_GIFT_STATE = _reset_gift_state


def _reset_gift_state(reason=""):
    for k in _BR_FEIFEI_HISTORY:
        _BR_FEIFEI_HISTORY[k] = 0
    _BR_FEIFEI_LAST_EFFECT[0] = ""
    return _ORIG_RESET_GIFT_STATE(reason)


# ============================================================
# 5) 福袋：FUBAI_EVENTS 的 pick 分改由表内福袋事件表生成
# ============================================================
_ORIG_FUBAI_OPTIONS = _fubai_options
_ORIG_FUBAI_STRICT_FILTER = _fubai_strict_filter

for _ev, _conf in list(FUBAI_EVENTS.items()):
    _BR_FUBAI_ORIG_PICK[_ev] = dict(_conf.get("pick") or {})


def _br_table_title(text):
    m = re.search(r"【([^】]+)】", str(text or ""))
    return (m.group(1) if m else str(text or "")).strip()


def _br_apply_fubai_scores(force=False):
    """把表内「福袋事件」每个事件的分转成 pick（10/20/30… 越低越优先，同旧代码口径）。"""
    tab = st_table()
    sig = (tab.get("path"), tab.get("mtime"))
    if not force and _BR_FUBAI_SIG[0] == sig:
        return
    by_name = {g["event"]: g["items"] for g in tab["fubai"]["events"]}
    for ev, conf in FUBAI_EVENTS.items():
        group = next((items for name, items in by_name.items() if ev in name), None)
        if not group:
            continue
        best = {}
        for idx, it in enumerate(group):
            title = _br_table_title(it.get("text"))
            if not title:
                continue
            sc = int(it.get("score", 0))
            prev = best.get(title)
            if prev is None or sc > prev[0]:
                best[title] = (sc, idx)
        ordered = sorted(best.items(), key=lambda kv: (-kv[1][0], kv[1][1]))
        pick = {}
        for rank, (title, _meta) in enumerate(ordered, 1):
            pick[title] = rank * 10
        if pick:
            conf["pick"] = pick
    _BR_FUBAI_SIG[0] = sig


def _fubai_options(context, event, page=None):
    if not _score_table_on():
        # 从评分表模式中途切回 legacy 时，把原静态 pick 还原，保证真的能回退
        if _BR_FUBAI_SIG[0] is not None:
            for ev, pick in _BR_FUBAI_ORIG_PICK.items():
                if ev in FUBAI_EVENTS:
                    FUBAI_EVENTS[ev]["pick"] = dict(pick)
            _BR_FUBAI_SIG[0] = None
        return _ORIG_FUBAI_OPTIONS(context, event, page=page)
    try:
        _br_apply_fubai_scores()
    except Exception as exc:  # noqa: BLE001
        _br_log_once("fubai", f"福袋评分表读取失败，沿用当前 pick：{type(exc).__name__}: {exc}")
    opts = _ORIG_FUBAI_OPTIONS(context, event, page=page)
    # 世子之争：表内「兴兵夺权」220 分最高，但只有主页缓存血量 >15 才能赌；
    # 其余情况把它压到本层最后（保留原动态安全口径，血量>15 时 HandleFubaiEvent 会 boost）。
    if event == "世子之争" and opts:
        try:
            hp, _age = _cached_hp()
            if not (hp is not None and hp > FUBAI_HP_CHOOSE_XINGBING):
                opts = sorted(opts, key=lambda o: ("兴兵夺权" in o[1], o[0], len(o[3])))
        except Exception:  # noqa: BLE001
            pass
    return opts


def _fubai_strict_filter(event, opts):
    if not _score_table_on():
        return _ORIG_FUBAI_STRICT_FILTER(event, opts)
    # 表内标题是「上书陈词 / 试图叫醒 / 按原计划点火」，用包含匹配保持旧严格禁选口径
    if event == "三顾茅庐":
        return [o for o in opts if "叫醒" in str(o[1])]
    if event == "老将之忧":
        return [o for o in opts if "上书" not in str(o[1])]
    if event == "火噬连营":
        return [o for o in opts if "点火" not in str(o[1])]
    return list(opts)


if _score_table_on():
    try:
        st_table()
        _br_apply_fubai_scores(force=True)
        print(f"[ScoreBridge] 已接入评分表（{os.path.basename(_ST_TABLE_NAME)}）："
              f"选项/赠礼/选点/朏朏/福袋 5 处评分入口；"
              f"回退旧逻辑可设环境变量 {_SCORE_TABLE_ENABLED_ENV}=legacy")
    except Exception as exc:  # noqa: BLE001
        _br_log_once("boot", f"评分表预加载失败（将在用到时重试/回退）：{type(exc).__name__}: {exc}")
else:
    print("[ScoreBridge] MJS_SCORE_ENGINE=legacy：保持旧评分逻辑（weights.json / 旧静态分）")
