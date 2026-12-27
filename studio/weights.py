"""事件选项评分权重 — 服务端与自定义动作进程共用的单一数据源。

用户在二级页面改完权重后写到 studio/weights.json；agent/main.py 每次评分前
调用 load_weights()，按文件修改时间自动重载，因此**不中断挂机、不重启服务**
即可在下一次事件判定时生效。
"""

from __future__ import annotations

import json
import os
import time

STUDIO = os.path.dirname(os.path.abspath(__file__))
WEIGHTS_PATH = os.path.join(STUDIO, "weights.json")
PRESETS_PATH = os.path.join(STUDIO, "weights_presets.json")
PRESET_SLOTS = 3

# (键名, 中文名, 默认值, 最小值, 最大值, 说明)
# 2026-12-26 11:25 用户口径：按「武将信息」面板的 8 项战役属性逐个分开，
# 增/减各一档；牌堆加牌按 战法 / 行动 / 装备 分开，行动里的 杀 / 易 再单独拎出。
# 默认分值对齐此前逐条校准过的历史口径。
WEIGHTS_META = [
    # ---- 地图节点选择（2026-12-26 12:36 用户口径：特殊地点含朏朏在内统一按权重选点，仅默认战斗保留固定在前）----
    # 分越高越先踩（≥0 为愿意去）；负分=不想去（图标不点，人像能跳就跳）。全没得选时按分从高到低兜底。
    ("node_feifei_first", "朏朏（初次）", 0, -10000, 10000,
     "本局第一次遇朏朏（尚未做过朏朏选择）的选点权重：进特殊地点池同比分；负分=初次也不主动踩"),
    ("node_feifei", "朏朏", 0, -10000, 10000,
     "本局第二次及以后遇朏朏的选点权重：进特殊地点池同比分；面板内选项仍固定按 伙伴+8%>减战>9折 挑"),
    ("node_ten", "十常侍", 0, -10000, 10000, "地图选点权重：分越高越先去；负分=不想去（只选带太平百钱的选项）"),
    ("node_baqing", "巴清（商店）", 11, -10000, 10000, "地图选点权重：分越高越先进；需太平百钱≥60门限；负分=不想去"),
    ("node_lvbuwei", "吕不韦（商店）", 12, -10000, 10000, "地图选点权重：分越高越先进；需太平百钱≥60门限；负分=不想去"),
    ("node_fire", "火堆", 0, -10000, 10000, "地图选点权重：分越高越先去；负分=不想去（面板内按选项权重评分）"),
    ("node_bag", "福袋", 0, -10000, 10000, "地图选点权重：分越高越先去；负分=不想去"),
    ("node_zuoci", "左慈 / 疯疯老道", 0, -10000, 10000,
     "人像事件（点开看标题才知）：负分则点再想一想跳过；非负分参与；全没得选时负得最少的优先"),
    ("node_zhanxing", "占星术士 / 诸葛亮", 0, -10000, 10000,
     "人像事件（点开看标题才知）：负分则跳过/尽量不开；非负分参与；全没得选时负得最少的优先"),
    ("node_mozi", "墨家巨子 / 墨子", 0, -10000, 10000,
     "人像事件：负分则跳过；非负分主动开（制造三选一仍避开黑名单技能）；全没得选时负得最少的优先"),
    ("node_xiannv", "神秘修仙女", 0, -10000, 10000,
     "人像事件：负分则点再想一想跳过；非负分参与；全没得选时负得最少的优先"),
    ("node_gouka", "小狗挡道 / 狗卡 / 卡卡转盘", 0, -10000, 10000,
     "人像事件：负分则尽量不去；非负分主动去；真进了面板仍按花碎银优先规则选（180s 限 3 次）"),
    # ---- 战役属性：先列全部增加，再列全部减少（界面第一列增加、第二列减少）----
    # 2026-12-26 11:35 用户口径：增加默认全部 60，绿字默认 50，减少与其余各项默认全部 0。
    ("attr_speed_add", "速度增加", 60, -10000, 10000, "速度增加时的加分"),
    ("attr_hand_add", "初始手牌增加", 60, -10000, 10000, "初始手牌增加时的加分"),
    ("attr_draw_add", "摸牌增加", 60, -10000, 10000, "每回合摸牌数增加的加分"),
    ("attr_handlimit_add", "手牌上限增加", 60, -10000, 10000, "手牌上限增加时的加分"),
    ("attr_hplimit_add", "体力上限增加", 60, -10000, 10000, "体力上限增加时的加分"),
    ("attr_sha_damage_add", "杀的伤害增加", 60, -10000, 10000, "杀/战法伤害增加的加分"),
    ("attr_zhanfa_damage_add", "战法增伤增加", 60, -10000, 10000, "战法增伤 / 战法伤害增加的加分"),
    ("attr_sha_count_add", "出杀次数增加", 60, -10000, 10000, "每回合出杀次数增加的加分"),
    ("attr_speed_sub", "速度减少", 0, -10000, 10000, "填负数按每点扣分（最多 4 点），≤-1000 一票否决；0 为不扣"),
    ("attr_hand_sub", "初始手牌减少", 0, -10000, 10000, "填负数按每点扣分（最多 4 点），≤-1000 一票否决；0 为不扣"),
    ("attr_draw_sub", "摸牌减少", 0, -10000, 10000, "填负数按每点扣分（最多 4 点），≤-1000 一票否决；0 为不扣"),
    ("attr_handlimit_sub", "手牌上限减少", 0, -10000, 10000, "填负数按每点扣分（最多 4 点），≤-1000 一票否决；0 为不扣"),
    ("attr_hplimit_sub", "体力上限减少", 0, -10000, 10000, "填负数按每点扣分（最多 4 点），≤-1000 一票否决；0 为不扣"),
    ("attr_sha_damage_sub", "杀的伤害减少", 0, -10000, 10000, "填负数按每点扣分（最多 4 点），≤-1000 一票否决；0 为不扣"),
    ("attr_zhanfa_damage_sub", "战法增伤减少", 0, -10000, 10000, "填负数按每点扣分（最多 4 点），≤-1000 一票否决；0 为不扣"),
    ("attr_sha_count_sub", "出杀次数减少", 0, -10000, 10000, "填负数按每点扣分（最多 4 点），≤-1000 一票否决；0 为不扣"),
    # ---- 往牌堆添加牌：按类别 ----
    ("deck_zhanfa_score", "加战法牌", 0, -10000, 10000,
     "添加战法牌（含识破、太公六韬、烈火焚城、专属战法等）；负分时不叠加绿字"),
    ("deck_sha_score", "加杀牌", 0, -10000, 10000, "往牌堆添加「杀」（行动牌里的杀单独可调）"),
    ("deck_yi_score", "加易牌", 0, -10000, 10000, "往牌堆添加「易」（行动牌里的易单独可调）"),
    ("deck_xingdong_score", "加行动牌", 0, -10000, 10000,
     "添加行动牌及其他未分类牌（桃/酒/符水/闪/随机牌等）；负分时不叠加绿字"),
    ("deck_equip_score", "加装备牌", 0, -10000, 10000, "添加装备 / 武器 / 防具牌；负分时不叠加绿字"),
    # ---- 基础项 ----
    ("option_green_bonus", "绿字基础分", 50, -10000, 10000, "游戏把选项效果标绿时的基础加分"),
    ("option_money_gain", "获得太平百钱（每枚分）", 10, -10000, 10000,
     "每获得 1 枚太平百钱加多少分（默认+10，填0则不加分）。例：获得30太平百钱 → +30×10=+300分；「太平百钱+15」同理"),
    ("option_money_loss", "失去太平百钱（每枚分）", -10, -10000, 10000,
     "每失去 1 枚太平百钱得多少分（填负数扣分，默认-10，填0则不按枚扣）。若带「持续Y场」再乘Y场。例：失去5持续3场 → 5×3×(-10)=-150分"),
    ("option_money_all_loss", "失去全部太平百钱", -70, -10000, 10000,
     "选项出现「失去全部太平百钱」时的固定得分（默认-70；填-1000可一票否决）。不再重复扣关键词「失去」"),
    ("option_money_half_loss", "失去一半太平百钱", -45, -10000, 10000,
     "选项出现「失去一半太平百钱」时的固定得分（默认-45）。不再重复扣关键词「失去」"),
    ("option_money_double", "太平百钱翻倍", 100, -10000, 10000,
     "选项出现「太平百钱翻倍 / 百钱翻倍 / 太平百钱双倍」时的加分（默认+100，想避开就填负数）"),
    ("option_hero_card_score", "获得武将牌", 0, -10000, 10000, "选项里获得/添加武将牌时的固定得分"),
    ("option_veto_score", "转移/交换属性", 0, -10000, 10000,
     "选项出现转移/交换属性时给这个分（想一票否决就填 -1000 或更小）"),
]

