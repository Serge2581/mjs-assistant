"""agent 模块 14_score_table — 评分表只读评分引擎（赠礼节点选择评分表.xlsx）。

纯标准库（zipfile + ElementTree + re），**不依赖 maa / cv2 / openpyxl**：
可脱离助手单独 import 做离线回归；也可以由 main.py 顺序 exec 进同一命名空间。

数据源（单一事实来源 = 评分表 xlsx，用户在前台/表格里改完立即生效）：
  · 武将赠礼      ：四类奖励分值（信物 / 武将牌 / 资助 / 驰援）+ 特殊说明（动态 / 黑名单）
  · 事件节点      ：一级节点（地图选点，含 node_xxx 键）+ 二级节点（面板选项）
  · 福袋事件      ：三列（一级 / 二级 / 三级）全部选项
  · 节点内计分规则：第 1~8 类的每点分（兜底关键字引擎的权重）→ 解析成 _ST_WEIGHTS 同形字典

对外 API（均为 st_ 前缀，避免与 main 命名空间里旧函数冲突）：
  st_table(path=None, force=False)              → 解析后的整张表（按 mtime 缓存，改表即重载）
  st_option_score(text, green=False)            → int，选项得分（先查表，未命中走兜底关键字引擎）
  st_option_score_detail(text, green=False)     → (int, [明细])
  st_lookup_option(text)                        → (score, 来源, 原文) | None，只查不算
  st_gift_score(hero, reward, state=None, blocked=None) → int | None
  st_gift_scores(hero, state=None, blocked=None)        → {信物:…, 武将牌:…, 资助:…, 驰援:…, 并肩作战:…}
  st_node_weights() / st_node_weight(key_or_name)       → 一级节点（地图选点）分值（朏朏统一 node_feifei）
  st_node_options(group_name=None, key=None)            → 某个节点的二级面板选项 [(文本, 分值)]
  st_feifei_next(history=None, seq=None)        → 朏朏下一次该拿哪项（动态节点拿取序列）
  st_feifei_done(history=None)                  → 三项奖励（伙伴3/战斗1/商店1）是否已全部拿完
  st_feifei_scores()                            → {"partner":30,"encounter":20,"shop":10}
  st_selfcheck()                                → 离线对齐报告（见测试脚本）

口径（2026-12-27 用户确认）：
  · 统一 ±100 标尺：1 点杀伤 = 100 分，1 点速度 = 50 分；一票否决 / 黑名单 = -100；
  · 一级节点（地图选点）分决定「去不去」，二级节点分决定「进去后面板点什么」；
  · 李斯驰援是动态分：首轮 100、首轮过后 -100（写在赠礼表「特殊说明」列，按 state["first_round"] 取）；
  · 朏朏是动态节点：面板里「伙伴概率 +8%」可叠加 3 次，另两项效果唯一；拿取顺序先战斗后商店（N=0 即 战斗→商店；
    引擎仍支持 st_feifei_parse_seq 自定义序列）；
    地图选点权重统一 node_feifei（10），先拿 N 次提权由设置项 node_feifei_boost 控制（见 03/15）。

新增功能请新建 15_xxx.py，勿改已有文件名/序号（加载顺序 = 文件名排序）。
"""

import os
import re
import json
import time
import difflib
import zipfile
import threading
import xml.etree.ElementTree as ET

_ST_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_ST_REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_ST_TABLE_NAME = "赠礼节点选择评分表.xlsx"
_ST_CACHE = {"sig": None, "tab": None}
_ST_LOCK = threading.RLock()


# ============================================================
# 路径与缓存
# ============================================================

def _st_find_table_path(path=None):
    """定位评分表：显式路径 > 环境变量 MJS_SCORE_TABLE > 从当前文件/studio 向上找 resource/（兼容根目录旧位置）。"""
    if path:
        return os.path.abspath(path)
    env = os.environ.get("MJS_SCORE_TABLE", "").strip()
    if env and os.path.isfile(env):
        return os.path.abspath(env)
    bases = []
    here = os.path.dirname(os.path.abspath(__file__))
    # 模块在 agent/modules/ 下：向上 2 层是项目根；被 main.py exec 时 __file__ 是 agent/main.py：向上 1 层
    for up in (2, 1, 0, 3):
        p = here
        for _ in range(up):
            p = os.path.dirname(p)
        bases.append(p)
    try:
        bases.append(os.path.abspath(os.getcwd()))
    except Exception:
        pass
    # 2026-12-27 起表格统一放在 resource/；根目录旧位置只作兼容兜底
    for b in bases:
        for cand in (os.path.join(b, "resource", _ST_TABLE_NAME), os.path.join(b, _ST_TABLE_NAME)):
            if os.path.isfile(cand):
                return cand
    # 兜底：直接给默认位置（resource/），即使现在不存在，调用时再报错
    return os.path.join(bases[0] if bases else here, "resource", _ST_TABLE_NAME)


def st_table(path=None, force=False):
    """读评分表并解析；按 (路径, mtime, 大小) 缓存，表一改下次调用自动重载。"""
    fp = _st_find_table_path(path)
    try:
        st = os.stat(fp)
        sig = (fp, st.st_mtime_ns, st.st_size)
    except OSError as exc:
        raise FileNotFoundError(f"找不到评分表：{fp}（{exc}）")
    with _ST_LOCK:
        if not force and _ST_CACHE["sig"] == sig and _ST_CACHE["tab"] is not None:
            return _ST_CACHE["tab"]
        sheets = _st_read_xlsx(fp)
        tab = _st_parse_table(sheets)
        tab["path"] = fp
        tab["mtime"] = st.st_mtime
        _ST_CACHE["sig"] = sig
        _ST_CACHE["tab"] = tab
        return tab


# ============================================================
# xlsx 最小读取器（sharedStrings / inlineStr / 数值）
# ============================================================

def _st_cell_value(c, ss):
    t = c.get("t")
    if t == "inlineStr":
        node = c.find(_ST_NS + "is")
        if node is None:
            return ""
        return "".join(x.text or "" for x in node.iter(_ST_NS + "t"))
    v = c.find(_ST_NS + "v")
    if v is None:
        return ""
    if t == "s":
        try:
            return ss[int(v.text)]
        except (ValueError, IndexError):
            return ""
    return v.text or ""


def _st_read_sheet(xml_bytes, ss):
    root = ET.fromstring(xml_bytes)
    rows = {}
    for row in root.iter(_ST_NS + "row"):
        try:
            r = int(row.get("r"))
        except (TypeError, ValueError):
            continue
        d = {}
        for c in row.findall(_ST_NS + "c"):
            ref = c.get("r") or ""
            m = re.match(r"[A-Z]+", ref)
            if not m:
                continue
            d[m.group(0)] = _st_cell_value(c, ss)
        rows[r] = d
    return rows


