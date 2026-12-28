"""agent 模块 21_chiyuan_chain — 驰援名单星标与顺序解锁链语法。

按 3.2「新增功能写新模块」独立成文件，不改 01/02/15 里跑熟的评分与收纳逻辑；
按 3.5「统一评分」不新增独立优先级表/权重表，把名单语法映射为评分表标尺内的
否决条件与提权：
  · 「范增|龙且」顺序解锁链：前序驰援未拿到前，后续武将的驰援作为否决条件直接剔除
    （与评分表内范增 95 / 龙且 55→95 的口径一致，通用化到任意 | 链）；
  · 「*马超」带星驰援：驰援优先于信物，映射为评分表标尺 95 分（_br_score_to_prio → 8），
    高于该武将信物分（马超信物 90），仍受已拿过(80)/黑名单(90)否决约束。

分值映射汇总（评分表.xlsx 标尺，分高优先）：
  · 带星驰援提权 → 95 分（等同范增顶档，仅次于李斯首轮资助 100）
  · | 链未解锁驰援 → 否决（-100，等同黑名单）
  · 其余驰援分值仍实时读 st_gift_score / 评分表.xlsx，不另立权重。

接线：包装 _parse_list / _get_active_list / _allowed_rewards / _reward_prio 四个入口，
      仅在名单含 * 或 | 时介入，其余情形原样透传，回退 MJS_SCORE_ENGINE=legacy 不生效。
"""

def _chiyuan_raw_slots(raw) -> list[str]:
    """驰援名单原始槽位：按中英文逗号拆槽（保留槽内 | 链），丢掉未替换的 {变量} 占位。"""
    if not raw or not isinstance(raw, str):
        return []
    out = []
    for part in re.split(r"[,，]", raw):
        p = part.strip()
        if p and "{" not in p and "}" not in p:
            out.append(p)
    return out

def _chiyuan_chain_slots(raw) -> list[list[tuple]]:
    """把每个槽位解析成 [(本名, 是否带*), ...]；无 | 的槽位就是单元素链。"""
    slots = []
    for slot in _chiyuan_raw_slots(raw):
        links = []
        for seg in slot.split("|"):
            s = seg.strip()
            starred = s.startswith(("*", "＊"))
            nm = _norm_hero(s.lstrip("*＊").strip())
            if nm:
                links.append((nm, starred))
        if links:
            slots.append(links)
    return slots

def _chiyuan_link_unlocked(links, idx) -> bool:
    """链上第 idx 环是否解锁：前面所有环的本局驰援都已拿到。"""
    for nm, _st in links[:idx]:
        if "驰援" not in _taken_of(nm):
            return False
    return True

def _chiyuan_active_slots(raw) -> list[str]:
    """各链当前生效的环，放在该链原本的槽位上（范增驰援到手后，龙且顶到范增的位置）。"""
    out = []
    for links in _chiyuan_chain_slots(raw):
        if len(links) == 1:
            nm = links[0][0]
        else:
            nm = next((n for n, _ in links if "驰援" not in _taken_of(n)), None)
            if nm is None:
                # 整条链的驰援都拿过了 → 不再占用驰援名单槽位
                continue
        if nm not in out:
            out.append(nm)
    return out

def _chiyuan_chain_locked(name, cat2_raw) -> bool:
    """name 是否因 | 链前序武将的驰援尚未拿到而被锁定（锁定期视同驰援黑名单）。"""
    clean = _norm_hero(_hero_alias(name))
    if not clean:
        return False
    for links in _chiyuan_chain_slots(cat2_raw):
        if len(links) < 2:
            continue
        for idx, (nm, _st) in enumerate(links):
            nrm = _norm_hero(_hero_alias(nm))
            if clean == nrm or (clean in nrm or nrm in clean):
                return not _chiyuan_link_unlocked(links, idx)
    return False

def _star_chiyuan_names(raw) -> list[str]:
    """驰援名单里带 * 前缀的武将本名列表（支持逗号与 | 混写，如 '*马超,鲁肃|*刘邦'）。"""
    out = []
    for links in _chiyuan_chain_slots(raw):
        for nm, starred in links:
            if starred and nm not in out:
                out.append(nm)
    return out

def _is_star_chiyuan(name, cat2_raw) -> bool:
    """这个武将是否在驰援名单里被标了 *（驰援优先于信物）。"""
    stars = _star_chiyuan_names(cat2_raw)
    if not stars:
        return False
    clean = _norm_hero(_hero_alias(name))
    if not clean:
        return False
    pool = [_norm_hero(_hero_alias(n)) for n in stars]
    return any(clean == n or clean in n or n in clean for n in pool if n)


