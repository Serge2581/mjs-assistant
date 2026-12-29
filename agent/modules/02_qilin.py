"""agent 模块 02_qilin（由 main.py 顺序加载；同命名空间，直接使用 main 的全局量）。
源码来源：原 agent/main.py 行 1441-3096。新增功能请新建文件，勿改已有文件名/序号。
"""



# ==================== 麒麟扫荡 ====================
# 用户口径（2026-10-31）：开启「麒麟扫荡」后，在地图页检查三个条件——
#   ① 太平百钱 ≥ 500；② 背包里有 2 本西园账簿；
#   ③ 已集齐司马懿、甘宁、刘表、张角四人的信物。
# 三条都满足就把出战宠物换成麒麟去战斗；没凑齐继续用「选将」里配的默认宠物。
# 凑齐后本局一直用麒麟（进程内记住，不再反复开背包——长按读名一轮要 20 多秒）。
QILIN_MONEY = 500            # 太平百钱门槛
QILIN_BOOKS = 2              # 西园账簿要几本
QILIN_NEED_HEROES = ("司马懿", "甘宁", "刘表", "张角")
QILIN_FLOOR_GAP = 10         # 每推进这么多层才检查一次（界面可改，QILIN_CHECK_GAP 是兜底）
QILIN_CHECK_GAP = 180.0      # 读不到层数时的兜底：隔这么久再查
_qilin_state = {"active": False, "last_check": 0.0, "last_floor": None}


def _qilin_enabled(raw) -> bool:
    s = str(raw or "").strip().strip("{}").lower()
    return s in ("true", "1", "yes", "on", "开", "开启")


def _qilin_eval_names(names):
    """从一批信物名里判麒麟条件：西园账簿本数 + 四人信物。返回 (是否齐, 缺什么)。"""
    books, owned = 0, set()
    for name in names:
        if "西园" in name or "账簿" in name or "帐薄" in name:
            books += 1
            continue
        owner = _shop_xinwu_owner(name)
        if owner in QILIN_NEED_HEROES:
            owned.add(owner)
    missing = []
    if books < QILIN_BOOKS:
        missing.append(f"西园账簿{books}/{QILIN_BOOKS}")
    missing += [f"{h}信物" for h in QILIN_NEED_HEROES if h not in owned]
    return (not missing), "、".join(missing)


def _stash_scan_bag_names(context, adb, serial):
    """把背包可见格逐个长按读名（面板须已打开）。返回 {(x,y): 名字}。

    整理背包和麒麟扫荡合并检查的关键：这一遍名字两边共用，
    不用为了麒麟再开一次面板、再长按一轮。
    """
    out = {}
    img = _grab(context)
    if img is None:
        return out
    for x, y in [(x, y) for y in STASH_BAG_ROWS for x in STASH_BAG_COLS
                 if _cell_filled(img, x, y)]:
        nm = _stash_read_cached(context, adb, serial, x, y, _stash_name_cache)
        if nm:
            out[(x, y)] = nm
    return out


def _qilin_periodic_due(params, context):
    """麒麟检查这次该不该做（只看开关和层数节流，不含钱/背包判断）。

    到期就把层数记下（无论后面查出什么结果），保证「每 gap 层查一次」的节奏。
    整理背包那边的合并检查和 SwitchPet 的独立检查都用它，谁先做谁记账。
    """
    if not _qilin_enabled(params.get("qilin")):
        return False
    st = _qilin_state
    if st["active"]:
        return False
    gap = _int_or(params.get("qilin_gap"), QILIN_FLOOR_GAP)
    floor = _read_floor_cached(context)
    if floor is not None:
        last = st["last_floor"]
        # 层数回跳视为新一轮，照常触发
        if last is not None and 0 <= floor - last < gap:
            return False
        st["last_floor"] = floor
    else:
        now = time.time()
        if now - st["last_check"] < QILIN_CHECK_GAP:
            return False
        st["last_check"] = now
    return True


def _qilin_bag_ok(context):
    """开背包面板数信物：西园账簿本数 + 四人信物是否齐全。返回 (是否齐, 缺什么)。

    只扫背包可见的 12 格：账簿和四人信物都是名单内/十常侍的，按收纳规则都会留背包。
    """
    adb, serial = _adb_target()
    if not adb:
        return False, "找不到 adb"
    if not _stash_open(context):
        return False, "背包面板打不开"
    names = []
    try:
        names = list(_stash_scan_bag_names(context, adb, serial).values())
        print(f"[Qilin] 背包读出 {len(names)} 个名字")
    finally:
        _stash_close(context)
    return _qilin_eval_names(names)


def _qilin_pick_pet(context, default_want: str, gap: int = QILIN_FLOOR_GAP) -> str:
    """麒麟扫荡模式下决定这层用哪个宠物，返回宠物名。

    按层数节流：每推进 gap 层（默认 10 层）才检查一次条件，中间层直接用默认宠物；
    读不到层数时退回时间节流（QILIN_CHECK_GAP）。
    注意：整理背包那边的合并检查也会调 _qilin_periodic_due 并记层数，
    所以同一层这里不会重复开面板（层数刚被记过，节流直接跳过）。
    """
    st = _qilin_state
    if st["active"]:
        return "麒麟"
    fake = {"qilin": "true", "qilin_gap": gap}
    if not _qilin_periodic_due(fake, context):
        return default_want          # 还没到下一个检查层
    money = _read_money(context)
    if money is None or money < QILIN_MONEY:
        print(f"[Qilin] 太平百钱={money}（要≥{QILIN_MONEY}），还没到扫荡线，继续用 {default_want}")
        return default_want
    ok, missing = _qilin_bag_ok(context)
    if not ok:
        print(f"[Qilin] 还差：{missing} → 继续用 {default_want}")
        return default_want
    st["active"] = True
    print(f"[Qilin] 条件全齐（钱{money}、账簿{QILIN_BOOKS}本、四人信物）→ 本局改用麒麟")
    return "麒麟"


def _stash_clear():
    with _xinwu_stash_lock:
        _xinwu_stash.clear()


# 买来就要立刻挪仓库的东西（2026-10-31 用户口径：草鞋便宜，看到就买，买完移仓库）。
# 它不算「要留在背包的信物」，只是买个便宜货，占背包没意义。
_stash_force: set = set()
_stash_adb_warn_at: float = 0.0   # 「找不到 adb」提示节流（30s 一条），防止刷屏触发值守重启


def _stash_force_pending():
    with _xinwu_stash_lock:
        return set(_stash_force)


def _stash_force_add(name):
    clean = (name or "").replace(" ", "").strip()
    if not clean:
        return
    with _xinwu_stash_lock:
        _stash_force.add(clean)


def _stash_force_match(name):
    """这个信物名是不是排队的常买件（OCR 认错一个字也算：草鞋→草靴）。"""
    plain = (name or "").replace(" ", "").strip()
    if not plain:
        return ""
    with _xinwu_stash_lock:
        for f in _stash_force:
            if not f:
                continue
            if f in plain or plain in f or _name_like(plain, f) >= 0.5:
                return f
    return ""


def _stash_force_done(name):
    hit = _stash_force_match(name)
    if hit:
        with _xinwu_stash_lock:
            _stash_force.discard(hit)


# 开局时要扫一次仓库，把名单信物拖回背包（否则本局不生效）。用 list 包一层免 global。
_stash_fail = [0]        # 面板连续打不开的次数，>=3 就本局放弃收纳
_stash_stall = [0]       # 常买件连着几轮没挪动（见 StashXinwu.run 的停滞看门狗）
_stash_debug_cnt = [0]   # 读名失败时打印 OCR 原文的次数（只打前 3 次，别刷屏）
# 信物名字缓存（2026-10-31 用户要求：每个信物都长按看一遍太慢）。
# 格子位置是固定的，游戏自己不会挪动背包里的东西——认过一格就把名字记住，
# 之后的整理轮次直接用缓存，不再长按；只有新出现的格子才读一次。
# 拖动（挪仓库/取回背包）会同步更新缓存，格子内容变化能被感知。
_stash_name_cache = {}   # {(x,y): 名字} 背包格
_stash_box_cache = {}    # {(x,y): 名字} 仓库格
_stash_miss = {}         # {(x,y): 读失败次数} 读空不再永久缓存，最多重试 STASH_READ_RETRY 轮


def _stash_read_cached(context, adb, serial, x, y, cache):
    """读格子名字，带缓存。**读空的格子只缓存失败次数，不永久记成空**。

    2026-11-01 实机：以前读空的格子直接 cache[(x,y)]="" 永久生效，于是「草鞋」
    这种躺在一个 OCR 死活认不出的格子里，之后每一轮都当它不存在 → 常买件永远挪不走，
    地图页每 7 秒空转。现在读空最多重试 STASH_READ_RETRY 轮，之后才当这格读不出。
    """
    if (x, y) in cache:
        return cache[(x, y)]
    miss = _stash_miss.get((x, y), 0)
    if miss >= STASH_READ_RETRY:
        return ""
    nm = _stash_read_name(context, adb, serial, x, y)
    if nm:
        cache[(x, y)] = nm
        _stash_miss.pop((x, y), None)
    else:
        _stash_miss[(x, y)] = miss + 1
    return nm
# 2026-11-01 用户口径：**开局不再扫仓库**（太费时间，一开面板就要 20 多秒长按读格）。
# 只有在真的拿到/买到指定信物、或者背包空位不够时才开面板。这个标志保留但不置位，
# 万一以后要恢复「开局检查」把它设回 True 就行。
_stash_verify_flag = [False]


def _stash_free_bag_slot(context, used=(), cap=None):
    """背包里第一个空格，返回 (x, y) 或 None。"""
    img = _grab(context)
    if img is None:
        return None
    for x, y in _bag_slots(cap):
        if (x, y) in used:
            continue
        if not _cell_filled(img, x, y):
            return (x, y)
    return None


def _stash_usage(context, roi):
    """读面板上的「N/M」，返回 (已用, 容量)；读不到返回 (None, None)。"""
    for t, _b in _ocr_up(context, roi, zoom_h=120):
        m = re.search(r"(\d{1,3})\s*[/|｜]\s*(\d{1,3})", t.replace(" ", ""))
        if not m:
            continue
        used, cap = int(m.group(1)), int(m.group(2))
        if 1 <= cap <= 200 and 0 <= used <= cap:
            return used, cap
    return None, None


STASH_USAGE_BAND = (856, 74, 424, 54)   # 「背包 N/M  仓库 N/M」整条（面板右上角）


def _stash_usage_band(context):
    """兜底：整条放大读一遍，取最左边那个 N/M 当背包。

    单 ROI 读「7/8」这种金色小字命中率不高（14:36 实机就漏了一次，于是白保守挪一件），
    放宽到整条后 OCR 有上下文、还能顺手排掉仓库那个 /99。
    """
    got = []
    for t, box in _ocr_up(context, STASH_USAGE_BAND, zoom_h=160):
        for m in re.finditer(r"(\d{1,3})\s*[/|｜]\s*(\d{1,3})", t):
            used, cap = int(m.group(1)), int(m.group(2))
            if 1 <= cap <= 200 and 0 <= used <= cap and cap != 99:
                got.append((box[0], used, cap))
    if not got:
        return None, None
    got.sort()
    return got[0][1], got[0][2]


def _stash_bag_state(context):
    """背包格数 (已用, 容量, 空位)；读不到返回 (None, None, None)。

    用户口径：背包要留 3 个空行囊，所以判断「要不要挪仓库」只看这个空位数，
    不再看拿到的是哪个武将的信物。
    """
    for i in range(3):
        used, cap = _stash_usage(context, STASH_BAG_USAGE_ROI)
        if used is None:
            used, cap = _stash_usage_band(context)     # 单 ROI 漏了就整条再读一遍
        if used is not None:
            return used, cap, cap - used
        if i < 2:
            time.sleep(_jitter(0.7))       # 面板刚开时数字可能还没渲染
    return None, None, None


