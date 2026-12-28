# -*- coding: utf-8 -*-
"""事件选项偏好（PR9）：预设选项评分=100、其余=0，统一走评分系统分高优先。

设计（规范 3.5：所有自动选择统一走评分系统，不再新增独立优先级表）：
- 偏好配置由 studio/event_option_prefs.py 管理（studio/event_option_prefs.json），
  与评分表.xlsx 解耦：未预设的事件完全不动评分表原有分值，取消预选即恢复原评分。
- 本模块包装 13/15 的 _fubai_options：对有偏好的事件，把预设选项评分置 100、同事件
  其余选项置 0，按分高优先重排（内部沿用「低分优先」的升序契约，故 100 分排第一）。
- 偏好优先于动态提权（世子之争/战前痛饮的 _boost_fubai_option）；严格禁选过滤
  （_fubai_strict_filter，老将之忧/三顾茅庐/火噬连营）在 _fubai_options 之后执行，
  始终兜底生效，偏好不会绕过已有禁选修复。
- 纯增量模块，不改既有文件；按 mtime 缓存读配置，改完 2~3 秒生效，无需重启。
"""
import os
import time

try:
    import event_option_prefs as _EP
except Exception as _exc:  # noqa: BLE001
    _EP = None
    print(f"[EventPref] 偏好模块加载失败，事件选项偏好不生效：{type(_exc).__name__}: {_exc}")

_EP_CACHE = {"sig": None, "data": None}


def _ep_prefs():
    """按 (mtime_ns, size) 缓存读偏好配置，文件变更即热重载。"""
    if _EP is None:
        return None
    path = _EP.PREFS_PATH
    try:
        st = os.stat(path)
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return _EP_CACHE["data"]
    if _EP_CACHE["sig"] != sig or _EP_CACHE["data"] is None:
        _EP_CACHE["data"] = _EP.load_prefs()
        _EP_CACHE["sig"] = sig
    return _EP_CACHE["data"]


def _ep_pref_titles(event):
    """返回该事件在偏好配置中的预设选项标题集合；未预设返回空集。"""
    prefs = _ep_prefs()
    if not prefs or not event:
        return set()
    titles = set()
    one = (prefs.get("single") or {}).get(event)
    if isinstance(one, str) and one:
        titles.add(one)
    tree = (prefs.get("tree") or {}).get(event)
    if isinstance(tree, dict):
        for v in tree.values():
            if isinstance(v, str) and v:
                titles.add(v)
    return titles


_EP_ORIG_FUBAI_OPTIONS = _fubai_options


def _fubai_options(context, event, page=None):
    """包装 13/15 的 _fubai_options：有偏好时把预设项置 100 分、其余置 0 分，分高优先。"""
    opts = _EP_ORIG_FUBAI_OPTIONS(context, event, page=page)
    titles = _ep_pref_titles(event)
    if not titles or not opts:
        return opts
    pref_score = _EP.PREF_SCORE if _EP is not None else 100
    other_score = _EP.OTHER_SCORE if _EP is not None else 0
    # 分高优先：预设项=100、其余=0；内部按升序（低分优先）返回，故 100 分排第一。
    # 同档保持评分表原有 pick 顺序（o[0] 越小越优先），长 OCR 原文排后。
    scored = [(pref_score if o[1] in titles else other_score, o) for o in opts]
    scored.sort(key=lambda kv: (-kv[0], kv[1][0], len(kv[1][3])))
    out = [(sc, o[1], o[2], o[3]) for sc, o in scored]
    hit = next((o[1] for sc, o in scored if sc == pref_score), None)
    if hit:
        print(f"[EventPref] 「{event}」预设「{hit}」={pref_score}分，同事件其余={other_score}分（走评分系统，分高优先）")
    return out


_EP_ORIG_BOOST = _boost_fubai_option


def _boost_fubai_option(opts, key):
    """动态提权（世子之争/战前痛饮）不得覆盖用户显式偏好（100 分项）。"""
    pref_score = _EP.PREF_SCORE if _EP is not None else 100
    if any(o[0] == pref_score for o in opts):
        return opts
    return _EP_ORIG_BOOST(opts, key)
