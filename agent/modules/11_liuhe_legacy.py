"""agent 模块 11_liuhe_legacy（由 main.py 顺序加载；同命名空间，直接使用 main 的全局量）。
源码来源：原 agent/main.py 行 16205-18125。新增功能请新建文件，勿改已有文件名/序号。
"""



def _gx_tabs(context):
    """当前这一屏的朝代页签 [(名字, bbox)]，从左到右"""
    out = []
    for t, b in _ocr_up(context, GX_TABROW, zoom_h=420):
        t = t.strip()
        if 1 <= len(t) <= 4 and all("\u4e00" <= ch <= "\u9fff" for ch in t):
            out.append((t, b))
    out.sort(key=lambda x: x[1][0])
    return out


def _gx_tabs_left(context, max_times=4):
    """把朝代页签行滚回最左（「全部」）。
    ★ 2026-11-29 用户反馈「一直往左滑，全部的左边明明什么都没有」：
    原来是死板滑 5 次，已经在最左也照滑。改成先看一眼，第一个页签就是「全部」就一下都不滑；
    真要滑时，滑完比对页签序列，不变即到底，立刻收手。"""
    cur = [t for t, _b in _gx_tabs(context)]
    if cur and cur[0] in ("全部", "全"):
        return
    prev = cur
    for _ in range(max_times):
        _gx_swipe(context, (300, 481), (1150, 481), 300, 0.4)
        time.sleep(_jitter(0.2))
        now = [t for t, _b in _gx_tabs(context)]
        if now == prev:
            return
        prev = now


def _gx_tab_index(context):
    """扫一遍全部朝代页签，建立 {武将名: 朝代}，并缓存到 resource/guixiang_tabs.json。
    ★ 选将网格**能上下滚**（2026-11-29 实测：起点必须落在网格内部 (640,620)，
    压在屏幕最底 y=700 会被系统手势吃掉），一屏 15 个，一次上滑翻一行；
    页签行能左右滚，按朝代逐个点开 + 翻屏读完，比在「全部」里翻快得多。"""
    try:
        with open(GX_TAB_FILE, encoding="utf-8") as f:
            cache = json.loads(f.read())
        if cache.get("heroes"):
            print(f"[GuiX] 用缓存的朝代索引（{len(cache['heroes'])} 个武将 / "
                  f"{len(cache.get('order') or [])} 个朝代）")
            return cache["heroes"], cache.get("order") or []
    except Exception:
        pass
    heroes, order, seen = {}, [], set()
    _gx_tabs_left(context)
    still = 0
    all_tab = False
    for _page in range(12):
        if _gx_stopped():
            break
        cur = _gx_tabs(context)
        for t, b in cur:
            if t in seen:
                continue
            if t in ("全部", "全"):
                # ★「全部」放最后单独补，否则它先扫会把 134 个武将的朝代全记成「全部」，
                #   后面点英雄时就只能去「全部」里一屏一屏翻（v2.9.17 实测就是这么翻不到人的）
                seen.add(t)
                order.append(t)
                all_tab = True
                continue
            seen.add(t)
            order.append(t)
            one = {}
            _click_box(context, b)
            time.sleep(_jitter(1.1))
            _gx_swipe(context, (640, 540), (640, 640), 400, 0.4)   # 回顶，防止上个朝代停在底部
            one = _gx_pick_scan(context)
            for h in one:
                heroes.setdefault(h, t)
            print(f"[GuiX] 朝代「{t}」：{len(one)} 个")
        before = [t for t, _b in cur]
        _gx_swipe(context, (1000, 481), (380, 481), 400, 0.5)
        if [t for t, _b in _gx_tabs(context)] == before:
            still += 1
            if still >= 2:                 # 连续两次滑不动才算到底（页签行惯性大，一次常常没到底）
                break
        else:
            still = 0
    if all_tab:
        _gx_tabs_left(context)
        for t, b in _gx_tabs(context):
            if t in ("全部", "全"):
                _click_box(context, b)
                time.sleep(_jitter(1.1))
                _gx_swipe(context, (640, 540), (640, 640), 400, 0.4)
                one = _gx_pick_scan(context, pages=10)
                for h in one:
                    heroes.setdefault(h, "全部")
                print(f"[GuiX] 朝代「全部」补扫：{len(one)} 个")
                break
    try:
        with open(GX_TAB_FILE, "w", encoding="utf-8") as f:
            f.write(json.dumps({"_note": "归隐选将面板的朝代索引，自动生成；武将变动后删掉本文件即可重扫",
                                "order": order, "heroes": heroes}, ensure_ascii=False, indent=1))
    except Exception as e:
        print(f"[GuiX] 写朝代索引失败: {e}")
    return heroes, order


def _gx_dyn_tap(context, dyn, order=None):
    """在朝代页签行里找到 dyn 并点开。
    ★ 只朝目标方向滑：先看当前这一屏有没有，有就直接点；没有就按 order 判断目标在左还是在右，
    滑到头（页签序列不再变化）立刻停 —— 不再「先回最左、再一路右滑」，
    否则每填一个武将要空滑 5+8 次，用户看到的就是页签一直在左边空转。"""
    seq = {t: i for i, t in enumerate(order or [])}

    def look(cur):
        for t, b in cur:
            if t == dyn:
                _click_box(context, b)
                time.sleep(_jitter(1.1))
                # ★ v2.9.33：切页签后强制把选将网格回顶（滑到名字不再变）。
                #   原来切页签继承了上个页签的滚动位置，_gx_pick_find 回顶又可能因
                #   动画没停不稳，导致西汉的主父偃/赵婕妤（在屏1）翻不到 → 漏填。
                prev = None
                for _ in range(6):
                    _gx_swipe(context, (640, 540), (640, 645), 380, 0.45)
                    time.sleep(0.3)
                    cur_names = tuple(sorted(_gx_names(context)))
                    if cur_names == prev:
                        break
                    prev = cur_names
                return True
        return False

    reset_done = False
    for _ in range(12):
        if _gx_stopped():
            return False
        cur = _gx_tabs(context)
        if not cur:
            return False
        if look(cur):
            return True
        before = [t for t, _x in cur]
        head, tail = seq.get(cur[0][0]), seq.get(cur[-1][0])
        tgt = seq.get(dyn)
        go_left = bool(head is not None and tgt is not None and tgt < head)
        if go_left:
            _gx_swipe(context, (300, 481), (900, 481), 320, 0.5)
        else:
            _gx_swipe(context, (900, 481), (500, 481), 400, 0.6)
        time.sleep(_jitter(0.2))
        after = [t for t, _x in _gx_tabs(context)]
        if after != before:
            continue
        # ★ v2.9.55：原来这里「往右滑不动 → 回最左重来」，左右来回弹，9 次全耗在振荡上，
        #   西晋/东晋 那一排永远点不到（荀勖/温峤/王戎 全被漏掉）。现在回最左只允许一次。
        if go_left or reset_done:
            print(f"[GuiX] 朝代页签行里没有「{dyn}」（当前：{'/'.join(after)}）")
            return False
        _gx_tabs_left(context)
        reset_done = True
    return False


def _gx_first_empty(context, tries=14):
    """从当前视图往下滚找第一个空格。
    ★ v2.9.20：tries 4→14 —— 4 次滚不到列表底部的空格，
      _gx_fill 就走「替换固定坐标(464,425)」兜底、日志假记成功，
      空格一直留着（2026-11-29 用户抓到身份模式 1 空、山河争锋 4 空）。"""
    for _ in range(tries):
        slots = _gx_empty_slots(context)
        if slots:
            return slots[0]
        if not _gx_scroll_down(context):
            return None   # 到底了，别再空划
    return None