def _stash_retrieve(context, adb, serial, cat1_list, tag="信物收纳", to_end=False):
    """仓库里属于名单武将的信物，拖回背包。返回拖回个数。

    用户要求「编辑的信物优先放在背包」：背包才是本局生效的那几十格，
    信物落在仓库等于没拿。每局开局扫一次就够，不必每层都扫。
    """
    pool = _parse_list(cat1_list, CAT1_DEFAULT)
    if not pool:
        return 0
    used_cnt, cap, free = _stash_bag_state(context)
    if free is not None and free <= 0 and not to_end:
        # to_end 例外：背包满的时候正是「信物被挤进仓库」的时候，得滚下去看一眼再决定
        print(f"[{tag}] 背包 {used_cnt}/{cap} 一个空位都没有，名单信物这次取不回来")
        return 0
    back = 0
    used = set()
    if to_end:
        # 用户口径：背包里找不到刚拿的信物，就去仓库看。
        # 2026-11-01 16:46 实机（马超的信物「出手法」）暴露了两个坑，都出在"先滚到末尾"：
        #   ① 仓库只有 7 件时，滚动把列表推得只剩底部 3 格可见，更早那几件直接滚出视野，
        #      新信物明明在里面也读不到；
        #   ② 长按读名会把格子选中，原先用返回键取消选中——返回键**会把面板关掉**，
        #      下一帧就抓到「仓库这一页是空的」，整轮白跑。
        # 改成：不预滚，从当前页读起；**只有这一页 18 格全满**才说明后面还有，才往下翻。
        print(f"[{tag}] 去仓库找新信物（从当前页读起，铺满才翻页）")
    page = 0
    while True:
        img = _grab(context)
        if img is None:
            return back
        cells = [(x, y) for y in STASH_BOX_ROWS for x in STASH_BOX_COLS
                 if _cell_filled(img, x, y)]
        if not cells:
            print(f"[{tag}] 仓库这一页是空的")
            break
        print(f"[{tag}] 仓库第 {page + 1} 屏可见 {len(cells)} 格，"
              f"检查名单信物是否落在这儿")
        if to_end:
            # 把「最后一格」是什么直接打出来：日志能一眼看出信物到底进没进仓库，
            # 不用再靠「取回 0 个」去反推。
            _lx, _ly = max(cells, key=lambda p: (p[1], p[0]))
            _last = _stash_read_cached(context, adb, serial, _lx, _ly, _stash_box_cache)
            print(f"[{tag}] 最后一格 ({_lx},{_ly}) = 「{_last or '读不出'}」")
        miss = 0
        miss_seq = 0
        for x, y in cells:
            name = _stash_read_cached(context, adb, serial, x, y, _stash_box_cache)
            if not name:
                miss += 1
                miss_seq += 1
                if miss <= 3:
                    print(f"[{tag}] 仓库格子({x},{y}) 长按后读不出名字")
                # 连着好几格都读不出 = 这一页长按弹不出详情条（翻过页的列表最容易这样），
                # 继续一格一格长按白等 3 秒/格，只会把这个循环拖到 40 多秒。直接收手，
                # 下一轮从第一页再来。
                if miss_seq >= STASH_BOX_MISS_MAX:
                    print(f"[{tag}] 仓库连续 {miss_seq} 格读不出名字，这一轮不取回了")
                    break
                continue
            miss_seq = 0
            owner = _shop_xinwu_owner(name)
            # 常买件（草鞋）是买来就丢仓库的，别再拖回背包——否则就是在两个库里来回搬
            if any(w and w in name for w in SHOP_ALWAYS_BUY):
                continue
            if not owner or not _in_names(owner, pool):
                continue
            slot = _stash_free_bag_slot(context, used, cap=cap)
            if not slot:
                print(f"[{tag}] 背包没有空格了，名单信物「{name}」取不回来")
                return back
            if _stash_drag(adb, serial, x, y, slot[0], slot[1], context=context, tag=tag):
                used.add(slot)
                back += 1
                _stash_box_cache.pop((x, y), None)   # 仓库这格空了
                _stash_name_cache[slot] = name       # 背包新格直接记住，不用再长按
                print(f"[{tag}] 「{name}」（{owner}）从仓库取回背包 {slot}")
                time.sleep(1.8)
        if not to_end:
            break
        # 这一屏没装满 = 仓库后面没有更多东西，再滚只会把上面几件推出视野
        full = len(STASH_BOX_ROWS) * len(STASH_BOX_COLS)
        if len(cells) < full:
            print(f"[{tag}] 这一屏只有 {len(cells)}/{full} 格 → 后面没有更多，收手")
            break
        page += 1
        if page >= STASH_BOX_PAGES:
            break
        print(f"[{tag}] 这一屏铺满了 → 往下翻第 {page + 1} 屏")
        # 长按读名会把格子选中，选中态下滑动=拖动物品；关掉面板重开是唯一干净的办法
        _stash_close(context)
        _stash_open(context)
        for _ in range(page):
            _stash_scroll_box(adb, serial)
            time.sleep(0.8)
    if back:
        print(f"[{tag}] 从仓库取回 {back} 个名单信物")
    return back


# 2026-11-01 用户口径：背包里找不到刚拿到的那件信物时，直接去仓库**最后一个**位置看
# （仓库是追加式的，新东西总在末尾）。为了知道「到底扫没扫到」，sweep 顺手记这两个数。
_stash_probe = {"scanned": False, "found": 0, "found_keep": 0}


def _stash_sweep(context, adb, serial, cat1_list, tag="信物收纳", reserve=None, pre_names=None):
    """背包空位不足 reserve 个时，把名单外的信物挪进仓库，返回挪走个数（面板须已打开）。

    reserve：本轮目标保留的空行囊数。调用方持有吕布信物时传 3；未持有吕布信物时
    非满包非名单内信物场景 want_reserve=False → reserve=0，只确认名单内信物在不在背包。
    pre_names：调用方已经长按读好的一遍名字 {(x,y): 名字}（整理背包+麒麟扫荡
    合并检查时传进来），有的话直接用，不再重复长按。
    """
    reserve = STASH_BAG_RESERVE if reserve is None else reserve
    _stash_probe["scanned"] = False
    _stash_probe["found"] = 0
    _stash_probe["found_keep"] = 0
    pool = _parse_list(cat1_list, CAT1_DEFAULT)
    print(f"[{tag}] 名单内 {len(pool)} 人：{'、'.join(pool)}")
    force = _stash_force_pending()
    if force:
        print(f"[{tag}] 常买件要移仓库：{'、'.join(sorted(force))}")
    used_cnt, cap, free = _stash_bag_state(context)
    if free is None:
        # 面板上「7/8」这种金色小字 OCR 经常整块读空（放大 3 倍也一样，14:36/14:40 各漏一次）。
        # 但「格子有东西」的判定是准的：实测数出 7 格、UI 正好 7/8。所以干脆数格子倒推空位，
        # 比读那三个小字可靠得多；数不出来才退回「保守挪 1 个」。
        _img0 = _grab(context)
        if _img0 is not None:
            _cells0 = [(x, y) for y in _bag_rows(cap) for x in STASH_BAG_COLS
                       if _cell_filled(_img0, x, y)]
            if _cells0:
                cap = cap or STASH_BAG_CAP
                used_cnt = len(_cells0)
                free = max(0, cap - used_cnt)
                print(f"[{tag}] 数字读不到 → 按格子占用推算 {used_cnt}/{cap}（空 {free} 格）")
    # pending 里属于名单内的武将 = 信物要留在背包的，空位够也得读一遍确认它在不在。
    must_find = [n for n in _stash_pending() if _in_names(n, pool)]
    # 2026-12-24：只要持有吕布信物在背包，目标空位持续保持 STASH_HOLD_LVBU_RESERVE（3 格）；
    # 其余仍沿用旧口径（只有触发名单/满背包才腾）。
    lvbu_held = _stash_lvbu_held() or any(_norm_hero(n) == STASH_LVBU_HERO for n in must_find)
    if lvbu_held:
        _stash_lvbu_mark_held(True)
    want_reserve = lvbu_held \
        or any(_in_names(n, STASH_RESERVE_TRIGGERS) for n in must_find) \
        or (free is not None and free <= 0 and bool(must_find))
    if lvbu_held:
        reserve = STASH_HOLD_LVBU_RESERVE
    if not want_reserve:
        reserve = 0
        if must_find:
            print(f"[{tag}] 「{'、'.join(must_find)}」不在腾空位名单里"
                  f"（只有 {'/'.join(STASH_RESERVE_TRIGGERS)} 才腾 {STASH_BAG_RESERVE} 格）→ 只确认在不在背包")
    elif lvbu_held and free is not None:
        print(f"[{tag}] 持有吕布信物在背包 → 背包需保持留 {reserve} 个空格（当前空 {free} 格）")
    if free is None:
        if not _stash_pending() and not force:
            print(f"[{tag}] 读不到背包格数，这次不挪")
            return 0
        need = 1 if (want_reserve or must_find) else 0
        if need:
            print(f"[{tag}] 读不到背包格数（本层刚拿了新信物），保守挪 1 个给信物腾位置")
        else:
            print(f"[{tag}] 读不到背包格数，但本轮不腾空位 → 只确认信物在不在背包")
    elif free >= reserve and not must_find and not force:
        print(f"[{tag}] 背包 {used_cnt}/{cap}，还空 {free} 格（要留 {reserve} 格）→ 不用挪")
        if lvbu_held:
            _stash_place_lvbu_first(context, adb, serial, tag)
        return 0
    else:
        need = max(0, reserve - free)
        if need:
            print(f"[{tag}] 背包 {used_cnt}/{cap}，只剩 {free} 格空位 < {reserve}，要挪 {need} 个非名单信物去仓库")
        else:
            print(f"[{tag}] 背包 {used_cnt}/{cap}，空位 {free} 格够了"
                  + ("，但还要确认名单内信物在不在背包" if must_find else "，只把常买件挪走"))
    moved = 0
    used_slot = set()
    # 这里不再翻页：此时可能有格子处于选中态，滑动会被当成拖动物品。
    # 翻页统一在面板刚打开、还没长按任何格子时做（见 StashXinwu.run）。
    if pre_names is not None:
        cells = list(pre_names.keys())
        print(f"[{tag}] 复用合并检查读好的 {len(cells)} 个名字，不再长按")
    else:
        img = _grab(context)
        if img is None:
            return 0
        cells = [(x, y) for y in _bag_rows(cap) for x in STASH_BAG_COLS
                 if _cell_filled(img, x, y)]
        _stash_probe["scanned"] = True
        print(f"[{tag}] 背包可见 {len(cells)} 格有东西，逐个看名字找能挪的")
    if pre_names is not None:
        _stash_probe["scanned"] = True
    # 2026-12-24 用户明确：受保护的信物只有两个（吕布信物、西园账簿），其它哪怕名单内也能挪。
    # 腾 3 空格分两趟（第二趟直接命中第一趟已读的名字缓存，不重复长按）：
    #   第 1 趟 allow_cat1=False：只挪名单外/未知名/常买件；
    #   第 2 趟 allow_cat1=True （仅第 1 趟挪完仍不够 need 且 lvbu_held）：再挪名单内非保护信物。
    # 受保护的两件（吕布信物、西园账簿）在两趟里都直接跳过，永不挪走。
    if must_find:
        print(f"[{tag}] 还要确认「{'、'.join(must_find)}」的信物在背包里 → 读完所有格子")
    miss = 0
    lvbu_found_in_scan = False
    xiaohe_pos = None          # 萧何信物最后读到的背包格坐标（若本轮又被挪去仓库则需排除）
    scan_completed = False   # 只有真跑完一整趟扫描才置 True（防止 need=0 直接 break 被误判成「完整扫过没找到」）
    moved_from = set()       # 本次已拖出背包的格子坐标（防 pre_names 静态快照二次处理）
    counted_pos = set()      # 已计入 found/found_keep 的格子坐标（防两趟重复计数）
    missed_pos = set()       # 已报过读空的格子坐标
    phases = (False, True) if (lvbu_held and need > 0) else (False,)
    for phase_idx, allow_cat1_move in enumerate(phases):
        phase_broke = False
        if phase_idx > 0 and moved >= need:
            break            # 第一趟已补够空位且已扫完全部格子，不再跑第二趟（原 `and not force` 无定义，已移除）
        for x, y in cells:
            if (x, y) in moved_from:
                continue
            # 注意：这里不能因为 moved >= need 就 break。must_find 非空时还要把剩余格子名字读完
            # 确认名单内信物/吕布信物在不在包（下方只停「挪」，不停「读名」）。
            name = (pre_names.get((x, y), "") if pre_names is not None else "") \
                or _stash_read_cached(context, adb, serial, x, y, _stash_name_cache)
            if not name:
                if (x, y) not in missed_pos:
                    missed_pos.add((x, y))
                    miss += 1
                    if miss <= 3:
                        print(f"[{tag}] 格子({x},{y}) 长按后读不出名字")
                continue
            owner = _shop_xinwu_owner(name)
            if owner == STASH_LVBU_HERO:
                lvbu_found_in_scan = True
            if owner == STASH_XIAOHE_HERO:
                xiaohe_pos = (x, y)
            if (x, y) not in counted_pos:
                counted_pos.add((x, y))
                if owner and owner in _stash_pending():
                    _stash_probe["found"] += 1
                    if _in_names(owner, pool):
                        _stash_probe["found_keep"] += 1
            # 非保护名单内信物在「非 allow_cat1_move 趟」跳过；need 补够后（无论 must_find 是否还有未确认项）一律停挪，只继续读名
            # 常买件（草鞋）：买来就是要丢仓库的，不受 need / 是否名单内限制，必须挪走
            is_force = bool(_stash_force_match(name))
            cat1_keep = bool(owner and _in_names(owner, pool) and not allow_cat1_move and not is_force)
            if (moved >= need and not is_force) or cat1_keep:
                continue
            if owner == "十常侍":
                print(f"[{tag}] 「{name}」是十常侍的西园账簿（受保护信物），留背包")
                continue
            if owner == STASH_LVBU_HERO:
                print(f"[{tag}] 「{name}」是吕布信物（受保护信物）→ 留背包")
                continue
            # 走到这里还需再确认非保护（上面 cat1_keep 只在 not allow_cat1_move 时拦，
            # allow_cat1_move 趟要拦的吕布/十常侍已在上面 continue 了）
            if owner and _in_names(owner, pool):
                print(f"[{tag}] 「{name}」是 {owner} 的信物（非受保护信物——仅吕布信物/西园账簿受保护）→ 挪仓库腾 3 格")
            elif not owner:
                print(f"[{tag}] 「{name}」不在信物对照表 → 按名单外，可挪仓库")
            slot = _stash_free_slot(context, used_slot)
            if not slot:
                print(f"[{tag}] 这一页仓库格子都占满了，停手")
                phase_broke = True
                break
            # 模板秒认/缓存命中不再留下长按选中态，统一先点一下源格确保金框高亮再拖
            context.tasker.controller.post_click(x, y).wait()
            time.sleep(_jitter(0.4))
            if _stash_drag(adb, serial, x, y, slot[0], slot[1]):
                used_slot.add(slot)
                moved += 1
                moved_from.add((x, y))
                _stash_name_cache.pop((x, y), None)   # 背包这格空了
                _stash_box_cache[slot] = name         # 仓库新格直接记住
                print(f"[{tag}] 「{name}」{'（常买件' + ('，强制' if is_force else '') + '）' if is_force else ''}"
                      f"（{owner or '名单外'}）→ 仓库 {slot}（{moved}/{need}）")
                if is_force:
                    _stash_force_done(name)
                    force = _stash_force_pending()
                time.sleep(1.8)
            else:
                print(f"[{tag}] 「{name}」拖不动，跳过")
        if phase_broke:
            scan_completed = False
            break
        scan_completed = True
    # 同步吕布信物是否在背包：扫到→置 True；完整读完所有格且无读空却没见吕布→修正为 False（可能被事件失去）
    if lvbu_found_in_scan:
        _stash_lvbu_mark_held(True)
    elif (scan_completed and miss == 0 and cells and cap
          and cap <= len(_bag_rows(cap)) * len(STASH_BAG_COLS)):
        _stash_lvbu_mark_held(False)
        print(f"[{tag}] 本次完整扫背包未见吕布信物 → 更新为未持有吕布信物（不再强制留空位）")
    # 同步萧何信物是否在背包：最后读到的格子未被挪走才算仍持有；完整读完且无读空却没见→修正为 False
    if (xiaohe_pos is not None and xiaohe_pos not in moved_from):
        _stash_xiaohe_mark_held(True)
    elif (scan_completed and miss == 0 and cells and cap
          and cap <= len(_bag_rows(cap)) * len(STASH_BAG_COLS)):
        _stash_xiaohe_mark_held(False)
    # 腾空位之后再把吕布信物归位到背包第一格（此时背包空格已补出来，换位中转更方便）
    if _stash_lvbu_held():
        _stash_place_lvbu_first(context, adb, serial, tag)
    # 原来写成 `{'，已补到 N 格' if moved >= need}`：need=0 时 0>=0 成立，
    # 明明一个没挪也会打出「背包空位已补到 0 格」，看着像腾好了，其实什么也没做。
    if moved:
        print(f"[{tag}] 挪进仓库 {moved} 个（要腾 {need} 个，目标留 {reserve} 格）")
    elif need:
        print(f"[{tag}] 一个都没挪动（本来要腾 {need} 个）")
    else:
        print(f"[{tag}] 不需要腾空位，没挪东西")
    return moved