def _st_read_xlsx(path):
    """返回 {sheet 名: {行号(int): {列字母: 文本}}}。"""
    z = zipfile.ZipFile(path)
    try:
        names = set(z.namelist())
        ss = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in root.findall(_ST_NS + "si"):
                ss.append("".join(t.text or "" for t in si.iter(_ST_NS + "t")))
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        rmap = {r.get("Id"): r.get("Target") for r in rels}
        out = {}
        for sh in wb.find(_ST_NS + "sheets"):
            nm = sh.get("name") or ""
            tgt = rmap.get(sh.get(_ST_REL_NS + "id"), "")
            if not tgt:
                continue
            if not tgt.startswith("xl/"):
                tgt = "xl/" + tgt.lstrip("/")
            if tgt not in names:
                continue
            out[nm] = _st_read_sheet(z.read(tgt), ss)
        return out
    finally:
        z.close()


# ============================================================
# 文本 / 数值辅助
# ============================================================

def _st_clean(s):
    """展示用：折叠空白（含换行）。"""
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _st_norm(s):
    """比对用：去掉空白与常见标点（【】：，。；（）-—+ 等），与构建脚本 nkey 同口径。"""
    t = _st_text(s)
    return re.sub(r"[\s【】《》〖〗「」『』：:，,。.；;、（）()\[\]\-—+＋/／·|｜]", "", t)


def _st_text(s):
    """引擎输入规范化（同构建脚本 T）：去空格、统一加减号。"""
    t = str(s or "")
    t = t.replace(" ", "").replace("\u3000", "")
    t = t.replace("＋", "+").replace("－", "-").replace("−", "-").replace("—", "-")
    return t


def _st_int(v, default=None):
    if v is None:
        return default
    s = str(v).strip().replace("−", "-").replace("－", "-").replace("—", "-")
    if not s:
        return default
    try:
        f = float(s)
    except ValueError:
        return default
    return int(f) if f == int(f) else f


# ============================================================
# 默认权重（表里第 1~8 类没写全时兜底；正常情况下全部从表里读）
# ============================================================

def _st_default_weights():
    return {
        "add": {"sha_damage": 100, "zhanfa_damage": 50, "draw": 100, "sha_count": 60,
                "speed": 50, "hand": 50, "hplimit": 10, "handlimit": 5},
        "sub": {"sha_damage": -100, "sha_count": -100, "hand": -100, "draw": -50,
                "zhanfa_damage": -25, "speed": -25, "hplimit": -10, "handlimit": -5},
        "hp_add": 5, "hp_sub": -5,
        "deck": {"zhanfa": 10, "sha": 10, "yi": 10, "action": -10, "equip": -10},
        "money_gain": 1, "money_loss": -2, "money_all": -1000, "money_half": -25, "money_double": 100,
        "hero_card": -10, "xinwu": 25, "bingjian": 30, "xingnang": 10, "skill": 50,
        "battle": -10, "enhance_per": 5, "copy_per": 5,
        "random_attr_per": 30, "all_attr_per": 100,
        "veto": -100,
        "bad": [("失去全部", -25), ("删除全部", -25), ("失去一半", -15), ("随机删除", -10),
                ("删除", -10), ("失去", -5), ("减少", -5), ("降低", -5), ("无法", -25), ("不能", -15)],
        "discard_self": -10,
    }


# ============================================================
# 第 4 张表：节点内计分规则 → 权重（第 1~8 类）
# ============================================================

_ST_ATTR_CN = (
    ("杀的伤害", "sha_damage"),
    ("战法增伤", "zhanfa_damage"),
    ("摸牌", "draw"),
    ("出杀次数", "sha_count"),
    ("速度", "speed"),
    ("初始手牌", "hand"),
    ("体力上限", "hplimit"),
    ("手牌上限", "handlimit"),
)

# 权重路径 → 中文名（只用于自检报告）
_ST_W_LABELS = {
    "add.sha_damage": "属性增加·杀的伤害", "add.zhanfa_damage": "属性增加·战法增伤",
    "add.draw": "属性增加·摸牌", "add.sha_count": "属性增加·出杀次数",
    "add.speed": "属性增加·速度", "add.hand": "属性增加·初始手牌",
    "add.hplimit": "属性增加·体力上限", "add.handlimit": "属性增加·手牌上限",
    "sub.sha_damage": "属性减少·杀的伤害", "sub.sha_count": "属性减少·出杀次数",
    "sub.hand": "属性减少·初始手牌", "sub.draw": "属性减少·摸牌",
    "sub.zhanfa_damage": "属性减少·战法增伤", "sub.speed": "属性减少·速度",
    "sub.hplimit": "属性减少·体力上限", "sub.handlimit": "属性减少·手牌上限",
    "hp_add": "回复体力/点", "hp_sub": "失去体力/点",
    "deck.zhanfa": "加战法牌", "deck.sha": "加杀牌", "deck.yi": "加易牌",
    "deck.action": "加行动牌", "deck.equip": "加装备牌",
    "copy_per": "复制牌堆中的牌/张", "enhance_per": "增强N张牌/张",
    "money_gain": "获得百钱/枚", "money_loss": "失去百钱/枚",
    "money_all": "失去全部百钱", "money_half": "失去一半百钱", "money_double": "百钱翻倍",
    "xinwu": "获得信物", "hero_card": "获得武将牌", "bingjian": "并肩作战",
    "xingnang": "获得行囊", "skill": "获得/失去技能", "battle": "与敌将战斗/次",
    "random_attr_per": "随机N个属性+1/个", "all_attr_per": "所有属性+1/点",
    "veto": "否决分", "discard_self": "随机弃置(自己)",
}


def _st_w_flatten(W):
    """把嵌套权重拍平成 {路径: 值}，便于对比与报告。bad 列表单独用 bad:<词>。"""
    flat = {}
    for k in ("add", "sub", "deck"):
        for kk, vv in W[k].items():
            flat[f"{k}.{kk}"] = vv
    for k, v in W.items():
        if k in ("add", "sub", "deck", "bad"):
            continue
        flat[k] = v
    for w, v in W.get("bad", []):
        flat[f"bad:{w}"] = v
    return flat