def _gx_fill(context, tag, heroes, dry=False):
    """按表格名单逐个替换归隐位。

    ★ v2.9.30 重写（用户 22:42 明确纠正）：**完全不需要「结束归隐」**。
      实测点任意格子（空格 or 已归隐武将）都会弹「选择武将归隐」面板，
      直接选表格里的武将即可替换。所以：
        - 不 _gx_clear（不清空，省掉满屏乱滚 + 第一列漏清 + 隔行清的残留）
        - 不检测空格（不管空/已归隐，格子都能点开替换）
        - 按固定格子坐标逐格走，一屏 10 格填完翻一屏，翻到底即停
      这样既不会「一直滚」，也不会「有空不选/漏填」。
    """
    got, miss = [], []
    # 开一次选将面板读朝代索引（后续每格复用）
    _gx_scroll_top(context)
    _gx_tap(context, (GX_COL_X[0], GX_ROW_Y0), 1.2)
    if not _gx_picker_open(context):
        s = _gx_empty_slots(context)
        if s:
            _gx_tap(context, s[0], 1.2)
    if not _gx_picker_open(context):
        print(f"[GuiX] {tag} 开不了选将面板，跳过")
        return [], list(heroes)
    idx, order = _gx_tab_index(context)
    _gx_close_picker(context)
    if not idx:
        print(f"[GuiX] {tag} 朝代索引是空的，跳过")
        return [], list(heroes)

    todo = []
    for h in heroes:
        hit = _gx_match(idx, h)
        if hit:
            todo.append((h, hit, idx[hit]))
        else:
            miss.append(h)
    print(f"[GuiX] {tag} 目标 {len(heroes)}，选将面板里找得到 {len(todo)}"
          f"，找不到 {len(miss)}：{'、'.join(miss) if miss else '无'}")
    if dry:
        return [h for h, _a, _d in todo], miss

    seq = {t: i for i, t in enumerate(order)}
    todo.sort(key=lambda x: (seq.get(x[2], 99), x[1]))

    def put_here(name, hit, dyn, cell=None, before_sig=None):
        """选将面板已经弹开：切朝代页签 → 找到人 → 点 → 关面板。

        → True 成功；False 这个人放不了（页签/面板里确实没有）；"retry" 点击了但格子没变。
        """
        spot, real = None, hit
        if _gx_dyn_tap(context, dyn, order):
            names = _gx_names(context)
            real = _gx_match(names, hit)
            spot = names.get(real) if real else None
            if spot is None:
                spot = _gx_pick_find(context, hit, pages=12)
                real = hit if spot else None
                if spot:
                    print(f"[GuiX] {tag}「{hit}」滚动找到了")
            if spot is None:
                print(f"[GuiX] {tag}「{dyn}」页签里没看到「{hit}」")
        else:
            # ★ v2.9.55：朝代页签行点不到（西晋/东晋在很右边）就别认输，
            #   退到「全部」一页页翻 —— 那里 201 个武将都在。
            print(f"[GuiX] {tag} 页签「{dyn}」点不到，改在「全部」里翻找「{hit}」")
            real = hit
        if spot is None:
            _gx_tabs_left(context)
            spot = _gx_pick_find(context, hit, pages=18)
            if spot:
                print(f"[GuiX] {tag}「{hit}」在「全部」里翻到了")
        if not spot:
            miss.append(name)
            print(f"[GuiX] {tag} 没找到「{hit}」")
            _gx_close_picker(context)
            return False
        _gx_tap(context, spot, 1.4, f"「{real}」")
        _gx_close_picker(context)
        # ★ v3.0.0 落地校验：关掉面板后这一格必须真的变了，否则算「没放上」
        if cell is not None and before_sig is not None:
            time.sleep(_jitter(0.35))
            diff = _gx_cell_diff(before_sig, _gx_cell_sig(_gx_frame(context), cell))
            if diff is not None and diff < 6.0:
                # ★ 差≈0 不是失败：这一格里原本就是这个武将（选同一个，画面一模一样）。
                #   老判据把它当「没放上」，于是换个格子再放一遍同一个 → 后面全是重复占位。
                if diff < 0.8:
                    if GX_QUIET.get("same") != real:
                        GX_QUIET["same"] = real
                        print(f"[GuiX] {tag}「{real}」本来就在这一格，跳过（差 {diff:.1f}）")
                    got.append(real)
                    return True
                print(f"[GuiX] {tag}「{real}」点了但格子几乎没变（差 {diff:.1f}），换格重试")
                return "retry"
        got.append(real)
        print(f"[GuiX] {tag} 放入「{real}」（{len(got)}/{len(heroes)}）")
        return True

    # ★ v2.9.38：「格子」和「名单」各是一条队列 —— 格子点不开（列表末尾残缺行
    #   只有 3 张卡，后两列是空白）时**不消耗名单**，换下一个格子继续放同一个人。
    #   原来 pt 一 pop 就 miss.append，每个模式最后 2 个武将都被这样吃掉
    #   （巅峰楚汉缺的 卫玠/司马炎/王导/王羲之 全是这么丢的）。
    _gx_scroll_top(context)
    pending = list(todo)
    retry_cnt = {}                 # 每个名字的落地校验失败次数
    # ★ v2.9.42：滚了多少要**量出来**，不能靠比行 y。
    #   网格是连续滚动，同一行会从 y=403 → 303 → 203 一路变小，按 y 去重就当新行反复填，
    #   后面的武将把前面的覆盖掉，汇总还照报 33/33。现在用相位相关量每次翻页的真实位移，
    #   累计成 cum，绝对坐标 = y + cum，除以行距 175 得行号，行号用过就不再碰。
    cum = [0.0]
    used = set()
    grid_prev = [_gx_grid_img(context)]
    rows_prev = [None]

    def take_cells(rows):
        fresh = []
        for y in rows:
            # 行号锚在 226（滚到顶时第一条可见行的中心），行距实测 175：
            # 226/401/576… 噪声值（如 293）也会落到最近的那一行，不会抢占隔壁行的号。
            rid = int(round((y + cum[0] - 226) / 175.0))
            if rid in used:
                continue
            used.add(rid)
            fresh.append(y)
        return [(x, y) for y in fresh for x in GX_COL_X], fresh

    rows = _gx_grid_rows(context)
    rows_prev[0] = list(rows)
    cells, new_rows = take_cells(rows)
    print(f"[GuiX] {tag} 起始格子 {len(cells)}（行y={rows}）")
    screen, scroll_tries, dead_taps, bottom_hits = 0, 0, 0, 0
    while pending:
        if _gx_stopped():
            break
        if not cells:
            # 当前屏格子用完 → 小步滚一下，量出真实位移，只收「真正新出现的行」
            scroll_tries += 1
            if scroll_tries > 22:
                print(f"[GuiX] {tag} 滚太多次仍无新格，剩 {len(pending)} 个放不下")
                break
            # 滑动起点要落在**卡片上**，落在两行之间的缝里 ScrollRect 不接管 → 画面不动
            #   → 被误判成「已到底」（实测：一条命都没填满就报到底）。
            sy = 400
            if rows:
                sy = max(250, min(440, rows[-1] - 10))
            # ★ v2.9.55：滑动手势改走 adb（_gx_swipe），170px/380ms 一屏翻一行。
            #   之前 Maa 滑动在这台 1080p 模拟器上位移恒为 0 → 第一屏填完就报
            #   「已到底」，剩二十多个全丢，用户看到的就是归隐面板一大片空格。
            moved = _gx_scroll_step(context, sy, down=True)
            rows = _gx_grid_rows(context)
            cur_img = _gx_grid_img(context)
            grid_prev[0] = cur_img
            rows_prev[0] = list(rows)
            if abs(moved) < 6:
                bottom_hits += 1
            else:
                bottom_hits = 0
                cum[0] += moved
            cells, new_rows = take_cells(rows)
            if not cells:
                # 兜底：行没认出来但屏上有空格（青色方块），直接拿空格填 ——
                # 填完它就变卡了，天然不会重复，不怕行号算错。
                holes = _gx_empty_slots(context)
                if holes:
                    cells = list(holes)
                    print(f"[GuiX] {tag} 没认到新行，改用空位 {len(holes)} 个")
            if not cells and bottom_hits >= 2:
                print(f"[GuiX] {tag} 已到底，剩 {len(pending)} 个放不下")
                break
            screen += 1
            if cells:
                print(f"[GuiX] {tag} 小步滚到第 {screen + 1} 段（新行y={new_rows}）")
            else:
                print(f"[GuiX] {tag} 滚一步没新格（y={rows} 位移={0 if moved is None else int(moved)}"
                      f" 累计={int(cum[0])}）")
            continue
        name, hit, dyn = pending[0]
        pt = cells.pop(0)
        before_sig = _gx_cell_sig(_gx_frame(context), pt)   # 点开之前先记一格长相
        dead_taps = 0 if _gx_tap_cell_ok(context, pt) else dead_taps + 1
        if dead_taps:
            print(f"[GuiX] {tag} 格子{pt}点不开，换下一格（「{name}」先留着）")
            if dead_taps > 40:
                print(f"[GuiX] {tag} 连点 {dead_taps} 个格子都不开，放弃剩余 {len(pending)} 个")
                break
            continue
        res = put_here(name, hit, dyn, cell=pt, before_sig=before_sig)
        if res == "retry":
            n_try = retry_cnt.get(name, 0) + 1
            retry_cnt[name] = n_try
            if n_try >= 2:
                # 两次都没落上 → 不再换格硬试，否则后面的格子会被这个人一路吃光
                print(f"[GuiX] {tag}「{name}」{n_try} 次没落上，先放下（留给补填）")
                pending.pop(0)
                miss.append(name)
            continue            # 人还在队列里，只是这一格没落上 → 换下一格再放
        pending.pop(0)          # False = 确实没有这个人；True = 放进去了
        if not res:
            continue
    # ★ v2.9.48：逐行遍历难免漏几格（滚到底时上面还有没填的空位），
    #   最后再从顶扫一遍「见空位就填」。空位填完就变成卡，天然不会重复，
    #   而且不依赖行号，所以这一轮几乎必收敛。最多跑 3 轮。
    for _r in range(8):
        if not pending or _gx_stopped():
            break
        _gx_scroll_top(context)
        did, bottom, sy_i = 0, 0, 0
        grid_prev2 = _gx_grid_img(context)
        for _step in range(26):
            if not pending or _gx_stopped():
                break
            holes = _gx_empty_slots(context)
            for hp in holes:
                if not pending or _gx_stopped():
                    break
                if _gx_picker_open(context):
                    _gx_close_picker(context)
                sig = _gx_cell_sig(_gx_frame(context), hp)
                if not _gx_tap_cell_ok(context, hp):
                    continue
                name, hit, dyn = pending[0]
                res2 = put_here(name, hit, dyn, cell=hp, before_sig=sig)
                if res2 == "retry":
                    n2 = retry_cnt.get(name, 0) + 1
                    retry_cnt[name] = n2
                    if n2 >= 3:
                        print(f"[GuiX] {tag}「{name}」补填也落不上，放弃")
                        pending.pop(0)
                    continue
                pending.pop(0)
                if res2:
                    did += 1
            cur_img = _gx_grid_img(context)
            d = _gx_shift(grid_prev2, cur_img)
            grid_prev2 = cur_img
            if abs(d) < 6:
                bottom += 1
                if bottom >= 2:
                    break
            else:
                bottom = 0
            sy = 430 if sy_i % 2 == 0 else 400
            sy_i += 1
            _gx_scroll_step(context, sy, down=True)
        print(f"[GuiX] {tag} 空位补填第 {_r + 1} 轮：补 {did} 个，还剩 {len(pending)} 个")
        if not did:
            break
    if pending:
        miss.extend(n for n, _h, _d in pending)
        print(f"[GuiX] {tag} 还剩 {len(pending)} 个没放："
              + "、".join(n for n, _h, _d in pending))
    print(f"[GuiX] {tag} 放入 {len(got)}/{len(heroes)}，缺 {len(miss)}：{'、'.join(miss) if miss else '无'}")
    return got, miss


def _gx_tap_cell_ok(context, pt):
    """点开一个归隐格子（必要时先关掉残留的选将面板）。真弹出来返回 True。"""
    if _gx_picker_open(context):
        _gx_close_picker(context)
    return _gx_tap_cell(context, pt[0], pt[1]) is not None


def _gx_open_panel(context):
    """主城 → 武将 → 右上「归隐」→「放逐归隐」面板 → 切到「武将归隐」。

    ★ 2026-11-29 实测改口径：入口是**武将页右上角那个圆形「归隐」按钮**
      （canvas 1060,83），不是武将详情页——详情页底部只有「查看皮肤 / 设计师 / 扩展包」。
      面板打开默认停「武将放逐」（解除某个武将在所有模式的放逐），必须再点左上的「武将归隐」。
    """
    def in_panel():
        return "放逐归隐" in _gx_text(context, (0, 100, 1280, 120), 260)

    def pick_tab(retry=3):
        """左上两个大页签：武将放逐 / 武将归隐（画布 y 约 222 / 280）。

        ★ v2.9.55：必须**验证高亮**才算切成功。原来只看「左栏有没有文字」，
          点歪了也照算通过 → 后面全在放逐页上跑，把武将放逐了一批。
        """
        for _ in range(retry):
            _gx_lane_top(context)
            if _gx_active_tab(context) == "归隐":
                return True
            items = _ocr_up(context, (150, 180, 260, 150), zoom_h=380)
            box = next((b for t, b in items if "武将归隐" in t), None)
            if box is not None:
                _click_box(context, box)
            else:
                _gx_tap(context, (291, 280), 0.8)
            time.sleep(_jitter(1.5))
        _gx_lane_top(context)
        ok = _gx_active_tab(context) == "归隐"
        if not ok:
            print("[GuiX] 切不到「武将归隐」页签，退出")
        return ok

    if in_panel():
        if _gx_picker_open(context):     # 上次停在中途，底部选将面板还开着
            _gx_close_picker(context)
        return pick_tab()

    for _ in range(2):
        _gx_tap(context, (963, 621), 2.0, "武将")
        _gx_tap(context, (1060, 83), 2.2, "归隐")
        if in_panel():
            return pick_tab()
        _gx_tap(context, (640, 360), 0.8)

    print("[GuiX] 没进到「放逐归隐」面板")
    return False