# ============================================================
# 最小接线（不改 01/02/15，仿 15_score_bridge / 16_pick_log 的包装模式）
# 仅在名单含 * 或 | 时介入；其余情形原样透传，评分仍走评分表引擎。
# ============================================================
_ORIG_PARSE_LIST = _parse_list
_ORIG_GET_ACTIVE_LIST = _get_active_list
_ORIG_ALLOWED_REWARDS = _allowed_rewards
# 2026-12-28 修复：15_score_bridge 已用共享 globals 里的 `_ORIG_REWARD_PRIO` 保存
# 01 原始 _reward_prio；此处若用同名会覆盖它，导致 15 的 _br_reward_prio 在表外武将
# （sc is None）回退时调回 15._reward_prio 自身，形成无限递归（RecursionError）。
# 改成独有名字，保证 15→01 与 21→15 两条回退链互不干扰。
_CHIYUAN_ORIG_REWARD_PRIO = _reward_prio

# 带星驰援提权分：评分表标尺 95 分（等同范增顶档，_br_score_to_prio → 8），
# 高于马超信物 90 分（→ 10）；仍受「已拿过 80 / 黑名单 90」否决约束。
_CHIYUAN_STAR_SCORE = 95


def _parse_list(raw: str, default: list[str]) -> list[str]:
    if isinstance(raw, str) and ("*" in raw or "＊" in raw or "|" in raw):
        # *马超 / 范增|龙且：去掉星标、把 | 当分隔符，其余分隔符沿用原版
        clean = raw.replace("|", ",").replace("*", "").replace("＊", "")
        return _ORIG_PARSE_LIST(clean, default)
    return _ORIG_PARSE_LIST(raw, default)


def _get_active_list(category: str, list_str: str = "") -> list[str]:
    active = _ORIG_GET_ACTIVE_LIST(category, list_str)
    if category != "cat2":
        return active
    slot_raw = list_str
    if not slot_raw:
        cfg = _read_config()
        slot_raw = (cfg or {}).get("cat2_list", "")
    if not slot_raw:
        slot_raw = ",".join(CAT2_DEFAULT)
    if "|" not in slot_raw or not _chiyuan_raw_slots(slot_raw):
        return active
    # 仅带 | 链时：每个槽位只放当前已解锁的那一环（范增驰援到手后龙且顶到范增的槽位）
    full = [n for n in _chiyuan_active_slots(slot_raw) if not _gift_done(n)]
    return full if full else active


def _allowed_rewards(name, rewards, blocked, tidy_on=True):
    cat2 = _gift_ctx_get().get("cat2", "")
    if ("*" not in cat2 and "|" not in cat2) or "驰援" not in rewards:
        return _ORIG_ALLOWED_REWARDS(name, rewards, blocked, tidy_on)
    keep = []
    for r in rewards:
        # | 链未解锁的驰援直接按黑名单剔除（不进候选，绝不点出去）
        if r == "驰援" and _chiyuan_chain_locked(name, cat2):
            print(f"◇ 跳过：{_clean_hero(name)} · 驰援（|链前序驰援未拿，暂未解锁）")
            continue
        keep.append(r)
    return _ORIG_ALLOWED_REWARDS(name, keep, blocked, tidy_on)


def _reward_prio(name, reward, cat1_list=None, cat2_list=None, blocked=None, tidy_on=None):
    ctx = _gift_ctx_get()
    cat2 = ctx["cat2"] if cat2_list is None else cat2_list
    if reward != "驰援" or ("*" not in cat2 and "|" not in cat2):
        return _CHIYUAN_ORIG_REWARD_PRIO(name, reward, cat1_list, cat2_list, blocked, tidy_on)
    clean = _hero_alias(name)
    # 与本机原版一致：「已拿过 / 黑名单」两条否决优先于链与星标，绝不被提权覆盖
    if "驰援" in _taken_of(clean):
        return PRIO_TAKEN
    blk = ctx["blocked"] if blocked is None else blocked
    if _gift_blocked(clean, reward, blk):
        return PRIO_BLOCKED
    # 链未解锁 → 黑名单档（等同评分表 -100）
    if _chiyuan_chain_locked(clean, cat2):
        return PRIO_BLOCKED
    # 带星驰援 → 评分表 95 分对应的优先级（高于该武将信物分），仍经评分表标尺换算
    if _is_star_chiyuan(clean, cat2):
        return _br_score_to_prio(_CHIYUAN_STAR_SCORE)
    return _CHIYUAN_ORIG_REWARD_PRIO(name, reward, cat1_list, cat2_list, blocked, tidy_on)