def _st_parse_weights(grid):
    """从「节点内计分规则」第 1~8 类解析权重；返回 (W, warnings, seen)。"""
    W = _st_default_weights()
    seen = set()
    warns = []
    grp = None

    def setv(path, val):
        seen.add(path)
        cur = W
        parts = path.split(".")
        for p in parts[:-1]:
            cur = cur[p]
        cur[parts[-1]] = val

    for r in sorted(grid or {}):
        row = grid[r]
        a = _st_clean(row.get("A", ""))
        c = _st_clean(row.get("C", ""))
        val = _st_int(row.get("D"))
        if a:
            m = re.match(r"(\d+)", a)
            grp = int(m.group(1)) if m else None
            if grp == 8:
                # 第 8 类整组都是否决项：标题行带 D=-100，读成 veto 即可
                if val is not None:
                    W["veto"] = val
                    seen.add("veto")
                continue
            # 注意：各组**第一行规则**的 A 列就是组标题（如「1 属性增加（每 +1 点）」），
            # 不能 continue，要继续解析这一行的 C/D，否则每组第一条权重会漏读。
        if grp is None or val is None or not c:
            continue

        if grp in (1, 2):
            side = "add" if grp == 1 else "sub"
            for cn, key in _ST_ATTR_CN:
                if cn in c:
                    setv(f"{side}.{key}", val)
                    break
        elif grp == 3:
            if "回复" in c or "增加体力" in c:
                setv("hp_add", val)
            elif "失去" in c or "减少体力" in c or "扣除" in c:
                setv("hp_sub", val)
        elif grp == 4:
            if "加战法牌" in c:
                setv("deck.zhanfa", val)
            elif "加杀牌" in c:
                setv("deck.sha", val)
            elif "加易牌" in c:
                setv("deck.yi", val)
            elif "加行动牌" in c:
                setv("deck.action", val)
            elif "加装备牌" in c:
                setv("deck.equip", val)
            elif "复制" in c:
                setv("copy_per", val)
            elif "增强" in c:
                setv("enhance_per", val)
        elif grp == 5:
            if "失去全部" in c:
                setv("money_all", val)
            elif "失去一半" in c:
                setv("money_half", val)
            elif "翻倍" in c or "双倍" in c:
                setv("money_double", val)
            elif "获得" in c and "太平百钱" in c:
                setv("money_gain", val)
            elif "失去" in c and "太平百钱" in c:
                setv("money_loss", val)
        elif grp == 6:
            if "获得信物" in c:
                setv("xinwu", val)
            elif "武将牌" in c:
                setv("hero_card", val)
            elif "并肩作战" in c:
                setv("bingjian", val)
            elif "行囊" in c:
                setv("xingnang", val)
            elif "获得技能" in c:
                setv("skill", val)
            elif "与敌将战斗" in c:
                setv("battle", val)
            elif "随机" in c and "战役属性" in c:
                setv("random_attr_per", val)
            elif "所有" in c and "战役属性" in c:
                setv("all_attr_per", val)
        elif grp == 7:
            if "失去全部" in c:
                W["bad"] = [(w, v) for w, v in W["bad"] if w not in ("失去全部", "删除全部")]
                W["bad"].append(("失去全部", val))
                seen.add("bad:失去全部")
                if "删除全部" in c:
                    W["bad"].append(("删除全部", val))
                    seen.add("bad:删除全部")
            elif "失去一半" in c:
                W["bad"] = [(w, v) for w, v in W["bad"] if w != "失去一半"]
                W["bad"].append(("失去一半", val))
                seen.add("bad:失去一半")
            elif "随机删除" in c:
                W["bad"] = [(w, v) for w, v in W["bad"] if w != "随机删除"]
                W["bad"].append(("随机删除", val))
                seen.add("bad:随机删除")
            elif c.startswith("删除"):
                W["bad"] = [(w, v) for w, v in W["bad"] if w != "删除"]
                W["bad"].append(("删除", val))
                seen.add("bad:删除")
            elif c.startswith("失去"):
                W["bad"] = [(w, v) for w, v in W["bad"] if w != "失去"]
                W["bad"].append(("失去", val))
                seen.add("bad:失去")
            elif "减少" in c or "降低" in c:
                W["bad"] = [(w, v) for w, v in W["bad"] if w not in ("减少", "降低")]
                W["bad"].append(("减少", val))
                W["bad"].append(("降低", val))
                seen.update(("bad:减少", "bad:降低"))
            elif "无法" in c:
                W["bad"] = [(w, v) for w, v in W["bad"] if w != "无法"]
                W["bad"].append(("无法", val))
                seen.add("bad:无法")
            elif "不能" in c:
                W["bad"] = [(w, v) for w, v in W["bad"] if w != "不能"]
                W["bad"].append(("不能", val))
                seen.add("bad:不能")
            elif "随机弃置" in c:
                setv("discard_self", val)

    # 缺失项提醒（表里没写的沿用默认值）
    for path, _label in _ST_W_LABELS.items():
        if path not in seen:
            warns.append(f"规则表未解析到「{_ST_W_LABELS[path]}」({path})，沿用默认值")
    return W, warns, seen


# ============================================================
# 武将赠礼
# ============================================================

# (奖励名, 分值列, 效果列)
_ST_GIFT_COLS = (
    ("信物", "E", "D"),
    ("武将牌", "G", "F"),
    ("资助", "I", "H"),
    ("驰援", "K", "J"),
)

_ST_GIFT_DYNAMIC_RE = re.compile(r"首轮(?!过后)\s*(-?\d+)\s*分.*?首轮过后\s*(-?\d+)\s*分")


def _st_parse_gift_dynamic(note):
    """从「特殊说明」里解析动态分：例「李斯：驰援首轮 100 分；首轮过后 -100 分」→ {'first':100,'after':-100}。"""
    m = _ST_GIFT_DYNAMIC_RE.search(str(note or ""))
    if not m:
        return None
    try:
        return {"first": int(m.group(1)), "after": int(m.group(2))}
    except ValueError:
        return None


def _st_parse_gift(grid):
    out = {}
    for r in sorted(grid or {}):
        if r == 1:
            continue
        row = grid[r]
        hero = _st_clean(row.get("A", ""))
        if not hero:
            continue
        rec = {"hero": hero, "item": _st_clean(row.get("B", "")),
               "scores": {}, "desc": {}, "note": _st_clean(row.get("L", ""))}
        for name, sc_col, d_col in _ST_GIFT_COLS:
            rec["scores"][name] = _st_int(row.get(sc_col))
            rec["desc"][name] = _st_clean(row.get(d_col, ""))
        rec["dynamic"] = _st_parse_gift_dynamic(rec["note"])
        out[hero] = rec
    return out


# ============================================================
# 事件节点（一级 = 地图选点；二级 = 面板选项）
# ============================================================

_ST_NODE_KEY_RE = re.compile(r"[（(](node_[a-z0-9_]+)[）)]")


def _st_parse_nodes(grid):
    groups = []
    cur = None
    for r in sorted(grid or {}):
        if r == 1:
            continue
        row = grid[r]
        a = _st_clean(row.get("A", ""))
        c = _st_clean(row.get("C", ""))
        d = _st_int(row.get("D"))
        e = _st_clean(row.get("E", ""))
        f = _st_int(row.get("F"))
        if a:
            cur = {"name": a, "l1": [], "opts": []}
            groups.append(cur)
        if cur is None:
            continue
        if c and d is not None:
            cur["l1"].append({"text": c, "score": d})
        if e and f is not None:
            cur["opts"].append({"text": e, "score": f})
    for g in groups:
        keys = []
        for h in g["l1"]:
            m = _ST_NODE_KEY_RE.search(h["text"])
            if m and m.group(1) not in keys:
                keys.append(m.group(1))
        g["keys"] = keys
        g["key"] = keys[0] if keys else _st_clean(g["name"])
    return groups