# ==================== 自动识别六合品阶（非六合武将）====================
# 起点：主城。流程 = 武将 → 筛选 → 「六合品阶」七档逐档点 → 确定 → 扫该档武将名
#     → 全部扫完写回表格（M 列品阶 + 「六合品阶」sheet）→ 点「重置」关面板 → 回武将页。
# 口径沿用 2026-11-29 实机核过的结论：初/壹/贰/叁/肆 = 非六合（归隐对象），伍 备选，陆 真六合。
GX_GRADE_ORDER = ["初", "壹", "贰", "叁", "肆", "伍", "陆"]
# 2026-12-04 实机校准（1920x1080 设备 → canvas ÷1.5 = 实测）：七档 chips 中心
GX_GRADE_X = (653, 737, 818, 900, 983, 1069, 1152)   # 初/壹/贰/叁/肆/伍/陆
GX_GRADE_Y = 338
GX_GRADE_BTN = (948, 562)        # 筛选面板「确定」（点完面板自动关闭）
GX_GRADE_CHIP = (653, 338)       # 「初」的位置，用来判断面板是否还在
GX_FILTER_BTN = (1115, 629)      # 武将底栏「筛选」
GX_FILTER_RESET = (753, 558)     # 筛选面板「重置」
GX_FILTER_OK = (965, 558)        # 筛选面板「确定」
GX_ROSTER_ROI = (60, 150, 1230, 470)   # 武将列表名字区


def _gx_hero_pool():
    """201 将名单（OCR 纠错用）：winrate.json → 表格数据页第 1 列。"""
    pool = set()
    try:
        with open(os.path.join(IMAGE_DIR, "..", "winrate.json"), encoding="utf-8") as fp:
            pool |= set(json.load(fp).get("heroes", {}).keys())
    except Exception:
        pass
    try:
        if GX_PYLIBS not in sys.path:
            sys.path.insert(0, GX_PYLIBS)
        import openpyxl
        wb = openpyxl.load_workbook(_gx_xlsx(), read_only=True, data_only=True)
        sh = _gx_sheet(wb, "武将胜率")
        if sh:
            for (n,) in wb[sh].iter_rows(min_row=2, max_col=1, values_only=True):
                if n:
                    pool.add(str(n).strip())
        wb.close()
    except Exception:
        pass
    return pool


def _gx_pool_match(text, pool):
    """OCR 出来的字 → 名单里唯一最像的那个（≥0.62，且必须拉开差距；宁缺勿错）。"""
    from difflib import SequenceMatcher

    t = str(text or "").strip()
    if not t:
        return None
    if t in pool:
        return t
    scored = []
    for c in pool:
        if abs(len(c) - len(t)) > 1:
            continue
        r = SequenceMatcher(None, t, c).ratio()
        scored.append((r, c))
    if not scored:
        return None
    scored.sort(reverse=True)
    top, best = scored[0]
    if top < 0.62:
        return None
    # 2026-12-25 审计：原来只取最高分，没有歧义检查；与 _gx_match 的旧坑同类。
    # 例如「张华」的错读和「张春华」「…」分数接近时不能硬认，宁缺勿错。
    if len(scored) > 1 and top - scored[1][0] < 0.08:
        return None
    return best


def _gx_roster_names(context, pool):
    """当前这一屏武将列表里认得出的名字（去重、保序）。"""
    out = []
    for t, _b in _ocr_up(context, GX_ROSTER_ROI, zoom_h=900):
        for piece in re.split(r"[、,，\s]+", str(t or "")):
            n = _gx_pool_match(piece, pool)
            if n and n not in out:
                out.append(n)
    return out


def _gx_scan_grade_list(context, pool):
    """一个档位筛选完之后：从顶部往下滚，把这一档的武将全认出来。"""
    seen = []
    _gx_scroll_top(context)
    idle = 0
    for _ in range(14):
        names = _gx_roster_names(context, pool)
        new = [n for n in names if n not in seen]
        seen.extend(new)
        if not new:
            idle += 1
            if idle >= 2:
                break
        else:
            idle = 0
        _gx_swipe(context, (640, 560), (640, 240), 900, 1.0)
    return seen


def _gx_scan_grades(context):
    """武将 → 筛选 → 六合品阶逐档扫。返回 {武将: 档}；任何一步不对就返回 None。"""
    pool = _gx_hero_pool()
    if not pool:
        print("[Grade] 拿不到武将名单，跳过识别")
        return None
    _gx_tap(context, (963, 621), 2.0, "武将")
    _gx_tap(context, GX_FILTER_BTN, 1.6, "筛选")
    head = _gx_text(context, (300, 120, 700, 120), 420)
    if "六合" not in head and "品阶" not in head:
        print(f"[Grade] 筛选面板没打开（认出「{head[:20]}」），跳过识别")
        _gx_tap(context, (640, 660), 0.8)
        return None
    grades = {}
    for i, g in enumerate(GX_GRADE_ORDER):
        if _gx_stopped():
            break
        _gx_tap(context, GX_FILTER_RESET, 0.9, "重置")
        _gx_tap(context, (GX_GRADE_X[i], GX_GRADE_Y), 0.9, f"品阶「{g}」")
        _gx_tap(context, GX_FILTER_OK, 1.8, "确定")
        names = _gx_scan_grade_list(context, pool)
        print(f"[Grade] {g}：{len(names)} 个 {'、'.join(names[:8])}{'…' if len(names) > 8 else ''}")
        for n in names:
            grades.setdefault(n, g)
        _gx_tap(context, GX_FILTER_BTN, 1.4, "筛选")
    _gx_tap(context, GX_FILTER_RESET, 0.9, "重置")
    _gx_tap(context, GX_FILTER_OK, 1.2, "确定")     # 重置后确定，列表恢复全量
    return grades


def _gx_write_grades(grades):
    """把识别结果写回表格：M 列「品阶」逐个武将，另把「六合品阶」sheet 重写一遍。"""
    if not grades:
        return False
    try:
        if GX_PYLIBS not in sys.path:
            sys.path.insert(0, GX_PYLIBS)
        import openpyxl
    except Exception as e:
        print(f"[Grade] openpyxl 不可用（{e}）")
        return False
    path = _gx_xlsx()
    try:
        wb = openpyxl.load_workbook(path)
    except Exception as e:
        print(f"[Grade] 表格打不开（{e}）")
        return False
    sh = _gx_sheet(wb, "武将胜率")
    if not sh:
        print("[Grade] 找不到「武将胜率」sheet")
        return False
    ws = wb[sh]
    grade_col = None
    for c in range(1, ws.max_column + 1):
        if str(ws.cell(1, c).value or "").strip() in ("品阶", "六合品阶"):
            grade_col = c
            break
    if not grade_col:
        print("[Grade] 数据页没有「品阶」列")
        return False
    n_set = 0
    for r in range(2, ws.max_row + 1):
        name = str(ws.cell(r, 1).value or "").strip()
        if not name:
            continue
        g = grades.get(name)
        if g:
            ws.cell(r, grade_col).value = g
            n_set += 1
        elif name not in grades and ws.cell(r, grade_col).value in GX_GRADE_ORDER:
            pass          # 这期没扫到就保留原值，别把表清空
    # 「六合品阶」sheet：按档重写（初~陆，人数 + 名单）
    sh6 = _gx_sheet(wb, "六合品阶")
    if sh6:
        w6 = wb[sh6]
        for r in range(2, w6.max_row + 1):
            for c in range(1, 4):
                w6.cell(r, c).value = None
        for i, g in enumerate(GX_GRADE_ORDER):
            row = i + 2
            names = [n for n, gg in grades.items() if gg == g]
            w6.cell(row, 1).value = g
            w6.cell(row, 2).value = str(len(names))
            w6.cell(row, 3).value = "、".join(names)
    wb.save(path)
    print(f"[Grade] 已写回表格：{n_set} 个武将的品阶（{path}）")
    return True


@AgentServer.custom_action("auto_guixiang")
class AutoGuiXiang(CustomAction):
    """按胜率表批量归隐。参数：各模式开关 + dry（演练，不点任何东西）"""

    def run(self, context, argv):
        params = _param_dict(argv)
        dry = str(params.get("dry", "")).lower() in ("1", "true", "yes")
        cfg = _gx_cfg()
        modes = cfg.get("modes") or {}
        keys = {
            "巅峰楚汉": "gx_dfc", "巅峰双龙": "gx_dfs", "楚汉争霸": "gx_chb",
            "身份模式": "gx_sfm", "兵临城下": "gx_blc", "龚行天罚": "gx_tf",
            "山河争锋": "gx_sh", "虎牢关": "gx_hl",
        }
        todo = []
        for m in GX_MODE_ORDER:
            if m not in modes:
                continue
            if not _dp_flag({"v": params.get(keys.get(m, ""), "true")}, "v", True):
                print(f"[GuiX] {m}：开关关闭，跳过")
                continue
            todo.append(m)
        if not todo:
            print("[GuiX] 一个模式都没开，退出")
            return True
        print(f"[GuiX] 本次要处理 {len(todo)} 个模式：{'、'.join(todo)}"
              f"{'（演练模式，不点任何东西）' if dry else ''}")

        # 先识别非六合（勾了就干；失败不影响后面归隐，最多用表里旧品阶）
        if _dp_flag({"v": params.get("gx_grade", "false")}, "v", False) and not dry:
            print("[GuiX] 先跑一遍六合品阶识别")
            grades = _gx_scan_grades(context)
            if grades:
                _gx_write_grades(grades)
                cfg = _gx_cfg()          # 品阶变了，名单要重算
                modes = cfg.get("modes") or {}
            else:
                print("[GuiX] 品阶识别没跑成，沿用表里原来的品阶")

        if not _gx_open_panel(context):
            print("[GuiX] 没进到「放逐归隐」面板，任务结束")
            return True
        _x, _y, _w, _h = GX_LANE
        print("[GuiX] 页签：" + " ".join(
            t for t, _b in _ocr_up(context, (_x, _y, _w, _h), zoom_h=420)))

        summary = {}
        for m in todo:
            if _gx_stopped():
                break
            heroes = (modes.get(m) or {}).get("heroes") or []
            custom = _gx_split(params.get("list_" + keys.get(m, "")[3:], ""))
            if custom:
                heroes = custom
                print(f"[GuiX] {m}：按界面里改过的名单，{len(heroes)} 个")
            print(f"[GuiX] ◆ {m}：目标 {len(heroes)} 个")
            pt = _gx_tab_pt(context, m)
            if pt is None:
                summary[m] = (0, 0, len(heroes), ["页签不可见"])
                continue
            _gx_tap(context, pt, 1.8, f"页签「{m}」")
            # 归隐页的卡片按钮是「结束归隐」；认出「解除放逐」= 跑到放逐页了，立刻停手
            if "解除放逐" in _gx_text(context, (400, 300, 700, 300), 300):
                print(f"[GuiX] {m}：当前是「武将放逐」页，跳过（不能动放逐名单）")
                _gx_lane_top(context)
                summary[m] = (0, 0, len(heroes), ["跑到放逐页"])
                continue
            # ★ v2.9.30（用户 22:42 明确纠正）：**根本不需要「结束归隐」**。
            #   点任意格子（空格或已归隐武将）都会弹选将面板，直接选表格里的武将替换即可。
            #   原来先 _gx_clear 一遍纯属多此一举：既滚半天、又「第一列不选/隔一行清」留残留。
            got, miss = _gx_fill(context, m, heroes, dry=dry)
            summary[m] = (0, len(got), len(heroes), miss)
            if not dry:
                _gx_audit(context, m)
            time.sleep(_jitter(1.0))

        print("[GuiX] ===== 汇总 =====")
        for m, (cl, ok, tgt, miss) in summary.items():
            tail = ("，缺：" + "、".join(miss)) if miss else ""
            print(f"[GuiX] {m}：填 {ok}/{tgt}{tail}")
        print("[GuiX] 全部处理完，停在放逐归隐面板（按需要自己点 X 关闭）")
        return True


