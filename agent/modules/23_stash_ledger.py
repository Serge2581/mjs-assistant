"""仓库台账逻辑优化（PR12，从旧版 v3.2.18 移植）。
============================================================
本模块按文件名顺序在 22_event_pref.py 之后加载进 agent/main.py 的共享 globals，
利用「后加载覆盖先加载」机制，替换 01/02 模块里旧版仓库整理编排函数，
引入逻辑槽位台账（_stash_slot_map）+ 免翻页 + 台账直达 + 长按缓存复用 +
全程面板不开关 + 安全通道回顶 + 小步滑，显著缩短仓库整理耗时。

刻意保留新版 02_qilin.py 的 StashXinwu（含吕布保3格、模板库补扫、萧何速度重记），
以及 PR5 19_xinwu_icon_learn.py 的 _stash_read_name/_stash_drag 图标识别底座；
本模块只覆盖仓库编排与台账辅助函数，不动图标识别与界面入口。

移植来源：A:/ai/名将杀助手/agent/main.py（v3.2.18 单文件版）对应函数，逐段核对依赖。
"""

# 台账长按配额：单屏每次最多长按几个图标未识格，防异常整屏慢读
STASH_UNKNOWN_HOLD_PER_PASS = 6

def _stash_scroll_box(adb, serial, to_top=False, short=False):
    """把仓库列表往下翻一页（to_top=True 则滚回顶部；short=True 小步滑约 200px 保证重叠区测位移准）。

    没选中格子时这一步就是纯滚动；仓库一页只有 18 格，容量 99，
    看到「整页满」必须往下翻，不能当成仓库满了。
    """
    w, h = _adb_dev_size(adb, serial)
    x1, y1 = STASH_BOX_SCROLL_FROM
    x2, y2 = STASH_BOX_SCROLL_TO
    if short and not to_top:
        x1, y1, x2, y2 = STASH_BOX_SCROLL_X, 505, STASH_BOX_SCROLL_X, 305
    if to_top:
        x1, y1, x2, y2 = STASH_BOX_SCROLL_X, 190, STASH_BOX_SCROLL_X, 520
    sx, sy = int(x1 * w / 1280), int(y1 * h / 720)
    ex, ey = int(x2 * w / 1280), int(y2 * h / 720)
    ok = _adb_shell(adb, serial,
                    f"input swipe {sx} {sy} {ex} {ey} {STASH_SCROLL_MS}")
    # 图标模式每次拖动前都实时匹配，无跨页名字缓存需要清理。
    return ok




def _stash_box_to_top(context, adb, serial, max_pulls=9):
    """沿列间边框安全通道（x=1045）下拉回顶，并确认列表确实不再动（已到顶），返回稳帧截图。

    替代旧「连发两次盲 swipe 1090 178→592 再固定睡 0.5s」：旧手势起点压在行1第2列图标上，
    会把刚放进 (1090,163) 的信物直接抓到下面格子；且在深处时拉一次不一定真到顶。
    现在在顶部时第 1 拉无位移（约 0.9s）即收工，在深处最多拉 max_pulls 次直到拉不动。
    """
    x1, y1, x2, y2 = STASH_BOX_SCROLL_X, 190, STASH_BOX_SCROLL_X, 520
    w, h = _adb_dev_size(adb, serial)
    sx, sy = int(x1 * w / 1280), int(y1 * h / 720)
    ex, ey = int(x2 * w / 1280), int(y2 * h / 720)
    before = _grab(context)
    for _ in range(max(1, int(max_pulls))):
        _adb_shell(adb, serial, f"input swipe {sx} {sy} {ex} {ey} {STASH_SCROLL_MS + 80}")
        time.sleep(0.45)
        after = _grab(context)
        if after is None or before is None:
            before = after if after is not None else before
            continue
        try:
            diff = float(np.abs(after[130:650, 958:1225].astype("int16")
                                - before[130:650, 958:1225].astype("int16")).mean())
        except Exception:  # noqa: BLE001
            diff = 99.0
        before = after
        if diff < 1.5:
            break
    return _stash_wait_panel_settle(context, max_wait=1.2)




def _stash_box_usage(context):
    """读面板右上角「仓库 N/M」（容量上限一般 99），返回 (已用, 容量)；读不到返回 (None, None)。"""
    u, c = _stash_usage(context, STASH_BOX_USAGE_ROI)
    if u is not None:
        return u, c
    got = []
    for t, box in _ocr_up(context, STASH_USAGE_BAND, zoom_h=160):
        for m in re.finditer(r"(\d{1,3})\s*[/|｜]\s*(\d{1,3})", t):
            u0, c0 = int(m.group(1)), int(m.group(2))
            if 1 <= c0 <= 200 and 0 <= u0 <= c0:
                got.append((box[0], u0, c0))
    if not got:
        return None, None
    c99 = [g for g in got if g[2] == 99]
    pick = c99[0] if c99 else sorted(got)[-1]
    return pick[1], pick[2]




def _stash_wait_panel_settle(context, max_wait=2.2):
    """等背包/仓库面板动画与滚动回弹停稳再截图识别，避免未稳帧位置偏移导致误认/漏认。"""
    t0 = time.monotonic()
    prev = _grab(context)
    while prev is not None and time.monotonic() - t0 < max_wait:
        time.sleep(0.35)
        cur = _grab(context)
        if cur is None:
            return prev
        try:
            d = np.abs(cur[130:660, 765:1225].astype("int16") - prev[130:660, 765:1225].astype("int16")).mean()
            if float(d) < 1.2:
                return cur
        except Exception:
            return cur
        prev = cur
    return prev