# ============================================================
# 福袋事件（一级 / 二级 / 三级三列）
# ============================================================

_ST_FUBAI_COLS = (("B", "C", 1), ("E", "F", 2), ("H", "I", 3))


def _st_parse_fubai(grid):
    events = []
    flat = []
    cur = None
    for r in sorted(grid or {}):
        if r == 1:
            continue
        row = grid[r]
        a = _st_clean(row.get("A", ""))
        if a:
            cur = {"event": a, "items": []}
            events.append(cur)
        if cur is None:
            continue
        for tc, sc, lvl in _ST_FUBAI_COLS:
            txt = _st_clean(row.get(tc, ""))
            val = _st_int(row.get(sc))
            if not txt or val is None:
                continue
            item = {"text": txt, "score": val, "level": lvl, "row": r, "event": cur["event"]}
            cur["items"].append(item)
            flat.append(item)
    return {"events": events, "flat": flat}


# ============================================================
# 朏朏动态节点分值 / 拿取序列（第 11 节）
# ============================================================

_ST_FEIFEI_SEQ_MAP = {"伙": "partner", "战": "encounter", "商": "shop"}
_ST_FEIFEI_DEFAULT_SEQ = ("encounter", "shop")               # 战,商（N=0：先战斗后商店）
_ST_FEIFEI_MAX = {"partner": 3, "encounter": 1, "shop": 1}
_ST_FEIFEI_FALLBACK_UNIQUE = ("encounter", "shop")           # 战 > 商
_ST_FEIFEI_CN = {"partner": "伙", "encounter": "战", "shop": "商"}


def _st_parse_feifei_scores(grid):
    """从规则表「单次分值」行解析三项单次分值（优先只看该行，避免说明文字里的 N=0/1 被误读）；解析不到用默认 30/20/10。"""
    sc = {"partner": 30, "encounter": 20, "shop": 10}
    rows = sorted((grid or {}).items())
    focus = [(r, row) for r, row in rows if "单次分值" in _st_clean(row.get("C", ""))]
    for _r, row in (focus or rows):
        c = _st_clean(row.get("C", ""))
        if "伙伴" in c:
            m = re.search(r"伙伴[^=＝]{0,20}[=＝]\s*\+?\s*(-?\d+)", c)
            if m:
                sc["partner"] = int(m.group(1))
        if "战斗" in c and "概率" in c:
            m = re.search(r"战斗[^=＝]{0,20}[=＝]\s*\+?\s*(-?\d+)", c)
            if m:
                sc["encounter"] = int(m.group(1))
        if "商店" in c and ("价格" in c or "降价" in c):
            m = re.search(r"商店[^=＝]{0,24}[=＝]\s*\+?\s*(-?\d+)", c)
            if m:
                sc["shop"] = int(m.group(1))
    return sc


def _st_parse_feifei_seq_setting(grid):
    """从第 11 节里读出默认序列文字（「默认（N=0 不提权）：战,商」）；读不到返回 None。"""
    for _r, row in sorted((grid or {}).items()):
        c = _st_clean(row.get("C", ""))
        if "默认" in c and "：" in c:
            tail = c.split("：", 1)[1]
            # 「默认（N=0 不提权）：战,商」→ 只取第一段写法
            tail = re.split(r"或|/|｜|\|", tail)[0]
            chars = re.findall(r"[伙战商]", tail)
            if chars:
                return ",".join(chars)
    return None


def st_feifei_parse_seq(raw=None):
    """把设置项 node_feifei_seq（如 "战,商" / "伙,商,战" / "伙,伙,伙,战,商"）解析成 effect 列表。

    也兼容已解析的英文键（"partner","encounter","shop"）与「伙伴/战斗/商店」全名。
    空值 → 默认 '战,商'。无法识别的字忽略；结果为空则回默认。
    """
    if isinstance(raw, (list, tuple)):
        raw = ",".join(str(x) for x in raw)
    s = str(raw or "").strip()
    if not s:
        return tuple(_ST_FEIFEI_DEFAULT_SEQ)
    out = []
    for tok in re.split(r"[,，;；\s/|｜>→]+", s):
        tok = tok.strip()
        if not tok:
            continue
        if tok in ("partner", "encounter", "shop"):
            out.append(tok)
            continue
        if "伙伴" in tok:
            out.append("partner")
            continue
        if "战斗" in tok or "遇敌" in tok or "遭遇" in tok:
            out.append("encounter")
            continue
        if "商店" in tok or "道具" in tok:
            out.append("shop")
            continue
        for ch in tok:
            if ch in _ST_FEIFEI_SEQ_MAP:
                out.append(_ST_FEIFEI_SEQ_MAP[ch])
    return tuple(out) if out else tuple(_ST_FEIFEI_DEFAULT_SEQ)


def st_feifei_next(history=None, seq=None):
    """朏朏面板下一次该拿哪项 → 'partner' / 'encounter' / 'shop'。

    history：{"partner": 已拿次数(0~3), "encounter": 0/1, "shop": 0/1}
             （也接受已解析的次数之和 / 中文键 / 缺失键按 0 算）
    seq    ：「战,商」这类序列，或已解析的 list；默认读表第 11 节的默认序列（先战斗后商店）。

    口径（表第 74 行）：
      1) 第 N 次（N = 已拿总次数）取序列第 N 项；该项已拿满（唯一项已拿过 / 伙伴满 3 次）→ 顺延序列下一项；
      2) 序列走完 → 兜底拿还没拿过的唯一项（战 > 商）；
      3) 都拿过 → 只剩伙伴（+30/次）。
    """
    counts = {"partner": 0, "encounter": 0, "shop": 0}
    if isinstance(history, dict):
        for k in ("partner", "encounter", "shop"):
            try:
                counts[k] = max(0, int(history.get(k, 0) or 0))
            except (TypeError, ValueError):
                counts[k] = 0
        # 兼容中文键
        for cn, k in (("伙伴", "partner"), ("战斗", "encounter"), ("商店", "shop")):
            if cn in history:
                try:
                    counts[k] = max(0, int(history.get(cn, 0) or 0))
                except (TypeError, ValueError):
                    pass
    elif isinstance(history, (list, tuple)):
        for i, k in enumerate(("partner", "encounter", "shop")):
            try:
                counts[k] = max(0, int(history[i])) if i < len(history) else 0
            except (TypeError, ValueError):
                pass

    if seq is None:
        seq = st_feifei_default_seq()
    elif not isinstance(seq, (list, tuple)):
        seq = st_feifei_parse_seq(seq)
    seq = list(seq) or list(_ST_FEIFEI_DEFAULT_SEQ)

    times = sum(counts.values())
    for eff in seq[times:]:
        if counts.get(eff, 0) < _ST_FEIFEI_MAX[eff]:
            return eff
    for eff in _ST_FEIFEI_FALLBACK_UNIQUE:
        if counts.get(eff, 0) < _ST_FEIFEI_MAX[eff]:
            return eff
    return "partner"