def main():
    # 获取当前脚本路径并设置工作目录
    current_file_path = os.path.abspath(__file__)
    current_script_dir = os.path.dirname(current_file_path)

    # 将脚本所在目录设置为工作目录
    if os.getcwd() != current_script_dir:
        os.chdir(current_script_dir)
    print(f"[GiftAgent] set cwd: {os.getcwd()}")

    # 将脚本目录添加到 sys.path，以便导入模块
    if current_script_dir not in sys.path:
        sys.path.insert(0, current_script_dir)

    Tasker.set_log_dir("./debug")

    if len(sys.argv) < 2:
        print("Usage: python gift_agent.py <socket_id>")
        print("socket_id is provided by AgentIdentifier.")
        exit(1)

    socket_id = sys.argv[-1]

    AgentServer.start_up(socket_id)
    AgentServer.join()
    AgentServer.shut_down()

# ==================== 合并保留：我方独有功能（自 v3.1.3 原样补回） ====================

# --- 我方顶层注解常量（ast.AnnAssign，自动合并时被吞，这里补回） ---
_xinwu_obtained: list[str] = []   # 本局拿到过的信物所属武将名（赠礼+商店统一在 _mark_xinwu_stash 记，只加不减，新局清空）
_xinwu_tpl_cache: dict = {"sig": None, "items": {}}
_xinwu_pending_mem: set = set()          # 本次进程已知登记过的名字，避免每格扫模板都读写硬盘


def _unrecorded_xinwu_hits(context):
    """底部武将栏里「信物属于未录入归属武将（25 分档）」的武将卡 [(规范名, 框)]，按选人顺位排。

    让不在 cat1/cat2 名单里的未录入归属武将也能参与外层选人比顺位（否则只有名单武将
    全不在场走 fallback 时才有机会被他补库优先选中）。黑名单(90)/已拿过(80)/高优先(10) 都不算。
    """
    items = _all_ocr(context, GIFT_SLOT_ROI)
    hits, seen = [], set()
    for text, box in items:
        raw = (text or "").strip()
        clean = _hero_alias(_clean_hero(raw).replace(" ", ""))
        if not clean or "赠礼" not in raw or clean in seen:
            continue
        if not re.fullmatch(r"[\u4e00-\u9fa5]{2,6}", clean):
            continue
        if _gift_done(clean):
            continue
        if _reward_prio(clean, "信物") != PRIO_XINWU_UNRECORDED:
            continue
        seen.add(clean)
        hits.append((clean, box))
    hits.sort(key=lambda x: (_hero_prio(x[0]), x[1][0]))
    return hits


# ==================== 唯一的优先级标准（2026-11-10 19:5x 用户口径）====================
# 主链（数字小的先拿）：
#   高优先信物 > 高优先驰援 > 未录入归属信物 > 驰援 > 资助 > 信物 > 武将牌 > 并肩作战 > 黑名单
#
# 「高优先信物」（原「自定义信物」，10）= 信物名单(cat1_list)里的武将 + 他的信物
# 「高优先驰援」（原「自定义驰援」，20）= 驰援名单(cat2_list)里的武将 + 他的驰援
# 「未录入归属信物」（25，2026-12-25 用户口径）= 归属武将名下在模板库里一张图标都没有的信物，
#   排在普通驰援(30)和录入了但没拿过的普通信物(50)之前；仍受黑名单(90)/已拿过(80)拦截。
#
# **动态降级**（用户明确要求）：某个武将的高优先信物已经拿到手 → 他不再是
#   「高优先信物」档，他的信物回落到普通「信物」档（50），于是
#     · 他页内不再优先点信物；
#     · 选人顺位也自动往后掉（选人顺位 = 他身上「还能拿的最好一档」）。
#   两个名单都在、但两边都拿过的，就只剩 资助/武将牌/并肩作战 可拿，自然排在最后。
#
# 历史坑（别再回退）：以前按「在 cat1 还是 cat2」分三套顺序 + 范增特例 +
#   单人物页另一套，一共 6 套互相打架，才会出现「鲁肃该拿驰援却去点信物」。
#   现在**只有这一个函数**：`_reward_prio()` 算出每一档的分，别处一律排序，不许再写死顺序。
# 2026-12-24 用户口径：龙且与范增的「驰援」高于所有武将信物（含高优先信物 10 / 普通信物 50）。
# 分设为 8：仅次于李斯本局首次资助(5)，高于高优先信物(10)；仍受黑名单(90)和已拿过(80)约束。
# 2026-12-26 用户口径补回（「范增不是必须在龙且前面拿吗」）：
#   范增的驰援必须先于龙且拿到。两人同屏一律先范增（名单顺序 + 档位 1<2 双保险）；
#   范增的驰援还没到手时，龙且的驰援不占 8 分顶档 → 按 41（资助 40 之后、信物 50 之前）排，
#   等范增拿到后龙且才恢复 8 分。这就是注释里提到的旧「范增特例」，别再去掉。
CHIYUAN_TOP_XINWU = ("范增", "龙且")
CHIYUAN_NEED_FIRST = {"龙且": "范增"}   # 驰援拿到前者(值)之前，后者(键)的驰援不占 8 分顶档


PRIO_TOP_CHIYUAN = 8     # 龙且/范增驰援（高于一切信物）


PRIO_XINWU_UNRECORDED = 25  # 未录入归属信物（归属武将名下无模板图标，在普通驰援之前）


_xinwu_rec_owners_cache = {"ts": 0.0, "owners": frozenset()}


def _xinwu_recorded_owners():
    """已入库模板图标覆盖到的归属武将集合（按模板文件名查 XINWU_OWNER 归属，2 秒缓存）。

    同一武将多个名字键（如萧何《九章律》/九章律）只要有一张对应图标入库就算「已录入」。
    """
    now = time.time()
    if now - _xinwu_rec_owners_cache["ts"] < 2.0:
        return _xinwu_rec_owners_cache["owners"]
    try:
        stems = [f[:-4] for f in os.listdir(XINWU_TPL_DIR) if f.endswith(".png")]
    except Exception:
        stems = []
    bare_map = {}
    for k, v in XINWU_OWNER.items():
        bare_map.setdefault(k.strip("《》"), v)
    owners = set()
    for t in stems:
        hero = XINWU_OWNER.get(t) or bare_map.get(t.strip("《》")) or _shop_xinwu_owner(t)
        if hero:
            owners.add(_norm_hero(_hero_alias(hero)))
    frozen = frozenset(owners)
    _xinwu_rec_owners_cache.update({"ts": now, "owners": frozen})
    return frozen


def _xinwu_owner_unrecorded(name) -> bool:
    """以归属武将为标识：该归属武将名下没有任何已入库的模板图标 → True。"""
    h = _norm_hero(_hero_alias(name))
    return bool(h) and h not in _xinwu_recorded_owners()


# 2026-12-24 用户新增口径（空位最终定为 3 个）：「如果持有吕布信物，背包留下 3 个空格子」。
# 只要本局持有吕布信物在背包，背包目标空位持续保持 3 格（旧逻辑只在刚拿到吕布那轮留 3 格，后续又被塞满）：
#   · 地图主页左下角直接读「背包 N/M」，空位 ≥3 不开面板（零打扰）；
#   · 空位 <3 时触发信物收纳开面板，把非 cat1 信物挪去仓库补回 3 格；
#   · 吕布信物本身与十常侍西园账簿一样受保护，永不挪仓库。
STASH_LVBU_HERO = "吕布"


STASH_HOLD_LVBU_RESERVE = 3


_stash_lvbu_in_bag = [False]      # 本局背包里已知持有吕布信物（由到手记录 + 背包扫格确认/修正）


_stash_lvbu_due_flag = [False]    # probe 因「持有吕布且地图读得空位<3」置位，通知 stash_xinwu 执行整理


_stash_lvbu_topup_floor = [None]  # 本层已做过一次吕布补空位的层数（防「名单内满包腾不出」导致每层反复开关背包）


_stash_lvbu_at_first = [False]    # 已确认吕布信物就在背包第一格 (817,163)（未确认时每层最多开包归位一次）


_stash_map_free_cache = {"ts": 0.0, "free": None}


def _xinwu_names_of_hero(hero: str) -> list[str]:
    """按归属武将反查代表信物名（用于直接查看「拿到过/持有哪些信物」）。"""
    h = _norm_hero(hero)
    names = [k for k, v in XINWU_OWNER.items() if _norm_hero(v) == h]
    if h == "十常侍" and not names:
        names = ["西园账簿"]
    return names


def _xinwu_holdings_snapshot() -> list[dict]:
    """直接读账本返回本局拿到过的信物列表（不落盘、不开背包、零识别开销）。"""
    with _xinwu_stash_lock:
        heroes = list(_xinwu_obtained)
    out = []
    for h in heroes:
        out.append({"hero": h, "xinwu": _xinwu_names_of_hero(h)})
    return out


# 信物图标模板库（图标 -> 信物名，配合 XINWU_OWNER 查归属，加速整理背包少长按）
# 模板取 1280x720 逻辑分辨率下格子中心 48x48（half=24）内框：
# 实测避开 ±35 外框与金框光晕后，选中/未选中自配 >=0.90、跨物品互配 <=0.25。
XINWU_TPL_DIR = os.path.normpath(os.path.join(CONFIG_DIR, "..", "resource", "xinwu_tpl"))


XINWU_TPL_HALF = 24


XINWU_TPL_MIN_SCORE = 0.80


XINWU_TPL_MIN_MARGIN = 0.08


def _adb_config_from_profile():
    """从 studio/profile.json 读实际配置的 adb_path / serial（MuMu 装在其它盘时也能找到）。"""
    try:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        pp = os.path.join(root, "studio", "profile.json")
        if os.path.exists(pp):
            with open(pp, encoding="utf-8") as f:
                dev = (json.load(f).get("device") or {})
            return str(dev.get("adb_path") or "").strip(), str(dev.get("serial") or "").strip()
    except Exception:
        pass
    return "", ""