# 已下线、仅为兼容旧配置文件而忽略的键（2026-12-26 去掉奸雄相邀特殊加分）
IGNORED_LEGACY_KEYS = frozenset({"option_coin_bonus"})

DEFAULT_WEIGHTS = {k: default for k, _name, default, _lo, _hi, _desc in WEIGHTS_META}
RANGES = {k: (lo, hi) for k, _name, _default, lo, hi, _desc in WEIGHTS_META}

_cache = {"sig": None, "data": dict(DEFAULT_WEIGHTS)}


def _normalize(raw: dict) -> dict:
    """只接受已知键的整数值，按范围夹取；缺项沿用默认值。"""
    data = dict(DEFAULT_WEIGHTS)
    for k, (lo, hi) in RANGES.items():
        v = raw.get(k)
        if v is None:
            continue
        try:
            # 禁止 bool（True/False 在 Python 里也是 int）
            if isinstance(v, bool):
                continue
            n = int(v)
        except (TypeError, ValueError):
            continue
        data[k] = max(lo, min(hi, n))
    return data


def load_weights(verbose: bool = False) -> dict:
    """读权重；文件未变直接返回缓存，避免每次评分都读盘。"""
    try:
        st = os.stat(WEIGHTS_PATH)
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return dict(_cache["data"])
    if sig == _cache["sig"]:
        return dict(_cache["data"])
    try:
        with open(WEIGHTS_PATH, encoding="utf-8-sig") as fp:
            raw = json.load(fp)
        data = _normalize(raw if isinstance(raw, dict) else {})
        changed = data != _cache["data"]
        _cache["sig"] = sig
        _cache["data"] = data
        if verbose and changed:
            print(f"[Weights] 已加载新权重：{json.dumps(data, ensure_ascii=False)}")
    except Exception as exc:
        # 文件正在写入或写坏时沿用上次结果，不让评分中断
        print(f"[Weights] 读取失败，沿用当前权重：{exc}")
    return dict(_cache["data"])