def st_feifei_done(history=None):
    """三项奖励是否已全部拿完（partner>=3 且 encounter>=1 且 shop>=1）→ 拿完后朏朏权重应为 0。"""
    counts = {"partner": 0, "encounter": 0, "shop": 0}
    if isinstance(history, dict):
        for k in ("partner", "encounter", "shop"):
            try:
                counts[k] = max(0, int(history.get(k, 0) or 0))
            except (TypeError, ValueError):
                counts[k] = 0
    elif isinstance(history, (list, tuple)):
        for i, k in enumerate(("partner", "encounter", "shop")):
            try:
                counts[k] = max(0, int(history[i])) if i < len(history) else 0
            except (TypeError, ValueError):
                pass
    return all(counts[k] >= _ST_FEIFEI_MAX[k] for k in _ST_FEIFEI_MAX)


def st_feifei_default_seq():
    """表第 11 节写的默认序列（"战,商"）→ ('encounter','shop')。"""
    try:
        tab = st_table()
        s = tab.get("feifei_default_seq")
        if s:
            return st_feifei_parse_seq(s)
    except Exception:
        pass
    return tuple(_ST_FEIFEI_DEFAULT_SEQ)


def st_feifei_scores():
    try:
        return dict(st_table()["feifei_scores"])
    except Exception:
        return {"partner": 30, "encounter": 20, "shop": 10}


# ============================================================
# 兜底关键字引擎（对应规则表第 1~8 类；逐条对齐 score_new.py）
# ============================================================

_ST_ATTR_WORDS = (
    ("sha_damage", r"(?:杀的伤害|杀伤害|出杀伤害|「杀」伤害)"),
    ("zhanfa_damage", r"(?:战法增伤|战法伤害|增伤)"),
    ("draw", r"(?:每回合)?摸牌数?"),
    ("sha_count", r"(?:每回合)?出杀次数"),
    ("speed", r"速度"),
    ("hand", r"初始手牌"),
    ("handlimit", r"手牌上限"),
    ("hplimit", r"体力上限"),
)

_ST_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

_ST_NUM = r"(\d+)"


def _st_classify_card(name):
    """往牌堆加牌的类别：战法 / 装备 / 杀 / 易 / 行动（桃酒闪符水等未分类）。"""
    c = str(name or "")
    if any(k in c for k in ("战法", "识破", "烈火焚城", "七星祭风", "夺粮劫营", "狐鸣", "太公六韬")):
        return "zhanfa"
    if any(k in c for k in ("装备", "武器", "防具")):
        return "equip"
    if "易" in c:
        return "yi"
    if "杀" in c:
        return "sha"
    return "action"


def _st_persist_sub(t, W):
    """「每场战斗结束后，X，持续 N 场战斗」→ 把 X 乘 N 次计入（返回 去持久段后的文本、明细、总分）。"""
    notes = []
    total = 0
    while True:
        m = re.search(r"每场战斗结束后[，,]?([^。；。]*?)[，,]?持续(\d+)场", t)
        if not m:
            break
        inner, n = m.group(1), int(m.group(2))
        s, det, _skip = _st_score_core(inner, W)
        notes.append(f"持续{n}场×{s}={s * n}")
        total += s * n
        t = t[:m.start()] + "〔PERSIST〕" + t[m.end():]
    return t, notes, total