def _adb_candidate_paths():
    import shutil
    prof_adb, _ = _adb_config_from_profile()
    paths = ([prof_adb] if prof_adb else []) + list(_ADB_CANDIDATES)
    w = shutil.which("adb")
    if w:
        paths.append(w)
    seen, out = set(), []
    for p in paths:
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _xinwu_tpl_items():
    """按需加载 resource/xinwu_tpl/*.png；目录里增删文件或改动时间变化会自动重载。"""
    try:
        files = sorted(f for f in os.listdir(XINWU_TPL_DIR) if f.endswith(".png"))
    except Exception:
        return {}
    sig = []
    for f in files:
        p = os.path.join(XINWU_TPL_DIR, f)
        try:
            sig.append((f, os.path.getmtime(p), os.path.getsize(p)))
        except OSError:
            continue
    sig = tuple(sig)
    if _xinwu_tpl_cache["sig"] != sig:
        items = {}
        for f, _mt, _sz in sig:
            p = os.path.join(XINWU_TPL_DIR, f)
            try:
                im = cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)
                if im is not None and im.shape[:2] == (XINWU_TPL_HALF * 2, XINWU_TPL_HALF * 2):
                    items[f[:-4]] = im
            except Exception:
                continue
        _xinwu_tpl_cache["items"] = items
        _xinwu_tpl_cache["sig"] = sig
    return _xinwu_tpl_cache["items"]


def _xinwu_patch_usable(im, x, y):
    """该格裁片能不能用来认图/存模板：非空格(std>20)，且没被长按弹出的黑底详情框盖住。
    实测：真图标 48x48 黑底(max<50)占比 0.001~0.086，被详情框盖住的格子占比 >0.7。"""
    if im is None:
        return False
    h = XINWU_TPL_HALF
    ih, iw = im.shape[:2]
    if x - h - 7 < 0 or y - h - 7 < 0 or x + h + 7 > iw or y + h + 7 > ih:
        return False
    p = im[y - h:y + h, x - h:x + h]
    if p.size == 0 or float(p.std()) <= 20:
        return False
    return float((p.max(axis=2) < 50).mean()) < 0.25


def _xinwu_match_slot(im, x, y):
    """模板匹配格子图标，返回 (标准信物名, 分数)；不够确定或被遮挡返回 ('', 最高分)。"""
    if im is None:
        return "", 0.0
    if im.shape[:2] != (720, 1280):
        im = cv2.resize(im, (1280, 720), interpolation=cv2.INTER_AREA)
    if not _xinwu_patch_usable(im, x, y):
        return "", 0.0
    tpls = _xinwu_tpl_items()
    if not tpls:
        return "", 0.0
    h = XINWU_TPL_HALF
    win = im[y - h - 6:y + h + 6, x - h - 6:x + h + 6]
    best_name, best_s = "", 0.0
    scores = []
    for name, tpl in tpls.items():
        r = cv2.matchTemplate(win, tpl, cv2.TM_CCOEFF_NORMED)
        # 只允许峰值中心偏离格子中心 <=3px（r 尺寸 13x13，中心在 [6,6]），避开详情条边缘峰
        s = float(r[3:10, 3:10].max())
        scores.append((s, name))
        if s > best_s:
            best_s, best_name = s, name
    scores.sort(reverse=True)
    runner = next((s for s, n in scores if n != best_name), 0.0)
    if best_s >= XINWU_TPL_MIN_SCORE and (best_s >= 0.93 or best_s - runner >= XINWU_TPL_MIN_MARGIN):
        return best_name, best_s
    return "", best_s


def _xinwu_canon_name(raw):
    """归一长按 OCR 读到的信物名：优先对回 XINWU_OWNER 标准键；表里没有的按严格格式收原名入库。"""
    t = (raw or "").replace(" ", "").strip()
    if not t:
        return ""
    if t in XINWU_OWNER:
        return t
    if "西园" in t and "西园帐薄" in XINWU_OWNER:
        return "西园帐薄"
    bare = t.strip("《》")
    for k in XINWU_OWNER:
        if k.strip("《》") == bare:
            return k
    # 2026-12-25：XINWU_OWNER 偶有漏收（如曾漏掉的囊中锥），严格满足详情框读名格式也允许存模板，
    # 避免同一格每 10 层反复白长按；归属仍由 _shop_xinwu_owner 决定，查不到归属就不会被误挪。
    if (2 <= len(t) <= 8 and t not in STASH_RARITY
            and not any(w in t for w in STASH_RARITY)
            and re.fullmatch(r"[一-龥《》]+", t)):
        return t
    return ""


def _xinwu_save_template(im0, x, y, raw_name, context=None):
    """长按读名成功后，用干净内框自动补一个模板（名单内归一标准键，名单外严格格式收原名）。"""
    canon = _xinwu_canon_name(raw_name)
    if not canon:
        return False
    src = im0
    if src is not None and src.shape[:2] != (720, 1280):
        src = cv2.resize(src, (1280, 720), interpolation=cv2.INTER_AREA)
    if not _xinwu_patch_usable(src, x, y):
        # 长按前这格被上一个详情框挡住了；长按后本格自身不会被自己的详情框挡住，重抓一张补裁
        src = _grab(context) if context is not None else None
        if src is not None and src.shape[:2] != (720, 1280):
            src = cv2.resize(src, (1280, 720), interpolation=cv2.INTER_AREA)
    if not _xinwu_patch_usable(src, x, y):
        return False
    try:
        os.makedirs(XINWU_TPL_DIR, exist_ok=True)
        p = os.path.join(XINWU_TPL_DIR, f"{canon}.png")
        if os.path.exists(p):
            return False
        h = XINWU_TPL_HALF
        crop = src[y - h:y + h, x - h:x + h]
        cv2.imencode(".png", crop)[1].tofile(p)
        _xinwu_tpl_cache["sig"] = None   # 触发下次重载
        if canon not in XINWU_OWNER:
            print(f"[XinwuTpl] 名单外新信物入库：{canon}（不在 XINWU_OWNER，归属待补），"
                  f"当前库 {len(_xinwu_tpl_items())} 件")
        else:
            print(f"[XinwuTpl] 新模板入库：{canon}（归属 {_shop_xinwu_owner(canon) or '?'}），"
                  f"当前库 {len(_xinwu_tpl_items())} 件")
        return True
    except Exception as e:
        print(f"[XinwuTpl] 保存模板失败 {canon}: {e}")
        return False


# 名单外漏收信物待补归属登记（2026-12-25 用户定稿）：
#   自动发现 XINWU_OWNER 和补充 CSV 里都没有的信物时，除存模板外还要自动登记到 CSV 顶部，
#   留空「归属武将」等用户补充；sidecar JSON 作为权威队列，防止 CSV 被 Excel 占用或覆盖丢记录。
XINWU_PENDING_JSON = os.path.normpath(os.path.join(
    CONFIG_DIR, "..", "resource", "xinwu_pending_owner.json"))


XINWU_PENDING_CSV = os.path.normpath(os.path.join(
    CONFIG_DIR, "..", "信物对照表_补充模板.csv"))


_xinwu_pending_mem_ready = [False]


_xinwu_pending_lock_warn = [0.0]


def _xinwu_is_table_name(t):
    """t（含书名号变体/西园别名）是否已在 XINWU_OWNER 中。"""
    s = (t or "").replace(" ", "").strip()
    if not s:
        return False
    if "西园" in s:
        return True
    bare = s.strip("《》")
    return any(s == k or bare == k.strip("《》") for k in XINWU_OWNER)


def _xinwu_owner_for_name(t):
    bare = (t or "").strip("《》")
    for k, v in XINWU_OWNER.items():
        if t == k or bare == k.strip("《》"):
            return v
    return ""


def _xinwu_auto_name_ok(nm):
    """自动补录前的信物名干净度校验：防止把「信物」「史诗品质」等 OCR 噪声写进归属表。"""
    s = (nm or "").replace(" ", "").strip()
    bare = s.strip("《》")
    if not (1 <= len(bare) <= 7):
        return False
    if any(w in s for w in ("信物", "品质", "稀有", "史诗", "传说", "精良", "普通", "非凡",
                            "长按", "详情", "关闭", "赠礼", "操作")):
        return False
    return all(("一" <= ch <= "龥") or ch in "·《》" for ch in s)


