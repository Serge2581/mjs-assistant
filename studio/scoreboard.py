"""千里选点偏好 — 前台与《赠礼节点选择评分表.xlsx》的双向联动。

只依赖标准库（zipfile + xml.etree），不引入 openpyxl：
  · 读：与 agent/modules/14_score_table.py 同一张表，前台展示的每一项分值都是表现值；
  · 写：直接改对应单元格（保留原样式），用 inlineStr 写文本、写数字不动样式；
        os.replace 原子替换，Excel/WPS 占用时抛 ScoreTableError 并由前端提示；
  · 联动：agent 那边的 14_score_table 按 (mtime,size) 自动重载，所以前台改完
        下一次判定即生效，不用重启、不用停任务。
  · 赠礼黑名单：来自 profile.json 的 block_xinwu / block_zizhu / block_chiyuan，
        命中武将的《武将赠礼》对应格（信物 E / 资助 I / 驰援 K）写成 -100，
        移出黑名单后恢复原分（记在 score_table_state.json，找不到记录则按规则回算）。
  · 墨家 / 战斗黑名单与朏朏序列：同步写进《节点内计分规则》第 8 类说明与第 11 节。
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import threading
import time
import zipfile
from xml.sax.saxutils import escape as _xml_escape

STUDIO = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(STUDIO)
TABLE_NAME = "赠礼节点选择评分表.xlsx"
# 2026-12-27 起项目表格统一放在 resource/（避免根目录与 resource 各存一份）
TABLE_PATH = os.path.join(ROOT, "resource", TABLE_NAME)
PROFILE_PATH = os.path.join(STUDIO, "profile.json")
STATE_PATH = os.path.join(STUDIO, "score_table_state.json")
PRESETS_PATH = os.path.join(STUDIO, "score_presets.json")
PICK_LOG_PATH = os.path.join(STUDIO, "logs", "拿取记录.jsonl")
TASK_NAME = "无尽千里单骑"
PRESET_SLOTS = 3

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RNS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

_LOCK = threading.RLock()
_CACHE = {"sig": None, "data": None}


class ScoreTableError(RuntimeError):
    """评分表读写失败（被占用 / 文件损坏等），前端直接提示这条文案。"""


# ============================================================
# 表字段定义：键名 → 规则表分组 / 匹配词 / 标签 / 默认值
# ============================================================
_ATTR_FIELDS = [
    ("sha_damage", "杀的伤害", 100, -100, "锚点：1 点杀伤 = 100 分"),
    ("zhanfa_damage", "战法增伤", 50, -25, "已下调（原 100）；每 1 点战法增伤 = 50 分，减少时 = -25"),
    ("draw", "摸牌", 100, -50, "每回合多摸 1 张；减少时 = -50"),
    ("sha_count", "出杀次数", 60, -100, "每回合多出 1 张杀；减少到 ≤ -100 即一票否决"),
    ("speed", "速度", 50, -25, "锚点：1 点速度 = 50 分；减少时 = -25"),
    ("hand", "初始手牌", 50, -100, "起手多 1 张（只生效一次）；减少到 ≤ -100 即一票否决"),
    ("hplimit", "体力上限", 10, -10, "每 1 点体力上限"),
    ("handlimit", "手牌上限", 5, -5, "每 1 点手牌上限"),
]

_NODE_FIELDS = [
    ("node_feifei", "朏朏", 10, "地图选点权重（统一 10，不再分初次/再次）；「朏朏选取设置」可设先拿 N 次，本局已拿次数 < N 时临时提到 100，拿满后恢复"),
    ("node_ten", "十常侍", 20, "地图选点权重：分越高越先去；负分=不想去"),
    ("node_baqing", "巴清（商店）", 11, "地图选点权重：需太平百钱≥60 门限；负分=不想去"),
    ("node_lvbuwei", "吕不韦（商店）", 12, "地图选点权重：需太平百钱≥60 门限；负分=不想去"),
    ("node_fire", "火堆", 15, "地图选点权重：分越高越先去；面板内选项也按本表评分"),
    ("node_bag", "福袋", 7, "地图选点权重：分越高越先去；负分=不想去"),
    ("node_zuoci", "左慈 / 疯疯老道", -4, "人像事件：负分则点「再想一想」跳过；非负分参与"),
    ("node_zhanxing", "占星术士 / 诸葛亮", -3, "人像事件：负分则跳过；非负分参与"),
    ("node_mozi", "墨家巨子 / 墨子", -2, "人像事件：负分则跳过；非负分主动开"),
    ("node_xiannv", "神秘修仙女", 0, "人像事件：负分则跳过；非负分参与"),
    ("node_gouka", "小狗挡道 / 狗卡 / 卡卡转盘", -100, "人像事件：-100 即一票否决，进去后其二级面板选项全部记 -100"),
]

# (key, group_no, match_regex, label, default, desc)
_RULE_FIELDS = []


def _addf(key, grp, pat, label, default, desc, group, layout="grid", lo=-10000, hi=10000):
    _RULE_FIELDS.append({
        "key": key, "grp": grp, "pat": re.compile(pat), "label": label,
        "default": int(default), "desc": desc, "group": group,
        "layout": layout, "lo": lo, "hi": hi,
    })


_G_ADD = "1 属性增加（每 +1 点）"
_G_SUB = "2 属性减少（每 −1 点）"
_G_HP = "3 体力（每 1 点）"
_G_DECK = "4 牌堆加牌（每张）"
_G_MONEY = "5 太平百钱"
_G_FIXED = "6 固定动作（每项）"
_G_COST = "7 代价词（同一条取最重，不叠加）"
_G_VETO = "8 否决 / 黑名单（一律 −100）"

for _k, _cn, _addv, _subv, _d in _ATTR_FIELDS:
    _addf(f"attr_{_k}_add", 1, rf"{_cn}", f"{_cn}增加", _addv, _d, _G_ADD, layout="attr2")
for _k, _cn, _addv, _subv, _d in _ATTR_FIELDS:
    _addf(f"attr_{_k}_sub", 2, rf"{_cn}", f"{_cn}减少", _subv, _d, _G_SUB, layout="attr2")

_addf("hp_add", 3, r"回复|增加体力", "回复 / 增加体力", 5, "每回复 1 点体力", _G_HP)
_addf("hp_sub", 3, r"失去|减少体力|扣除", "失去 / 减少体力", -5, "每失去 1 点体力", _G_HP)

_addf("deck_zhanfa_score", 4, r"加战法牌", "加战法牌", 10, "识破 / 烈火焚城 / 专属战法等，每张",
      _G_DECK)
_addf("deck_sha_score", 4, r"加杀牌", "加杀牌", 10, "往牌堆添加「杀」，每张", _G_DECK)
_addf("deck_yi_score", 4, r"加易牌", "加易牌", 10, "往牌堆添加「易」，每张", _G_DECK)
_addf("deck_xingdong_score", 4, r"加行动牌", "加行动牌", -10, "桃 / 酒 / 闪 / 符水 / 随机牌等，每张", _G_DECK)
_addf("deck_equip_score", 4, r"加装备牌", "加装备牌", -10, "装备 / 武器 / 防具牌，每张", _G_DECK)
_addf("deck_copy_score", 4, r"复制", "复制牌堆中的牌", 5, "每张", _G_DECK)
_addf("deck_enhance_score", 4, r"增强", "增强牌堆中的牌", 5, "每张", _G_DECK)

_addf("option_money_gain", 5, r"获得.*太平百钱", "获得太平百钱", 1, "每获得 1 枚", _G_MONEY)
_addf("option_money_loss", 5, r"^失去太平百钱", "失去太平百钱", -2, "每失去 1 枚（带「持续 N 场」再 ×N）", _G_MONEY)
_addf("option_money_all_loss", 5, r"失去全部太平百钱", "失去全部太平百钱", -1000, "固定 -1000（一票否决：带这条的选项直接压到底）", _G_MONEY)
_addf("option_money_half_loss", 5, r"失去一半太平百钱", "失去一半太平百钱", -25, "固定", _G_MONEY)
_addf("option_money_double", 5, r"翻倍|双倍", "太平百钱翻倍 / 双倍", 100, "固定", _G_MONEY)

_addf("option_xinwu_score", 6, r"获得信物", "获得信物", 25, "每项", _G_FIXED)
_addf("option_hero_card_score", 6, r"武将牌", "获得武将牌", -10, "尽量少拿额外武将牌", _G_FIXED)
_addf("option_bingjian_score", 6, r"并肩作战", "加入并肩作战", 30, "每项", _G_FIXED)
_addf("option_xingnang_score", 6, r"行囊", "获得行囊", 10, "每项", _G_FIXED)
_addf("option_skill_score", 6, r"获得技能", "获得 / 失去技能", 50, "获得技能 +50；失去技能 -50", _G_FIXED)
_addf("option_battle_score", 6, r"与敌将战斗", "与敌将战斗", -10, "无论胜负，每次", _G_FIXED)
_addf("option_random_attr_score", 6, r"随机.*战役属性", "随机 N 个战役属性 +1", 30, "不可控，按三折，每个", _G_FIXED)
_addf("option_all_attr_score", 6, r"所有.*战役属性", "所有战役属性 +1", 100, "八项一起涨，综合折价", _G_FIXED)

_addf("cost_all_loss", 7, r"失去全部", "失去全部 / 删除全部", -25, "代价词取最重，不叠加", _G_COST)
_addf("cost_half_loss", 7, r"失去一半", "失去一半", -15, "代价词取最重，不叠加", _G_COST)
_addf("cost_random_delete", 7, r"随机删除", "随机删除", -10, "代价词取最重，不叠加", _G_COST)
_addf("cost_delete", 7, r"^删除", "删除", -10, "代价词取最重，不叠加", _G_COST)
_addf("cost_lose", 7, r"^失去", "失去", -5, "代价词取最重，不叠加", _G_COST)
_addf("cost_reduce", 7, r"减少|降低", "减少 / 降低", -5, "代价词取最重，不叠加", _G_COST)
_addf("cost_cannot_do", 7, r"无法", "无法", -25, "代价词取最重，不叠加", _G_COST)
_addf("cost_cannot", 7, r"不能", "不能", -15, "代价词取最重，不叠加", _G_COST)
_addf("cost_random_discard", 7, r"随机弃置", "随机弃置（自己）", -10, "代价词取最重，不叠加", _G_COST)

_addf("option_veto_score", 8, r".", "一票否决 / 黑名单", -100,
      "命中转移/交换属性、减少杀伤害/出杀次数/初始手牌、各类黑名单时一律记这个分（默认 -100）",
      _G_VETO, hi=-1)

_FIELD_BY_KEY = {f["key"]: f for f in _RULE_FIELDS}
_NODE_BY_KEY = {k: {"key": k, "label": lb, "default": dv, "desc": ds, "group": "地图节点选择（事件节点表一级评分）",
                    "layout": "grid", "lo": -10000, "hi": 10000}
                for k, lb, dv, ds in _NODE_FIELDS}

DEFAULT_WEIGHTS = {f["key"]: f["default"] for f in _RULE_FIELDS}
DEFAULT_WEIGHTS.update({k: v["default"] for k, v in _NODE_BY_KEY.items()})


def _meta_rows():
    out = []
    for spec in _NODE_BY_KEY.values():
        out.append([spec["key"], spec["label"], spec["default"], spec["lo"], spec["hi"],
                    spec["desc"], spec["group"], spec["layout"]])
    for spec in _RULE_FIELDS:
        out.append([spec["key"], spec["label"], spec["default"], spec["lo"], spec["hi"],
                    spec["desc"], spec["group"], spec["layout"]])
    return out


# ============================================================
# xlsx 读写（纯标准库）
# ============================================================
def _sheet_targets(zf: zipfile.ZipFile):
    import xml.etree.ElementTree as ET
    wb = ET.fromstring(zf.read("xl/workbook.xml"))
    rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    rmap = {r.get("Id"): r.get("Target") for r in rels}
    out = {}
    for sh in wb.find(NS + "sheets"):
        tgt = rmap[sh.get(RNS + "id")]
        if not tgt.startswith("xl/"):
            tgt = "xl/" + tgt.lstrip("/")
        out[sh.get("name")] = tgt
    return out


def _read_table(force=False):
    try:
        st = os.stat(TABLE_PATH)
        sig = (st.st_mtime_ns, st.st_size)
    except OSError as exc:
        raise ScoreTableError(f"找不到评分表：{TABLE_PATH}") from exc
    with _LOCK:
        if not force and _CACHE["sig"] == sig and _CACHE["data"] is not None:
            return _CACHE["data"]
        try:
            zf = zipfile.ZipFile(TABLE_PATH)
        except Exception as exc:  # noqa: BLE001
            raise ScoreTableError(f"评分表打不开：{exc}") from exc
        try:
            import xml.etree.ElementTree as ET
            ss = []
            if "xl/sharedStrings.xml" in zf.namelist():
                root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in root.findall(NS + "si"):
                    ss.append("".join(t.text or "" for t in si.iter(NS + "t")))
            targets = _sheet_targets(zf)
            sheets = {}
            for name, tgt in targets.items():
                root = ET.fromstring(zf.read(tgt))
                rows = {}
                for row in root.iter(NS + "row"):
                    r = int(row.get("r"))
                    d = {}
                    for c in row.findall(NS + "c"):
                        ref = c.get("r") or ""
                        col = re.match(r"[A-Z]+", ref).group()
                        t = c.get("t")
                        v = c.find(NS + "v")
                        if t == "inlineStr":
                            is_ = c.find(NS + "is")
                            d[col] = "".join(x.text or "" for x in is_.iter(NS + "t")) if is_ is not None else ""
                        elif v is None:
                            d[col] = ""
                        elif t == "s":
                            try:
                                d[col] = ss[int(v.text)]
                            except (ValueError, IndexError):
                                d[col] = ""
                        else:
                            d[col] = v.text or ""
                    rows[r] = d
                sheets[name] = rows
        finally:
            zf.close()
        data = {"sheets": sheets, "targets": targets, "mtime": st.st_mtime}
        _CACHE["sig"] = sig
        _CACHE["data"] = data
        return data


def _norm(v):
    return str(v if v is not None else "").strip()


def _int(v, default=0):
    try:
        s = _norm(v).replace("−", "-").replace("＋", "+")
        return int(float(s))
    except (TypeError, ValueError):
        return default


def _write_cells(updates: dict):
    """updates = {sheet_name: {cell_ref: value}}；数字写 <v>，文本写 inlineStr。"""
    if not updates:
        return
    with _LOCK:
        try:
            with zipfile.ZipFile(TABLE_PATH) as zf:
                infos = zf.infolist()
                parts = {i.filename: zf.read(i.filename) for i in infos}
        except Exception as exc:  # noqa: BLE001
            raise ScoreTableError(f"评分表读取失败：{exc}") from exc
        targets = {}
        # 由 workbook.xml 解析 sheet 名 → 路径
        import xml.etree.ElementTree as ET
        wb = ET.fromstring(parts["xl/workbook.xml"])
        rels = ET.fromstring(parts["xl/_rels/workbook.xml.rels"])
        rmap = {r.get("Id"): r.get("Target") for r in rels}
        for sh in wb.find(NS + "sheets"):
            tgt = rmap[sh.get(RNS + "id")]
            if not tgt.startswith("xl/"):
                tgt = "xl/" + tgt.lstrip("/")
            targets[sh.get("name")] = tgt

        for sname, cells in updates.items():
            tgt = targets.get(sname)
            if not tgt:
                continue
            xml = parts[tgt].decode("utf-8")
            for ref, raw in cells.items():
                xml = _set_cell_xml(xml, ref, raw)
            parts[tgt] = xml.encode("utf-8")

        tmp = TABLE_PATH + ".tmp"
        try:
            with zipfile.ZipFile(tmp, "w") as zo:
                for info in infos:
                    zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                    zi.compress_type = info.compress_type
                    zi.external_attr = info.external_attr
                    zi.internal_attr = info.internal_attr
                    zi.create_system = info.create_system
                    zo.writestr(zi, parts[info.filename])
        except Exception as exc:  # noqa: BLE001
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise ScoreTableError(f"评分表写入失败：{exc}") from exc
        last_exc = None
        for attempt in range(4):
            try:
                os.replace(tmp, TABLE_PATH)
                last_exc = None
                break
            except PermissionError as exc:
                # Windows 上刚关闭的 zip 句柄 / 杀软扫描可能短暂占用，重试几次再报「被占用」
                last_exc = exc
                time.sleep(0.12 * (attempt + 1))
            except OSError as exc:
                last_exc = exc
                break
        if last_exc is not None:
            try:
                os.remove(tmp)
            except OSError:
                pass
            if isinstance(last_exc, PermissionError):
                raise ScoreTableError("评分表正被 Excel / WPS 占用，请先关闭表格再保存") from last_exc
            raise ScoreTableError(f"评分表保存失败：{last_exc}") from last_exc
        _CACHE["sig"] = None
        _CACHE["data"] = None


def _set_cell_xml(xml: str, ref: str, raw) -> str:
    """把指定单元格改成数值/文本，保留原样式 s。"""
    pat = re.compile(r'<c\b[^>]*\br="' + re.escape(ref) + r'"[^>]*?(?:/>|>)', re.S)
    m = pat.search(xml)
    if not m:
        # 单元格不存在：在对应 <row> 末尾补一个（WPS/Excel 都接受）
        row_no = int(re.search(r"\d+", ref).group())
        rp = re.search(r'<row\b[^>]*\br="%d"[^>]*?(?:/>|>)' % row_no, xml, re.S)
        if not rp:
            # 行不存在：在 sheetData 末尾追加新行（调用方按行号升序写，顺序正确）
            k = xml.rfind("</sheetData>")
            if k == -1:
                return xml
            s = _norm(raw)
            if s == "":
                newtag = f'<c r="{ref}"/>'
            else:
                newtag = f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{_xml_escape(s)}</t></is></c>'
            return xml[:k] + f'<row r="{row_no}">{newtag}</row>' + xml[k:]
        tag = rp.group(0)
        if tag.endswith("/>"):
            new_open = tag[:-2] + ">"
            xml = xml[:rp.start()] + new_open + "</row>" + xml[rp.end():]
            rp = re.search(r'<row\b[^>]*\br="%d"[^>]*?(?:/>|>)' % row_no, xml, re.S)
        style = ""
        val = raw
        if isinstance(val, bool):
            val = int(val)
        if isinstance(val, (int, float)):
            body = f'<v>{val}</v>'
            newtag = f'<c r="{ref}"{style}>{body}</c>'
        else:
            s = _norm(val)
            if s == "":
                newtag = f'<c r="{ref}"{style}/>'
            else:
                newtag = f'<c r="{ref}"{style} t="inlineStr"><is><t xml:space="preserve">{_xml_escape(s)}</t></is></c>'
        close = xml.find("</row>", rp.end())
        if close == -1:
            return xml
        return xml[:close] + newtag + xml[close:]

    start_tag = m.group(0)
    if start_tag.endswith("/>"):
        end = m.end()
    else:
        close = xml.find("</c>", m.end())
        end = (close + 4) if close != -1 else m.end()
    sm = re.search(r'\bs="(\d+)"', start_tag)
    style = f' s="{sm.group(1)}"' if sm else ""
    val = raw
    if isinstance(val, bool):
        val = int(val)
    if isinstance(val, (int, float)):
        newtag = f'<c r="{ref}"{style}><v>{val}</v></c>'
    else:
        s = _norm(val)
        if s == "":
            newtag = f'<c r="{ref}"{style}/>'
        else:
            newtag = f'<c r="{ref}"{style} t="inlineStr"><is><t xml:space="preserve">{_xml_escape(s)}</t></is></c>'
    return xml[:m.start()] + newtag + xml[end:]


# ============================================================
# 规则表解析与写回
# ============================================================
def _rules_groups(sheet):
    """返回 {group_no: [(row_no, rowdict)]}"""
    groups = {}
    cur = None
    for r in sorted(sheet):
        if r == 1:
            continue
        row = sheet[r]
        a = _norm(row.get("A"))
        m = re.match(r"(\d+)", a)
        if m:
            cur = int(m.group(1))
        if cur is not None:
            groups.setdefault(cur, []).append((r, row))
    return groups


def _resolve_rule_rows(sheet):
    """key → {sheet, cells: [refs]}；同时校验每项都能在表中找到。"""
    groups = _rules_groups(sheet)
    out = {}
    for grp, items in groups.items():
        specs = [f for f in _RULE_FIELDS if f["grp"] == grp]
        used = set()
        for spec in specs:
            if grp == 8:
                refs = [f"D{r}" for r, row in items if _norm(row.get("D")) != ""]
                out[spec["key"]] = {"sheet": "节点内计分规则", "cells": refs}
                continue
            for r, row in items:
                if r in used:
                    continue
                c = _norm(row.get("C"))
                if c and spec["pat"].search(c):
                    out[spec["key"]] = {"sheet": "节点内计分规则", "cells": [f"D{r}"]}
                    used.add(r)
                    break
    return out


def _resolve_node_rows(sheet):
    out = {}
    for r in sorted(sheet):
        if r == 1:
            continue
        row = sheet[r]
        c = _norm(row.get("C"))
        m = re.search(r"[（(](node_[a-z0-9_]+)[）)]", c)
        if m and m.group(1) not in out:
            out[m.group(1)] = {"sheet": "事件节点", "cells": [f"D{r}"]}
    return out


def _cell_map():
    t = _read_table()
    sheets = t["sheets"]
    return _resolve_rule_rows(sheets["节点内计分规则"]), _resolve_node_rows(sheets["事件节点"])


def read_weights():
    t = _read_table()
    sheets = t["sheets"]
    rule_rows, node_rows = _cell_map()
    rule_grid = sheets["节点内计分规则"]
    node_grid = sheets["事件节点"]
    out = dict(DEFAULT_WEIGHTS)
    for key, info in rule_rows.items():
        ref = info["cells"][0] if info["cells"] else ""
        m = re.match(r"([A-Z]+)(\d+)", ref or "")
        val = None
        if m:
            val = _int(rule_grid.get(int(m.group(2)), {}).get(m.group(1)), None)
        if val is not None:
            out[key] = val
    for key, info in node_rows.items():
        if key not in out:
            continue
        ref = info["cells"][0] if info["cells"] else ""
        m = re.match(r"([A-Z]+)(\d+)", ref or "")
        if m:
            val = _int(node_grid.get(int(m.group(2)), {}).get(m.group(1)), None)
            if val is not None:
                out[key] = val
    return out


# 已废弃的旧评分键（旧预设 / 旧 weights.json 里带）：校验时静默忽略，不再写回表格
_LEGACY_WEIGHT_KEYS = ("node_feifei_first",)


def _validate_weights(raw: dict):
    if not isinstance(raw, dict):
        raise ValueError("评分数据必须是对象")
    raw = {k: v for k, v in raw.items() if k not in _LEGACY_WEIGHT_KEYS}
    unknown = [k for k in raw if k not in DEFAULT_WEIGHTS]
    if unknown:
        raise ValueError("未知评分项：" + ", ".join(unknown))
    out = {}
    for k, v in raw.items():
        if isinstance(v, bool):
            raise ValueError(f"{k} 需要整数")
        try:
            n = int(v)
        except (TypeError, ValueError):
            raise ValueError(f"{k} 需要整数")
        spec = _FIELD_BY_KEY.get(k) or _NODE_BY_KEY.get(k)
        lo, hi = spec.get("lo", -10000), spec.get("hi", 10000)
        if n < lo or n > hi:
            raise ValueError(f"{k} 超出范围 [{lo}, {hi}]")
        out[k] = n
    return out


def _build_weight_updates(weights: dict):
    rule_rows, node_rows = _cell_map()
    updates = {}
    for key, val in weights.items():
        info = rule_rows.get(key)
        if info:
            for ref in info["cells"]:
                updates.setdefault(info["sheet"], {})[ref] = int(val)
            continue
        info = node_rows.get(key)
        if info:
            for ref in info["cells"]:
                updates.setdefault(info["sheet"], {})[ref] = int(val)
    return updates


def save_weights(raw: dict):
    vals = _validate_weights(raw)
    cur = read_weights()
    cur.update(vals)
    updates = _build_weight_updates(vals)
    _write_cells(updates)
    return read_weights()


def reset_weights():
    return save_weights(dict(DEFAULT_WEIGHTS))


# ============================================================
# 预设（3 套，存 score_presets.json；应用 = 全部写回表格）
# ============================================================
def _blank_presets():
    return [{"slot": i, "name": f"预设 {i}", "weights": None, "saved_at": None}
            for i in range(1, PRESET_SLOTS + 1)]


def load_presets():
    rows = _blank_presets()
    try:
        with open(PRESETS_PATH, encoding="utf-8-sig") as fp:
            raw = json.load(fp)
    except FileNotFoundError:
        return rows
    except Exception:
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
                row["weights"] = _validate_weights(item["weights"])
                row["saved_at"] = str(item.get("saved_at") or "")
            except ValueError:
                pass
    return rows


def _save_presets(rows):
    data = {}
    for r in rows:
        nm = str(r.get("name") or "").strip()[:20]
        has_w = bool(r.get("weights"))
        # 没存权重但改过名字的槽位也要落盘（否则改名字刷新/重开就丢）
        if not has_w and (not nm or nm == f"预设 {r['slot']}"):
            continue
        data[str(r["slot"])] = {
            "name": nm or f"预设 {r['slot']}",
            "weights": r["weights"] if has_w else None,
            "saved_at": r["saved_at"] if has_w else None,
        }
    tmp = PRESETS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)
        fp.write("\n")
    os.replace(tmp, PRESETS_PATH)


def _check_slot(slot):
    try:
        n = int(slot)
    except (TypeError, ValueError):
        raise ValueError("预设槽位必须是 1~3")
    if n < 1 or n > PRESET_SLOTS:
        raise ValueError(f"只支持 {PRESET_SLOTS} 套预设")
    return n


def preset_save(slot, name=None, weights=None):
    n = _check_slot(slot)
    rows = load_presets()
    row = rows[n - 1]
    if name is not None:
        nm = str(name).strip()[:20]
        if nm:
            row["name"] = nm
    if weights is not None:
        row["weights"] = _validate_weights(weights)
        row["saved_at"] = time.strftime("%m-%d %H:%M")
    _save_presets(rows)
    return rows


def preset_apply(slot):
    n = _check_slot(slot)
    rows = load_presets()
    row = rows[n - 1]
    if not row["weights"]:
        raise ValueError(f"{row['name']} 还没有保存评分")
    save_weights(row["weights"])
    return rows


def preset_delete(slot):
    n = _check_slot(slot)
    rows = load_presets()
    rows[n - 1] = {"slot": n, "name": f"预设 {n}", "weights": None, "saved_at": None}
    _save_presets(rows)
    return rows


# ============================================================
# 赠礼黑名单 / 朏朏序列 与表格同步
# ============================================================
_HERO_ALIAS = {"甄姬": "甄宓", "吕后": "吕雉", "钟离眛": "钟离昧", "蒙括": "蒙恬"}
_NAME_SPLIT_RE = re.compile(r"[,，、;；\s]+")

_GIFT_COL = {"信物": "E", "资助": "I", "驰援": "K"}
_BLOCK_FIELD = {"信物": "block_xinwu", "资助": "block_zizhu", "驰援": "block_chiyuan"}

_FIXED_NOTES = {
    "刘禅": "金蝉 30（低于武将牌 40）",
    "范增": "驰援优先档 95：必须先拿范增，再拿龙且",
    "龙且": "驰援 55（范增未到手）→ 范增到手后 95",
    "李斯": "特殊驰援：首轮 100 分；首轮过后 -100 分（只拿一次）",
}
_CHI_LOW = {"曹操", "郭嘉", "荀彧", "张春华", "王异", "关羽", "吴国太", "左慈", "钟离昧"}
_DEFAULT_CAT1 = "司马懿,甘宁,刘表,张角,甄姬,马超,吕布,关羽,黄忠,孙策,龙且,章邯"
_DEFAULT_CAT2 = "刘禅,孙权,萧何,马超,曹丕,周勃,张宝"

_FEIFEI_NOTE_MARK = "（当前前台设置："


def _norm_hero(name):
    n = re.sub(r"\s+", "", str(name or ""))
    return _HERO_ALIAS.get(n, n)


def _parse_names(raw):
    out = []
    for tok in _NAME_SPLIT_RE.split(str(raw or "")):
        n = _norm_hero(tok)
        if n and n not in out:
            out.append(n)
    return out


def _base_gift_score(hero, reward, values):
    cat1 = _parse_names(values.get("cat1_list") or _DEFAULT_CAT1)
    cat2 = _parse_names(values.get("cat2_list") or _DEFAULT_CAT2)
    hero = _norm_hero(hero)
    if reward == "信物":
        if hero == "刘禅":
            return 30
        return 90 if hero in cat1 else 50
    if reward == "武将牌":
        return 40
    if reward == "资助":
        return 100 if hero == "李斯" else 60
    if reward == "驰援":
        if hero == "李斯":
            return 100
        if hero == "范增":
            return 95
        if hero == "龙且":
            return 55
        if hero == "典韦":
            return 70
        if hero in cat2:
            return 80
        if hero in _CHI_LOW:
            return 55
        return 70
    return 0


def _load_state():
    try:
        with open(STATE_PATH, encoding="utf-8-sig") as fp:
            d = json.load(fp)
        if isinstance(d, dict):
            d.setdefault("active", {})
            d.setdefault("saved", {})
            return d
    except Exception:
        pass
    return {"active": {}, "saved": {}, "cat1": None, "cat2": None}


def _save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(state, fp, ensure_ascii=False, indent=2)
        fp.write("\n")
    os.replace(tmp, STATE_PATH)


def _gift_rows(sheet1):
    out = {}
    for r in sorted(sheet1):
        if r == 1:
            continue
        hero = _norm_hero(sheet1[r].get("A"))
        if hero:
            out[hero] = (r, sheet1[r])
    return out


def _normalize_seq(raw):
    s = str(raw or "").strip()
    if not s:
        return "战,商"
    out = []
    for tok in re.split(r"[,，;；\s/|｜>→]+", s):
        tok = tok.strip()
        if not tok:
            continue
        if "伙伴" in tok:
            out.append("伙")
        elif "战斗" in tok or "遇敌" in tok or "遭遇" in tok:
            out.append("战")
        elif "商店" in tok or "道具" in tok:
            out.append("商")
        else:
            for ch in tok:
                if ch in "伙战商":
                    out.append(ch)
    if not out:
        raise ValueError("朏朏序列只能用 伙 / 战 / 商，例如 战,商")
    return ",".join(out)


FEIFEI_BOOST_MAX = 3          # 伙伴概率最多叠 3 次；「先拿几次」= 先拿几次伙伴概率
_NODE_WEIGHT_NOTE_TEXT = (
    "地图选点权重（与《事件节点》一级评分一致）：朏朏 10（先拿 N 次伙伴概率时临时 100；三项奖励全拿完为 0，见第 11 节）、"
    "十常侍 20、火堆 15、吕不韦 12、巴清 11、福袋 7、左慈 −4、占星 −3、墨家 −2、神秘修仙女 0、小狗挡道 −100")
_FEIFEI_LANDING_TEXT = (
    "助手落地：节点记账别只记「拿过没」，要记「三个奖励各拿过几次」（唯一项 0/1、伙伴 0～3）；"
    "node_feifei_boost 决定先拿几次伙伴概率（这几次遇朏朏把选点权重提到 100，0=不提）；"
    "面板按 伙伴×N → 战斗 → 商店（N=0 即 战斗→商店；之后补满剩余伙伴）拿；三项奖励全部拿完（伙伴 3 次 + 战斗降低 1 次 + 商店 9 折 1 次）后权重降为 0；"
    "每局拿到的信物/战令都写进拿取记录。")
_FEIFEI_SEQ_FIXED = "战,商"
_FEIFEI_SEQ_NOTE_TEXT = (
    "面板拿取顺序（先战斗后商店）：由「先拿几次伙伴概率」N 决定 = 先拿 N 次伙伴概率，再拿 战斗 → 商店，最后补满剩余伙伴（最多 3 次）；"
    "N=0 时直接按 战斗 → 商店 拿（不先拿伙伴、不提权）；不再单独设置序列。")
_FEIFEI_BOOST_ROW_PREFIX = "朏朏选点：基础权重"


def _normalize_boost(raw):
    """「先拿几次伙伴概率并提高优先级」：0=不改优先级，N=前 N 次拿伙伴概率时权重提到 100，拿满恢复（上限 3）。"""
    s = str(raw if raw is not None else "").strip()
    if not s:
        return 0
    if s.endswith("%"):
        s = s[:-1].strip()
    try:
        n = int(float(s))
    except (TypeError, ValueError):
        return 0
    return max(0, min(FEIFEI_BOOST_MAX, n))


def _feifei_boost_text(boost):
    return (f"{_FEIFEI_BOOST_ROW_PREFIX} = 表中「朏朏」分（10）；设置项 node_feifei_boost = 先拿几次伙伴概率"
            f"（0~3）：0=不改优先级，1=第 1 次拿伙伴概率时提至 100、拿到后恢复，2/3=前 2/3 次拿伙伴概率时提至 100"
            f"{_FEIFEI_NOTE_MARK}{boost}）。"
            "本局伙伴概率已拿次数 < N 时该节点权重取 max(基础, 100)，拿满 N 次后恢复基础分；"
            "三项奖励全部拿完（伙伴 3 次 + 战斗降低 1 次 + 商店 9 折 1 次）后权重降为 0，不再主动去也不提权。")


def _is_seq_note_row(c):
    """规则表里「面板拿取顺序」那一行（旧表叫「拿取顺序写成设置项…」）。"""
    return "拿取顺序" in _norm(c)


def sync_from_values(values: dict | None = None):
    """把前台的赠礼黑名单 / 优先名单 / 墨家·战斗黑名单 / 朏朏序列同步进表格。

    只在确有单元格需要变化时才写盘；返回变化摘要（给日志/接口）。
    """
    if values is None:
        values = load_profile_values()
    if not isinstance(values, dict):
        values = {}
    with _LOCK:
        t = _read_table()
        sheets = t["sheets"]
        s1, s4 = sheets.get("武将赠礼") or {}, sheets.get("节点内计分规则") or {}
        gift_rows = _gift_rows(s1)
        state = _load_state()
        changes = []
        updates = {}
        # ---------- 1) 赠礼黑名单 → 对应评分格 -100 / 解除恢复 ----------
        blocked = {}
        for reward, field in _BLOCK_FIELD.items():
            for hero in _parse_names(values.get(field, "")):
                if hero in gift_rows:
                    blocked[f"{hero}|{reward}"] = (hero, reward)
        # 1a) 之前由前台写入、现在已从黑名单移除的：恢复
        for key in list(state["active"].keys()):
            if key in blocked:
                continue
            hero, reward = state["active"][key].get("hero"), state["active"][key].get("reward")
            if not hero or reward not in _GIFT_COL or hero not in gift_rows:
                state["active"].pop(key, None)
                continue
            r, row = gift_rows[hero]
            saved = state["saved"].pop(key, None)
            if saved:
                score = saved.get("score")
                note = saved.get("note", "")
            else:
                score = _base_gift_score(hero, reward, values)
                note = _FIXED_NOTES.get(hero, "")
            ref = f"{_GIFT_COL[reward]}{r}"
            if _norm(row.get(_GIFT_COL[reward])) != str(score):
                updates.setdefault("武将赠礼", {})[ref] = int(score)
                changes.append(f"{hero}·{reward} 解除黑名单 → {score}")
            lref = f"L{r}"
            if _norm(row.get("L")) != _norm(note):
                updates.setdefault("武将赠礼", {})[lref] = str(note)
            state["active"].pop(key, None)

        # 1b) 当前黑名单命中：写 -100
        for key, (hero, reward) in blocked.items():
            r, row = gift_rows[hero]
            col = _GIFT_COL[reward]
            cur = _norm(row.get(col))
            if key not in state["active"]:
                saved = None
                if cur != "-100":
                    saved = {"score": _int(cur, 0), "note": _norm(row.get("L"))}
                state["active"][key] = {"hero": hero, "reward": reward}
                if saved:
                    state["saved"][key] = saved
            if cur != "-100":
                updates.setdefault("武将赠礼", {})[f"{col}{r}"] = -100
                changes.append(f"{hero}·{reward} 黑名单 → -100")
            # 备注：保留原备注 + 标出黑名单
            base_note = _FIXED_NOTES.get(hero, "")
            saved_note = (state["saved"].get(key) or {}).get("note")
            if saved_note is not None:
                base_note = saved_note
            want_note = (base_note + "｜" if base_note else "") + f"{reward}黑名单 → -100"
            cur_note = _norm(row.get("L"))
            if cur_note != want_note and (cur_note == "" or "黑名单" not in cur_note):
                updates.setdefault("武将赠礼", {})[f"L{r}"] = want_note

        # ---------- 2) 高优先信物 / 高优先驰援 名单变更 → 重算 E / K ----------
        cat1_raw = _norm(values.get("cat1_list")) or _DEFAULT_CAT1
        cat2_raw = _norm(values.get("cat2_list")) or _DEFAULT_CAT2
        cat1_now = ",".join(_parse_names(cat1_raw))
        cat2_now = ",".join(_parse_names(cat2_raw))
        if state.get("cat1") is not None and state.get("cat1") != cat1_now:
            for hero, (r, row) in gift_rows.items():
                if f"{hero}|信物" in blocked:
                    continue
                if hero == "刘禅":
                    continue
                want = 90 if hero in _parse_names(cat1_raw) else 50
                if _norm(row.get("E")) != str(want):
                    updates.setdefault("武将赠礼", {})[f"E{r}"] = int(want)
                    changes.append(f"{hero}·信物 优先名单变更 → {want}")
        if state.get("cat2") is not None and state.get("cat2") != cat2_now:
            for hero, (r, row) in gift_rows.items():
                if f"{hero}|驰援" in blocked or hero in ("李斯", "范增", "龙且", "典韦"):
                    continue
                want = _base_gift_score(hero, "驰援", values)
                if _norm(row.get("K")) != str(want):
                    updates.setdefault("武将赠礼", {})[f"K{r}"] = int(want)
                    changes.append(f"{hero}·驰援 优先名单变更 → {want}")
        state["cat1"] = cat1_now
        state["cat2"] = cat2_now

        # ---------- 3) 规则表第 8 类黑名单说明 + 朏朏序列说明 ----------
        s4_rows = {r: row for r, row in s4.items()}
        # 找到三行说明
        def _find_row(kw):
            for r in sorted(s4_rows):
                if kw in _norm(s4_rows[r].get("C")):
                    return r
            return None

        xinwu = "、".join(_parse_names(values.get("block_xinwu", ""))) or "无"
        zizhu = "、".join(_parse_names(values.get("block_zizhu", ""))) or "无"
        chiyuan = "、".join(_parse_names(values.get("block_chiyuan", ""))) or "无"
        row53 = _find_row("赠礼黑名单")
        if row53:
            want = f"赠礼黑名单：信物 {xinwu}；资助 {zizhu}；驰援 {chiyuan} → -100"
            if _norm(s4_rows[row53].get("C")) != want:
                updates.setdefault("节点内计分规则", {})[f"C{row53}"] = want
                changes.append("规则表·赠礼黑名单说明已同步")
            if _norm(s4_rows[row53].get("D")) != "-100":
                updates.setdefault("节点内计分规则", {})[f"D{row53}"] = -100

        skills = _parse_names(values.get("block_manu_skills", ""))
        row54 = _find_row("墨家制造黑名单")
        if row54:
            sl = "、".join(skills) if skills else "无"
            want = (f"墨家制造黑名单（{len(skills)} 个）：{sl} → -100；"
                    "严格禁选：老将之忧「上书」、三顾茅庐非「叫醒」、火噬连营「点火」→ -100")
            if _norm(s4_rows[row54].get("C")) != want:
                updates.setdefault("节点内计分规则", {})[f"C{row54}"] = want
                changes.append("规则表·墨家制造黑名单说明已同步")
            if _norm(s4_rows[row54].get("D")) != "-100":
                updates.setdefault("节点内计分规则", {})[f"D{row54}"] = -100

        battle = _parse_names(values.get("block_battle_heroes", ""))
        row55 = _find_row("战斗黑名单")
        if row55:
            bl = "、".join(battle) if battle else "无"
            want = (f"战斗黑名单（{len(battle)} 人）：{bl}"
                    "（战斗节点避开，不在本表选项分里）→ -100")
            if _norm(s4_rows[row55].get("C")) != want:
                updates.setdefault("节点内计分规则", {})[f"C{row55}"] = want
                changes.append("规则表·战斗黑名单说明已同步")
            if _norm(s4_rows[row55].get("D")) != "-100":
                updates.setdefault("节点内计分规则", {})[f"D{row55}"] = -100

        # 朏朏拿取顺序：固定 先战斗后商店（N=0 即 战斗→商店；N≥1 伙伴×N→战斗→商店），不再设置序列
        row_feifei = None
        for r in sorted(s4_rows):
            if _is_seq_note_row(s4_rows[r].get("C")):
                row_feifei = r
                break
        if row_feifei and _norm(s4_rows[row_feifei].get("C")) != _FEIFEI_SEQ_NOTE_TEXT:
            updates.setdefault("节点内计分规则", {})[f"C{row_feifei}"] = _FEIFEI_SEQ_NOTE_TEXT
            changes.append("规则表·朏朏拿取顺序说明已同步（先战斗后商店）")

        # 朏朏先拿次数（node_feifei_boost）写进第 11 节说明
        boost = _normalize_boost(values.get("node_feifei_boost"))
        row_boost = None
        for r in sorted(s4_rows):
            if _norm(s4_rows[r].get("C")).startswith(_FEIFEI_BOOST_ROW_PREFIX) or \
                    _norm(s4_rows[r].get("C")).startswith("一级选点不变"):
                row_boost = r
                break
        if row_boost:
            want = _feifei_boost_text(boost)
            if _norm(s4_rows[row_boost].get("C")) != want:
                updates.setdefault("节点内计分规则", {})[f"C{row_boost}"] = want
                changes.append(f"规则表·朏朏先拿次数已同步（{boost}）")

        # 第 9 节权重说明 / 第 11 节落地说明：固定成统一 10 的新口径（旧表只有第一次会命中）
        for r in sorted(s4_rows):
            c = _norm(s4_rows[r].get("C"))
            if (c.startswith("旧选点权重") or c.startswith("地图选点权重（与《事件节点》")) \
                    and c != _NODE_WEIGHT_NOTE_TEXT:
                updates.setdefault("节点内计分规则", {})[f"C{r}"] = _NODE_WEIGHT_NOTE_TEXT
                changes.append("规则表·地图选点权重说明已同步")
            elif c.startswith("助手落地：节点记账") and c != _FEIFEI_LANDING_TEXT:
                updates.setdefault("节点内计分规则", {})[f"C{r}"] = _FEIFEI_LANDING_TEXT
                changes.append("规则表·朏朏落地说明已同步")

        if updates:
            _write_cells(updates)
        _save_state(state)
        return {"changed": changes}


def write_feifei_note(boost=None):
    """把朏朏设置（先拿几次提权）写进规则表第 11 节说明。boost=None 时保持表内现值。"""
    t = _read_table(force=True)
    s4 = t["sheets"].get("节点内计分规则") or {}
    if boost is None:
        boost = 0
        for r in sorted(s4):
            c = _norm(s4[r].get("C"))
            if c.startswith(_FEIFEI_BOOST_ROW_PREFIX) or c.startswith("一级选点不变"):
                m = re.search(r"（当前前台设置：(\d+)）", c)
                boost = int(m.group(1)) if m else 0
                break
    else:
        boost = _normalize_boost(boost)
    updates = {}
    for r in sorted(s4):
        c = _norm(s4[r].get("C"))
        if _is_seq_note_row(c):
            if c != _FEIFEI_SEQ_NOTE_TEXT:
                updates[f"C{r}"] = _FEIFEI_SEQ_NOTE_TEXT
        elif c.startswith(_FEIFEI_BOOST_ROW_PREFIX) or c.startswith("一级选点不变"):
            want = _feifei_boost_text(boost)
            if c != want:
                updates[f"C{r}"] = want
        elif (c.startswith("旧选点权重") or c.startswith("地图选点权重（与《事件节点》")) \
                and c != _NODE_WEIGHT_NOTE_TEXT:
            updates[f"C{r}"] = _NODE_WEIGHT_NOTE_TEXT
        elif c.startswith("助手落地：节点记账") and c != _FEIFEI_LANDING_TEXT:
            updates[f"C{r}"] = _FEIFEI_LANDING_TEXT
    if updates:
        _write_cells({"节点内计分规则": updates})
    return boost


# ============================================================
# profile / 前台数据
# ============================================================
def load_profile_values():
    try:
        with open(PROFILE_PATH, encoding="utf-8-sig") as fp:
            data = json.load(fp)
        return (data.get("values") or {}).get(TASK_NAME) or {}
    except Exception:
        return {}


def save_profile_task_values(patch: dict):
    """把若干任务参数写回 profile.json（仅改 values[无尽千里单骑] 里对应键）。"""
    try:
        with open(PROFILE_PATH, encoding="utf-8-sig") as fp:
            data = json.load(fp)
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    vals = data.setdefault("values", {}).setdefault(TASK_NAME, {})
    for k, v in (patch or {}).items():
        vals[k] = "" if v is None else str(v)
    tmp = PROFILE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)
    os.replace(tmp, PROFILE_PATH)
    return vals


def read_pick_records(limit: int = 200, run: str | None = None):
    """读 studio/logs/拿取记录.jsonl：默认返回最后一局（run）的记录（给前台只读展示）。"""
    entries = []
    try:
        with open(PICK_LOG_PATH, "rb") as fp:
            fp.seek(0, 2)
            size = fp.tell()
            start = max(0, size - 512 * 1024)
            fp.seek(start)
            raw = fp.read().decode("utf-8", "replace")
        lines = raw.splitlines()
        if start > 0 and lines:
            lines = lines[1:]          # 文件中间截断，丢掉可能不完整的首行
        for ln in lines[-limit:]:
            ln = ln.strip()
            if not ln:
                continue
            try:
                rec = json.loads(ln)
            except Exception:
                continue
            if isinstance(rec, dict):
                entries.append(rec)
    except FileNotFoundError:
        return {"run": "", "started": "", "items": [], "path": PICK_LOG_PATH}
    except Exception:
        return {"run": "", "started": "", "items": [], "path": PICK_LOG_PATH}
    if entries:
        if run is None:
            run = str(entries[-1].get("run") or "")
        entries = [e for e in entries if str(e.get("run") or "") == run]
        started = next((e.get("ts") for e in entries if e.get("kind") == "局开始"),
                       entries[0].get("ts", "") if entries else "")
    else:
        run, started = run or "", ""
    return {"run": run or "", "started": started or "", "items": entries, "path": PICK_LOG_PATH}


# ============================================================
# 通用 sheet 读写（宠物表 / 信物补充 / 事件选项偏好 等扩展 sheet）
# 统一由《赠礼节点选择评分表.xlsx》承载，别的模块只当读写工具用。
# ============================================================
def table_sig():
    try:
        st = os.stat(TABLE_PATH)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def sheet_exists(name):
    try:
        return name in (_read_table().get("targets") or {})
    except ScoreTableError:
        return False


def _col_index(c):
    n = 0
    for ch in str(c):
        n = n * 26 + (ord(ch.upper()) - 64)
    return n


def _col_letters(idx):
    s = ""
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        s = chr(65 + rem) + s
    return s


def read_sheet_grid(name, skip_header=True):
    """读整张 sheet → [(row_no, {col: text})]，只返回非空行；默认跳过第 1 行表头。"""
    sh = (_read_table().get("sheets") or {}).get(name) or {}
    out = []
    for r in sorted(sh):
        if skip_header and r <= 1:
            continue
        row = {c: _norm(v) for c, v in sh[r].items()}
        if any(v != "" for v in row.values()):
            out.append((r, row))
    return out


def read_sheet_table(name, ncols=6):
    """读成 list[list[str]]（跳过表头和空行，每行补齐到 ncols 列）。"""
    out = []
    for _, row in read_sheet_grid(name):
        out.append([row.get(_col_letters(i), "") for i in range(1, ncols + 1)])
    return out


def _split_rels(rels: str):
    """把 rels 拆成 (头部, [<Relationship .../> 条目])"""
    entries = re.findall(r"<Relationship\b[^>]*/>", rels)
    head = rels[:rels.index(entries[0])] if entries else rels
    return head, entries


def repair_workbook_rels():
    """修复 xl/_rels/workbook.xml.rels 里重复的 Id（返回 True 表示改过）。

    早期用 zip/XML 新建 sheet 时，新编号撞上了 theme(rId5) / styles(rId6) / sharedStrings(rId7)，
    同一个 Id 在 rels 里出现两次；Excel / WPS 打开会把这几张新 sheet 当损坏内容丢掉
    （表现：表里只剩原来 4 张 sheet，看不到「宠物表 / 信物补充 / 事件选项偏好」）。
    规则：worksheet 关系保留 workbook.xml 里被 r:id 引用的编号；与它冲突的其它关系改新编号。
    """
    try:
        with zipfile.ZipFile(TABLE_PATH) as zf:
            try:
                wbt = zf.read("xl/workbook.xml").decode("utf-8", "replace")
                rels = zf.read("xl/_rels/workbook.xml.rels").decode("utf-8", "replace")
            except KeyError:
                return False
    except (OSError, zipfile.BadZipFile):
        return False
    sheet_rids = set(re.findall(r'<sheet\b[^>]*\br:id="([^"]+)"', wbt))
    head, entries = _split_rels(rels)
    if not entries:
        return False
    used = set()
    next_n = max([int(x) for x in re.findall(r'Id="rId(\d+)"', rels)] + [0]) + 1
    fixed = []
    changed = False
    for ent in entries:
        m = re.search(r'Id="([^"]+)"', ent)
        rid = m.group(1) if m else ""
        is_ws = "relationships/worksheet" in ent
        if is_ws and rid in sheet_rids and rid not in used:
            used.add(rid)
            fixed.append(ent)
            continue
        if rid in used or (rid in sheet_rids and not is_ws):
            new = f"rId{next_n}"
            next_n += 1
            ent = ent.replace(f'Id="{rid}"', f'Id="{new}"', 1)
            rid = new
            changed = True
        used.add(rid)
        fixed.append(ent)
    if not changed:
        return False
    with zipfile.ZipFile(TABLE_PATH) as zf:
        infos = zf.infolist()
        parts = {i.filename: zf.read(i.filename) for i in infos}
    parts["xl/_rels/workbook.xml.rels"] = (head + "".join(fixed) + "</Relationships>").encode("utf-8")
    tmp = TABLE_PATH + ".tmp"
    with zipfile.ZipFile(tmp, "w") as zo:
        for info in infos:
            zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            zi.compress_type = info.compress_type
            zo.writestr(zi, parts[info.filename])
    _replace_table(tmp)
    return True


# ------------------------------------------------------------
# 表内嵌图片（「武将赠礼」每个信物都贴了一张图，锚在 C 列对应行上）
# ------------------------------------------------------------
_XDR = "{http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing}"
_DML = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_ODR = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_IMG_CACHE = {"sig": None, "sheets": {}, "bytes": {}}


def _rel_target(base_dir: str, target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(base_dir, target))


def _sheet_images_raw(name):
    """读 xlsx：{行号(1-based): {"descr":..., "part": "xl/media/imageN.png", "col": 列号}}"""
    import xml.etree.ElementTree as ET
    try:
        zf = zipfile.ZipFile(TABLE_PATH)
    except Exception:
        return {}
    try:
        names = set(zf.namelist())
        targets = _sheet_targets(zf)
        sheet_part = targets.get(name)
        if not sheet_part or sheet_part not in names:
            return {}
        sbase = sheet_part.rsplit("/", 1)[-1]
        srels = f"xl/worksheets/_rels/{sbase}.rels"
        if srels not in names:
            return {}
        draw_part = None
        for r in ET.fromstring(zf.read(srels)):
            if (r.get("Type") or "").endswith("/drawing"):
                draw_part = _rel_target("xl/worksheets", r.get("Target") or "")
                break
        if not draw_part or draw_part not in names:
            return {}
        dbase = draw_part.rsplit("/", 1)[-1]
        ddir = posixpath.dirname(draw_part)
        drels_path = posixpath.join(ddir, "_rels", dbase + ".rels")
        rmap = {}
        if drels_path in names:
            for r in ET.fromstring(zf.read(drels_path)):
                rmap[r.get("Id")] = _rel_target(ddir, r.get("Target") or "")
        out = {}
        root = ET.fromstring(zf.read(draw_part))
        for anc in root:
            tag = anc.tag.split("}")[-1]
            if tag not in ("oneCellAnchor", "twoCellAnchor"):
                continue
            frm = anc.find(_XDR + "from")
            if frm is None:
                continue
            row_el = frm.find(_XDR + "row")
            col_el = frm.find(_XDR + "col")
            blip = anc.find(".//" + _DML + "blip")
            if row_el is None or blip is None:
                continue
            part = rmap.get(blip.get(_ODR + "embed") or "")
            if not part or part not in names:
                continue
            cnv = anc.find(".//" + _XDR + "cNvPr")
            try:
                row = int(row_el.text) + 1
                col = int(col_el.text) + 1 if col_el is not None else 0
            except (TypeError, ValueError):
                continue
            out[row] = {"descr": (cnv.get("descr") if cnv is not None else "") or "", "part": part, "col": col}
        return out
    except Exception:
        return {}
    finally:
        zf.close()


def _img_cache_sync():
    sig = table_sig()
    if _IMG_CACHE["sig"] != sig:
        _IMG_CACHE["sig"] = sig
        _IMG_CACHE["sheets"] = {}
        _IMG_CACHE["bytes"] = {}


def sheet_images(name):
    """某张 sheet 里嵌入的图片（按锚点所在行）：{行号: {descr, part, col}}，带缓存。"""
    with _LOCK:
        _img_cache_sync()
        if name not in _IMG_CACHE["sheets"]:
            _IMG_CACHE["sheets"][name] = _sheet_images_raw(name)
        return _IMG_CACHE["sheets"][name]


def read_part_bytes(part: str) -> bytes:
    """读 xlsx 里某个部件（如 xl/media/image1.png）的原始字节，带缓存。"""
    if not part:
        return b""
    with _LOCK:
        _img_cache_sync()
        if part in _IMG_CACHE["bytes"]:
            return _IMG_CACHE["bytes"][part]
    try:
        with zipfile.ZipFile(TABLE_PATH) as zf:
            data = zf.read(part)
    except Exception:
        data = b""
    with _LOCK:
        if _IMG_CACHE["sig"] == table_sig():
            _IMG_CACHE["bytes"][part] = data
    return data


def _add_empty_sheet(name):
    """在评分表里新建一个空 sheet（纯标准库：改 zip 内 workbook.xml / rels / Content_Types）。"""
    try:
        repair_workbook_rels()
    except Exception:
        pass
    with zipfile.ZipFile(TABLE_PATH) as zf:
        infos = zf.infolist()
        parts = {i.filename: zf.read(i.filename) for i in infos}
    wbt = parts["xl/workbook.xml"].decode("utf-8")
    rels = parts["xl/_rels/workbook.xml.rels"].decode("utf-8")
    ct = parts["[Content_Types].xml"].decode("utf-8")
    maxsid = max([int(x) for x in re.findall(r'sheetId="(\d+)"', wbt)] + [0])
    maxrid = max([int(x) for x in re.findall(r'Id="rId(\d+)"', rels)] + [0])
    maxfile = max([int(x) for x in re.findall(r'worksheets/sheet(\d+)\.xml', ct)] + [0])
    newrid = maxrid + 1
    newfile = maxfile + 1
    rid = f"rId{newrid}"
    wbt = wbt.replace("</sheets>", f'<sheet name="{name}" sheetId="{maxsid + 1}" r:id="{rid}"/></sheets>')
    parts["xl/workbook.xml"] = wbt.encode("utf-8")
    rels = rels.replace(
        "</Relationships>",
        f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{newfile}.xml"/></Relationships>')
    parts["xl/_rels/workbook.xml.rels"] = rels.encode("utf-8")
    ct = ct.replace(
        "</Types>",
        f'<Override PartName="/xl/worksheets/sheet{newfile}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
    parts["[Content_Types].xml"] = ct.encode("utf-8")
    sheet_path = f"xl/worksheets/sheet{newfile}.xml"
    slim = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<dimension ref="A1"/><sheetViews><sheetView tabSelected="0" workbookViewId="0"/></sheetViews>'
            '<sheetFormatPr defaultRowHeight="16"/><sheetData/></worksheet>')
    tmp = TABLE_PATH + ".tmp"
    with zipfile.ZipFile(tmp, "w") as zo:
        for info in infos:
            zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            zi.compress_type = info.compress_type
            zo.writestr(zi, parts[info.filename])
        zo.writestr(sheet_path, slim.encode("utf-8"))
    _replace_table(tmp)


def _replace_table(tmp):
    last = None
    for attempt in range(4):
        try:
            os.replace(tmp, TABLE_PATH)
            last = None
            break
        except PermissionError as exc:
            last = exc
            time.sleep(0.12 * (attempt + 1))
        except OSError as exc:
            last = exc
            break
    if last is not None:
        try:
            os.remove(tmp)
        except OSError:
            pass
        if isinstance(last, PermissionError):
            raise ScoreTableError("评分表正被 Excel / WPS 占用，请先关闭表格再保存") from last
        raise ScoreTableError(f"评分表保存失败：{last}") from last
    _CACHE["sig"] = None
    _CACHE["data"] = None


def write_sheet_grid(name, rows, ncols=None):
    """整表重写某 sheet：rows[0] 是表头，其后是数据行；多余的旧行/旧列清空。
    工作表不存在时自动新建。"""
    rows = [[("" if v is None else str(v)) for v in r] for r in (rows or [])]
    ncols = int(ncols or max([len(r) for r in rows] + [1]))
    try:
        repair_workbook_rels()
    except Exception:
        pass
    if not sheet_exists(name):
        _add_empty_sheet(name)
    cur = (_read_table().get("sheets") or {}).get(name) or {}
    max_row = max([0] + list(cur.keys()))
    max_col = 0
    for _, row in cur.items():
        for c in row:
            max_col = max(max_col, _col_index(c))
    total = len(rows)
    updates = {}
    for ri in range(1, max(total, max_row) + 1):
        vals = rows[ri - 1] if ri <= total else []
        for ci in range(1, max(ncols, max_col) + 1):
            val = vals[ci - 1] if ci - 1 < len(vals) else ""
            updates[f"{_col_letters(ci)}{ri}"] = val
    _write_cells({name: updates})


def score_payload(values: dict | None = None):
    """前台「千里选点偏好」整页数据。values 为空时读 profile.json。"""
    if values is None:
        values = load_profile_values()
    if not isinstance(values, dict):
        values = {}
    weights = read_weights()
    presets = load_presets()
    boost = _normalize_boost(values.get("node_feifei_boost"))
    return {
        "ok": True,
        "weights": weights,
        "default": dict(DEFAULT_WEIGHTS),
        "meta": _meta_rows(),
        "presets": presets,
        "feifei": {"boost": boost, "seq": _FEIFEI_SEQ_FIXED, "max": FEIFEI_BOOST_MAX},
        "blacklist": {
            k: str(values.get(k, "") or "")
            for k in ("block_xinwu", "block_chiyuan", "block_zizhu",
                      "block_manu_skills", "block_battle_heroes")
        },
        "table": {"path": TABLE_PATH, "name": TABLE_NAME},
        "records": read_pick_records(200),
    }


def set_feifei(boost=None, values=None):
    """保存朏朏设置：boost=先拿几次伙伴概率（0~3；None 表示不改，保持 profile 现值）。"""
    if values is None:
        values = load_profile_values()
    if boost is None:
        boost = _normalize_boost((values or {}).get("node_feifei_boost"))
    else:
        boost = _normalize_boost(boost)
    # 先写表格说明，再改 profile（表格失败时 profile 不动，避免两处不一致）
    write_feifei_note(boost)
    save_profile_task_values({"node_feifei_seq": _FEIFEI_SEQ_FIXED, "node_feifei_boost": str(boost)})
    return boost


def set_blacklist(patch: dict, values=None):
    if values is None:
        values = load_profile_values()
    merged = dict(values or {})
    allowed = ("block_xinwu", "block_chiyuan", "block_zizhu",
               "block_manu_skills", "block_battle_heroes")
    for k in allowed:
        if k in (patch or {}):
            merged[k] = str(patch[k] or "")
    res = sync_from_values(merged)   # 表格先同步；失败时 profile 不动
    save_patch = {k: merged[k] for k in allowed if k in (patch or {})}
    save_profile_task_values(save_patch)
    return merged, res