def _st_score_core(t, W):
    """纯加分/减分项（不含否决与代价词）。返回 (分, 明细, 已计价代价词集合)。"""
    s = 0
    det = []
    skip = set()
    t = _st_text(t)

    # 失去全部太平百钱：直接一票否决（固定 W["money_all"]，默认 -1000），不再叠加其它加减分
    if "失去全部太平百钱" in t:
        return W["money_all"], [f"失去全部太平百钱={W['money_all']:+d}（一票否决）"], {"失去全部", "失去"}

    # 所有属性 +N
    for m in re.finditer(r"(?:所有战役属性|所有属性)\+" + _ST_NUM, t):
        n = int(m.group(1))
        v = W["all_attr_per"] * n
        s += v
        det.append(f"所有属性+{n}={v:+d}")
    t = re.sub(r"(?:所有战役属性|所有属性)\+" + _ST_NUM, "", t)

    # 随机 N 个战役属性 +M
    for m in re.finditer(r"随机(\d+)个战役属性\+" + _ST_NUM, t):
        n, k = int(m.group(1)), int(m.group(2))
        v = W["random_attr_per"] * k * n
        s += v
        det.append(f"随机{n}个属性+{k}={v:+d}")
    t = re.sub(r"随机(\d+)个战役属性\+" + _ST_NUM, "", t)

    # 8 项属性增 / 减
    for key, rx in _ST_ATTR_WORDS:
        for mm in re.finditer(rx + r"\+" + _ST_NUM, t):
            n = int(mm.group(1))
            v = W["add"][key] * n
            s += v
            det.append(f"{key}+{n}={v:+d}")
        t = re.sub(rx + r"\+" + _ST_NUM, "", t)
        for mm in re.finditer(rx + r"-" + _ST_NUM, t):
            n = int(mm.group(1))
            if key in ("sha_damage", "sha_count", "hand") and W["sub"][key] <= -100:
                return -100, [f"否决:{key}-{n}"], set()
            v = W["sub"][key] * n
            s += v
            det.append(f"{key}-{n}={v:+d}")
        t = re.sub(rx + r"-" + _ST_NUM, "", t)

    # 体力回复 / 增减
    for mm in re.finditer(r"(?:回复|恢复)" + _ST_NUM + r"点?体力", t):
        n = int(mm.group(1))
        v = W["hp_add"] * n
        s += v
        det.append(f"回复体力{n}={v:+d}")
    t = re.sub(r"(?:回复|恢复)" + _ST_NUM + r"点?体力", "", t)
    for mm in re.finditer(r"体力\+" + _ST_NUM, t):
        n = int(mm.group(1))
        v = W["hp_add"] * n
        s += v
        det.append(f"体力+{n}={v:+d}")
    t = re.sub(r"体力\+" + _ST_NUM, "", t)
    for mm in re.finditer(r"(?:失去|扣除|受到)" + _ST_NUM + r"点?体力|体力-" + _ST_NUM, t):
        n = int([g for g in mm.groups() if g][0])
        v = W["hp_sub"] * n
        s += v
        det.append(f"体力-{n}={v:+d}")
        skip.add("失去")
    t = re.sub(r"(?:失去|扣除|受到)" + _ST_NUM + r"点?体力|体力-" + _ST_NUM, "", t)

    # 太平百钱（「失去全部太平百钱」已在函数开头按一票否决直接返回）
    if "失去一半太平百钱" in t:
        s += W["money_half"]
        det.append(f"失去一半太平百钱={W['money_half']:+d}")
        skip |= {"失去一半", "失去"}
        t = t.replace("失去一半太平百钱", "")
    if re.search(r"(?:太平百钱|百钱)[^。；]{0,10}?(?:翻倍|双倍)", t):
        s += W["money_double"]
        det.append(f"太平百钱翻倍={W['money_double']:+d}")
    for mm in re.finditer(r"获得" + _ST_NUM + r"(?:枚)?太平百钱|获得" + _ST_NUM + r"(?:枚)?钱|太平百钱\+" + _ST_NUM, t):
        n = int([g for g in mm.groups() if g][0])
        v = W["money_gain"] * n
        s += v
        det.append(f"获得钱{n}={v:+d}")
    t = re.sub(r"获得" + _ST_NUM + r"(?:枚)?太平百钱|获得" + _ST_NUM + r"(?:枚)?钱|太平百钱\+" + _ST_NUM, "", t)
    for mm in re.finditer(r"(?:失去|消耗|扣除)" + _ST_NUM + r"(?:枚)?太平百钱|太平百钱-" + _ST_NUM, t):
        n = int([g for g in mm.groups() if g][0])
        v = W["money_loss"] * n
        s += v
        det.append(f"失去钱{n}={v:+d}")
        skip.add("失去")
    t = re.sub(r"(?:失去|消耗|扣除)" + _ST_NUM + r"(?:枚)?太平百钱|太平百钱-" + _ST_NUM, "", t)
    skip.add("失去")

    # 专属战法牌（先于通用加牌匹配）
    for mm in re.finditer(r"添加([^，。；]{1,8}?)([一二三四五六七八九十\d]+)张专属战法牌", t):
        n = _ST_CN_NUM.get(mm.group(2)) or int(mm.group(2) or 1)
        v = W["deck"]["zhanfa"] * n
        s += v
        det.append(f"加{n}张专属战法={v:+d}")
    t = re.sub(r"添加([^，。；]{1,8}?)[一二三四五六七八九十\d]+张专属战法牌", "", t)

    # 加牌至牌堆
    for mm in re.finditer(
            r"(?:添加|加入|放进|放入|置入)(\d+)?张?([^，。；]{1,12}?)(?:至|进|入|到)(?:你与敌方|敌方|自己|己方|你)?牌堆", t):
        if mm.group(1) is None and "张" not in mm.group(0):
            continue
        card = mm.group(2)
        n = int(mm.group(1) or 1) + sum(int(x) for x in re.findall(r"(\d+)张", card))
        kind = _st_classify_card(card)
        v = W["deck"][kind] * n
        s += v
        det.append(f"加{n}张{card[:8]}({kind})={v:+d}")
    t = re.sub(
        r"(?:添加|加入|放进|放入|置入)(\d+)?张?([^，。；]{1,12}?)(?:至|进|入|到)(?:你与敌方|敌方|自己|己方|你)?牌堆", "", t)

    # 复制 / 增强
    for mm in re.finditer(r"复制(?:并添加)?牌堆中(?:的)?(\d+)张", t):
        n = int(mm.group(1))
        v = W["copy_per"] * n
        s += v
        det.append(f"复制{n}张={v:+d}")
    t = re.sub(r"复制(?:并添加)?牌堆中(?:的)?(\d+)张", "", t)
    for mm in re.finditer(r"增强(?:牌堆[中里]?)?(?:的)?(\d+)张", t):
        n = int(mm.group(1))
        v = W["enhance_per"] * n
        s += v
        det.append(f"增强{n}张={v:+d}")
    t = re.sub(r"增强(?:牌堆[中里]?)?(?:的)?(\d+)张", "", t)

    # 固定动作
    for mm in re.finditer(r"获得[^，。；]{0,6}?(\d*)个?信物", t):
        n = int(mm.group(1) or 1)
        v = W["xinwu"] * n
        s += v
        det.append(f"获得信物×{n}={v:+d}")
    for mm in re.finditer(r"获得(\d*)个?行囊", t):
        n = int(mm.group(1) or 1)
        v = W["xingnang"] * n
        s += v
        det.append(f"行囊×{n}={v:+d}")
    if "获得技能" in t:
        s += W["skill"]
        det.append(f"获得技能={W['skill']:+d}")
    if re.search(r"失去技能(?!.*失去此技能)", t) or ("失去技能" in t and "失去此技能" not in t):
        s -= W["skill"]
        det.append(f"失去技能={-W['skill']:+d}")
    if "并肩作战" in t and "失去" not in t:
        s += W["bingjian"]
        det.append(f"并肩作战={W['bingjian']:+d}")
    if re.search(r"(?:添加|获得).{0,6}武将牌", t):
        s += W["hero_card"]
        det.append(f"武将牌={W['hero_card']:+d}")
    nb = len(re.findall(r"与[^。；]{1,14}?战斗", t))
    if nb:
        s += W["battle"] * nb
        det.append(f"战斗×{nb}={W['battle'] * nb:+d}")
    if "弃置" in t and "敌方" not in t:
        s += W["discard_self"]
        det.append(f"弃置={W['discard_self']:+d}")
    return s, det, skip


def _st_engine_score(text, W):
    """兜底关键字引擎：返回 (分, 明细列表)。对应规则表第 1~8 类。"""
    t = _st_text(text)
    # 只有「【标题】：正文」才去掉标题；整句只有一个【…】（如「【杀的伤害 + 2】」）
    # 时那是正文本身，去括号保留内容，否则会把整句清空算成 0 分。
    m = re.match(r"^【([^】]*)】(?:[：:]?(.*))?$", t)
    if m and (m.group(2) or ""):
        t = m.group(2)
    else:
        t = t.replace("【", "").replace("】", "")
    # 否决：转移 / 交换属性
    if re.search(r"(?:转移|交换)(?:到|至|给|为)?其他属性|将杀的伤害全部转移|杀的伤害(?:随机)?分配到其他属性|交换\d*个属性的加成", t):
        return W["veto"], ["否决:转移/交换属性"]
    t, persist_notes, persist_total = _st_persist_sub(t, W)
    score, detail, skip_bad = _st_score_core(t, W)
    score += persist_total
    detail = persist_notes + detail
    # 代价词：同一条取最重，不叠加
    bad = [(w, v) for w, v in W["bad"] if w in t and w not in skip_bad]
    if bad:
        w, v = min(bad, key=lambda kv: kv[1])
        score += v
        detail.append(f"{w}{v:+d}")
    return score, detail