def validate_weights(raw: dict) -> dict:
    """严格校验并补齐为完整权重字典；非法输入抛 ValueError。"""
    if not isinstance(raw, dict):
        raise ValueError("权重数据必须是对象")
    unknown = [k for k in raw if k not in DEFAULT_WEIGHTS and k not in IGNORED_LEGACY_KEYS]
    if unknown:
        raise ValueError("未知权重项：" + ", ".join(unknown))
    raw = {k: v for k, v in raw.items() if k in DEFAULT_WEIGHTS}
    data = dict(load_weights())
    for k, v in raw.items():
        lo, hi = RANGES[k]
        try:
            if isinstance(v, bool):
                raise ValueError
            n = int(v)
        except (TypeError, ValueError):
            raise ValueError(f"{k} 需要整数")
        if n < lo or n > hi:
            raise ValueError(f"{k} 超出范围 [{lo}, {hi}]")
        data[k] = n
    return data


def save_weights(raw: dict) -> dict:
    """校验并写盘；返回保存后的完整权重。非法输入抛 ValueError。"""
    data = validate_weights(raw)
    tmp = WEIGHTS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)
        fp.write("\n")
    os.replace(tmp, WEIGHTS_PATH)
    _cache["sig"] = None
    _cache["data"] = dict(data)
    return dict(data)


def reset_weights() -> dict:
    """恢复全部默认权重。"""
    return save_weights(dict(DEFAULT_WEIGHTS))


# ---------------------------------------------------------------- 3 套预设
def _blank_presets() -> list[dict]:
    return [{"slot": i, "name": f"预设 {i}", "weights": None, "saved_at": None}
            for i in range(1, PRESET_SLOTS + 1)]


def load_presets() -> list[dict]:
    """返回固定 3 个槽位；未保存的槽位 weights 为 None。"""
    rows = _blank_presets()
    try:
        with open(PRESETS_PATH, encoding="utf-8-sig") as fp:
            raw = json.load(fp)
    except FileNotFoundError:
        return rows
    except Exception as exc:
        print(f"[Weights] 读取预设失败：{exc}")
        return rows
    if not isinstance(raw, dict):
        return rows
    for row in rows:
        item = raw.get(str(row["slot"]))
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()[:20]
        if name:
            row["name"] = name
        if isinstance(item.get("weights"), dict):
            try:
                row["weights"] = validate_weights(item["weights"])
                row["saved_at"] = str(item.get("saved_at") or "")
            except ValueError:
                pass
    return rows


def _save_presets(rows: list[dict]) -> None:
    data = {
        str(r["slot"]): {"name": r["name"], "weights": r["weights"], "saved_at": r["saved_at"]}
        for r in rows if r["weights"]
    }
    tmp = PRESETS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)
        fp.write("\n")
    os.replace(tmp, PRESETS_PATH)


def _check_slot(slot) -> int:
    try:
        n = int(slot)
    except (TypeError, ValueError):
        raise ValueError("预设槽位必须是 1~3")
    if n < 1 or n > PRESET_SLOTS:
        raise ValueError(f"只支持 {PRESET_SLOTS} 套预设")
    return n


def preset_save(slot, name=None, weights=None) -> list[dict]:
    """把当前权重存到指定槽位；name 可自定义（最多 20 字）。"""
    n = _check_slot(slot)
    rows = load_presets()
    row = rows[n - 1]
    if name is not None:
        nm = str(name).strip()[:20]
        if nm:
            row["name"] = nm
    if weights is not None:
        row["weights"] = validate_weights(weights)
        row["saved_at"] = time.strftime("%m-%d %H:%M")
    _save_presets(rows)
    return rows


def preset_apply(slot) -> list[dict]:
    """把某套预设写入当前权重并立即生效。"""
    n = _check_slot(slot)
    rows = load_presets()
    row = rows[n - 1]
    if not row["weights"]:
        raise ValueError(f"{row['name']} 还没有保存权重")
    save_weights(row["weights"])
    return rows


def preset_delete(slot) -> list[dict]:
    """清空某个槽位。"""
    n = _check_slot(slot)
    rows = load_presets()
    rows[n - 1] = {"slot": n, "name": f"预设 {n}", "weights": None, "saved_at": None}
    _save_presets(rows)
    return rows