@AgentServer.custom_action("stash_xinwu")
class StashXinwu(CustomAction):
    """地图页收纳：背包留 3 个空行囊，名单信物优先在背包，不够才挪仓库。

    触发来源：本层刚拿了要挪的信物（pending）、吕布信物保 3 空格（lvbu_due）、
    周期整理（periodic，当前 tidy_gap=0 已关闭）、模板库补扫（lib_scan）。麒麟扫荡条件到期的层，趁面板开着一起查，
    名字只长按读一遍，两边共用。
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        params = _param_dict(argv)
        periodic = _tidy_due_flag[0]
        _tidy_due_flag[0] = False
        lvbu_due = _stash_lvbu_due_flag[0]
        _stash_lvbu_due_flag[0] = False
        pending = _stash_pending()
        force = _stash_force_pending()
        lib_scan = _xinwu_lib_scan_due[0]
        _xinwu_lib_scan_due[0] = False
        if not lib_scan and not pending and not periodic and not lvbu_due and not force:
            return True
        if not _on_map_page(context):
            if lib_scan:
                _xinwu_lib_scan_floor[0] = None   # 还没真在地图页开成面板，回退层数记账，回到地图后重触发
            return True                    # 只在真正的地图页动手，战斗里点左下角会乱
        cat1_list = params.get("cat1_list", "")
        # tidy_gap = 0 表示不做周期整理，只在「真拿到/买到指定信物」或「常买件要挪」时才开面板
        tidy_gap = _int_or(params.get("tidy_gap"), 0)
        gap_txt = f"每 {tidy_gap} 层一次" if tidy_gap > 0 else "关闭周期整理（只在拿到指定信物时查）"
        # 持有吕布信物时目标空位固定为 STASH_HOLD_LVBU_RESERVE（3 格）；否则默认 STASH_BAG_RESERVE
        lvbu_keep3 = bool(lvbu_due or _stash_lvbu_held())
        reserve = STASH_HOLD_LVBU_RESERVE if lvbu_keep3 else STASH_BAG_RESERVE
        # 2026-12-25 用户口径：背包内移出信物时地图左下角 N/M 会模糊，改在吕布保 3 格实际挪出信物后重记速度
        xiaohe_held_before = _stash_xiaohe_held()
        adb, serial = _adb_target()
        if not adb:
            print("[Xinwu] 找不到 adb，这次跳过（信物仍留在背包）")
            _stash_clear()
            with _xinwu_stash_lock:
                _stash_force.clear()   # 连草鞋的强制挪仓也一并清掉，否则地图节点循环里会反复重试
            return True

        # 合并检查：这次开面板时麒麟条件也到期，就一起看。
        # 钱要先在开面板前读——抽屉一开就把地图右上角的钱挡住了。
        qilin_names = None
        if _qilin_periodic_due(params, context):
            money = _read_money(context)
            if money is None or money < QILIN_MONEY:
                print(f"[Qilin] 太平百钱={money}（要≥{QILIN_MONEY}），未到扫荡线"
                      f"（跟整理背包合并检查，{gap_txt}）")
            else:
                qilin_names = True         # 占位：面板打开后统一扫名字再评估

        if not _stash_open(context):
            _stash_fail[0] += 1
            print(f"[Xinwu] 背包面板打不开（第 {_stash_fail[0]} 次），下次再试")
            if _stash_fail[0] >= 3:
                print("[Xinwu] 连续 3 次打不开，本局先放弃收纳（信物仍在背包）")
                _stash_fail[0] = 0
                _stash_clear()
            return True
        _stash_fail[0] = 0
        # 仓库是可滚动列表：先把列表滚回顶部，否则上一轮滑到中段/底部时，
        # 这一轮的读名和找空位都是从半截开始的，会漏看前面的信物。
        for _ in range(2):
            _stash_scroll_box(adb, serial, to_top=True)
            time.sleep(_jitter(0.6))
        if periodic:
            print(f"[Xinwu] 周期整理背包（{gap_txt}）")
        else:
            print(f"[Xinwu] 打开背包面板（本层新信物 {len(pending)} 个）")
        lvbu_free_after = None
        moved_total = 0
        stash_err = None
        panel_closed_clean = True
        try:
            if qilin_names:
                # 只长按这一遍，名字给麒麟评估和 sweep 共用
                qilin_names = _stash_scan_bag_names(context, adb, serial)
                ok, missing = _qilin_eval_names(qilin_names.values())
                if ok:
                    _qilin_state["active"] = True
                    print("[Qilin] 条件全齐（钱够、账簿够、四人信物）→ 本局改用麒麟")
                else:
                    print(f"[Qilin] 还差：{missing}（{max(1, _int_or(params.get('qilin_gap'), QILIN_FLOOR_GAP))} 层后再查）")
            # 取回放在翻页之前：滚过一遍的列表里长按常常弹不出详情条
            # （2026-10-31 22:49 实测翻页后 14 格全读不出），而信物基本都在第一页。
            # 顺序改成：滚到顶 → 第一页取回 → 再往下翻找空位 → 挪东西。
            back = 0
            if periodic:
                back = _stash_retrieve(context, adb, serial, cat1_list)
            # 只有「真的可能要挪东西」时才去翻仓库找空位页——不需要挪却翻 5 页，
            # 每页 1 秒，白花 5 秒（用户 2026-11-01：一次就够，别反复开关）。
            _used, _cap, _free = _stash_bag_state(context)
            _need_move = (_free is not None and _free < reserve) or bool(force)
            if _free is None and (pending or periodic or lvbu_due):
                _need_move = True          # 格数读不到又确实有事要做，保守翻一下
            if _need_move:
                _stash_ensure_empty_page(context, adb, serial, reserve + 2)
            if pending:
                print(f"[Xinwu] 本层新信物：{'、'.join(pending)}")
                # 「背包没有就直接去看仓库最后一个」：靠 sweep 逐格读名来判断，
                # 不能用「到手时空位够不够」猜——背包满的时候信物照样可能在包里（14:21 实机翻车）。
                moved_total += _int_or(_stash_sweep(context, adb, serial, cat1_list, reserve=reserve, pre_names=qilin_names), 0)
                # 只有「名单内」（要留背包）的信物才需要找：名单外的进仓库是正常归宿。
                _pool = _parse_list(cat1_list, CAT1_DEFAULT)
                keep = [n for n in _stash_pending() if _in_names(n, _pool)]
                if keep and _stash_probe["found_keep"] < len(keep):
                    print(f"[Xinwu] 背包里没找到「{'、'.join(keep)}」的信物 → 去仓库末尾看")
                    _stash_retrieve(context, adb, serial, cat1_list, to_end=True)
                elif keep:
                    print(f"[Xinwu] 「{'、'.join(keep)}」的信物在背包里（不用翻仓库）")
            elif lvbu_due:
                print(f"[Xinwu] 持有吕布信物且背包空位不足 {reserve} 格 → 整理非名单信物腾到 {reserve} 格")
                moved_total += _int_or(_stash_sweep(context, adb, serial, cat1_list, reserve=reserve, pre_names=qilin_names), 0)
            elif periodic:
                # 周期整理 = 完整过一遍：腾空位 + 把仓库里的名单信物取回来
                moved_total += _int_or(_stash_sweep(context, adb, serial, cat1_list, reserve=reserve, pre_names=qilin_names), 0)
                if back:
                    moved_total += _int_or(_stash_sweep(context, adb, serial, cat1_list, reserve=reserve), 0)
            elif force:
                # 只是想把手上的常买件（草鞋）丢仓库
                # （合并 v3.2.3 时 StashXinwu 取了本线版，对方版这段强制挪仓被漏掉：草鞋买了从没挪过）
                print(f"[Xinwu] 常买件要移仓库：{'、'.join(sorted(force))}")
                moved_total += _int_or(_stash_sweep(context, adb, serial, cat1_list, reserve=reserve, pre_names=qilin_names), 0)
            # 持有吕布信物时记录关包前面板实测空位（在取回/腾空位之后、模板补扫之前读）：
            # 面板数字比地图小字可靠，≥3 可直接回填地图缓存防地图 OCR 误读导致立刻重开。
            if lvbu_due or _stash_lvbu_held():
                _u_after, _c_after, lvbu_free_after = _stash_bag_state(context)
            # 未入库图标补扫放在原有收纳动作之后：它自己的翻页/长按不会干扰原有取回和腾空位；
            # 扫完（或 30 秒到点收工）直接落进 finally 关面板回地图。
            if lib_scan:
                print(f"[XinwuLib] 开始本轮未入库信物补扫（预算 {XINWU_LIB_SCAN_BUDGET:.0f} 秒，到点直接关面板回地图）")
                _xinwu_scan_unknown_templates(context, adb, serial)
        except Exception as e:
            stash_err = f"{type(e).__name__}: {e}"
            print(f"[Xinwu] 收纳异常: {e}")
        finally:
            if not _stash_close(context):
                print("[Xinwu] 面板没关掉，点地图空白兜底")
                context.tasker.controller.post_click(*_jitter_pt(STASH_CLOSE_PT)).wait()
            if lib_scan and _stash_panel_open(context):
                _stash_close(context)
            panel_closed_clean = not _stash_panel_open(context)
            if lib_scan:
                _map_page_cache["t"] = 0.0      # 开关过抽屉面板，清地图页缓存让后续立即重判
        # 只要这轮真的把面板开了、活干完了，就得记层数——不能只记 periodic。
        # 2026-11-01 13:52 实机：整理干完活没记账，回到地图后
        # probe 一看「本层还没整理过」立刻又命中周期整理，同一层连开两次背包。
        f = _read_floor_cached(context)
        # 关包后刷新地图空位缓存：面板实测空位可信就回填；否则作废让下次探测重读地图实时数字。
        if lvbu_free_after is not None and lvbu_free_after >= STASH_HOLD_LVBU_RESERVE:
            _stash_map_free_cache.update({"ts": time.time(), "free": lvbu_free_after})
        elif lvbu_due or lvbu_free_after is not None:
            _stash_map_free_cache.update({"ts": 0.0, "free": None})
        if lvbu_due or lvbu_free_after is not None:
            # 只有「开包后实测空位仍不足 3 格」或「吕布仍未归位第 1 格」才暂停本层；
            # 后续拿到新信物（_mark_xinwu_stash）或下一层会解除暂停重新检查。
            if (lvbu_free_after is not None and lvbu_free_after >= STASH_HOLD_LVBU_RESERVE
                    and _stash_lvbu_at_first[0]):
                _stash_lvbu_topup_floor[0] = None
            else:
                _stash_lvbu_topup_floor[0] = f if f is not None else -1
        if f is not None:
            _tidy_state["last_floor"] = f
        # 买来的草鞋（常买件）若躺在「读不出名字」的格子里会一直挪不走 → probe 每轮都命中
        # → 地图页每 7 秒开一次背包空转。连着两轮没清掉就本局先放弃常买件，不再空转。
        left = _stash_force_pending()
        if left:
            _stash_stall[0] += 1
            if _stash_stall[0] >= 2:
                print(f"[Xinwu] 「{'、'.join(sorted(left))}」连着 {_stash_stall[0]} 轮没挪动"
                      f"（格子读不出名字），本局先放弃，不再空转")
                with _xinwu_stash_lock:
                    _stash_force.clear()
                _stash_stall[0] = 0
        else:
            _stash_stall[0] = 0
        _stash_clear()
        # 吕布保 3 格完成后的萧何速度重记：只在本轮确实从背包挪出信物（moved_total > 0）且持有萧何信物时触发。
        # 过程中若出现异常（收纳抛错/面板没关干净），自动截图留档给用户判断，不盲目阻塞流程。
        if lvbu_keep3 and xiaohe_held_before and not _stopping() and _speed_feature_enabled():
            if stash_err is not None:
                _xiaohe_anomaly_shot(context, "stash_exception", f"吕布保3格收纳异常（挪出{moved_total}个）：{stash_err}")
            if not panel_closed_clean:
                _xiaohe_anomaly_shot(context, "bag_panel_stuck", "吕布保3格结束后背包面板未关干净")
            if moved_total > 0 and panel_closed_clean and stash_err is None:
                old_speed = _recorded_hero_speed()
                _xiaohe_resample.update({
                    "pending": True, "tries": 0, "last_try": 0.0,
                    "reason": f"吕布保3格挪出{moved_total}个信物", "old_speed": old_speed,
                })
                print(f"[XiaoHe] 持有萧何信物，吕布保3格完成并挪出 {moved_total} 个信物进仓库"
                      f" → 挂起回地图重记武将速度（当前记录速度 {old_speed}）")
        return True


_map_page_cache = {"t": 0.0, "ok": False}


def _on_map_page_cached(context, ttl=20.0):
    """带缓存的地图页判断，给 probe 这种高频入口用。"""
    now = time.time()
    if now - _map_page_cache["t"] < ttl:
        return _map_page_cache["ok"]
    ok = _on_map_page(context)
    _map_page_cache["t"] = now
    _map_page_cache["ok"] = ok
    return ok


_HAND_CHANGE_CANCEL_PT = (736, 413)


@AgentServer.custom_recognition("probe_hand_change")
class ProbeHandChange(CustomRecognition):
    """换手牌弹窗：双按钮组/标题模板优先，严格问句 OCR 兜底（不误认初始手牌增减）。

    BUG-14：复用 19 模块已移植的 _detect_hand_change（模板 + 严格问句 OCR），
    并复用 MaaFW 本次候选扫描已截好的同一帧，免每轮重复截屏；
    不再用宽泛的「初始手牌/更换+手牌」关键词误认「初始手牌增减」增益选项。
    """

    # 实测：标题 (536,336,209,20)，两个按钮 y≈402~426（更换在 544,414 / 取消在 735,414）
    ROI = (450, 300, 390, 100)

    def analyze(self, context, argv):
        hit = _detect_hand_change(context, getattr(argv, "image", None))
        if hit:
            print(f"[Battle] 认到换手牌弹窗（{hit[1]}）→ 点取消")
            return hit[0]
        return None


@AgentServer.custom_action("cancel_hand_change")
class CancelHandChange(CustomAction):
    """点换牌弹窗「取消」后复查是否关闭，没关再点（最多 4 次）；异常不外抛。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            for attempt in range(1, 5):
                hit = _detect_hand_change(context)
                if not hit:
                    if attempt > 1:
                        print(f"[Battle] 换手牌弹窗已关闭（第 {attempt - 1} 次点击生效）")
                    return True
                if _stopping():
                    return True
                if attempt == 1:
                    # 2026-12-26 用户口径：随机抖动加在「认到换手牌 → 点取消」这一步，
                    # 基准 0.5s、上下波动约 ±0.25s（0.25~0.75s），模拟人看清弹窗后的反应。
                    time.sleep(random.uniform(0.25, 0.75))
                context.tasker.controller.post_click(
                    *_jitter_pt(_HAND_CHANGE_CANCEL_PT, 4)).wait()
                time.sleep(0.3)
            hit = _detect_hand_change(context)
            if hit:
                print(f"[Battle] ⚠ 连点 4 次换手牌取消仍未关闭（{hit[1]}），交回主流程继续接管")
            else:
                print("[Battle] 换手牌弹窗已关闭")
            return True
        except Exception as e:  # noqa: BLE001
            print(f"[Battle] 取消换手牌动作异常（已忽略并交回流程）：{e}")
            return True