# ============================================================
# 表索引与查询
# ============================================================

def _st_parse_table(sheets):
    gift = _st_parse_gift(sheets.get("武将赠礼"))
    nodes = _st_parse_nodes(sheets.get("事件节点"))
    fubai = _st_parse_fubai(sheets.get("福袋事件"))
    rule_grid = sheets.get("节点内计分规则")
    weights, warns, _seen = _st_parse_weights(rule_grid)
    fei_scores = _st_parse_feifei_scores(rule_grid)
    fei_seq_txt = _st_parse_feifei_seq_setting(rule_grid)

    # 选项索引：事件节点二级 + 福袋全部选项
    opt_index = {}
    opt_index_bare = {}
    for src_items in ([{"text": o["text"], "score": o["score"], "src": "node"}
                       for g in nodes for o in g["opts"]]
                      + [{"text": it["text"], "score": it["score"], "src": "fubai"}
                         for it in fubai["flat"]]):
        raw_text = src_items["text"]
        k = _st_norm(raw_text)
        if not k:
            continue
        entry = (src_items["score"], raw_text, src_items["src"])
        opt_index.setdefault(k, []).append(entry)
        # 去掉开头【标题】后的索引（给 OCR 只读到说明、没读到标题时兜底）
        bare = _st_norm(re.sub(r"^【[^】]*】\s*[：:]?\s*", "", raw_text))
        if bare and bare != k:
            opt_index_bare.setdefault(bare, []).append(entry)

    node_by_key = {}
    node_by_name = {}
    for g in nodes:
        node_by_key.setdefault(g["key"], g)
        for k in g.get("keys", []):
            node_by_key.setdefault(k, g)
        node_by_name.setdefault(g["name"], []).append(g)

    return {
        "gift": gift,
        "nodes": nodes,
        "node_by_key": node_by_key,
        "node_by_name": node_by_name,
        "fubai": fubai,
        "weights": weights,
        "warnings": warns,
        "opt_index": opt_index,
        "opt_index_bare": opt_index_bare,
        "feifei_scores": fei_scores,
        "feifei_default_seq": fei_seq_txt,
    }


def _st_pick_entry(entries, src, raw):
    """同一文本多条记录：分值一致才算命中；不一致视为歧义（交给引擎算）。"""
    if not entries:
        return None
    scores = {e[0] for e in entries}
    if len(scores) != 1:
        return None
    e = entries[0]
    return e[0], ("事件节点" if e[2] == "node" else "福袋事件"), e[1]


def _st_lookup_option(tab, text):
    """查表：先精确（nkey），再去【标题】，最后模糊（OCR 少字/错字）。返回 (score, 来源, 原文) | None。"""
    raw = _st_clean(text)
    if not raw:
        return None
    key = _st_norm(raw)
    if not key:
        return None
    hit = _st_pick_entry(tab["opt_index"].get(key), None, None)
    if hit:
        return hit
    # OCR 只读到说明、没读到【标题】：按去标题索引再查一次（表里同一条说明分值不一致时视为歧义）
    hit = _st_pick_entry(tab["opt_index_bare"].get(key), None, None)
    if hit:
        return hit
    bare = _st_norm(re.sub(r"^【[^】]*】\s*[：:]?\s*", "", raw))
    if bare and bare != key:
        hit = _st_pick_entry(tab["opt_index_bare"].get(bare), None, None)
        if hit:
            return hit
    # 模糊：包含关系（相似度 ≥0.80）或 difflib ≥0.90
    best = None
    for k, entries in tab["opt_index"].items():
        if not k:
            continue
        ratio = 0.0
        if k in key or key in k:
            ratio = min(len(k), len(key)) / max(len(k), len(key))
        elif abs(len(k) - len(key)) <= 16:
            ratio = difflib.SequenceMatcher(None, k, key).ratio()
            ratio = ratio * 0.95 if ratio < 0.90 else ratio
        if ratio >= 0.80 and (best is None or ratio > best[0]):
            best = (ratio, k, entries)
    if best:
        hit = _st_pick_entry(best[2], None, None)
        if hit:
            return hit
    return None


def st_lookup_option(text):
    """只查表不算分：命中返回 (score, '事件节点'|'福袋事件', 原文)，否则 None。"""
    try:
        return _st_lookup_option(st_table(), text)
    except Exception:
        return None


def st_option_score_detail(text, green=False, green_bonus=0):
    """选项得分 + 明细：先查评分表；查不到才走兜底关键字引擎。

    green=True 时加 green_bonus（新表规则里没有「绿字」条目，默认 0；
    需要时由调用方传值或以后在规则表补一行）。
    """
    tab = st_table()
    extra = green_bonus if green else 0
    hit = _st_lookup_option(tab, text)
    if hit:
        sc, src, raw = hit
        return int(sc) + extra, [f"查表[{src}]={sc}"]
    sc, det = _st_engine_score(text, tab["weights"])
    return int(sc) + extra, [f"兜底引擎={sc}"] + det


def st_option_score(text, green=False, green_bonus=0):
    """选项得分（int）：查表优先，未命中走兜底关键字引擎。"""
    return st_option_score_detail(text, green=green, green_bonus=green_bonus)[0]


# ---------- 赠礼 ----------

def _st_find_hero(tab, hero):
    """武将名归一：精确 → 去空格 → 包含（「仲谋赠礼」这种由调用方先转本名）。"""
    gift = tab["gift"]
    h = _st_clean(hero).replace(" ", "")
    if not h:
        return None
    if h in gift:
        return gift[h]
    for k, rec in gift.items():
        if h == k or h in k or k in h:
            return rec
    return None


def _st_blocked_hit(blocked, hero, reward):
    """blocked 支持：{"驰援": {"典韦"}, ...} / {"驰援": "典韦, ..."} / {"典韦": "驰援"} / ["典韦"]（任意奖励）。"""
    if not blocked:
        return False
    if isinstance(blocked, (set, list, tuple)):
        return hero in {str(x).strip() for x in blocked}
    if isinstance(blocked, dict):
        for k, v in blocked.items():
            names, rw = None, None
            if k == reward or k in ("信物", "武将牌", "资助", "驰援"):
                rw = k
                if isinstance(v, (set, list, tuple)):
                    names = {str(x).strip() for x in v}
                else:
                    names = {x.strip() for x in re.split(r"[,，、;；\s]+", str(v or "")) if x.strip()}
            else:
                # 反过来：{武将: 奖励}
                if str(v).strip() == reward or (isinstance(v, (set, list, tuple)) and reward in v):
                    if hero == str(k).strip():
                        return True
                continue
            if rw == reward and hero in (names or set()):
                return True
    return False