def _stash_tap_empty_source(context, x, y):
    """在刚拖空的源格上轻点 1 下，消掉残留的详情条/选中态（绝不按返回键，绝不关面板）。

    只准传「拖动已确认源格变空」的坐标：空格不会选中别的信物，也不会弹出物品详情。
    """
    img = _grab(context)
    if img is not None:
        try:
            occupied = _box_cell_filled(img, int(x), int(y)) if x >= 960 else _cell_filled(img, int(x), int(y))
            if occupied:
                return          # 自动补位后原格已放进别的信物，绝不轻点选中它
        except Exception:  # noqa: BLE001
            return
    try:
        context.tasker.controller.post_click(int(x), int(y)).wait()
    except Exception:
        pass
    time.sleep(0.25)


def _stash_report_unknown_cells(tag, img, coords):
    """把未识图格子存证截图并打印前 3 名候选与分数（最多保留最近 40 张，便于复盘误认原因）。"""
    if img is None or not coords:
        return
    parts = []
    for x, y in coords[:6]:
        ranked = _stash_match_cell_ranked(img, x, y)
        top3 = "/".join(f"{k}:{s:.2f}" for s, k, _o in ranked[:3])
        parts.append(f"({x},{y})[{top3 or '无候选'}]")
    saved = ""
    try:
        d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "信物未识别")
        os.makedirs(d, exist_ok=True)
        fname = time.strftime("%Y%m%d_%H%M%S") + f"_{int(time.time() * 100) % 100:02d}.jpg"
        fpath = os.path.join(d, fname)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if ok:
            buf.tofile(fpath)
            saved = fpath
        files = sorted(f for f in os.listdir(d) if f.endswith(".jpg"))
        for old in files[:-40]:
            try:
                os.remove(os.path.join(d, old))
            except OSError:
                pass
    except Exception as e:
        print(f"[{tag}] 未识图存证保存失败: {e}")
    print(f"[{tag}] 未识图格子 {len(coords)} 个，保守留原处不盲挪：{'；'.join(parts)}"
          + (f"｜截图 {saved}" if saved else ""), flush=True)


def _stash_is_force_item(name):
    """常买件（如草鞋，买来就是要丢仓库的）：无论是常买队列入队还是常态名单命中都算。"""
    if not name:
        return False
    if any(w and w in name for w in SHOP_ALWAYS_BUY):
        return True
    return bool(_stash_force_match(name))


def _stash_unknown_move_safe(pool):
    """名单内每个武将都有图标模板时，才允许把「图标没认出的背包物品」按名单外移入仓库。

    若某个名单武将的信物没配图，背包里认不出的格子可能就是它的信物，保守留在背包不动。
    """
    items = _stash_icon_catalog()
    for h in pool:
        if not any(o and _in_names(o, [h]) for _k, o, _tl in items):
            return False
    return True


def _stash_scan_bag_icons(context, cap=None):
    """纯图标扫一遍背包可见格（只抓 1 张图、零点击零长按）。

    返回 (scan_dict, (used, cap, free))：scan_dict[(x,y)] = (信物key 或 "", 分数, owner)。
    """
    used_cnt, cap, free = _stash_bag_state(context)
    img = _grab(context)
    if img is None:
        return {}, (used_cnt, cap, free)
    eff_cap = cap if cap else STASH_BAG_CAP
    slots = _bag_slots(cap)
    cells = [(x, y) for (x, y) in slots if _cell_filled(img, x, y)]
    if used_cnt is None or free is None:
        base_cells = [(x, y) for (x, y) in _bag_slots(STASH_BAG_CAP) if _cell_filled(img, x, y)]
        used_cnt = len(base_cells)
        free = max(0, eff_cap - used_cnt)
    out = {}
    for x, y in cells:
        key, sc = _stash_match_cell_icon(img, x, y)
        owner = XINWU_OWNER.get(key, "") if key else ""
        out[(x, y)] = (key, sc, owner)
    return out, (used_cnt, cap, free)


# 背包固定格 (x,y) -> (长按确认的信物 key, 长按前抓取的图标中心 32x32 灰度指纹)。
# 下次扫背包时格子仍占用、图标仍认不出且指纹与缓存一致（防背包补位后别的信物挪到此格）才直接复用，不再重复长按。


_stash_bag_hold_cache = {}


def _bag_hold_patch(img, x, y):
    """取格子中心 32x32 灰度块作指纹（避开外圈高亮环 r≈33+ 与右上角数量角标）。"""
    if img is None:
        return None
    try:
        roi = img[int(y) - 16:int(y) + 16, int(x) - 16:int(x) + 16]
        g = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
        if g.shape != (32, 32):
            return None
        return g.astype(np.float32)
    except Exception:  # noqa: BLE001
        return None


def _bag_hold_patch_same(p1, p2, min_ncc=0.85):
    """同一背包格前后指纹比对：归一化相关系数 >=0.85（全表不同信物两两实测最高 0.668）。"""
    if p1 is None or p2 is None or p1.shape != p2.shape:
        return False
    a = p1 - p1.mean()
    b = p2 - p2.mean()
    denom = float(np.sqrt((a * a).sum() * (b * b).sum()))
    if denom <= 1e-6:
        return False
    return float((a * b).sum() / denom) >= min_ncc


def _stash_clean_box_page(context, adb, serial, page):
    """关面板重开（清掉选中框与详情条）并把仓库滑到指定屏（从 0 开始）。返回稳帧截图。"""
    _stash_close(context)
    _stash_open(context)
    _stash_box_to_top(context, adb, serial)
    for _ in range(max(0, int(page))):
        _stash_scroll_box(adb, serial)
        time.sleep(0.55)
    return _stash_wait_panel_settle(context, max_wait=1.8)