def _cancel_hand_change_after_ten(context, tag="TenReward"):
    """十常侍蛊惑面板关掉后，若弹出「是否需要更换初始手牌？」→ 精准认到才点「取消」。

    BUG-14：旧版「未认到也按惯例盲点 (736,413)」在选完蛊惑直接回地图时会误点地图。
    现改为复用 _detect_hand_change（双按钮/标题模板 + 严格问句 OCR），最多轮询等 4 秒：
    认到才交给 CancelHandChange 点击并复查；认不到不盲点，直接交回 pipeline 兜住。
    """
    try:
        deadline = time.time() + 4.0
        while time.time() < deadline:
            if _stopping():
                return
            hit = _detect_hand_change(context)
            if hit:
                print(f"[{tag}] 蛊惑结束 → 认到换手牌弹窗（{hit[1]}），点取消")
                CancelHandChange().run(context, None)
                return
            time.sleep(min(0.35, max(0.05, deadline - time.time())))
        print(f"[{tag}] 蛊惑结束 4 秒内未认到换手牌弹窗 → 不盲点，交回 pipeline")
    except Exception as e:  # noqa: BLE001
        print(f"[{tag}] 蛊惑后换牌检查异常（已忽略，交回 pipeline）：{e}")


def _battle_menu_state(context, image):
    """优先排除取消托管，两种按钮共用图标，不能只比图标。"""
    img = _canvas(image)
    if img is None:
        return None
    if _match(img, "battle_auto_active.png", (1180, 155, 100, 62), .76):
        return "active"
    if _match(img, "托管.png", (1195, 128, 80, 84), .86):
        return "ready"
    # 未展开时不跑小字 OCR。展开后即使缺图也能按完整文字判断。
    if not _match(img, "battle_menu_settings.png", (1110, 45, 90, 85), .76):
        return None
    text = "".join(t for t, _ in _ocr_up_on(context, img, (1180, 174, 100, 30), 150))
    if "取消" in text:
        return "active"
    return "ready" if text == "托管" else None


@AgentServer.custom_recognition("battle_panel_needed")
class BattlePanelNeeded(CustomRecognition):
    """「打开作战面板」的前置判定：确认还在战斗里，再去点右上角菜单。

    2026-12-24 实机：刚打赢/结算画面出来时，左上仍 OCR 得到「第」，
    命中「打开作战面板」→ 点 (1224,80) 打开菜单，但这时根本没有托管
    按钮可点，空转约 20 秒后报「流程未走通」，14:52/14:53 连续触发值守
    重启死循环。这里先看底部是否已经出现结算按钮字样（下一步/点击空白/
    确定/领取奖励），有就直接让位给「下一步」「点击空白下一步」等节点。
    """

    PANEL_ROI = (55, 45, 110, 40)
    BOTTOM_ROI = (430, 575, 420, 115)

    def analyze(self, context, argv):
        raw = getattr(argv, "image", None)
        hit = None
        for t, b in _ocr_up_on(context, raw, self.PANEL_ROI, zoom_h=300):
            if "第" in (t or ""):
                hit = b
                break
        if hit is None:
            return None
        bottom = "".join(t for t, _ in _ocr_on(context, raw, self.BOTTOM_ROI))
        for w in ("下一步", "点击空白", "确定", "领取奖励", "已通关", "战绩"):
            if w in bottom:
                print(f"[Battle] 底部出现「{w}」→ 已是结算画面，不打开作战面板")
                return None
        # 2026-12-25：已是托管状态就别再开面板。否则菜单会盖住「离开中…」提示条，
        # 之后既认不出已托管、又反复点菜单，卡到 20s 超时重启。
        img = getattr(argv, "image", None)
        if _match(_canvas(img), "battle_auto_active.png", (1180, 155, 100, 62), .76):
            return None
        if EnsureTuoguan.active_on(context, img):
            print("[Battle] 已是托管状态 → 不打开作战面板（避免菜单遮住离开中提示）")
            return None
        # 菜单已展开且托管按钮就绪时，不再点 (1224,80) 把面板收起，直接让位给「托管」补点
        if _battle_menu_state(context, img) == "ready":
            return None
        # 2026-12-28（托管面板不收回加固补全）：(1224,80) 是开/关 toggle，面板已展开但
        # 托管按钮暂未就绪（技能弹窗顶住 / 渲染慢）时若再点一次，会把刚展开的面板收起，
        # 下一轮再点开，形成「接替操作↔打开作战面板」数分钟空转（17:05~17:15 实测
        # battle_panel_needed 103/103 命中、battle_auto_ready 仅 2/216 就绪）。
        # 此时保持面板展开、不再点 (1224,80)，让位给战斗流程等弹窗消失后补点托管。
        if _match(_canvas(img), "battle_menu_settings.png", (1110, 45, 90, 85), .76):
            print("[Battle] 作战面板已展开但未就绪 → 不点 (1224,80) 收起菜单，保持展开让位托管")
            return None
        return tuple(int(v) for v in hit)