def st_gift_score(hero, reward="驰援", state=None, blocked=None):
    """赠礼某一类奖励的分；hero 不在表里返回 None。

    reward：信物 / 武将牌 / 资助 / 驰援 / 并肩作战（并肩作战不在赠礼表列里，取规则表固定分 30）。
    state  ：{"first_round": bool}；李斯驰援动态分：首轮 100、首轮过后 -100（默认按首轮算）。
    blocked：黑名单（命中 → -100）。支持 {"驰援": {"典韦"}} 或 {"典韦": ["驰援"]} 或 ["典韦"]。
    """
    tab = st_table()
    reward = _st_clean(reward)
    rec = _st_find_hero(tab, hero)
    if reward == "并肩作战":
        base = int(tab["weights"]["bingjian"])
        if rec and _st_blocked_hit(blocked, rec["hero"], reward):
            return -100
        return base
    if not rec:
        return None
    if reward not in rec["scores"]:
        return None
    base = rec["scores"][reward]
    if base is None:
        return None
    dyn = rec.get("dynamic")
    if dyn and reward == "驰援":
        first = True if state is None else bool(state.get("first_round", True))
        base = dyn["first"] if first else dyn["after"]
    if _st_blocked_hit(blocked, rec["hero"], reward):
        base = -100
    return int(base)


def st_gift_scores(hero, state=None, blocked=None):
    """这个武将五类奖励的分：{信物, 武将牌, 资助, 驰援, 并肩作战}；不在表里返回 None。"""
    rec = _st_find_hero(st_table(), hero)
    if not rec:
        return None
    out = {}
    for r in ("信物", "武将牌", "资助", "驰援", "并肩作战"):
        out[r] = st_gift_score(rec["hero"], r, state=state, blocked=blocked)
    return out


def st_gift_record(hero):
    """原始记录（含效果文案 / 特殊说明 / 动态分），查不到返回 None。"""
    rec = _st_find_hero(st_table(), hero)
    return dict(rec) if rec else None


def st_gift_note(hero):
    rec = _st_find_hero(st_table(), hero)
    return rec["note"] if rec else ""


# ---------- 事件节点 ----------

def st_node_weights():
    """一级节点（地图选点）分值：{node_key: 分}（node_feifei / node_fire / ...）。"""
    tab = st_table()
    out = {}
    for g in tab["nodes"]:
        if not g["l1"]:
            continue
        # 一个组里多条一级（极少见）时取第一条，其余进 key#2 以免丢
        out[g["key"]] = int(g["l1"][0]["score"])
    return out


def st_node_weight(key_or_name):
    """按 node_xxx 键或节点名取一级分；查不到返回 None。同名多组（偶遇朏朏）返回第一组。"""
    tab = st_table()
    k = _st_clean(key_or_name)
    if not k:
        return None
    if k == "node_feifei_first":
        k = "node_feifei"          # 兼容旧写法：初次/再次已合并
    if k in tab["node_by_key"]:
        g = tab["node_by_key"][k]
        return int(g["l1"][0]["score"]) if g["l1"] else None
    if k.startswith("node_"):
        return None
    gs = tab["node_by_name"].get(k)
    if gs:
        return int(gs[0]["l1"][0]["score"]) if gs[0]["l1"] else None
    # 名字里带 node 键（如「朏朏（node_feifei）｜…」）
    m = _ST_NODE_KEY_RE.search(k)
    if m:
        return st_node_weight(m.group(1))
    # 简称 / 全名互相包含（「火堆」→「火堆 / 休息点」）
    for name, gs in tab["node_by_name"].items():
        if gs and gs[0]["l1"] and (k in name or name in k):
            return int(gs[0]["l1"][0]["score"])
    return None


def st_node_options(group_name=None, key=None):
    """某个节点的二级面板选项 → [(文本, 分值)]；找不到返回 []。"""
    tab = st_table()
    g = None
    if key:
        g = tab["node_by_key"].get(_st_clean(key))
    elif group_name:
        nm = _st_clean(group_name)
        gs = tab["node_by_name"].get(nm) or []
        if not gs:
            # 简称 / 全名互相包含（「火堆」→「火堆 / 休息点」）
            for name, cand in tab["node_by_name"].items():
                if cand and (nm in name or name in nm):
                    gs = cand
                    break
        g = gs[0] if gs else None
    if not g:
        return []
    return [(o["text"], int(o["score"])) for o in g["opts"]]


# ---------- 福袋事件 ----------

def st_fubai_events():
    """福袋事件分组列表：[{event, items:[{text, score, level, row}]}]（浅拷贝外层）。"""
    return [dict(e) for e in st_table()["fubai"]["events"]]


def st_fubai_score(text):
    """在福袋表里查这个选项文本的分；查不到返回 None（不跑兜底引擎）。"""
    hit = _st_lookup_option(st_table(), text)
    if hit and hit[1] == "福袋事件":
        return hit[0]
    return None


# ============================================================
# 自检（离线对齐用；也可被测试脚本调用）
# ============================================================

def st_selfcheck(path=None, force=False):
    """离线对齐报告：权重解析、选项逐条对齐、赠礼 / 选点 / 朏朏抽查。"""
    tab = st_table(path=path, force=force)
    W = tab["weights"]
    dflt = _st_default_weights()
    flat, dflat = _st_w_flatten(W), _st_w_flatten(dflt)
    wdiff = {k: (dflat.get(k), flat.get(k)) for k in flat if dflat.get(k) != flat.get(k)}

    node_rows = []
    for g in tab["nodes"]:
        for o in g["opts"]:
            eng, det = _st_engine_score(o["text"], W)
            node_rows.append({"group": g["name"], "key": g["key"], "text": o["text"],
                              "table": int(o["score"]), "engine": int(eng),
                              "same": int(eng) == int(o["score"]), "detail": det})
    fubai_rows = []
    for it in tab["fubai"]["flat"]:
        eng, det = _st_engine_score(it["text"], W)
        fubai_rows.append({"event": it["event"], "level": it["level"], "text": it["text"],
                           "table": int(it["score"]), "engine": int(eng),
                           "same": int(eng) == int(it["score"]), "detail": det})
    return {
        "path": tab["path"],
        "gift_heroes": len(tab["gift"]),
        "node_groups": len(tab["nodes"]),
        "node_l1": sum(len(g["l1"]) for g in tab["nodes"]),
        "node_opts": len(node_rows),
        "fubai_items": len(fubai_rows),
        "weight_warnings": list(tab["warnings"]),
        "weight_diff_from_default": wdiff,
        "node_rows": node_rows,
        "fubai_rows": fubai_rows,
        "node_mismatch": [r for r in node_rows if not r["same"]],
        "fubai_mismatch": [r for r in fubai_rows if not r["same"]],
        "node_weights": st_node_weights(),
        "feifei_scores": st_feifei_scores(),
        "feifei_default_seq": st_feifei_default_seq(),
    }
