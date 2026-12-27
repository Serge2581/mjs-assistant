"""agent 模块 16_pick_log — 每局拿取记录（信物 / 赠礼 / 驰援 / 朏朏 / 事件 / 战令…）

为什么单独一个文件：遵循「只提交增量文件」约定 —— 不改 01/02/03/06 的既有逻辑，
只在最后（文件名排序 16 在 15 之后）对拿取入口做一层包装。

记录什么：
  · 每局开始（选将面板打开 = 新一局）：生成一个 run（形如 20261227-183005），写「局开始」；
  · 赠礼拿到奖励：kind=赠礼, item=武将, detail=信物/驰援/资助/武将牌/并肩作战；
  · 信物入手：kind=信物, item=信物归属武将（赠礼刚记过的 12 秒内自动去重）；
  · 驰援：kind=驰援, item=武将（赠礼刚记过的自动去重）；
  · 朏朏：kind=朏朏, item=拿到的效果, detail=本局第 N 次；
  · 其他可扩展：_pick_log_add("战令", ...) / _pick_log_add("事件", ...) 直接调用即可。

落盘：studio/logs/拿取记录.jsonl（追加写，一行一条 JSON，UTF-8，>4MB 轮转 .1）
     字段：ts / run / floor / kind / item / detail / source
局内查询：_pick_log_state（本局内存视图）+ _pick_log_has(kind, item) + _pick_log_snapshot()
"""

_PICK_LOG_PATH = os.environ.get("MJS_PICK_LOG") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "studio", "logs", "拿取记录.jsonl")
_PICK_LOG_LOCK = threading.Lock()
_PICK_LOG_STATE = {"run": "", "started": "", "floor": 0, "items": []}
_PICK_LOG_MAX_MEM = 400
_PICK_LOG_MAX_BYTES = 4 * 1024 * 1024
_FEIFEI_PICK_CN = {
    "partner": "伙伴技能触发概率+8%",
    "encounter": "需要战斗的概率降低",
    "shop": "商店道具价格降低10%",
}


def _pick_log_floor():
    try:
        fl = _map_floor_cache.get("floor") if "_map_floor_cache" in globals() else None
        return int(fl) if fl is not None else 0
    except Exception:  # noqa: BLE001
        return 0


def _pick_log_rotate():
    try:
        if os.path.exists(_PICK_LOG_PATH) and os.path.getsize(_PICK_LOG_PATH) > _PICK_LOG_MAX_BYTES:
            os.replace(_PICK_LOG_PATH, _PICK_LOG_PATH + ".1")
    except Exception:  # noqa: BLE001
        pass


def _pick_log_append(rec):
    try:
        os.makedirs(os.path.dirname(_PICK_LOG_PATH), exist_ok=True)
    except Exception:  # noqa: BLE001
        pass
    try:
        with _PICK_LOG_LOCK:
            _pick_log_rotate()
            with open(_PICK_LOG_PATH, "a", encoding="utf-8") as fp:
                fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as exc:  # noqa: BLE001
        print(f"[拿取记录] 写盘失败（不影响流程）：{type(exc).__name__}: {exc}")


def _pick_log_new_run(reason=""):
    """新一局：重置本局内存视图并写一条「局开始」。"""
    now = time.time()
    run = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    st = _PICK_LOG_STATE
    st["run"] = run
    st["started"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
    st["floor"] = _pick_log_floor()
    st["items"] = []
    rec = {"ts": st["started"], "run": run, "floor": st["floor"], "kind": "局开始",
           "item": "", "detail": str(reason or "")[:60], "source": "reset"}
    _pick_log_append(rec)
    print(f"[拿取记录] 新一局 {run}（本局拿到的信物 / 战令 / 朏朏都会记到 studio/logs/拿取记录.jsonl）")
    return run


def _pick_log_same_group(a, b):
    g1 = ("赠礼", "信物", "驰援")
    g2 = ("朏朏", "事件", "战令")
    if a == b:
        return True
    return a in g1 and b in g1 or (a in g2 and b in g2)


def _pick_log_add(kind, item="", detail="", source="", dedupe_sec=0):
    """记一条本局拿取事件。dedupe_sec>0 时：同组（赠礼/信物/驰援 或 朏朏/事件/战令）同 item
    在 dedupe_sec 秒内重复触发只记一次（防止 _gift_mark 后紧跟 _mark_xinwu_stash 记两遍）。"""
    st = _PICK_LOG_STATE
    if not st["run"]:
        _pick_log_new_run("自动开新局")
    now = time.time()
    item = str(item or "").strip()
    if dedupe_sec and item:
        for old in reversed(st["items"][-12:]):
            if old.get("item") == item and _pick_log_same_group(old.get("kind", ""), kind):
                if now - float(old.get("_ts") or 0) <= dedupe_sec:
                    return False
    rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
           "run": st["run"], "floor": _pick_log_floor(), "kind": kind,
           "item": item, "detail": str(detail or ""), "source": source}
    st["floor"] = rec["floor"]
    st["items"].append(dict(rec, _ts=now))
    if len(st["items"]) > _PICK_LOG_MAX_MEM:
        del st["items"][: len(st["items"]) - _PICK_LOG_MAX_MEM]
    _pick_log_append(rec)
    tail = " · ".join(x for x in (f"{item}" if item else "", detail) if x)
    print(f"[拿取记录] #{len(st['items'])} {kind}：{tail}")
    return True