@AgentServer.custom_recognition("battle_auto_ready")
class BattleAutoReady(CustomRecognition):
    def analyze(self, context, argv):
        # 结算页上点出来的菜单也可能糊弄出「托管」按钮，先排掉已经打完的画面
        img = getattr(argv, "image", None)
        if _battle_over_hint(context, img):
            return None
        if _battle_menu_state(context, img) == "ready":
            return (1209, 151, 47, 48)


def _battle_over_hint_detail(context, image=None):
    """返回 (结算提示文本, box)。box 用于当场点击，不只是用于判断。"""
    items = (_ocr_on(context, image, (430, 575, 420, 115)) if image is not None
             else _all_ocr(context, (430, 575, 420, 115)))
    for t, b in items:
        s = (t or "").replace(" ", "")
        if any(w in s for w in ("下一步", "点击空白", "领取奖励", "已通关")):
            return s, tuple(b)
    return "", None


def _battle_over_hint(context, image=None):
    """底部是否出现结算提示词（下一步/点击空白/领取奖励/已通关）。

    可选传入已有的一帧复用，避免每次判定都重新截屏。
    """
    return _battle_over_hint_detail(context, image)[0]


def _click_battle_over_prompt(context, image, over):
    """已确认本场结束后，直接点 OCR 到的结算提示按钮，避免停留在托管节点。

    这是原 pipeline「下一步 / 点击空白下一步」会做的同一件事，只是把交接
    提前到 EnsureTuoguan 内：识别到就立即点，不再依赖下一轮节点重新命中。
    """
    text, box = _battle_over_hint_detail(context, image)
    if not text or box is None:
        print(f"[Battle] 已看到「{over}」但这一帧定位不到按钮框，交回 pipeline 结算")
        return False
    cx, cy = int(box[0] + box[2] // 2), int(box[1] + box[3] // 2)
    context.tasker.controller.post_click(*_jitter_pt((cx, cy))).wait()
    print(f"[Battle] 战斗已结束（{over}）→ 当场点击「{text}」({cx},{cy})，直接交接给结算")
    time.sleep(_jitter(0.5))
    return True


# 2026-12-26 03:44 复盘：战斗在托管生效前已打完、点掉「点击空白处关闭」后，
# 游戏会再弹「不在房间内」提示框；旧结算提示词不含它，助手停在「开启托管」直到流程未走通。
_NOT_IN_ROOM_ROI = (380, 290, 520, 200)
_NOT_IN_ROOM_OK_ROI = (500, 400, 280, 110)


def _not_in_room_detail(context, image=None):
    """识别「不在房间内」提示框，返回 (提示文字, 提示框)。"""
    items = (_ocr_on(context, image, _NOT_IN_ROOM_ROI) if image is not None
             else _all_ocr(context, _NOT_IN_ROOM_ROI))
    for t, b in items:
        s = (t or "").replace(" ", "")
        if "不在房间" in s:
            return s, tuple(b)
    return "", None


def _dismiss_not_in_room(context, image=None):
    """当场点掉「不在房间内」提示框的「确定」，避免卡在托管/结算之间。"""
    text, _ = _not_in_room_detail(context, image)
    if not text:
        return False
    ok = None
    items = (_ocr_on(context, image, _NOT_IN_ROOM_OK_ROI) if image is not None
             else _all_ocr(context, _NOT_IN_ROOM_OK_ROI))
    for t, b in items:
        if "确定" in (t or "").replace(" ", ""):
            ok = tuple(b)
            break
    pt = (int(ok[0] + ok[2] // 2), int(ok[1] + ok[3] // 2)) if ok else (640, 457)
    context.tasker.controller.post_click(*_jitter_pt(pt)).wait()
    print(f"[Battle] 不在房间内提示（{text}）→ 点「确定」{pt}")
    time.sleep(_jitter(0.6))
    return True


@AgentServer.custom_action("ensure_tuoguan")
class EnsureTuoguan(CustomAction):
    """由托管图标模板触发。按钮中心与右侧武将重叠，点上沿并确认状态。

    2026-12-23 用户反馈：托管偶尔点不了、会误点开武将详情页导致卡住。
    改为在按钮上沿安全区轮换多个落点，误开详情时立即关闭再换位置重试。
    """

    # 1280×720 画布。托管按钮识别框 (1209,151,47,48)，向下偏移会进入右侧武将详情，
    # 候选落点全部压在上沿 y<=166，避开详情热区。
    BTN = (1233, 164)
    BTN_CANDIDATES = ((1233, 164), (1221, 157), (1245, 157), (1215, 162), (1250, 162))
    # 2026-12-25 07:30 复盘：「离开中…点击取消离开状态」提示条横跨 x≈505~875、y≈568~605，
    # 旧 ROI (442,534,405,102) 右缘只到 847 切掉尾巴，133 宽的 pipeline ROI 更是只切到左半截，
    # 战斗中特效/慢帧一叠加就 OCR 读空 → 误判「没托管」→ 去开作战面板，菜单一盖更读不到，
    # 空转到 20s 超时重启（03:50 / 05:16 / 07:30 三次都是它）。放宽到整条并放大再认。
    ROI = (430, 525, 480, 115)

    @classmethod
    def active(cls, context):
        """截图一次后复用同一帧做多项判定，避免每次判定连抓 3~4 次屏。"""
        try:
            context.tasker.controller.post_screencap().wait()
            raw = context.tasker.controller.cached_image
        except Exception:  # noqa: BLE001
            return False
        return cls.active_on(context, raw)

    _ACTIVE_CACHE = {}   # digest -> bool，同一帧在「已托管/打开作战面板/执行前」间复用结果

    @classmethod
    def active_on(cls, context, image):
        if image is None:
            return False
        img = _canvas(image)
        if img is None:
            return False
        digest = _ocr_digest(img)
        if digest is not None:
            cached = cls._ACTIVE_CACHE.get(digest)
            if cached is not None:
                return cached

        def _done(val):
            if digest is not None:
                cls._ACTIVE_CACHE[digest] = val
                if len(cls._ACTIVE_CACHE) > 64:
                    cls._ACTIVE_CACHE.pop(next(iter(cls._ACTIVE_CACHE)))
            return val

        if _battle_menu_state(context, img) == "active":
            return _done(True)
        # 便宜的原尺寸 OCR（宽 ROI 已覆盖整条提示），同一帧内只跑一遍
        plain_rows = _ocr_on(context, img, cls.ROI)
        for t, _ in plain_rows:
            if "离开中" in t or "取消离开" in t:
                return _done(True)
        for t, _ in _ocr_on(context, img, (1180, 145, 100, 68)):
            if "取消托管" in t:
                return _done(True)
        # 2026-12-27 提速（移植自 v3.2.16）：原尺寸整条底部 OCR 完全没读到任何字（非托管常态）时，
        # 不再盲目做 400px 放大 OCR（实测每次多花 ~250ms 且只会读出一堆特效噪音）；
        # 只有原尺寸读到了残字才放大兜底。
        if any(("离开" in t or "取消" in t) for t, _ in plain_rows):
            for t, _ in _ocr_up_on(context, img, cls.ROI, zoom_h=400):
                s = (t or "").replace(" ", "")
                if "离开中" in s or "取消离开" in s:
                    return _done(True)
        return _done(False)

    # 提示条实测横跨 x≈505~875、y≈568~605：窄 ROI 比原 480×115 面积小约 3.5 倍，特效多时 OCR 不再拖到 0.6s
    FAST_TIP_ROI = (495, 560, 395, 52)

    @classmethod
    def active_icon_on(cls, context, image):
        """只匹配已托管图标模板（几毫秒、严格零 OCR），供高频轮询使用。

        不再调 _battle_menu_state（它查不到图标且菜单展开时会回退做 100×30 放大 OCR，实测单次 120ms）。
        """
        if image is None:
            return False
        img = _canvas(image)
        if img is None:
            return False
        return bool(_match(img, "battle_auto_active.png", (1180, 155, 100, 62), .76))

    @classmethod
    def active_fast_on(cls, context, image):
        """已托管图标模板 + 窄条底部提示 OCR，不污染 _ACTIVE_CACHE。"""
        if cls.active_icon_on(context, image):
            return True
        if image is None:
            return False
        img = _canvas(image)
        if img is None:
            return False
        plain_rows = _ocr_on(context, img, cls.FAST_TIP_ROI)
        for t, _ in plain_rows:
            if "离开中" in t or "取消离开" in t:
                return True
        if any(("离开" in t or "取消" in t) for t, _ in plain_rows):
            for t, _ in _ocr_up_on(context, img, cls.FAST_TIP_ROI, zoom_h=200):
                s = (t or "").replace(" ", "")
                if "离开中" in s or "取消离开" in s:
                    return True
        return False

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        frame = _grab(context)
        if _dismiss_not_in_room(context, frame):
            frame = _grab(context)
        if self.active_fast_on(context, frame):
            print("[Battle] 已在托管中，不重复点击")
            return True
        over = _battle_over_hint(context, frame)
        if over:
            print(f"[Battle] 底部出现「{over}」→ 战斗已结束，不再找托管")
            _click_battle_over_prompt(context, frame, over)
            _dismiss_not_in_room(context)
            return False   # 直接交回 pipeline on_error 结算链，不再继续走「托管」
        if _stopping():
            return False
        # 菜单被技能弹窗顶掉或吞点收起时，不静默退出让 pipeline 空转 ~20s：
        # 当场复点右上角花形菜单把作战面板重新展开（保持菜单不收回），再继续补点托管。
        if _battle_menu_state(context, frame) != "ready":
            if _battle_over_hint(context, frame):
                return False
            print("[Battle] 作战面板未展开 → 复点右上角菜单重新展开")
            context.tasker.controller.post_click(1224, 80).wait()
            time.sleep(0.45)
            frame = _grab(context)
            if _battle_menu_state(context, frame) != "ready":
                print("[Battle] 复点菜单后仍未就绪，交回战斗流程")
                return False
        total = len(self.BTN_CANDIDATES)
        # 2026-12-27 二轮提速（移植自 v3.2.16，09:18 复盘：落点 1 吞点后确认循环跑了 6.6s + 全屏 OCR 0.8s，落点 2 只用 0.3s）：
        # 前 1.2s 只做 6 次纯图标模板轮询（单次几毫秒、零 OCR），图标一亮立即返回；
        # 1.45s 再做 1 次「模板 + 窄条提示 OCR」补漏；仍不亮立刻换下一个落点，单落点确认总成本压到 ~1.8s。
        schedule = (
            (0.20, "tpl"), (0.40, "tpl"), (0.60, "tpl"),
            (0.80, "tpl"), (1.00, "tpl"), (1.20, "tpl"), (1.45, "ocr"),
        )
        for idx, pt in enumerate(self.BTN_CANDIDATES, 1):
            if _stopping():
                return False
            if idx > 1:
                # 防「上一落点其实已生效只是图标刷新慢」：换点重试前先确认一次，避免把托管点关掉
                f_pre = _grab(context)
                if self.active_icon_on(context, f_pre):
                    print(f"[Battle] 换落点前确认已处于托管状态（无需再点 {pt}）")
                    return True
            context.tasker.controller.post_click(*pt).wait()
            t_click = time.time()
            frame = None
            for target_s, mode in schedule:
                remain = target_s - (time.time() - t_click)
                if remain > 0:
                    time.sleep(remain)
                if _stopping():
                    return False
                frame = _grab(context)
                ok = (self.active_icon_on(context, frame) if mode == "tpl"
                      else self.active_fast_on(context, frame))
                if ok:
                    print(f"[Battle] 托管上沿点击成功（落点 {idx}/{total} {pt}），已确认托管状态")
                    return True
            # 一个落点未确认后只做一次收尾检查（结算提示、不在房间、武将详情窄区域 OCR），不再每轮重复扫
            over = _battle_over_hint(context, frame)
            if over:
                # 这一场在点托管期间已经打完：别再换落点乱点，直接让结算流程接手
                print(f"[Battle] 底部出现「{over}」→ 本场已结束，放弃继续找托管")
                _click_battle_over_prompt(context, frame, over)
                _dismiss_not_in_room(context)
                return False   # 交回 pipeline on_error 结算链，跳过后续托管落点
            if _dismiss_not_in_room(context, frame):
                frame = _grab(context)
            items = _ocr_on(context, frame, (540, 95, 620, 80)) or []
            if _hero_detail_open(items):
                print(f"[Battle] 托管落点 {idx}/{total} {pt} 点开武将详情 → 关闭并换位置")
                _close_hero_detail(context)   # 传 None 让它自己全屏 OCR（属性记录要用全屏文字）
            else:
                print(f"[Battle] 托管落点 {idx}/{total} {pt} 未确认托管状态，换位置重试")
            if _battle_menu_state(context, _grab(context)) != "ready":
                break
        # 最后再给一次慢帧确认机会，避免「其实已经托管了」却报失败走 on_error
        time.sleep(1.0)
        frame = _grab(context)
        if self.active_on(context, frame):
            print("[Battle] 托管状态延迟确认成功（已开启托管）")
            return True
        over = _battle_over_hint(context, frame)
        if over:
            print(f"[Battle] 底部出现「{over}」→ 战斗已结束，不再找托管")
            _click_battle_over_prompt(context, frame, over)
            _dismiss_not_in_room(context)
            return False   # 直接交回 pipeline on_error 结算链，不再继续走「托管」
        print("[Battle] 多个落点均未确认托管状态，交回战斗流程重新识别")
        return False


@AgentServer.custom_recognition("battle_auto_active_probe")
class BattleAutoActiveProbe(CustomRecognition):
    """pipeline「已托管」节点改用它判定：提示条 + 右上取消托管图标任一命中即算在托管。

    原节点是 OCR「离开中」ROI (472,533,133,111)，只切到提示条左半截，瞄不到整句；
    战斗中技能特效/动画帧一挡就读空，节点不命中 → 兜底去点「打开作战面板」，
    菜单弹出来反而把提示条盖住，之后永远认不出已托管，一路空转到 20s 超时重启。
    """

    def analyze(self, context, argv):
        if EnsureTuoguan.active_on(context, getattr(argv, "image", None)):
            return (1209, 151, 47, 48)
        return None


@AgentServer.custom_recognition("probe_settle")
class ProbeSettle(CustomRecognition):
    """结算页兜底识别（2026-11-12 v2.7.83 改用**文字**判定）。

    新版结算页：左上「失败/完胜」印章 / 右侧「本局战绩·本局奖励」/ 底部居中「确定」。
    前两版都用颜色兜底，两次都翻车：
      · v2.7.79：实测「本局战绩」bbox=(813,96,115,24)，识别 ROI 只到 y=115 切掉字底；
      · v2.7.82：改成「底部暖金按钮」颜色判据，结果千里地图页底部整片金黄沙地
        占比 0.85（比结算页 0.45 还高）→ 每轮误判成结算页去点空白，流程原地空转，
        还把 MapEventNode 一起带偏（以为"是结算页"，地图人像事件全不处理）。
    现在只认文字：右侧战绩栏或左上印章字样。战斗界面用托管/手牌字样排掉。
    """

    def analyze(self, context: Context, argv):
        words = _all_ocr(context, (0, 0, 1280, 720))
        txt = "".join(t for t, _b in words)
        if not txt:
            return None
        if not any(w in txt for w in ("本局战绩", "本局奖励", "完胜")):
            return None
        if any(w in txt for w in ("离开中", "回合", "手牌", "弃牌", "出牌", "托管")):
            return None
        print("[Battle] 文字识别到结算页（本局战绩）→ 点确定")
        return [1, 1, 1, 1]



@AgentServer.custom_recognition("probe_stash_pending")
class ProbeStashPending(CustomRecognition):
    """三种情况才命中：有待挪信物 / 开局没查过仓库 / 到了周期整理的层。其余零开销跳过。"""

    def analyze(self, context: Context, argv):
        param = _param_dict(argv)
        _stash_lvbu_due_flag[0] = False
        # 信物图标补库：每前进 XINWU_LIB_SCAN_GAP 层触发一轮。放在 pending 早退之前，
        # 否则只要某段路 pending 不断，补扫层数检查会被一直跳过。
        # 只在地图页触发；触发即记层数（同一层重复探测不会反复触发）；层数回跳（新局/换链）视为新一轮。
        if XINWU_LIB_SCAN_GAP > 0 and not _xinwu_lib_scan_due[0] and _on_map_page_cached(context):
            cur_f = _read_floor_cached(context)
            if cur_f is not None:
                last_f = _xinwu_lib_scan_floor[0]
                if last_f is None or cur_f < last_f or cur_f - last_f >= XINWU_LIB_SCAN_GAP:
                    _xinwu_lib_scan_floor[0] = cur_f
                    _xinwu_lib_scan_due[0] = True
                    print(f"[XinwuLib] 层数 {last_f} → {cur_f}，到点触发未入库信物补扫"
                          f"（间隔 {XINWU_LIB_SCAN_GAP} 层，本轮最长 {XINWU_LIB_SCAN_BUDGET:.0f} 秒）")
        lib_hit = [1, 1, 1, 1] if _xinwu_lib_scan_due[0] else None
        if _stash_pending():
            _tidy_due_flag[0] = False
            return [1, 1, 1, 1]
        # 常买件（草鞋）买了还没挪仓库 → 也触发一次收纳（合并 v3.2.3 时这段被漏掉）
        if _stash_force_pending():
            _tidy_due_flag[0] = False
            return [1, 1, 1, 1]
        # 2026-12-25 用户口径：持有吕布信物时检查背包剩余空格，空位不足 3 格就把背包信物挪去仓库保持 3 格。
        # 不再一刀切「每层只补一次」：拿到新信物会作废缓存并解除暂停，回地图空位 <3 就再补；
        # 只有开包后实测仍凑不够 3 格（全是保护信物腾不动/仓库满等）才按层暂停，防空转反复开关背包。
        if _stash_lvbu_held() and _on_map_page_cached(context):
            cur_floor = _read_floor_cached(context)
            done_floor = _stash_lvbu_topup_floor[0]
            already_tried = done_floor is not None and (cur_floor is None or cur_floor == done_floor)
            if not already_tried:
                free_map = _map_bag_free_slots(context)
                need_topup = (free_map is not None and free_map < STASH_HOLD_LVBU_RESERVE)
                need_first = not _stash_lvbu_at_first[0]
                if need_topup or need_first:
                    _tidy_due_flag[0] = False
                    _stash_lvbu_due_flag[0] = True
                    reason = f"背包空位 {free_map} < {STASH_HOLD_LVBU_RESERVE}" if need_topup else "吕布信物待确认在第一格"
                    print(f"[Xinwu] 持有吕布信物，{reason} → 开背包整理/归位（当前层 {cur_floor}）")
                    return [1, 1, 1, 1]
        # 周期整理：每 tidy_gap 层一次（0 = 关掉周期整理，只留事件驱动）；
        # 只在地图页触发，战斗/事件页里层数虽能读到但不整理
        gap = _int_or(param.get("tidy_gap"), 0)
        if gap <= 0 or not _on_map_page_cached(context):
            _tidy_due_flag[0] = False
            return lib_hit
        floor = _read_floor_cached(context)
        if floor is None:
            _tidy_due_flag[0] = False
            return lib_hit
        last = _tidy_state["last_floor"]
        # 层数回跳（floor < last）说明换了战斗链/读了战斗轮数，视为新一轮照常触发
        if last is not None and 0 <= floor - last < gap:
            _tidy_due_flag[0] = False
            return lib_hit
        _tidy_due_flag[0] = True
        return [1, 1, 1, 1]


def _split_names(raw):
    # `{cat1_list}` / `{block_xinwu}` 这种没被 option 替换掉的字面量要丢掉，
    # 否则会变成一个人造武将名（曾经让「张角」「马超」的信物被误挪仓库）。
    return [x.strip() for x in re.split(r"[,，;；\n|/、\s]+", str(raw or ""))
            if x.strip() and "{" not in x and "}" not in x]


def _parse_blacklist(params):
    """返回 {奖励类型: [武将名]}，例如 {"驰援": ["典韦"], "资助": ["孙权"]}。"""
    return {
        "信物": _split_names(params.get("block_xinwu", "")),
        "驰援": _split_names(params.get("block_chiyuan", "")),
        "资助": _split_names(params.get("block_zizhu", "")),
    }


def _gift_blocked(name, reward, blocked):
    n = _norm_hero(name)
    for hero in blocked.get(reward, ()):
        h = _norm_hero(hero)
        if h and (h in n or n in h):
            return True
    return False


def _tidy_on(params):
    """「自动整理背包」开关是否打开。pipeline 里 tidy 参数缺省 = 开。"""
    v = str(params.get("tidy", "true")).strip().lower()
    return v not in ("false", "0", "no", "off")


def _allowed_rewards(name, rewards, blocked, tidy_on=True):
    keep = []
    for r in rewards:
        if _gift_blocked(name, r, blocked):
            if r == "资助" and _hero_alias(name) in GIFT_ZIZHU_FIRST:
                # 2026-11-06 19:20 用户口径：**李斯的资助第一个拿**——本局还没拿过任何资助时拿，
                # 拿过之后就不拿了。这里不能按黑名单跳过：他那页只剩资助时点不了 → 返回键又关不掉
                # → 死循环。早晚由 `_reward_prio` 统一算（李斯的资助 = 5 = 全盘最先）。
                if _zizhu_taken():
                    print(f"◇ {_clean_hero(name)} · 资助（已拿过别的资助，本不该拿；页内没人只能拿）")
                else:
                    print(f"◇ {_clean_hero(name)} · 资助（本局第一个资助，优先拿）")
                keep.append(r)
            elif r == "信物" and tidy_on:
                # 2026-10-31 用户口径：整理背包开着时，黑名单信物照样拿，
                # 回到地图页后按背包空位挪仓库。不选会让这一页没东西可点、
                # 界面卡住，收益也白丢。
                print(f"◇ {_clean_hero(name)} · 信物在黑名单 → 照样拿，之后挪仓库")
                keep.append(r)
            else:
                print(f"◇ 跳过：{_clean_hero(name)} · {r}（黑名单）")
        else:
            keep.append(r)
    # 他身上已经拿过的类目：从候选里剔掉（页里还挂着就留着兜底，不然点不动页面）。
    # 这是「鲁肃那页连点 6 次信物」的根治点：点过的那类不再排进候选。
    got = _taken_of(name)
    fresh = [r for r in keep if r not in got]
    if fresh and len(fresh) != len(keep):
        print(f"◇ {_clean_hero(name)} · 已拿过 {'/'.join(sorted(set(keep) - set(fresh)))} → 本页跳过")
        keep = fresh
    return keep


def _clean_hero(name):
    """OCR 出来的「张宝赠礼」收敛成「张宝」，并统一异体字/别名（如 钟离昧→钟离眜）"""
    return _norm_hero((name or "").replace("赠礼", "").replace("的", "").strip())


def _reward_label(text) -> str:
    """把 OCR 出来的一整行（可能带数字/杂字）收敛成「信物」「驰援」这类词"""
    text = (text or "").strip()
    for word in GIFT_REWARD_WORDS:
        if word in text:
            return word
    return text[:6]


def _gift_title_name(context):
    """从「文若赠礼」这种标题里取武将名（这类赠礼没有武将栏，武将已经定死）。"""
    for text, _box in _all_ocr(context, (300, 50, 700, 120)):
        clean = (text or "").replace(" ", "")
        if "赠礼" in clean and len(clean) >= 3:
            name = clean.replace("赠礼", "").strip("·-—|【】[]()（） ")
            if name and re.fullmatch(r"[\u4e00-\u9fa5]{2,6}", name):
                return name
    return ""


def _fallback_rewards(name, cat1_list, cat2_list, blocked, tidy_on=True):
    """没有武将栏时按什么顺序拿奖励 —— 全部交给 `_reward_order`（唯一的八级链）。

    以前这里还按「在 cat1 还是 cat2 名单」再分一套顺序，跟全局打架；现在不分了：
    名单判断已经在 `_reward_prio` 里做成 10 / 20 两档。
    """
    clean = _clean_hero(name)
    if not name:
        return _reward_order("")       # 名字都没认出来就别套黑名单（空串会命中所有规则）
    order = _reward_order(name, cat1_list, cat2_list, blocked, tidy_on)
    if _chiyuan_tier(clean) in CHIYUAN_BAD_TIERS:
        print(f"[GiftAgent] 「{clean}」{_chiyuan_note(clean) or '驰援档位差'} → 驰援压到资助后面")
    final = _allowed_rewards(name, order, blocked, tidy_on) or order
    print(f"[GiftAgent] 「{clean}」可拿顺序：{' > '.join(final)}")
    return final


def _current_general_name(context):
    """尽力读出赠礼界面当前武将名（读不到返回空串，调用方自行降级）。

    注意别用 run_recognition 带 expected=[]：MaaFW 那边 expected 为空时 hit 直接是 False，
    就算满屏是字也拿不到结果（之前 fallback 一直显示「随机武将」就是这个原因）。
    """
    items = _all_ocr(context, (179, 509, 929, 49))
    if not items:
        print("[GiftAgent] 赠礼界面底部没读到任何文字，武将名只能空着")
        return ""
    seen = []
    for t, _box in items:
        t = (t or "").strip().replace(" ", "")
        if not t:
            continue
        seen.append(t)
        # 只要纯中文 2~6 个字：这块区域还会扫到等级、按钮上的英文缩写（读出过「KAA」）
        if not re.fullmatch(r"[\u4e00-\u9fa5]{2,6}", t):
            continue
        if any(w in t for w in GIFT_REWARD_WORDS):
            continue
        return t
    # 读不到名字时把原文打出来，下次能直接看出是 ROI 歪了还是被过滤条件拦了
    print(f"[GiftAgent] 武将名没认出来，底部读到的文字: {seen[:10]}")
    return ""


def _try_rewards(context, name, rewards, blocked, tries, tidy_on=True):
    """按顺序试这些奖励，黑名单里的直接剔除；全被剔就不点。
    返回实际点中的奖励名（信物/驰援/资助…），没点中返回空串。"""
    allowed = _allowed_rewards(name, rewards, blocked, tidy_on)
    if not allowed:
        return ""
    return _click_until_gone(context, GIFT_REWARD_ROI, allowed, 0.5, tries, hero_name=name) or ""


# 选择赠礼
def _single_gift_pick(context):
    """单人物赠礼：「请选择一项赠礼？」——一般只有 信物 / 武将牌 / 并肩作战 三行。

    2026-11-05 21:08 实测（国太赠礼）：旧代码只认多人版「请选择接受谁的赠礼」，
    这块认不到就直接当「赠礼完成」返回 True，pipeline 立刻又命中同一个界面 →
    死循环（日志里连着几十条「赠礼完成」）。优先级沿用总顺序：信物 > 武将牌 > 并肩作战。

    2026-11-06 18:32 实测（孙权「仲谋赠礼」）：这一页**整页只有一个「资助」行**
    （失去全部太平百钱 → 换等量铜钱），而且**返回键关不掉**。旧代码只认前三个词，
    认不到就按 4 然后 return，页面原地不动 → 每 2.5 秒一条「单人物赠礼没有可选行」死循环。
    现在的口径（用户原话「这一层没办法只能点了，还不点就一直卡住」）：
    认得到就按优先级点；一个词都认不到也要点掉最长的那行，宁拿烂奖励也不能停在这页。
    """
    def _pick_and_close(want):
        # OPT-5：短等 + 窄区域轮询（x320..960、y170..675，同时罩住「恭喜获得」标题和底部
        # 「点击空白处关闭」），单次小区域 OCR 比全屏快一半以上；两轮（约 0.9s）都没见到弹窗就提前收工。
        t0 = time.time()
        deadline = t0 + 1.2
        time.sleep(_jitter(0.35))
        checks = 0
        while True:
            rest = _all_ocr(context, (320, 170, 640, 505))
            checks += 1
            close = next(((t, b) for t, b in rest if "点击空白" in t or "恭喜获得" in t), None)
            if close:
                _click_box(context, close[1])
                time.sleep(_jitter(0.45))
                break
            if checks >= 2 and time.time() - t0 >= 0.85:
                break
            if time.time() >= deadline:
                break
            time.sleep(_jitter(0.12))
        # 记账：单人物页也要记（标题是「仲谋赠礼」这种字，换成孙权的本名再记）。
        # 不记的话「孙权驰援拿完 → 优先级调低」这条永远判不出来。
        if hero and want != "兜底":
            _gift_mark(hero, want)
            print(f"[GiftAgent] 单人物赠礼记账：{hero} · {want}")
        return want

    # 标题里的字→本名，必须在点之前读（点完页面就没了）
    hero = _hero_alias(_gift_title_name(context) or "")
    # 页内顺序也走同一条八级链（`_reward_order`）：
    #   自定义信物 10 > 自定义驰援 20 > 驰援 30 > 资助 40 > 信物 50 > 武将牌 60 > 并肩作战 70
    #   李斯的资助 = 5（本局还没拿过资助时全盘最先）、孙权孙策驰援拿过后垫底，
    #   这些都是 `_reward_prio` 里的分，不再在这里写第二套顺序。
    words = tuple(_reward_order(hero)) if hero else SINGLE_GIFT_WORDS
    if hero:
        print(f"[GiftAgent] 单人物赠礼（{hero}）顺序：{' > '.join(words)}")
    # 2026-11-10 07:40 实机（子敬 = 鲁肃）：同一页反复点「信物」6 遍——点过的那类虽然记账了，
    # 但页内顺序没跟着变，下次还挑同一样，页面不推进就是死循环。
    # 口径：**这个武将身上已经拿过的类目直接跳过**；四类都拿过页面还挂着（偶尔会这样），
    # 就退回完整顺序至少点掉一样，绝不能停在这一页（返回键关不掉）。
    _got_here = _taken_of(hero) if hero else set()
    if _got_here:
        _left = tuple(w for w in words if w not in _got_here)
        if _left:
            if len(_left) != len(words):
                print(f"[GiftAgent] 单人物赠礼（{hero}）已拿过 "
                      f"{'/'.join(sorted(_got_here))} → 跳过这些类目")
            words = _left
        else:
            print(f"[GiftAgent] 单人物赠礼（{hero}）四类都拿过、页面还挂着 → 按原顺序再点一次脱身")
    items = _ocr_up(context, (330, 140, 620, 420), 1080)
    for want in words:
        hit = next(((t, b) for t, b in items if want in (t or "")), None)
        if hit:
            _click_box(context, hit[1])
            print(f"[GiftAgent] 单人物赠礼 → 选「{want}」")
            return _pick_and_close(want)

    # 兜底：五个关键词一个都没认到（页面文案变了 / 只剩一行说明），点最长的那行正文。
    # 排掉标题「请选择一项赠礼」和「XX赠礼」，剩下的最长行就是奖励行的说明文字。
    body = [b for t, b in items
            if t and "请选择" not in t and "赠礼" not in t and len(t.strip()) >= 4]
    if body:
        box = max(body, key=lambda b: b[2] * b[3])
        _click_box(context, box)
        print("[GiftAgent] 单人物赠礼 → 五个关键词都没认到，兜底点最长那行（返回键关不掉，必须点）")
        return _pick_and_close("兜底")
    return ""


def _gift_clear_update_popup(context):
    """赠礼界面被「检测到有新资源可下载是否更新？」盖住（2026-12-29 实机）。

    底部「请选择接受谁的赠礼」没被盖住时旧逻辑以为在正常赠礼页，反复点卡片底下
    却全是遮罩 → 「没抢到」死循环。这里整屏 OCR 查更新弹窗：勾「本次登录不再提示」
    （点那行字左边的小方框）+ 点「取消」（本次不更新，不影响游戏），返回是否处理过。
    """
    try:
        items = _all_ocr(context) or []
    except Exception:
        return False
    if not _has_popup(items):
        return False
    print("[Gift][Update] 资源更新提示盖住赠礼 → 勾「本次登录不再提示」并点「取消」（本次不更新）")
    chk = next(((t, b) for t, b in items if "不再提示" in t), None)
    if chk:
        bx, by, bw, bh = chk[1]
        _click_and_wait(context, (max(0, bx - 16), by + bh // 2 - 4, 8, 8))
        time.sleep(_jitter(0.35))
    cancel = next(((t, b) for t, b in (_all_ocr(context) or items) if "取消" in t), None)
    if cancel:
        _click_and_wait(context, cancel[1])
    time.sleep(_jitter(0.6))
    return True


@AgentServer.custom_action("handle_gift_selection")
class HandleGiftSelection(CustomAction):
    def run(self, context, argv):
        params = (
            json.loads(argv.custom_action_param)
            if isinstance(argv.custom_action_param, str)
            else (argv.custom_action_param or {})
        )
        cat1_list = params.get("cat1_list", "")
        cat2_list = params.get("cat2_list", "")
        blocked = _parse_blacklist(params)
        tidy_on = _tidy_on(params)
        # 本轮名单/黑名单登记到全局，所有排序函数都从这里取（唯一来源，不许再各传一套）
        _set_gift_ctx(cat1_list, cat2_list, blocked, tidy_on)
        current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"[{current_time}] [GiftAgent] 原始 cat1_list: {cat1_list}")
        print(f"[{current_time}] [GiftAgent] 原始 cat2_list: {cat2_list}")
        print(f"[{current_time}] [GiftAgent] 自动整理背包: {'开（信物都拿，之后整理）' if tidy_on else '关（只拿名单内信物）'}")
        print(f"[{current_time}] [GiftAgent] 优先级链: 龙且/范增驰援{PRIO_TOP_CHIYUAN} > 高优先信物{PRIO_CAT1_XINWU} > 高优先驰援{PRIO_CAT2_CHIYUAN}"
              f" > 未录入归属信物{PRIO_XINWU_UNRECORDED} > 驰援{PRIO_CHIYUAN} > 资助{PRIO_ZIZHU} > 信物{PRIO_XINWU} > 武将牌{PRIO_HERO_CARD}"
              f" > 并肩作战{PRIO_BINGJIAN} > 黑名单{PRIO_BLOCKED}")
        print(f"[{current_time}] [GiftAgent] 本次优先级 信物: {' > '.join(_get_active_list('cat1', cat1_list)) or '无'}")
        # 驰援显示的是实际挑选顺序：按视频档位排（强档在前、典韦最后），同档保持名单先后
        _cy_sorted = sorted(_get_active_list('cat2', cat2_list), key=_chiyuan_tier)
        print(f"[{current_time}] [GiftAgent] 本次优先级 驰援: {' > '.join(_cy_sorted) or '无'}")
        # 高优先信物已经到手的：顺位已经自动下调（信物 10 → 80/50），这里先点名让日志可对账
        _xinwu_done = [n for n in _parse_list(cat1_list, CAT1_DEFAULT) if "信物" in _taken_of(n)]
        if _xinwu_done:
            print(f"[{current_time}] [GiftAgent] 高优先信物已到手（顺位自动下调）: {'、'.join(_xinwu_done)}")
        # 当前场上归属武将未录入模板的名单，方便日志直接对账为什么先点谁
        _rec_owners = _xinwu_recorded_owners()
        print(f"[{current_time}] [GiftAgent] 模板库已覆盖归属武将 {len(_rec_owners)} 名；未录入归属信物档={PRIO_XINWU_UNRECORDED}")
        print(
            f"[{current_time}] [GiftAgent] 黑名单 信物{blocked['信物'] or '无'} "
            f"驰援{blocked['驰援'] or '无'} 资助{blocked['资助'] or '无'}"
        )
        with _gift_taken_lock:
            _done = sorted(n for n, got in _gift_taken.items() if GIFT_FULL_SET <= got)
            _prog = {n: "".join(sorted(got)) for n, got in _gift_taken.items()}
        print(f"[{current_time}] [GiftAgent] 已领明细: {_prog or '无'}")
        print(f"[{current_time}] [GiftAgent] 四类已齐（不再选）: {_done or '无'}")

        for outer in range(10):
            # 2026-12-29 03:05 实机：赠礼界面被「检测到有新资源可下载是否更新？」提示框盖住，
            # 底部的「请选择接受谁的赠礼」还能认到 → 旧逻辑跳过 popup 检查，反复点底下的
            # 扶苏卡（全点在弹窗遮罩上）打「赠礼：扶苏 · 没抢到」，空转 3 分钟一直绕。
            # 每一轮开头先整屏 OCR 查这类弹窗：勾「本次登录不再提示」+ 点「取消」（本次不更新）。
            if _gift_clear_update_popup(context):
                continue
            # 外层：验证赠礼界面是否还开着
            context.tasker.controller.post_screencap().wait()
            try:
                image = context.tasker.controller.cached_image
            except RuntimeError:
                continue
            reco = context.run_recognition(
                "_check_gift",
                image,
                {
                    "_check_gift": {
                        "recognition": "OCR",
                        "roi": [340, 545, 640, 150],
                        "expected": ["接受谁的", "选择一项赠礼"],
                    }
                },
            )
            if not (reco and reco.hit and reco.best_result):
                # 认不出赠礼界面，先别急着认定"赠礼完成"：很可能是被游戏弹窗
                # （新资源可下载那种）整个挡住，关掉再重来一轮
                if _dismiss_popup(context):
                    continue
                print(f"[{current_time}] [GiftAgent] 赠礼完成")
                return True

            # ========== 单人物赠礼（只有 信物/武将牌/并肩作战 三行）==========
            _txt = getattr(reco.best_result, "text", "") or ""
            if "接受谁的" not in _txt and any(
                "选择一项赠礼" in (t or "") for t, _ in _all_ocr(context)
            ):
                _txt = "选择一项赠礼"
            if "选择一项赠礼" in _txt:
                # 神秘修仙女底部也写「请选择一项赠礼」，但三行不是信物/驰援，
                # 绝不能让 _single_gift_pick 按「兜底点最长行」乱点（会点进百骸复生敌人复活）。
                if _mystic_woman_state_kind(_all_ocr(context)) == "options":
                    print(f"[{current_time}] [MysticWoman] 拦截到「选择赠礼」误入神秘修仙女面板，改走专属记录处理")
                    _mystic_woman_step(context, source="gift_guard", cat1_raw=cat1_list, cat2_raw=cat2_list)
                    return True
                got = _single_gift_pick(context)
                if not got:
                    print(f"[{current_time}] [GiftAgent] 单人物赠礼没有可选行，退出这一页")
                    context.tasker.controller.post_press_key(4).wait()
                    time.sleep(_jitter(0.8))
                    return True
                print(f"◇ 赠礼：单人物 · {got}")
                continue

            # ========== 名单武将（高优先信物 / 高优先驰援）+ 未录入归属信物武将 ==========
            # 谁的人顺位更靠前就先进谁的分支。以前固定「先 cat1 再 cat2」，
            # 于是「高优先信物已到手、顺位掉到 30」的人还会盖住 20 档的驰援名单成员，
            # 动态降级等于白做。
            _h1 = _general_hits(context, "cat1", cat1_list)
            _h2 = _general_hits(context, "cat2", cat2_list, rank_by_tier=True)
            # 龙且/范增的驰援还没拿（且未被黑名单挡）时，不论他是否在 cat1/cat2 名单里，
            # 都作为独立候选跟各名单头名比顺位（范增不在名单也能被优先点进来拿驰援）。
            _ht = [(n, b) for n, b in _general_hits(context, "cat2", ",".join(CHIYUAN_TOP_XINWU),
                                                    rank_by_tier=True)
                   if _reward_prio(n, "驰援") == PRIO_TOP_CHIYUAN]
            _hu = _unrecorded_xinwu_hits(context)
            _choices = []
            if _ht:
                _choices.append((_hero_prio(_ht[0][0]), 0, "top"))
            if _h1:
                _choices.append((_hero_prio(_h1[0][0]), 1, "cat1"))
            if _h2:
                _choices.append((_hero_prio(_h2[0][0]), 2, "cat2"))
            if _hu:
                _choices.append((_hero_prio(_hu[0][0]), 3, "unrec"))
            _pool = min(_choices)[2] if _choices else None
            name = None
            if _pool == "top":
                name = _ht[0][0]
                print(f"[{current_time}] [GiftAgent] 龙且/范增驰援优先：直接选中 {name}（驰援 {PRIO_TOP_CHIYUAN} 分，高于所有信物）")
                _click_and_wait(context, _ht[0][1])
                time.sleep(_jitter(0.5))
                _pool = "cat2"       # 后续走驰援名单的记账与日志分支
            elif _pool == "cat1":
                name = _click_general_until_gone(context, "cat1", cat1_list)
            elif _pool == "cat2":
                name = _click_general_until_gone(context, "cat2", cat2_list, rank_by_tier=True)
            elif _pool == "unrec":
                name, _ubox = _hu[0]
                print(f"[{current_time}] [GiftAgent] 未录入归属信物优先：选中 {name}"
                      f"（信物 {PRIO_XINWU_UNRECORDED} 分，在普通驰援{PRIO_CHIYUAN}/普通信物{PRIO_XINWU}之前）")
                _click_and_wait(context, _ubox)
                time.sleep(_jitter(0.5))
            if name:
                tag = {"cat1": "信物名单", "cat2": "驰援名单"}.get(_pool, "未录入信物")
                tier_note = _chiyuan_note(name)
                print(f"[{current_time}] [GiftAgent] {tag} 选中 {name}"
                      f"（顺位 {_hero_prio(name)}{'，' + tier_note if tier_note else ''}）")
                # 顺序由打分链算：高优先信物 10 / 高优先驰援 20 / 未录入归属信物 25 打头，
                # 已到手就自动掉到下一档
                _ord = _reward_order(name)
                print(f"[{current_time}] [GiftAgent] 奖励顺序：{' > '.join(_ord)}（{_prio_note(name)}）")
                # 不在补充 CSV 归属武将列：点进赠礼卡片后、点奖励前只读 OCR「获得XXX」自动补录归属
                _gift_maybe_shot_unlisted_hero(context, name)
                got = _try_rewards(context, name, _ord, blocked, 15, tidy_on)
                if not got:
                    # 全被黑名单挡了：什么都不点会让界面停在这一页，直接退出更安全
                    print(f"◇ 赠礼：{_clean_hero(name)} · 没找到能拿的奖励（黑名单或不在这页），退出赠礼")
                    context.tasker.controller.post_press_key(4).wait()
                    time.sleep(_jitter(0.8))
                    return True
                if _pool == "cat1":
                    with _claimed_cat1_lock:
                        _claimed_cat1.add(_clean_hero(name))
                else:
                    with _claimed_cat2_lock:
                        _claimed_cat2.add(_clean_hero(name))
                _gift_mark(name, got)      # 记下这个武将拿到的是哪一类，四类齐了才不再选他
                if _reward_label(got) == "驰援":
                    _chiyuan_remember(name)
                if _reward_label(got) == "信物":
                    _mark_xinwu_stash(name, cat1_list)
                print(f"◇ 赠礼：{_clean_hero(name)} · {_reward_label(got)}")
                continue

            # ========== fallback 分支 ==========
            # 名单里的武将一个都不在场。这时候两种界面要分开处理：
            #   · 底部还有武将卡（张郃赠礼/子婴赠礼/张良赠礼）→ 随便挑一个人再选奖励
            #   · 底部没有卡（文若赠礼这种固定武将，页面直接三选一）→ 按标题里的名字定顺序
            if os.environ.get("MJS_SHOT"):
                _page = _all_ocr(context)
                _shot_probe(context, "gift_probe", _page)
                print("[GiftAgent] fallback 整页文字: " + " | ".join(t for t, _ in _page)[:300])

            picked = _any_general(context, rank_by_tier=True)
            if picked:
                picked_name, picked_box = picked
                picked_note = _chiyuan_note(picked_name)
                print(f"[{current_time}] [GiftAgent] 名单一个都不在场，改成场上的「{picked_name}」"
                      + (f"（{picked_note}）" if picked_note else ""))
                _click_and_wait(context, picked_box)
                time.sleep(_jitter(0.7))
                _gift_maybe_shot_unlisted_hero(context, picked_name)
                rewards = _fallback_rewards(picked_name, cat1_list, cat2_list, blocked, tidy_on)
                if not rewards:
                    print(f"◇ 赠礼：{picked_name} · 整理背包已关且没有能拿的奖励，退出赠礼")
                    context.tasker.controller.post_press_key(4).wait()
                    time.sleep(_jitter(0.8))
                    return True
                got = _click_until_gone(context, GIFT_REWARD_ROI, rewards, 0.5, 12, hero_name=picked_name)
                # 不知道这个人算信物还是驰援，两边都记上；再按实际拿到的那类记账
                with _claimed_cat1_lock:
                    _claimed_cat1.add(picked_name)
                with _claimed_cat2_lock:
                    _claimed_cat2.add(picked_name)
                if got:
                    _gift_mark(picked_name, got)
                if got and _reward_label(got) == "驰援":
                    _chiyuan_remember(picked_name)
                if got and _reward_label(got) == "信物":
                    _mark_xinwu_stash(picked_name, cat1_list)
                print(f"◇ 赠礼：{picked_name} · {_reward_label(got) if got else '没抢到'}")
                continue

            title_name = _gift_title_name(context)
            rewards = _fallback_rewards(title_name, cat1_list, cat2_list, blocked, tidy_on)
            if not rewards:
                print(f"◇ 赠礼：{_clean_hero(title_name) or '界面上的武将'} · 整理背包已关且没有能拿的奖励，退出赠礼")
                context.tasker.controller.post_press_key(4).wait()
                time.sleep(_jitter(0.8))
                return True
            got = _click_until_gone(context, GIFT_REWARD_ROI, rewards, 0.5, 8, hero_name=title_name)
            if not got and _click_until_gone(context, [531, 504, 220, 51], ["赠礼"], 0.5, 6, top_grace=0.0):
                print(f"[{current_time}] [GiftAgent] fallback 选中赠礼")
                got = _click_until_gone(context, GIFT_REWARD_ROI, rewards, 0.5, 10, hero_name=title_name)
            if got and _reward_label(got) == "驰援":
                _chiyuan_remember(title_name)
            if got and _reward_label(got) == "信物":
                _mark_xinwu_stash(title_name, cat1_list)
            print(f"◇ 赠礼：{_clean_hero(title_name) or '界面上的武将（名字没认出来）'} · {_reward_label(got) if got else '没抢到'}")

        # 外层 10 轮耗尽，保底退出
        return True


# 赠礼选择失败
@AgentServer.custom_action("handle_gift_fallback")
class HandleGiftFallback(CustomAction):
    """
    赠礼选择失败时的 fallback 处理
    识别屏幕上的选项（资助、武将牌、驰援、信物、并肩作战）并点击
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"[{current_time}] [GiftFallback] 开始执行 fallback 处理")

        # 先尝试点击"赠礼"按钮
        fallback = _poll_ocr(context, [531, 504, 220, 51], ["赠礼"], timeout=3)
        if fallback:
            _click_and_wait(context, fallback.box)
            # 等待界面加载
            time.sleep(_jitter(1.0))

            # 识别并点击可用选项。顺序交给 _click_until_gone 自己排：
            # Maa 的 order_by 不生效，交给它等于随机点。
            got = _click_until_gone(context, GIFT_REWARD_ROI, GIFT_ORDER_DEFAULT, 0.5, 8)
            if got:
                print(f"[{current_time}] [GiftFallback] 成功选择选项: {got}")
                return True
            print(f"[{current_time}] [GiftFallback] 未识别到任何选项")
        else:
            print(f"[{current_time}] [GiftFallback] 未识别到'赠礼'按钮")

        return True