def _xinwu_register_owner(xw_name, hero_name, source="自动识别补录"):
    """直接把「信物名 → 归属武将」补进 XINWU_OWNER（立即生效）、sidecar JSON（重启持久）和补充 CSV。

    返回 True=本次新录入或补齐，False=参数无效或已有不同归属未改动。
    """
    nm = (xw_name or "").replace(" ", "").strip()
    hero = (hero_name or "").strip()
    if not nm or not hero or not _xinwu_auto_name_ok(nm):
        return False
    exist = _xinwu_owner_for_name(nm)
    if exist and _norm_hero(exist) != _norm_hero(hero):
        print(f"[XinwuTpl] 「{nm}」已有归属「{exist}」，与本次「{hero}」不同，不自动覆盖（保留原归属）")
        return False
    XINWU_OWNER[nm] = hero

    # 1) sidecar JSON 持久化（重载/重启自动合并）
    data = {}
    try:
        if os.path.exists(XINWU_AUTO_OWNER_JSON):
            d = json.load(open(XINWU_AUTO_OWNER_JSON, encoding="utf-8"))
            if isinstance(d, dict):
                data = d
        data[nm] = hero
        os.makedirs(os.path.dirname(XINWU_AUTO_OWNER_JSON), exist_ok=True)
        tmpj = XINWU_AUTO_OWNER_JSON + ".tmp_agent"
        with open(tmpj, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmpj, XINWU_AUTO_OWNER_JSON)
    except Exception as e:
        print(f"[XinwuTpl] 写自动归属 JSON 失败 {nm}（内存已生效）: {e}")

    # 2) 从待补队列移除
    try:
        if os.path.exists(XINWU_PENDING_JSON):
            pend = json.load(open(XINWU_PENDING_JSON, encoding="utf-8"))
            if isinstance(pend, list):
                left = [it for it in pend if not (isinstance(it, dict) and (it.get("name") or "").strip() in (nm, nm.strip("《》")))]
                if len(left) != len(pend):
                    tmpp = XINWU_PENDING_JSON + ".tmp_agent"
                    with open(tmpp, "w", encoding="utf-8") as f:
                        json.dump(left, f, ensure_ascii=False, indent=2)
                    os.replace(tmpp, XINWU_PENDING_JSON)
    except Exception as e:
        print(f"[XinwuTpl] 清理待补队列失败 {nm}: {e}")

    # 3) 同步 CSV：已有行填上归属并标已录入；没有则追加到表尾「现有记录」区并更新计数
    import csv
    try:
        rows = []
        if os.path.exists(XINWU_PENDING_CSV):
            with open(XINWU_PENDING_CSV, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.reader(f))
        hit = False
        for r in rows[1:]:
            if len(r) >= 2 and (r[1] or "").strip() in (nm, nm.strip("《》")):
                while len(r) < 4:
                    r.append("")
                r[0] = "已录入"
                r[2] = hero
                tag = r[3] if "【" in r[3] else ""
                r[3] = (tag + " " if tag else "") + f"已自动录入 XINWU_OWNER（归属 {hero}，{source}）"
                hit = True
        if not hit:
            rows.append(["", nm, hero, f"{source}自动补录"])
        # 更新表尾计数标签
        in_bottom = False
        bottom_cnt = 0
        for r in rows:
            if r and r[0].startswith("---- 以下为现有"):
                in_bottom = True
                continue
            if in_bottom and len(r) > 1 and (r[1] or "").strip():
                bottom_cnt += 1
        for r in rows:
            if r and r[0].startswith("---- 以下为现有"):
                r[0] = f"---- 以下为现有 {bottom_cnt} 条记录（不改可整段忽略） ----"
                break
        tmpc = XINWU_PENDING_CSV + ".tmp_agent"
        with open(tmpc, "w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows(rows)
        os.replace(tmpc, XINWU_PENDING_CSV)
    except Exception as e:
        print(f"[XinwuTpl] 自动补录写 CSV 失败 {nm}（内存与 JSON 已生效，CSV 暂被占用时下次补写）: {e}")

    # 让赠礼页 CSV 缓存立即失效重读，避免刚录完又被当成「不在 CSV 归属武将列」
    if "_GIFT_CSV_OWNERS_CACHE" in globals():
        _GIFT_CSV_OWNERS_CACHE["mtime"] = None

    print(f"[XinwuTpl] ★ 已自动补录归属：「{nm}」→「{hero}」（{source}），"
          f"本局立即生效（背包长按/商店认名、表格查重；后续背包图标模板入库后自动退出 25 分档），并已落盘持久保存")
    return True


def _xinwu_sync_pending_csv(pending):
    """把 sidecar 待补名单同步进补充 CSV 顶部填写区；已进 XINWU_OWNER 的自动行标「已录入」。返回剩余待补列表。"""
    import csv
    tag_mark = "【自动补库发现】"
    rows = []
    if os.path.exists(XINWU_PENDING_CSV):
        with open(XINWU_PENDING_CSV, "r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
    if not rows:
        rows = [["操作(新增/修改/删除/留空不改)", "信物名(游戏内标准名)",
                 "归属武将(游戏内名)", "备注(可选,我录入时会忽略)"]]

    remain = [it for it in pending if not _xinwu_is_table_name(it.get("name", ""))]
    remain_names = {it["name"] for it in remain}

    # 1) 自动添加的行若现已进表，标已录入并从待补队列移除
    changed_rows = False
    for r in rows[1:]:
        if len(r) < 4 or tag_mark not in r[3]:
            continue
        nm = r[1].strip() if len(r) > 1 else ""
        if nm and _xinwu_is_table_name(nm):
            r[0] = "已录入"
            if not r[2].strip():
                r[2] = _xinwu_owner_for_name(nm)
            r[3] = tag_mark + " 已录入 XINWU_OWNER（归属 " + r[2] + "）"
            changed_rows = True

    # 2) 找出 CSV 里已有的信物名（避免重复插入），收集待插入行
    existing_names = {(r[1] or "").strip() for r in rows[1:] if len(r) > 1 and (r[1] or "").strip()}
    new_rows = []
    for it in remain:
        nm = it["name"]
        if nm in existing_names:
            continue
        rar = ("稀有度：" + it["rarity"] + "；") if it.get("rarity") else ""
        new_rows.append(["新增", nm, "",
                         tag_mark + rar + f"首次于 {it.get('ts', '')} 自动补库发现，待补归属武将"])
    if new_rows:
        # 单独放在「自动发现的漏收信物」小标题区块下，不与顶部手填新增行混在一起
        sec_title = "---- 自动发现的漏收信物（在「归属武将」列填好后发给助手录入） ----"
        sec_idx = None
        for idx, r in enumerate(rows):
            if r and r[0].startswith("---- 自动发现的漏收信物"):
                sec_idx = idx
                break
        if sec_idx is None:
            ins_idx = len(rows)
            for idx, r in enumerate(rows):
                first = r[0] if r else ""
                if idx >= 1 and first.startswith("---- 以下为现有"):
                    ins_idx = idx
                    break
            rows[ins_idx:ins_idx] = [[sec_title, "", "", ""]]
            sec_idx = ins_idx
        rows[sec_idx + 1:sec_idx + 1] = new_rows
        changed_rows = True

    if not changed_rows:
        return remain
    tmp = XINWU_PENDING_CSV + ".tmp_agent"
    try:
        with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows(rows)
        os.replace(tmp, XINWU_PENDING_CSV)
        return remain
    except OSError as e:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        now = time.time()
        if now - _xinwu_pending_lock_warn[0] > 60:
            _xinwu_pending_lock_warn[0] = now
            print(f"[XinwuTpl] 补充 CSV 暂不可写（可能被 Excel 打开占用），已先记入 "
                  f"xinwu_pending_owner.json，稍后自动补写 CSV：{e}")
        return remain


def _xinwu_maybe_record_off_table(raw_name, rarity="", source="", context=None, img=None):
    """若名字不在 XINWU_OWNER（漏收新信物），持久化到待补队列并同步 CSV。

    2026-12-25 用户口径调整：本函数只负责「表外信物名登记」，不再在背包里截图；
    截图改到「选人页选中不在 CSV 归属武将列里的武将 → 点进赠礼详情页」时触发。
    context/img 参数保留以兼容原调用点。
    """
    t = (raw_name or "").replace(" ", "").strip()
    if not t or _xinwu_is_table_name(t):
        return
    if not _xinwu_pending_mem_ready[0]:
        try:
            if os.path.exists(XINWU_PENDING_JSON):
                data = json.load(open(XINWU_PENDING_JSON, encoding="utf-8"))
                if isinstance(data, list):
                    for it in data:
                        if isinstance(it, dict) and it.get("name"):
                            _xinwu_pending_mem.add(it["name"])
        except Exception:
            pass
        _xinwu_pending_mem_ready[0] = True

    pending = []
    try:
        if os.path.exists(XINWU_PENDING_JSON):
            data = json.load(open(XINWU_PENDING_JSON, encoding="utf-8"))
            if isinstance(data, list):
                pending = [it for it in data if isinstance(it, dict) and it.get("name")]
    except Exception:
        pending = []

    now_txt = time.strftime("%Y-%m-%d %H:%M:%S")
    entry = next((it for it in pending if it.get("name") == t), None)
    is_new = entry is None
    if is_new:
        entry = {"name": t, "rarity": rarity or "", "ts": now_txt}
        if source:
            entry["source"] = source
        pending.append(entry)
        _xinwu_pending_mem.add(t)
    else:
        if rarity and not entry.get("rarity"):
            entry["rarity"] = rarity

    remain = _xinwu_sync_pending_csv(pending)
    # 已进表的从 sidecar 队列里清掉，保持队列干净
    try:
        os.makedirs(os.path.dirname(XINWU_PENDING_JSON), exist_ok=True)
        tmpj = XINWU_PENDING_JSON + ".tmp_agent"
        with open(tmpj, "w", encoding="utf-8") as f:
            json.dump(remain, f, ensure_ascii=False, indent=2)
        os.replace(tmpj, XINWU_PENDING_JSON)
    except Exception as e:
        print(f"[XinwuTpl] 写待补名单 JSON 失败 {t}: {e}")

    if is_new:
        print(f"[XinwuTpl] 名单外新信物「{t}」（{rarity or '品质未知'}）尚未录入对照表，"
              f"已登记到 CSV 待你补归属武将")


# 赠礼详情页自动补录：选中武将名不在补充 CSV「归属武将」列时，只读 OCR「获得XXX」直接补录归属（不截图留档）
_GIFT_CSV_OWNERS_CACHE = {"mtime": None, "names": set(), "xinwu": set()}


_GIFT_HERO_SHOT_TS = {}          # 归一武将名 -> 上次尝试自动补录时间戳（60 秒节流，新一局清空）


def _gift_csv_tables():
    """读取补充 CSV 的「归属武将」列和「信物名」列（按 mtime 缓存，返回两个集合）。"""
    try:
        mt = os.path.getmtime(XINWU_PENDING_CSV)
    except OSError:
        mt = None
    if _GIFT_CSV_OWNERS_CACHE["mtime"] == mt and _GIFT_CSV_OWNERS_CACHE["names"]:
        return _GIFT_CSV_OWNERS_CACHE["names"], _GIFT_CSV_OWNERS_CACHE.get("xinwu", set())
    names, xinwu_names = set(), set()
    if mt is not None:
        import csv
        try:
            with open(XINWU_PENDING_CSV, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.reader(f))
            owner_col, xw_col = 2, 1
            for r in rows[:3]:
                for i, c in enumerate(r):
                    if "归属武将" in (c or ""):
                        owner_col = i
                    if "信物名" in (c or ""):
                        xw_col = i
            for r in rows:
                if len(r) > owner_col:
                    raw = (r[owner_col] or "").strip()
                    if raw and not raw.startswith("----") and "归属武将" not in raw:
                        names.add(raw)
                        names.add(_norm_hero(raw))
                        names.add(_norm_hero(_hero_alias(raw)))
                if len(r) > xw_col:
                    xraw = (r[xw_col] or "").strip()
                    if xraw and not xraw.startswith("----") and "信物名" not in xraw:
                        xinwu_names.add(xraw)
                        xinwu_names.add(xraw.strip("《》"))
        except Exception as e:
            print(f"[GiftShot] 读取补充 CSV 异常（本次沿用空集合）: {e}")
    _GIFT_CSV_OWNERS_CACHE.update({"mtime": mt, "names": names, "xinwu": xinwu_names})
    return names, xinwu_names


def _gift_csv_owner_names():
    """补充 CSV「归属武将(游戏内名)」列归一化名集合。"""
    return _gift_csv_tables()[0]


def _gift_find_xinwu_row(context):
    """在详情页奖励栏里找「信物」那一行，返回 (文字, box=(x,y,w,h))；找不到返回 None。"""
    for t, b in _all_ocr(context, GIFT_REWARD_ROI):
        if "信物" in (t or ""):
            return t, b
    return None


def _gift_parse_gain_name(items, label_box):
    """纯函数：从「信物」标签附近的 OCR 结果里解析「获得XXX」中的信物名（去「获得」前缀）。"""
    bx, by, bw, bh = [float(v) for v in label_box]
    cands = []
    for t, b in items or []:
        s = (t or "").replace(" ", "").strip()
        if not s or "获得" not in s:
            continue
        x, y, w, h = [float(v) for v in b]
        cy = y + h / 2.0
        # 必须在「信物」标签下方紧贴的第一行（标签 y≈183、获得行 y≈215），且左缘与标签对齐
        if cy < by + bh * 0.45 or y > by + bh + 42:
            continue
        if x < bx - 30 or x > bx + 80:
            continue
        nm = s.split("获得", 1)[1]
        if not nm:
            # 「获得」和信物名被 OCR 拆成两个框：找同一行右侧紧邻的短中文串拼接
            best = None
            for t2, b2 in items or []:
                s2 = (t2 or "").replace(" ", "").strip()
                if not s2 or "获得" in s2:
                    continue
                x2, y2, w2, h2 = [float(v) for v in b2]
                gap = x2 - (x + w)
                if abs((y2 + h2 / 2.0) - cy) <= 12 and -4 <= gap <= 20 and x2 <= bx + 170:
                    if best is None or gap < best[0]:
                        best = (gap, s2)
            if best:
                nm = best[1]
        nm = nm.strip("《》\"'“”‘’「」『』[]【】（）()，。、；;：:！!？?|丨-—_ \t")
        if not nm or "枚" in nm or re.match(r"^\d", nm):
            continue
        cands.append((y, nm, s))
    if not cands:
        return "", ""
    cands.sort(key=lambda it: it[0])
    return cands[0][1], cands[0][2]


def _gift_read_gain_xinwu_name(context, xinwu_hit):
    """只读 OCR「信物」下方的「获得XXX」文本，返回 (信物名, 原始获得文本)。

    绝不点击/长按「信物」行——赠礼页短按或原地 swipe 都可能被游戏当成领取奖励而直接退出页面。
    先试 _ocr_up 放大识别，读不到再用 _all_ocr 原图兜底；两者都带有限高 ROI，不会串到下一行「并肩作战/驰援」。
    """
    _t, _b = xinwu_hit
    bx, by, bw, bh = [int(v) for v in _b]
    rx, ry = max(0, bx - 12), max(0, by - 4)
    rw, rh = 175, bh + 42
    roi = (rx, ry, rw, rh)
    items = []
    try:
        items = _ocr_up(context, roi, zoom_h=280)
    except Exception as e:
        print(f"[GiftShot] 「信物」下方放大 OCR 异常（稍后尝试原图兜底）: {e}")
    nm, raw = _gift_parse_gain_name(items, _b)
    if nm:
        return nm, raw
    try:
        items2 = _all_ocr(context, roi)
    except Exception:
        items2 = []
    nm, raw = _gift_parse_gain_name(items2, _b)
    if nm:
        return nm, raw
    merged = []
    for t, _ in list(items or []) + list(items2 or []):
        if t not in merged:
            merged.append(t)
    print(f"[GiftShot] 未从「信物」下方 OCR 出「获得XXX」文本，区域 {roi} 读到的文字: {' | '.join(merged)[:200]}")
    return "", ""


def _gift_maybe_shot_unlisted_hero(context, hero_name):
    """选中武将不在补充 CSV「归属武将」列 → 点进赠礼详情页后直接只读 OCR「信物」下方的「获得XXX」，自动补录归属。

    时机：调用点都在点击「XX赠礼」卡片之后、_try_rewards/_click_until_gone 点具体奖励之前。
    全程只做只读 OCR，不截图留档、不写截图索引，不点击、不长按、不领取；补录完成后流程照常由 _try_rewards 正常领取奖励。
    返回 True 表示归属已补录（或本就归该武将），False 表示未处理或未写入。
    """
    try:
        raw_clean = _clean_hero(hero_name).replace(" ", "")
        norm = _norm_hero(_hero_alias(hero_name))
        if not raw_clean:
            return False
        csv_names, csv_xinwu = _gift_csv_tables()
        if norm in csv_names or raw_clean in csv_names or _norm_hero(raw_clean) in csv_names:
            return False
        now = time.time()
        if now - _GIFT_HERO_SHOT_TS.get(norm, 0.0) < 60.0:
            return False

        # 1) 确认已点进赠礼详情页，并找到「信物」奖励行（没有信物行就没有信物名可查）
        xinwu_hit = None
        for _ in range(4):
            try:
                xinwu_hit = _gift_find_xinwu_row(context)
            except Exception:
                xinwu_hit = None
            if xinwu_hit:
                break
            time.sleep(0.4)
        if not xinwu_hit:
            print(f"[GiftAuto] 选中武将「{norm}」不在 CSV 归属武将列，但详情页未读到「信物」行，本次不处理")
            return False

        # 2) 直接 OCR「信物」下方的「获得XXX」（纯只读，无点击无长按）
        nm, gain_text = _gift_read_gain_xinwu_name(context, xinwu_hit)
        _GIFT_HERO_SHOT_TS[norm] = now

        # 3) 拿到干净信物名 → 直接自动补录「信物名 → 该武将」进对照表并立即生效（无需再问用户，不截图）
        nm_clean = (nm or "").strip()
        auto_ok = False
        if nm_clean and _xinwu_auto_name_ok(nm_clean):
            exist_owner = _xinwu_owner_for_name(nm_clean)
            if exist_owner and _norm_hero(exist_owner) == _norm_hero(norm):
                auto_ok = True
            else:
                auto_ok = _xinwu_register_owner(nm_clean, norm, source=f"赠礼页获得行OCR自动识别（武将 {norm}）")
        elif nm_clean:
            print(f"[GiftAuto] OCR 读出的「{nm_clean}」未通过信物名干净度校验，不自动写入对照表")

        print(f"[GiftAuto] 选中武将「{norm}」原不在 CSV 归属武将列 → 直接 OCR「信物」下方「{gain_text or '未识别'}」"
              f"→ 信物名「{nm_clean or '未拆出'}」，自动补录结果={'成功/已有' if auto_ok else '未写入'}"
              f"（归属「{_xinwu_owner_for_name(nm_clean) or '无'}」）")
        return bool(auto_ok)
    except Exception as e:
        print(f"[GiftAuto] 赠礼详情页只读识别异常: {type(e).__name__}: {e}")
        return False


# 信物图标模板补库（第一阶段，2026-12-25 用户定稿）：
#   每前进 10 层在地图页触发一轮，只扫「背包+仓库里模板库还不认识的信物」；
#   已入库格子靠实时图案模板匹配毫秒级跳过（不点、不长按、不弹详情框，也不怕格子挪过位置）；
#   不设入库件数上限，只设 30 秒总时间兜底：到点立即停止长按，关面板回地图页让任务继续前进。
XINWU_LIB_SCAN_GAP = 10


XINWU_LIB_SCAN_BUDGET = 30.0


_xinwu_lib_scan_due = [False]           # probe 置位，StashXinwu.run 消费


_xinwu_lib_scan_floor = [None]          # 上次触发补扫时的层数


def _xinwu_lib_scan_need_template(img, x, y) -> bool:
    """这一格是否需要长按补库：有物品 + 未被详情框黑底遮挡 + 模板库暂未认出。"""
    if not _cell_filled(img, x, y):
        return False
    if not _xinwu_patch_usable(img, x, y):
        return False
    tname, _s = _xinwu_match_slot(img, x, y)
    return not tname


def _xinwu_scan_unknown_templates(context, adb, serial, budget=XINWU_LIB_SCAN_BUDGET):
    """只扫未入库信物图标的补库流程（自带 30 秒硬预算；背包格 + 仓库当前页逐屏向下翻）。"""
    t0 = time.time()
    deadline = t0 + float(budget)
    try:
        before_names = set(_xinwu_tpl_items().keys())
    except Exception:
        before_names = set()
    reason = "扫完全部可见仓库页"

    def _over_time():
        return time.time() >= deadline

    try:
        # 1) 背包格（位置固定，不用滚动；模板认识的格子直接跳过）
        for y in _bag_rows():
            for x in STASH_BAG_COLS:
                if _over_time():
                    reason = "达到时间上限"
                    return
                img = _grab(context)
                if img is None or not _xinwu_lib_scan_need_template(img, x, y):
                    continue
                # tries=1：只长按一轮，读不出留给下个 10 层，绝不在一格上反复重试拖时间
                _stash_read_name(context, adb, serial, x, y, tries=1)

        # 2) 仓库：先滚回顶部，从第 1 屏起逐屏扫；当前屏未满 18 格说明后面没有，直接结束
        for _ in range(2):
            if _over_time():
                reason = "达到时间上限"
                return
            _stash_scroll_box(adb, serial, to_top=True)
            time.sleep(0.5)

        box_cells = [(x, y) for y in STASH_BOX_ROWS for x in STASH_BOX_COLS]
        for page in range(STASH_BOX_PAGES + 1):
            if _over_time():
                reason = "达到时间上限"
                break
            img = _grab(context)
            if img is None:
                reason = "抓图失败收工"
                break
            filled_cnt = sum(1 for x, y in box_cells if _cell_filled(img, x, y))
            if filled_cnt == 0:
                reason = f"仓库第 {page + 1} 屏为空，无更多信物"
                break
            miss_seq = 0
            bail_pages = False
            for x, y in box_cells:
                if _over_time():
                    reason = "达到时间上限"
                    bail_pages = True
                    break
                im2 = _grab(context)
                if im2 is None or not _xinwu_lib_scan_need_template(im2, x, y):
                    continue
                nm = _stash_read_name(context, adb, serial, x, y, tries=1)
                if nm:
                    miss_seq = 0
                else:
                    miss_seq += 1
                    # 沿用历史教训：翻页后列表常弹不出详情条，连续读不出就别白等 3 秒/格
                    if miss_seq >= 4:
                        print(f"[XinwuLib] 仓库第 {page + 1} 屏连续 {miss_seq} 格读不出名字，本轮提前收工")
                        reason = "连续多格读不出名字收工"
                        bail_pages = True
                        break
            if bail_pages or filled_cnt < len(box_cells):
                if not bail_pages:
                    reason = f"仓库第 {page + 1} 屏未满，已到底"
                break
            # 当前屏满 18 格且预算还够 → 往下翻一屏；翻不动（有选中框残留等）就直接收工，不反复重开面板
            before_sw = _grab(context)
            _stash_scroll_box(adb, serial)
            time.sleep(0.8)
            after_sw = _grab(context)
            if (before_sw is not None and after_sw is not None
                    and not _stash_img_moved(before_sw, after_sw)):
                print("[XinwuLib] 仓库列表翻页未滚动，本轮先收工（下个 10 层再补）")
                reason = "仓库翻页未滚动收工"
                break
    finally:
        try:
            now_names = set(_xinwu_tpl_items().keys())
        except Exception:
            now_names = set(before_names)
        added = sorted(now_names - before_names)
        cost = time.time() - t0
        print(f"[XinwuLib] 本轮补库结束（{reason}）：耗时 {cost:.1f}s（预算 {budget:.0f}s），"
              f"新入库 {len(added)} 件{f'：' + '、'.join(added) if added else ''}；"
              f"模板库现有 {len(now_names)} 件")


def _stash_lvbu_mark_held(val: bool) -> None:
    with _xinwu_stash_lock:
        _stash_lvbu_in_bag[0] = bool(val)


def _stash_lvbu_held() -> bool:
    """当前是否应视为「持有吕布信物在背包」（内存确认标记 + 本层待确认队列里的吕布）。"""
    with _xinwu_stash_lock:
        if _stash_lvbu_in_bag[0]:
            return True
        return any(_norm_hero(n) == STASH_LVBU_HERO for n in _xinwu_stash)


STASH_XIAOHE_HERO = "萧何"


_stash_xiaohe_in_bag = [False]          # 本局背包内已知持有萧何信物（到手记录 + 背包扫格确认/修正）


_xiaohe_resample = {"pending": False, "tries": 0, "last_try": 0.0, "reason": "", "old_speed": None}


def _stash_xiaohe_mark_held(val: bool) -> None:
    with _xinwu_stash_lock:
        _stash_xiaohe_in_bag[0] = bool(val)


def _stash_xiaohe_held() -> bool:
    """当前背包是否视为持有萧何信物（背包内确认标记 + 本层待确认队列里的萧何）。"""
    with _xinwu_stash_lock:
        if _stash_xiaohe_in_bag[0]:
            return True
        return any(_norm_hero(n) == STASH_XIAOHE_HERO for n in _xinwu_stash)


def _xiaohe_anomaly_shot(context, tag: str, reason: str) -> None:
    """萧何信物保 3 格触发重记出现异常时自动截图留档（等用户判断怎么改逻辑），不中断流程。"""
    try:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        out_dir = os.path.join(root, "工作区", "异常截图")
        os.makedirs(out_dir, exist_ok=True)
        img = _grab(context)
        if img is None:
            print(f"[XiaoHe] ⚠ 异常（{reason}）但截图获取失败")
            return
        safe_tag = re.sub(r"[^\w一-龥-]", "_", str(tag or "anomaly"))[:40]
        fname = time.strftime(f"xiaohe_{safe_tag}_%Y%m%d_%H%M%S") + f"_{int(time.time() * 1000) % 1000:03d}.jpg"
        path = os.path.join(out_dir, fname)
        cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 92])[1].tofile(path)
        print(f"[XiaoHe] 📷 异常截图已保存：{path}（{reason}）—— 先留档等你判断如何修改逻辑")
    except Exception as e:
        print(f"[XiaoHe] 异常截图保存失败: {type(e).__name__}: {e}")