def _pick_log_snapshot(kind=None):
    """本局内存快照（给前台 / 局内逻辑用）：{run, started, floor, items:[...]}。"""
    st = _PICK_LOG_STATE
    items = [dict(x) for x in st["items"] if kind is None or x.get("kind") == kind]
    for x in items:
        x.pop("_ts", None)
    return {"run": st["run"], "started": st["started"], "floor": st["floor"], "items": items}


def _pick_log_has(kind, item):
    """本局是否已经拿过/记过某项（如 _pick_log_has("信物", "黄忠")）。"""
    for x in _PICK_LOG_STATE["items"]:
        if x.get("kind") == kind and x.get("item") == item:
            return True
    return False


# ============================================================
# 包装现有入口（不改旧文件）
# ============================================================
_ORIG_GIFT_MARK_PL = _gift_mark


def _gift_mark(name, reward):
    ret = _ORIG_GIFT_MARK_PL(name, reward)
    try:
        clean = _hero_alias(name) if "_hero_alias" in globals() else name
        clean = str(clean or "").replace(" ", "")
        label = _reward_label(reward) if "_reward_label" in globals() else str(reward or "")
        if clean and label:
            _pick_log_add("赠礼", clean, detail=label, source="gift", dedupe_sec=12)
    except Exception:  # noqa: BLE001
        pass
    return ret


_ORIG_MARK_XINWU_PL = _mark_xinwu_stash


def _mark_xinwu_stash(name, cat1_list=None):
    ret = _ORIG_MARK_XINWU_PL(name, cat1_list)
    try:
        clean = _clean_hero(name) if "_clean_hero" in globals() else name
        clean = str(clean or "").replace(" ", "")
        if clean:
            _pick_log_add("信物", clean, detail="入手", source="xinwu", dedupe_sec=12)
    except Exception:  # noqa: BLE001
        pass
    return ret


_ORIG_CHIYUAN_PL = _chiyuan_remember


def _chiyuan_remember(name):
    ret = _ORIG_CHIYUAN_PL(name)
    try:
        clean = _hero_alias(name) if "_hero_alias" in globals() else name
        clean = str(clean or "").replace(" ", "")
        if clean:
            _pick_log_add("驰援", clean, detail="领取", source="chiyuan", dedupe_sec=12)
    except Exception:  # noqa: BLE001
        pass
    return ret


_ORIG_FEIFEI_RUN_PL = FeifeiPick.run


def _pl_feifei_run(self, context, argv):
    before_cnt = int(_feifei_pick_count[0]) if "_feifei_pick_count" in globals() else 0
    ok = _ORIG_FEIFEI_RUN_PL(self, context, argv)
    try:
        cnt = int(_feifei_pick_count[0]) if "_feifei_pick_count" in globals() else 0
        if cnt > before_cnt:
            eff = _BR_FEIFEI_LAST_EFFECT[0] if "_BR_FEIFEI_LAST_EFFECT" in globals() else ""
            key = _FEIFEI_EFF_TO_KEY.get(eff, "") if "_FEIFEI_EFF_TO_KEY" in globals() else ""
            name = _FEIFEI_PICK_CN.get(key) or eff or "朏朏效果"
            _pick_log_add("朏朏", name, detail=f"本局第 {cnt} 次", source="feifei")
    except Exception:  # noqa: BLE001
        pass
    return ok


FeifeiPick.run = _pl_feifei_run

_ORIG_RESET_GIFT_STATE_PL = _reset_gift_state


def _reset_gift_state(reason=""):
    ret = _ORIG_RESET_GIFT_STATE_PL(reason)
    try:
        _pick_log_new_run(reason or "新一局")
    except Exception:  # noqa: BLE001
        pass
    return ret