def _stash_sweep(context, adb, serial, cat1_list, tag="信物收纳", reserve=None, pre_names=None, move_unknown=False):
    """图标优先把背包里名单外/常买信物移入仓库；名单内信物、十常侍账簿留背包；长按仅兜底未识格。

    2026-12-27 改进：
    1. 全程保持面板打开，拖完一件只轻点刚腾空的源格清详情条，再在当前面板实时复核下一件；
       只有拖动失败需要恢复干净状态时，才关面板重开一次（不再每移 1 件开关 1 次）。
    2. 图标优先：先用纯图标扫描分类；只有图标没认出的格子才长按读详情条兜底，按同样规则分流
       （绝不盲挪未确认物品）。长按后、拖拽前轻点确认空格清掉金色选中态。
    3. 长按缓存复用：跨轮记住背包固定格的长按结果与图标指纹；格子仍占用、图标仍空且指纹一致
       直接复用免重复长按，格子变空/图标认出/指纹不符（补位换了别的件）立即作废重读。
    """
    global _stash_map_complete
    _stash_probe["scanned"] = True
    _stash_probe["found"] = 0
    _stash_probe["found_keep"] = 0
    pool = _parse_list(cat1_list, CAT1_DEFAULT)

    _stash_wait_panel_settle(context)
    scan, (used_cnt, cap, free) = _stash_scan_bag_icons(context)
    eff_cap = cap or STASH_BAG_CAP

    def _classify_known(key, sc, x, y, via_hold=False):
        """按已确认的 key 分流（图标和长按共用同一套保留/入仓规则）。"""
        owner = XINWU_OWNER.get(key, "") if key else ""
        tag_suffix = "·长按识" if via_hold else ""
        if key and owner and _in_names(owner, _stash_pending()):
            _stash_probe["found"] += 1
        if _stash_is_force_item(key):
            move_items.append((0, -sc, x, y, key, owner or "常买件"))
        elif owner == "十常侍" or "西园" in key:
            keep_desc.append(f"{key}(账簿留)")
            _stash_probe["found_keep"] += 1
        elif _in_names(owner, pool):
            keep_desc.append(f"{key}({owner}留)")
            _stash_probe["found_keep"] += 1
        else:
            move_items.append((1, -sc, x, y, key, (owner or "名单外") + tag_suffix))

    keep_desc, move_items = [], []
    unknown_cells = []
    hold_bag_ok = {}     # 由长按（含指纹缓存命中）确认的背包格 {(x,y): key}（源格复核时图标仍空才采信）
    hold_ok_cnt = 0
    cache_hit_cnt = 0
    for (x, y), (key, sc, owner) in sorted(scan.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if key:
            _classify_known(key, sc, x, y, via_hold=False)
        else:
            unknown_cells.append((x, y))

    # 清理背包长按缓存中已失效的位置（格子已空或图标本轮已能认出 → 以图标/实空为准）
    unknown_set = set(unknown_cells)
    for pos in list(_stash_bag_hold_cache.keys()):
        if pos not in unknown_set:
            _stash_bag_hold_cache.pop(pos, None)

    # 第一趟：缓存命中直接复用（不消耗长按配额）；第二趟：仅对缓存未命中格真正长按
    need_fresh_hold = []
    cache_lines = []
    img0 = None
    if unknown_cells and not move_unknown:
        img0 = _grab(context)
        for ux, uy in unknown_cells:
            hit = _stash_bag_hold_cache.get((ux, uy))
            cur_p = _bag_hold_patch(img0, ux, uy) if img0 is not None else None
            if hit and cur_p is not None and _bag_hold_patch_same(hit[1], cur_p):
                canon_c = hit[0]
                if _cell_filled(img0, ux, uy):
                    hold_bag_ok[(ux, uy)] = canon_c
                    cache_hit_cnt += 1
                    _classify_known(canon_c, 0.0, ux, uy, via_hold=True)
                    owner_c = XINWU_OWNER.get(canon_c, "") or "未识所属"
                    dest_c = ("移入仓库" if any(it[2] == ux and it[3] == uy and it[4] == canon_c for it in move_items)
                              else "留背包")
                    cache_lines.append(f"[{tag}] 背包 ({ux},{uy}) 长按缓存命中「{canon_c}」（{owner_c}，{dest_c}，图标指纹一致免重复长按）")
                    continue
            # 未命中或指纹对不上：清掉旧缓存，转入待长按列表
            _stash_bag_hold_cache.pop((ux, uy), None)
            need_fresh_hold.append((ux, uy))
        for ln in cache_lines:
            print(ln, flush=True)

    # 图标优先之后的兜底：只对图标未识且缓存未命中的格长按读详情，读到有效名字才按规则分类并写缓存
    if need_fresh_hold and not move_unknown:
        hold_pos_list = []
        still_unknown = []
        for i, (ux, uy) in enumerate(need_fresh_hold):
            if i >= STASH_UNKNOWN_HOLD_PER_PASS or _stopping():
                still_unknown.append((ux, uy))
                continue
            p_before = _bag_hold_patch(img0, ux, uy) if img0 is not None else None
            raw_nm = _stash_read_name(context, adb, serial, ux, uy, tries=2)
            canon = _stash_canon_xinwu_name(raw_nm)
            if canon:
                hold_bag_ok[(ux, uy)] = canon
                hold_ok_cnt += 1
                _stash_learn_icon_from_frame(img0, ux, uy, canon, tag=tag)
                try:
                    _xinwu_capture_selected_variant(context, img0, ux, uy, canon, tag=tag)
                except Exception as e:
                    print(f"[{tag}] 采集带金框模板异常（忽略）：{e}", flush=True)
                if p_before is not None:
                    _stash_bag_hold_cache[(ux, uy)] = (canon, p_before)
                owner_h = XINWU_OWNER.get(canon, "")
                _classify_known(canon, 0.0, ux, uy, via_hold=True)
                hold_pos_list.append((ux, uy, canon, owner_h or "未识所属", raw_nm))
            else:
                still_unknown.append((ux, uy))
                hold_pos_list.append((ux, uy, "", "", raw_nm))
        unknown_cells = still_unknown
        if hold_bag_ok:
            _stash_clear_bag_selection(context, None, eff_cap)
        for hx, hy, canon, owner_h, raw_nm in hold_pos_list:
            if canon:
                dest_desc = ("移入仓库" if any(it[2] == hx and it[3] == hy and it[4] == canon for it in move_items)
                             else "留背包")
                print(f"[{tag}] 背包 ({hx},{hy}) 图标未识图，长按兜底读到「{raw_nm}」→「{canon}」"
                      f"（{owner_h}，{dest_desc}）", flush=True)
            else:
                print(f"[{tag}] 背包 ({hx},{hy}) 图标未识图，长按兜底也未读出有效信物名"
                      + (f"（OCR「{raw_nm}」）" if raw_nm else "") + "，保守留背包", flush=True)
    elif not move_unknown:
        unknown_cells = need_fresh_hold

    if unknown_cells and not move_unknown:
        _stash_report_unknown_cells(tag, _grab(context), unknown_cells)
    for x, y in unknown_cells:
        if move_unknown:
            move_items.append((2, 0.0, x, y, "未识图信物", "图标未匹配"))
    print(f"[{tag}] 背包图标扫描（{used_cnt}/{cap or '?'}）：名单内/保留 {len(keep_desc)} 件"
          + (f"［{'、'.join(keep_desc)}］" if keep_desc else "")
          + f"，待移仓库 {len(move_items)} 件"
          + (f"，长按兜底认出 {hold_ok_cnt} 件" if hold_ok_cnt else "")
          + (f"，长按缓存复用 {cache_hit_cnt} 件" if cache_hit_cnt else "")
          + (f"，未识图留背包 {len(unknown_cells)} 件" if unknown_cells and not move_unknown else ""), flush=True)
    if not move_items:
        return 0

    move_items.sort(key=lambda t: (t[0], t[1]))
    moved = 0
    cur_page = 0
    dirty = False
    for _prio, _negsc, x, y, label, owner_label in move_items:
        done_item = False
        for item_attempt in range(2):       # 回弹/落点异常最多换干净面板重试 1 次
            for page_try in range(cur_page, STASH_BOX_PAGES):
                cur_page = page_try
                if dirty:
                    img = _stash_clean_box_page(context, adb, serial, cur_page)
                    dirty = False
                    time.sleep(0.4)
                else:
                    img = _grab(context)
                if img is None or not _stash_panel_open(context):
                    dirty = True
                    continue

                sx, sy = x, y
                if label != "未识图信物":
                    cur_key, _cur_sc = _stash_match_cell_icon(img, sx, sy)
                    if cur_key != label:
                        # 若背包物品位置有变化，在当前可见格中重新找同名图标（未用过的格）
                        found_pos = None
                        for bx, by in _bag_slots(eff_cap):
                            if (bx, by) == (sx, sy) or not _cell_filled(img, bx, by):
                                continue
                            mk, msc = _stash_match_cell_icon(img, bx, by)
                            if mk == label:
                                found_pos = (bx, by)
                                break
                        if found_pos is None:
                            if item_attempt == 0 and _stash_panel_open(context):
                                # 可能是上一轮拖动后背包自动换位或刚重开动画未稳，先稳帧再找一次
                                img2 = _stash_wait_panel_settle(context, max_wait=1.2)
                                for bx, by in _bag_slots(eff_cap):
                                    if img2 is not None and _cell_filled(img2, bx, by):
                                        mk, _msc = _stash_match_cell_icon(img2, bx, by)
                                        if mk == label:
                                            found_pos = (bx, by)
                                            img = img2
                                            break
                            if (found_pos is None and not cur_key
                                    and hold_bag_ok.get((x, y)) == label and _cell_filled(img, x, y)):
                                found_pos = (x, y)   # 长按兜底确认过的源格：图标仍空时采信长按结果
                            if found_pos is None:
                                print(f"[{tag}] 背包源格 ({x},{y}) 复核为「{cur_key or '未识图'}」，当前屏也找不到「{label}」，跳过本件", flush=True)
                                # 常买件（草鞋）在背包里已找不到（多半本就在仓库，或弱图标模板误认）：
                                # 直接清队，否则 _stash_force_pending() 一直非空，probe_stash_pending
                                # 每 7 秒反复触发 StashXinwu 开背包面板空转。
                                if _stash_is_force_item(label):
                                    _stash_force_done(label)
                                done_item = True
                                break
                        sx, sy = found_pos
                        if (sx, sy) != (x, y):
                            print(f"[{tag}] 「{label}」位置有变，重新定位到背包 ({sx},{sy})", flush=True)
                elif not _cell_filled(img, sx, sy):
                    done_item = True
                    break

                # 用对齐后的真实行中心 ys = yb + dy 选空格（140~620 含第 6 行；行序遍历使第 6 行排在最后）
                dy = _box_grid_dy(img)
                empties = [(bx, yb + dy) for yb in STASH_BOX_ROWS for bx in STASH_BOX_COLS
                           if STASH_BOX_Y_MIN <= yb + dy <= STASH_BOX_Y_MAX and not _box_cell_filled(img, bx, yb + dy)]
                if not empties:
                    dirty = True
                    continue
                slot = (int(empties[0][0]), int(empties[0][1]))
                exp_key = None if label == "未识图信物" else label
                if _stash_drag(adb, serial, sx, sy, slot[0], slot[1], context=context, tag=tag,
                               expect_key=exp_key, target_is_box=True, bag_cap=eff_cap):
                    hold_bag_ok.pop((int(sx), int(sy)), None)
                    hold_bag_ok.pop((int(x), int(y)), None)
                    _stash_bag_hold_cache.pop((int(sx), int(sy)), None)
                    _stash_bag_hold_cache.pop((int(x), int(y)), None)
                    moved += 1
                    _stash_map_complete = False
                    # 入仓会触发游戏自动填补空位，旧槽位坐标可能整体挪动：清台账让取回阶段按实图重建
                    _stash_slot_map.clear()
                    _stash_hold_sids.clear()
                    if label != "未识图信物":
                        _stash_force_done(label)
                    real_slot = _stash_drag_info.get("landed_at") or slot
                    pos_note = f"{real_slot}" if real_slot == slot else f"{real_slot}（目标 {slot} 被游戏自动补位调整）"
                    print(f"[{tag}] 「{label}」（{owner_label}）从背包 ({sx}, {sy}) 移入仓库 {pos_note}"
                          f"（累计 {moved} 件，仓库第 {cur_page + 1} 屏）", flush=True)
                    # 仅当源格仍确认为空时才轻点清详情条（_stash_tap_empty_source 内也会再查一次）
                    _stash_tap_empty_source(context, sx, sy)
                    time.sleep(0.6)
                else:
                    print(f"[{tag}] 「{label}」拖动未确认 ({sx},{sy})→{slot}，"
                          + ("重开干净面板再试 1 次" if item_attempt == 0 else "放弃本件留背包"), flush=True)
                    dirty = True
                    time.sleep(0.5)
                    break
                done_item = True
                break
            if done_item or item_attempt >= 1:
                break
    return moved


def _box_grid_dy(img):
    """仓库列表滚动后不一定停在整数行，按当前帧自动找行中心纵向偏移 dy（模 89 全周期 [-44,44]）。

    2026-12-27 修正（09:37 大泉当千漏识复盘：真偏移 0，旧法选了 -14 导致匹配分 0.854→0.678）：
    旧法在「暗格数」打平的平台上用暗格方差最小决胜——但方差小 0.3 纯属噪声，平台范围是 [-14,+14] 对称区间，
    决胜却跳到平台边缘 -14，使所有格子中心偏 14px、图标下沿被搜索窗裁掉。
    现改为：52×52 内腔暗格（std<7.5）最大数量平台的「最长连续区间中点」锁定真中心附近，
    再在平台内用格子顶边框亮线（yb+dy-35）对比度微调定准到 ±1~3px；全空格少（仓库几乎满格）时用全区间边框对比。
    """
    if img is None:
        return 0
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
    h_img, w_img = g.shape[:2]
    if h_img < 660 or w_img < 1240:
        return 0
    curve = []
    for dy in range(-44, 45):
        dark = 0
        for y in STASH_BOX_ROWS:
            yy = y + dy
            if yy - 26 < 156 or yy + 26 > 604:
                continue
            for x in STASH_BOX_COLS:
                if float(g[yy - 26:yy + 26, x - 26:x + 26].std()) < 7.5:
                    dark += 1
        curve.append((dy, dark))
    mx = max(d for _dy, d in curve)
    lo, hi = -44, 44
    if mx >= 2:
        runs, run_cur = [], []
        for dy, d in curve:
            if d == mx:
                run_cur.append(dy)
            elif run_cur:
                runs.append(run_cur)
                run_cur = []
        if run_cur:
            runs.append(run_cur)
        best_run = max(runs, key=lambda r: (len(r), -abs((r[0] + r[-1]) / 2.0)))
        lo, hi = best_run[0], best_run[-1]
    prof = g[:, 968:1212].mean(axis=1).astype(np.float32)
    best_key, best_dy = None, 0
    for dy in range(lo, hi + 1):
        vals = []
        for yb in STASH_BOX_ROWS:
            by = int(round(yb + dy - 35))
            if by - 8 < 128 or by + 8 > 632:
                continue
            vals.append(float(prof[by - 1:by + 2].mean()
                              - 0.5 * (prof[by - 7:by - 3].mean() + prof[by + 4:by + 8].mean())))
        s = sum(vals) / len(vals) if vals else -1e9
        key = (s, -abs(dy))
        if best_key is None or key > best_key:
            best_key, best_dy = key, dy
    return int(best_dy)




STASH_BOX_ROW_PITCH = 89.0
# 仓库逻辑槽位台账 {(逻辑行号 r_idx, 列号 c_idx): 图标 key}。
# 只记逻辑槽位不记屏幕 y（屏幕 y 随滚动变），跨整理轮次保留；亲眼见空格会删，拖动前复核图标。
_stash_slot_map = {}
_stash_hold_sids = set()  # 与 _stash_slot_map 同步维护：记录哪些逻辑槽位的台账名字来自长按详情条（跨轮保留，拖前图标仍空时不推翻）
_stash_map_complete = False
_stash_box_u_verified = None  # 上次完整核对仓库时的总件数 N：只有 N 没变过才允许免翻页（防新货绕过背包直接入仓被跳过）


def _box_slot_id(x, ys, scroll_s):
    """屏幕对齐坐标 → 仓库固定逻辑槽位 (r_idx, c_idx)，与当前滚动位置无关。"""
    c_idx = min(range(len(STASH_BOX_COLS)), key=lambda i: abs(STASH_BOX_COLS[i] - x))
    r_idx = int(round((ys + float(scroll_s) - STASH_BOX_ROWS[0]) / STASH_BOX_ROW_PITCH))
    return r_idx, c_idx


def _stash_cached_wanted(pool):
    """台账里属于名单池的槽位 [(r_idx, c_idx, key, owner)]，按逻辑行升序。"""
    out = []
    for (r_idx, c_idx), key in list(_stash_slot_map.items()):
        owner = XINWU_OWNER.get(key, "") if key else ""
        if key and not _stash_is_force_item(key) and owner and _in_names(owner, pool):
            out.append((r_idx, c_idx, key, owner))
    out.sort(key=lambda t: (t[0], t[1]))
    return out


def _stash_add_seen_pos(seen_list, x, vy, tol=28):
    """把列表内容坐标 vy（= 屏幕 y + 累计滚动量 S）归入已见货物位置，±tol 内视为同一格。

    相邻槽位行距 89px，tol=28 足以合并重叠屏重复出现的同一格，又不会把相邻行并成一格。
    """
    for i, (ex, ev) in enumerate(seen_list):
        if ex == x and abs(ev - vy) <= tol:
            return
    seen_list.append((x, vy))


def _stash_remove_seen_pos(seen_list, x, vy, tol=32):
    """取回成功后从已见货物位置里移除该格（对应剩余仓库件数同步减 1）。"""
    best_i, best_d = None, tol + 1
    for i, (ex, ev) in enumerate(seen_list):
        if ex == x and abs(ev - vy) < best_d:
            best_i, best_d = i, abs(ev - vy)
    if best_i is not None:
        seen_list.pop(best_i)


def _stash_retrieve(context, adb, serial, cat1_list, tag="信物收纳", to_end=False):
    """图标识别仓库信物：背包有空格时，把仓库里名单武将的信物拖回背包。返回拖回个数。

    2026-12-27 三轮改进（逻辑槽位台账记忆位置，免每次从头逐屏找货）：
    - 货物在列表里的固定槽位记为 (逻辑行号 r_idx, 列号 c_idx) → 图标 key，跨整理轮次保留；
      已记录的非名单格不再重复跑 14 模板图标匹配，亲眼确认空格才从台账删除。
    - 台账已完整覆盖全部仓库件数且无名单信物 → 首屏核对完直接收工，不再往下逐屏翻。
    - 台账里已知名单信物在下方远处 → 连续小步快进到目标行附近（途中不做整屏识图），
      到位后候选格拖动前必须重新匹配图标复核一致才拖；对不上自动修正台账并走原扫描兜底。
    - 其余保持 _box_grid_dy 行对齐与 (x, sid) 去重对账（仓库 N 件对 N 个逻辑槽位，不跨屏重复计数）。
    """
    global _stash_map_complete, _stash_box_u_verified
    pool = _parse_list(cat1_list, CAT1_DEFAULT)
    if not pool:
        return 0
    used_cnt, cap, free = _stash_bag_state(context)
    if free is not None and free <= 0:
        print(f"[{tag}] 背包 {used_cnt}/{cap} 无空格，仓库里的名单信物暂不取回")
        return 0
    box_used0, box_cap0 = _stash_box_usage(context)
    if box_used0 == 0:
        print(f"[{tag}] 仓库 0/{box_cap0 or '?'} 为空，直接跳过取回（不滑动仓库列表）", flush=True)
        return 0
    eff_cap = cap or STASH_BAG_CAP

    _stash_box_to_top(context, adb, serial)

    back = 0
    page = 0                 # 已向下翻的小步页数（用于日志展示）
    max_pages = 24           # 每步 ~200px，24 步约 4.8k px，足以覆盖任何稀疏分布仓库；正常对账达标远早于此
    failed_pos = set()       # 当前画面里拖不动而跳过的格坐标（按对齐后屏幕坐标记）
    hold_failed_sids = set()  # 本轮长按也没读出有效名字的仓库逻辑槽位（防同一格反复长按空转）
    need_clean = False
    clean_retries = 0
    bottom_recheck_done = False
    cached_img = None
    unknown_shots = 0
    scroll_s = 0.0           # 从列表顶部累计向下滚动的像素量 S
    seen_pos = set()         # 本轮见过的仍在仓库中的货物逻辑槽位 {(r_idx, c_idx)}
    max_trips = max(80, int(eff_cap) * 5 + max_pages * 4)

    for _trip in range(max_trips):
        if page >= max_pages:
            break
        if need_clean:
            # 重开面板列表回顶：同步重置累计滚动坐标与已见位置集合，按干净首屏重新累计
            img = _stash_clean_box_page(context, adb, serial, 0)
            need_clean = False
            failed_pos.clear()
            clean_retries += 1
            scroll_s = 0.0
            seen_pos.clear()
            _stash_map_complete = False
            time.sleep(0.3)
        elif cached_img is not None:
            img = cached_img
            cached_img = None
        else:
            img = _grab(context)
        if img is None:
            if clean_retries < 4:
                need_clean = True
                continue
            break

        bag_free = [(x, y) for (x, y) in _bag_slots(eff_cap) if not _cell_filled(img, x, y)]
        if not bag_free:
            print(f"[{tag}] 背包已没有空格，停止从仓库取回（本轮共取回 {back} 件）", flush=True)
            break

        box_u, box_c = _stash_box_usage(context)
        if box_u == 0:
            print(f"[{tag}] 仓库已取空（0/{box_c or '?'}），停止取回（本轮共取回 {back} 件）", flush=True)
            break

        dy = _box_grid_dy(img)
        row_map = []  # [(logical_y, screen_y_aligned)]，保留全部 6 行（含第 6 行 yb=608），按 STASH_BOX_Y_MIN/MAX 过滤
        for yb in STASH_BOX_ROWS:
            ys = yb + dy
            if STASH_BOX_Y_MIN <= ys <= STASH_BOX_Y_MAX and ys + 20 <= img.shape[0]:
                row_map.append((yb, ys))

        cells = []       # [(x, ys_screen, y_logical, sid)]
        for _yl, ys in row_map:
            for x in STASH_BOX_COLS:
                sid = _box_slot_id(x, ys, scroll_s)
                if _box_cell_filled(img, x, ys, box_u):
                    cells.append((x, ys, _yl, sid))
                    seen_pos.add(sid)
                else:
                    # 亲眼确认这个固定逻辑槽位为空，同步清掉台账旧坐标（不会误删相邻行）
                    _stash_slot_map.pop(sid, None)
                    _stash_hold_sids.discard(sid)

        # 图标没认出的格子：长按读详情条名字，归一到信物对照表后计入逻辑槽位台账
        to_hold = []
        for x, ys, yb, sid in cells:
            if sid in _stash_slot_map or sid in hold_failed_sids:
                continue
            k0, _s0 = _stash_match_cell_icon(img, x, ys)
            if k0:
                _stash_slot_map[sid] = k0
                _stash_hold_sids.discard(sid)
            else:
                to_hold.append((x, ys, sid))
        hold_attempted = False
        for hx, hy, hsid in to_hold[:STASH_UNKNOWN_HOLD_PER_PASS]:
            if _stopping():
                break
            raw_nm = _stash_read_name(context, adb, serial, hx, hy, tries=2)
            canon = _stash_canon_xinwu_name(raw_nm)
            hold_attempted = True
            if canon:
                _stash_slot_map[hsid] = canon
                _stash_hold_sids.add(hsid)
                _stash_map_complete = False
                _stash_learn_icon_from_frame(img, hx, hy, canon, tag=tag)
                try:
                    _xinwu_capture_selected_variant(context, img, hx, hy, canon, tag=tag)
                except Exception as e:
                    print(f"[{tag}] 采集带金框模板异常（忽略）：{e}", flush=True)
                print(f"[{tag}] 仓库 ({hx},{hy}) 图标未识图，长按读到「{raw_nm}」→「{canon}」"
                      f"（{XINWU_OWNER.get(canon, '')}），已计入台账（逻辑槽 {hsid}）", flush=True)
            else:
                hold_failed_sids.add(hsid)
                print(f"[{tag}] 仓库 ({hx},{hy}) 图标未识图，长按也未读出有效信物名"
                      + (f"（OCR「{raw_nm}」）" if raw_nm else "")
                      + "，本轮不再重复长按该槽位", flush=True)
        if hold_attempted:
            _stash_clear_box_selection(context, img)

        candidates = []
        known_names = []
        wanted_all = []
        unknown_coords = []
        for x, ys, yb, sid in cells:
            if sid in _stash_slot_map:
                # 已记过坐标的格子直接用台账名字，不再对 18 格反复跑图标匹配（拖前会单独复核）
                key, sc = _stash_slot_map[sid], 1.0
            else:
                key, sc = _stash_match_cell_icon(img, x, ys)
                if key:
                    _stash_slot_map[sid] = key
                    _stash_hold_sids.discard(sid)
            owner = XINWU_OWNER.get(key, "") if key else ""
            if key:
                known_names.append(key)
            elif (x, ys) not in failed_pos:
                unknown_coords.append((x, ys))
            if key and not _stash_is_force_item(key) and owner and _in_names(owner, pool):
                wanted_all.append((x, ys, key, owner, sc))
                if (x, ys) not in failed_pos:
                    candidates.append((x, ys, key, owner, sc, sid))

        if candidates:
            candidates.sort(key=lambda t: -t[4])
            x, ys, key, owner, sc, sid = candidates[0]
            if sc >= 0.999:
                # 台账缓存来的候选：拖动前对这一格重新匹配一次图标，确认没被自动填位挪走/换掉
                vkey, _vsc = _stash_match_cell_icon(img, x, ys)
                if vkey != key:
                    if not vkey and sid in _stash_hold_sids:
                        # 长按已确认名字的格子（跨轮全局标记）：图标因角标/遮挡仍认不出属预期，不推翻台账
                        pass
                    else:
                        if vkey:
                            _stash_slot_map[sid] = vkey
                        else:
                            _stash_slot_map.pop(sid, None)
                        _stash_hold_sids.discard(sid)
                        _stash_map_complete = False
                        failed_pos.add((x, ys))
                        print(f"[{tag}] 台账坐标 ({x},{ys}) 复核变为「{vkey or '未识图'}」（原记「{key}」），已修正台账并跳过本格", flush=True)
                        continue
            slot = bag_free[0]
            _sc_lbl = (f"长按确认" if sid in _stash_hold_sids else "台账记录") if sc >= 0.999 else f"图标分 {sc:.2f}"
            print(f"[{tag}] 仓库第 {page + 1} 屏准备取回「{key}」（{owner}，{_sc_lbl}）"
                  f"→ 背包空格 {slot}（本屏候选 {len(candidates)} 件，背包空 {len(bag_free)} 格）", flush=True)
            if _stash_drag(adb, serial, x, ys, slot[0], slot[1], context=context, tag=tag,
                           expect_key=key, target_is_box=False, bag_cap=eff_cap):
                back += 1
                seen_pos.discard(sid)
                _stash_slot_map.pop(sid, None)
                _stash_hold_sids.discard(sid)
                _stash_map_complete = False   # 拖出后可能有自动填位变动，下次跑一轮完整核对再启用免翻
                real_bag = _stash_drag_info.get("landed_at") or (slot[0], slot[1])
                print(f"[{tag}] 「{key}」已从仓库取回背包 {real_bag}（累计 {back} 件，继续本屏）", flush=True)
                # 仓库自动补位若已在源槽塞进别的信物，_stash_tap_empty_source 会自查并跳过，不会误点选中
                _stash_tap_empty_source(context, x, ys)
                time.sleep(0.5)
            else:
                failed_pos.add((x, ys))
                print(f"[{tag}] 仓库「{key}」拖动未确认 ({x},{ys})，本屏换其他候选再试（已跳过 {len(failed_pos)} 格）", flush=True)
                time.sleep(0.6)
                if len(failed_pos) >= 3 and clean_retries < 3:
                    need_clean = True
                    clean_retries = 0
                    failed_pos.clear()
            continue

        full = len(STASH_BOX_ROWS) * len(STASH_BOX_COLS)
        _names_brief = "、".join(known_names[:12]) + ("…" if len(known_names) > 12 else "")
        print(f"[{tag}] 仓库第 {page + 1} 屏认出 {len(known_names)}/{len(cells)} 件"
              + (f"［{_names_brief}］" if known_names else "")
              + f"，无可新取回的名单信物（名单内 {len(wanted_all)} 件）", flush=True)
        if unknown_coords and unknown_shots < 2:
            # 用原图存证即可（坐标已是对齐后的真实槽中心）
            _stash_report_unknown_cells(tag, img, unknown_coords)
            unknown_shots += 1

        # 数量对账：去重后的已读逻辑槽位数达到仓库剩余件数 N，说明剩余货物全部看过，直接结束不再翻
        if box_u is not None and box_u > 0 and len(seen_pos) >= box_u:
            _stash_map_complete = True
            _stash_box_u_verified = box_u
            print(f"[{tag}] 仓库剩余 {box_u} 件，累计已读位置 {len(seen_pos)} 个（已读够全部剩余数），不再往下翻", flush=True)
            break

        if page + 1 >= max_pages:
            print(f"[{tag}] 已到最大翻页步数 {max_pages} 步，停止继续翻找", flush=True)
            break

        # 台账免翻：首屏核对后若仓库总件数与上次完整核对一致（无新货入仓）且台账无名单信物，直接收工
        if (page == 0 and box_u is not None and box_u > 0 and _stash_map_complete
                and _stash_box_u_verified is not None and box_u == _stash_box_u_verified
                and len(_stash_slot_map) >= box_u):
            if not _stash_cached_wanted(pool):
                print(f"[{tag}] 位置台账已记录全部 {len(_stash_slot_map)} 个货物槽位（仓库 {box_u} 件）且无名单信物，免翻页直接结束", flush=True)
                break

        # 台账直达：本屏无候选，但台账记录下方有名单信物 → 连续短滑直达目标行附近，途中不做整屏识图/OCR
        _goals = []
        for _r, _c, _k, _o in _stash_cached_wanted(pool):
            _gs = STASH_BOX_ROWS[0] + _r * STASH_BOX_ROW_PITCH - 252.0
            if _gs > scroll_s + 80:
                _goals.append((_gs, _r))
        if _goals:
            goal_s, goal_r = min(_goals, key=lambda t: t[0])
            pre_fast = _stash_wait_panel_settle(context, max_wait=1.2) or img
            hopped = 0
            for _hop in range(6):
                if abs(goal_s - scroll_s) <= 80:
                    break
                _stash_scroll_box(adb, serial, short=True)
                time.sleep(0.45)
                after = _grab(context)
                d_px = _stash_scroll_shift_px(pre_fast, after) if after is not None else 0
                if after is None or d_px < 15:
                    break
                scroll_s += float(d_px)
                pre_fast = after
                hopped += 1
                dy_h = _box_grid_dy(after)
                arrived = any(
                    150 <= STASH_BOX_ROWS[0] + _r * STASH_BOX_ROW_PITCH - scroll_s + dy_h <= 560
                    for _r, _c, _k, _o in _stash_cached_wanted(pool)
                )
                if arrived:
                    break
            if hopped > 0:
                print(f"[{tag}] 按台账坐标直达第 {goal_r + 1} 行附近：快进 {hopped} 小步（累计滚动 {int(scroll_s)}px），到位后复核目标格", flush=True)
                cached_img = pre_fast
                failed_pos.clear()
                page += hopped
                continue

        pre_scroll = _stash_wait_panel_settle(context, max_wait=1.6)
        if pre_scroll is None:
            pre_scroll = img
        _stash_scroll_box(adb, serial, short=True)
        time.sleep(0.5)
        after = _stash_wait_panel_settle(context, max_wait=1.8)
        bu_b, _bc_b = _stash_box_usage(context)
        d_px = _stash_scroll_shift_px(pre_scroll, after) if after is not None else 0
        moved_ok = after is not None and (
            d_px >= 40
            or (d_px >= 15 and _stash_box_page_changed(pre_scroll, after, box_u, bu_b))
        )
        if moved_ok:
            scroll_s += float(d_px if d_px >= 15 else 180)
            # 新露出屏也提前登记货物位置，减少下一轮的重复累计开销（主对账仍在主循环做）
            page += 1
            failed_pos.clear()
            clean_retries = 0
            cached_img = after
            bottom_recheck_done = False
            continue

        # 小步滑不动：若本屏货物较多怀疑残留选中态吃掉滑动，干净重开回顶恢复一次再试；否则认定到底结束
        if not bottom_recheck_done and clean_retries < 4 and len(cells) >= full // 2:
            bottom_recheck_done = True
            need_clean = True
            continue
        _stash_map_complete = True
        _stash_box_u_verified = box_u
        print(f"[{tag}] 仓库已滑到底部（停在第 {page + 1} 屏），取回结束", flush=True)
        break

    if back:
        print(f"[{tag}] 本轮从仓库取回 {back} 个名单信物（结束位置：仓库第 {min(page + 1, max_pages)} 屏）", flush=True)
    return back