def _map_bag_free_slots(context):
    """在地图主页左下角读「背包 N/M」（上面一行是背包、下面一行是仓库），返回空位数 M-N；读不到返回 None。"""
    now = time.time()
    if now - _stash_map_free_cache["ts"] < 6.0:
        return _stash_map_free_cache["free"]
    free = None
    try:
        items = _ocr_up(context, STASH_MAP_ROI, zoom_h=120)
        # 优先带「背包」前缀的一条
        for t, _b in items:
            compact = str(t or "").replace(" ", "")
            if "背包" in compact:
                m = re.search(r"背包[^\d]{0,4}(\d{1,3})\s*[/|｜]\s*(\d{1,3})", compact)
                if m:
                    free = int(m.group(2)) - int(m.group(1))
                    break
        # 兜底：OCR 把「背包」和「5/8」拆开时，取 ROI 内靠上（y 最小）的那组 N/M
        if free is None:
            ratios = []
            for t, b in items:
                m = re.search(r"(\d{1,3})\s*[/|｜]\s*(\d{1,3})", str(t or "").replace(" ", ""))
                if m and b is not None:
                    ratios.append((b[1] + b[3] / 2.0, int(m.group(1)), int(m.group(2))))
            if ratios:
                ratios.sort(key=lambda p: p[0])
                _cy, u, c = ratios[0]
                free = c - u
    except Exception as e:
        print(f"[Xinwu] 读地图背包格数异常：{e}")
        free = None
    _stash_map_free_cache["ts"] = now
    _stash_map_free_cache["free"] = free
    return free


def _stash_place_lvbu_first(context, adb, serial, tag="信物收纳"):
    """把背包里的吕布信物归位到第一格 (STASH_BAG_COLS[0], STASH_BAG_ROWS[0]) = (817,163)。

    安全设计：
      · 先读第一格名字，已是吕布信物直接返回，不重复搬；
      · 第一格为空：直接选中吕布格拖入第一格，并用实时格子占用校验落位；
      · 第一格被其它信物占用：借一个背包空格做中转（吕布→空格、原第一格物品→吕布原位、吕布→第一格），
        每步都用 _cell_filled 校验成功才走下一步，中途失败不会丢信物；
      · 背包一个空格都没有时跳过（不硬对调），本层不再反复尝试。
    """
    slot1 = (STASH_BAG_COLS[0], STASH_BAG_ROWS[0])
    try:
        img = _grab(context)
        if img is None:
            return False
        _u0, cap0, _f0 = _stash_bag_state(context)
        bag_cells = [(x, y) for y in _bag_rows(cap0 or STASH_BAG_CAP) for x in STASH_BAG_COLS]
        # 先清掉已变空格子的旧名字缓存，避免缓存位置漂移误判
        for pos in bag_cells:
            if not _cell_filled(img, pos[0], pos[1]):
                _stash_name_cache.pop(pos, None)

        if _cell_filled(img, slot1[0], slot1[1]):
            name1 = _stash_read_cached(context, adb, serial, slot1[0], slot1[1], _stash_name_cache)
            if name1 and _shop_xinwu_owner(name1) == STASH_LVBU_HERO:
                _stash_lvbu_at_first[0] = True
                print(f"[{tag}] 吕布信物「{name1}」已在背包第一格 {slot1} ✓")
                return True

        # 找吕布信物当前所在格：优先用仍有效的缓存位置，没有再逐格读
        lv_pos, lv_name = None, ""
        for pos in bag_cells:
            if pos == slot1 or not _cell_filled(img, pos[0], pos[1]):
                continue
            cached = _stash_name_cache.get(pos, "")
            if cached and _shop_xinwu_owner(cached) == STASH_LVBU_HERO:
                lv_pos, lv_name = pos, cached
                break
        if lv_pos is None:
            for pos in bag_cells:
                if pos == slot1 or not _cell_filled(img, pos[0], pos[1]):
                    continue
                nm = _stash_read_cached(context, adb, serial, pos[0], pos[1], _stash_name_cache)
                if nm and _shop_xinwu_owner(nm) == STASH_LVBU_HERO:
                    lv_pos, lv_name = pos, nm
                    break
        if not lv_pos:
            print(f"[{tag}] 当前可见背包格里没找到吕布信物（可能在仓库或超出可见屏），本轮暂不移动")
            return False
        if lv_pos == slot1:
            _stash_lvbu_at_first[0] = True
            return True

        def _move(src, dst):
            # 先点一下源格确保金色高亮选中态（长按读名后选中态可能在别的格子上）
            context.tasker.controller.post_click(src[0], src[1]).wait()
            time.sleep(_jitter(0.4))
            ok = _stash_drag(adb, serial, src[0], src[1], dst[0], dst[1])
            time.sleep(_jitter(1.3))
            im = _grab(context)
            if im is None:
                return False
            dst_filled = _cell_filled(im, dst[0], dst[1])
            src_filled = _cell_filled(im, src[0], src[1])
            return bool(ok and dst_filled and not src_filled)

        im_now = _grab(context)
        first_filled = bool(im_now is not None and _cell_filled(im_now, slot1[0], slot1[1]))
        ok_all = False
        if not first_filled:
            print(f"[{tag}] 吕布信物「{lv_name}」从 {lv_pos} → 第一格 {slot1}（第一格为空，直接拖入）")
            ok_all = _move(lv_pos, slot1)
            if ok_all:
                _stash_name_cache.pop(lv_pos, None)
                _stash_name_cache[slot1] = lv_name
        else:
            tmp = _stash_free_bag_slot(context, used=(slot1, lv_pos))
            if not tmp:
                print(f"[{tag}] 背包没有空余缓冲格可做换位中转，本轮吕布信物暂不置入第一格")
                return False
            other_name = _stash_name_cache.get(slot1, "")
            print(f"[{tag}] 第一格已有「{other_name or '其它信物'}」→ 经空格 {tmp} 三步换位把吕布信物「{lv_name}」放入第一格")
            ok1 = _move(lv_pos, tmp)
            if ok1:
                _stash_name_cache[tmp] = _stash_name_cache.pop(lv_pos, lv_name)
                ok2 = _move(slot1, lv_pos)
                if ok2:
                    if other_name:
                        _stash_name_cache[lv_pos] = other_name
                    _stash_name_cache.pop(slot1, None)
                    ok3 = _move(tmp, slot1)
                    ok_all = ok3
                    if ok_all:
                        _stash_name_cache.pop(tmp, None)
                        _stash_name_cache[slot1] = lv_name
                        if other_name:
                            _stash_name_cache[lv_pos] = other_name
                else:
                    # 第二步没动成：lv_pos 仍是空的，把吕布退回原位保底
                    _move(tmp, lv_pos)
                    print(f"[{tag}] 换位第二步未完成，已尝试把吕布信物退回 {lv_pos}")
            else:
                print(f"[{tag}] 换位第一步（吕布进缓冲格）未成功，原地放弃")

        # 最终确认：直接长按重读第一格名字（绕缓存）验证真是吕布信物
        if ok_all:
            chk = _stash_read_name(context, adb, serial, slot1[0], slot1[1], tries=1)
            if chk and _shop_xinwu_owner(chk) == STASH_LVBU_HERO:
                _stash_name_cache[slot1] = chk
                _stash_lvbu_at_first[0] = True
                print(f"[{tag}] 已确认吕布信物「{chk}」置入背包第一格 {slot1} ✓")
                return True
            print(f"[{tag}] 移动后重读第一格为「{chk or '未读出'}」，未确认是吕布信物，下轮再核")
        return False
    except Exception as e:
        print(f"[{tag}] 吕布信物置入第一格异常：{e}")
        return False


def _ten_hand_change_cancel_pt(context, img=None):
    """确认屏幕上有「是否需要更换初始手牌？」弹窗时，返回「取消」按钮点击坐标；没有弹窗返回 None（绝不盲点）。"""
    if img is None:
        img = _grab(context)
    if img is None:
        return None
    head = _ocr_crop_on_frame(context, img, (430, 290, 420, 120), zoom_h=360)
    head_txt = "".join((t or "").replace(" ", "") for t, _b in (head or []))
    has_head = ("初始手牌" in head_txt) or ("更换" in head_txt)
    btn_items = _ocr_crop_on_frame(context, img, (620, 360, 240, 110), zoom_h=220)
    cancel_box = next(((t, b) for t, b in (btn_items or []) if "取消" in (t or "") and b is not None), None)
    if has_head and cancel_box is not None:
        t, b = cancel_box
        return int(b[0] + b[2] / 2.0), int(b[1] + b[3] / 2.0), head_txt
    if has_head:
        return 736, 413, head_txt
    if cancel_box is not None and any(k in head_txt for k in ("手牌", "初始", "更换")):
        t, b = cancel_box
        return int(b[0] + b[2] / 2.0), int(b[1] + b[3] / 2.0), head_txt
    return None
