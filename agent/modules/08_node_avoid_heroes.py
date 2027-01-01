"""agent 模块 08_node_avoid_heroes（由 main.py 顺序加载；同命名空间，直接使用 main 的全局量）。
源码来源：原 agent/main.py 行 8633-11041。新增功能请新建文件，勿改已有文件名/序号。
"""



# ==================== 地图人像节点：武将 / 伙伴 / 事件（左慈、墨子、狗卡这类） ====================
# 这类节点在地图上是圆形头像，pipeline 里一张模板都没有。一层如果只剩它们，
# next 里所有节点都不命中 —— 白等 20 秒后报「流程未走通」，今天多次卡死都是这个原因。
# 做法：霍夫圆找人像 → 点开 → 读金色标题 → 该参与的参与，该跳过的跳过。
MAP_AREA = (520, 150, 700, 380)     # 地图可点区域（避开左侧角色卡、左下「武库/武将」按钮、左上起点旗）
MAP_R_MIN, MAP_R_MAX = 18, 34       # 头像半径（1280x720 画布）
# 圆内亮度标准差下限：背景的塔/云只有 6~18，装饰圆 30，人像/草垛节点 34~70
MAP_MIN_STD = 33
EVENT_TITLE_ROI = (440, 440, 400, 45)   # 弹窗金色标题：疯疯老道 / 墨家巨子 / 小狗挡道
EVENT_JOIN_BTN = (463, 609)         # 弹窗左键「选择武将 / 选择事件」
EVENT_SKIP_BTN = (812, 607)         # 弹窗右键「再想一想」
MAP_EVENT_MAX_TRY = 3               # 同一个位置最多点几次，超了就放弃，避免死循环
MAP_EVENT_BAN_TTL = 240             # 拉黑多少秒后自动解封（v3.0.9，防一层地图被瞬间拉全黑）

# 点开后按标题分档：
#   纯负面的（左慈：变形易貌、遁地穿墙，选他只会坑自己）→ 能跳过就跳过
#   有收益的（墨子给技能，可能好可能坏但值得赌；狗卡花 5 碎银转盘，50% 白拿两张牌）→ 参与
EVENT_SKIP_KEYS = ("疯疯老道", "左慈")
# 2026-11-05 22:42 用户口径：「何以家为」「奇画策算」都可以拿 → 明确进白名单，
# 日志会打「值得选（有收益）→ 参与」，不再落进「没见过」那一档。
EVENT_JOIN_KEYS = ("墨家巨子", "墨子", "狗卡", "卡卡转盘",
                   "何以家为", "奇画策算", "神秘修仙女")


# ==================== 前 15 层避开曹操的赠礼（战前三选一赠礼面板） ====================
# 2026-12-24 用户口径：点战斗点位后的战前三选一面板（下方有「开始对局 / 再想一想」、三张卡名条各是
# 一位赠礼武将），若当前层数 <= 15 且三张候选卡名条里出现「曹操」→ 不选曹操这份赠礼，
# 点「再想一想」退回地图，换其它战斗点位（该点位拉黑不再点）。
# 层数来源：主页循环/所有 _read_floor 步骤共同维护的 _map_floor_cache（面板打开时左卡被遮挡，靠缓存读）。
# 2027-01-01 用户口径纠偏：这是「避开曹操的赠礼」，不是避开曹操的战斗——曹操不是战斗黑名单、
# 不禁打曹操，只是前 15 层不拿曹操这份赠礼（12-31 误把本规则当成战斗避战关了，现已恢复 15）。
CAOCAO_AVOID_MAX_FLOOR = 15
# 名条带加宽到 x40~1240, y120~290：3 卡面板第 3 张卡名条可能在 x>910 处，旧 ROI(x≤910) 会漏曹操而只读到中间的虞姬；
# 框中心 y 常在 209~217（框高 126~147），势力标签「曹魏」不含「曹操/虞姬」字样，加宽安全。
CAOCAO_NAME_ROI = (40, 120, 1200, 170)
CAOCAO_START_ROI = (376, 588, 189, 46)    # 原「开始对局」节点的 OCR ROI，保持一致
CAOCAO_SKIP_RETRY_WINDOW = 90.0           # 防死循环窗口（秒）：同一层窗口内连跳达到上限就放行一次
CAOCAO_SKIP_MAX_IN_WINDOW = 4             # 90 秒内最多连跳 4 次曹操面板，第 5 次放行进入对局防整张图只有曹操时空转
_caocao_skip_hist = {"floor": None, "times": [], "last_at": 0.0}

# 识别到曹操后拉黑该地图战斗点位（2026-12-24 用户口径：识别到曹操后不要选择同一个战斗点位）
MAP_BATTLE_TPL = "战斗.png"
MAP_BATTLE_ROI_DEFAULT = (398, 203, 390, 349)   # 原「默认战斗」ROI
MAP_BATTLE_ROI_WIDE = (180, 140, 920, 500)      # 原 ROI 内点位全被拉黑时，扩大到地图节点区域找其它战斗点位
MAP_BATTLE_TPL_THRESHOLD = 0.8                  # 与原 TemplateMatch 默认阈值一致
MAP_BATTLE_CLICK_DY = -20                       # 与原默认战斗 action.param.target_offset=[0,-20,0,0] 一致
CAOCAO_BAN_RADIUS = 45                          # 距已拉黑点位中心 45px 内视为同一个战斗点位
_caocao_banned_points = {}                      # {floor 或 -1(未知层): [(click_cx, click_cy), ...]}
_recent_battle_point_picks = []                 # 最近点过的战斗点位 [{cx, cy, floor, ts}, ...]（最多留 10 条）
_pick_battle_log_at = {"t": 0.0}
# 2026-12-31 实机第 11 层死循环：3 个可见战斗点位全被拉黑后 PickBattle 永远返回 None，
# 与「人像点不开」交替空转（每 9 秒一圈，地面无进度，约 19s 后报「流程未走通」重启）；
# 若只剩战斗点位（无其它节点可交回），永远出不来。改为连续两轮全黑（约 8s）就清本层拉黑强制放行一次，
# 被再次拉黑就再等一轮；上游 _caocao_skip_hist 90s/4 次后也会放行进战斗。
_pick_all_banned = {"floor": None, "hits": 0}
_point_ban_why = {}     # {(floor, cx, cy): 原因} 只给 PickBattle 日志说人话，不参与判定


def _ban_why_label(floor, cx, cy):
    """某个点位为什么被跳过：说清原因（曹操赠礼 / 虞姬赠礼 / 速度避战 / 战斗黑名单「某某」）。"""
    try:
        for (f, bx, by), lab in _point_ban_why.items():
            if (f == floor or f == -1) and math.hypot(cx - bx, cy - by) <= 28:
                return lab
        with _map_event_lock:
            for _r, sx, sy, _b, nm in _battle_block_seen.values():
                if abs(sx - cx) <= 45 and abs(sy - cy) <= 45:
                    return f"战斗黑名单「{nm}」"
    except Exception:
        pass
    return "已拉黑"


def _caocao_in_name_roi(page):
    """全屏 OCR 结果里，名条 ROI 内的「曹操」命中框（ROI 内不含势力标签「曹魏」，子串匹配安全）。"""
    x0, y0, w0, h0 = CAOCAO_NAME_ROI
    for t, b in page:
        s = str(t or "").replace(" ", "")
        if "曹操" not in s:
            continue
        cx = b[0] + b[2] / 2.0
        cy = b[1] + b[3] / 2.0
        if x0 <= cx <= x0 + w0 and y0 <= cy <= y0 + h0:
            return b
    return None


def _caocao_evaluate(context, page):
    """判定当前帧是否属于「前15层不选曹操赠礼」的战前三选一面板。

    返回 (是否应避开, 信息字典)。只负责判断与防死循环计数，不负责点击。
    """
    now = time.time()
    floor, age = _cached_map_floor()
    info = {"floor": floor, "age": age}
    if floor is None:
        info["why"] = "暂无主页层数缓存，不盲避"
        return False, info
    if not (1 <= floor <= CAOCAO_AVOID_MAX_FLOOR):
        info["why"] = f"当前缓存层数 {floor} 不在 1~{CAOCAO_AVOID_MAX_FLOOR} 内"
        return False, info

    # 面板特征：同时有「开始对局」和「再想一想」（防止地图/战斗/别的弹窗里出现曹操二字误判）
    start_box = next((b for t, b in page if "开始对局" in str(t)), None)
    skip_box = next((b for t, b in page if "再想一想" in str(t)), None)
    if not start_box or not skip_box:
        info["why"] = "不是「开始对局 / 再想一想」战前赠礼面板"
        return False, info
    info["start_box"] = start_box
    info["skip_box"] = skip_box

    cc_box = _caocao_in_name_roi(page)
    if not cc_box:
        info["why"] = "三张候选卡名条里没认到「曹操」"
        return False, info
    info["cc_box"] = cc_box

    # 防死循环：层数变了就清零计数；同一层 90 秒内已跳过 >=4 次则本次放行
    hist = _caocao_skip_hist
    if hist["floor"] != floor:
        hist["floor"], hist["times"] = floor, []
    hist["times"] = [t for t in hist["times"] if now - t <= CAOCAO_SKIP_RETRY_WINDOW]
    if len(hist["times"]) >= CAOCAO_SKIP_MAX_IN_WINDOW:
        info["why"] = (f"第{floor}层 {CAOCAO_SKIP_RETRY_WINDOW:.0f}秒内已连跳 "
                       f"{len(hist['times'])} 次曹操面板，防死循环本次放行进入战斗")
        return False, info
    return True, info


def _ban_recent_battle_point(floor):
    """把当前战前面板对应的最近一次地图点位拉进共享跳过表（曹操赠礼/虞姬赠礼/速度避战通用，25px 去重）。
    返回 (本次新增拉黑的点位或None, 日志说明文字)。幂等，已拉黑过不重复追加。"""
    now = time.time()
    fkey = floor if floor is not None else -1
    pt = None
    for rec in reversed(_recent_battle_point_picks):
        if now - rec["ts"] > 60.0:
            continue
        if floor is None or rec.get("floor") in (None, floor):
            pt = rec
            break
    if pt is None:
        return None, "（未查到对应地图点位点击记录，未拉黑具体点位）"
    lst = _caocao_banned_points.setdefault(fkey, [])
    added = not any(math.hypot(pt["cx"] - x, pt["cy"] - y) <= 25.0 for x, y in lst)
    if added:
        lst.append((pt["cx"], pt["cy"]))
        _point_ban_why[(fkey, pt["cx"], pt["cy"])] = "速度避战"
    # 防字典无限增长：非当前层桶太多时清理旧层
    for k in list(_caocao_banned_points.keys()):
        if k not in (fkey, -1) and len(_caocao_banned_points) > 20:
            _caocao_banned_points.pop(k, None)
    ban_txt = (f"，已拉黑该地图战斗点位 @({pt['cx']},{pt['cy']})"
               f"（该层累计拉黑 {len(lst)} 个，退回地图不再选它）")
    return (pt if added else None), ban_txt


def _caocao_mark_skip_and_ban(info, prefix=""):
    """记录一次曹操跳过（节流 2s），并把对应的地图战斗点位拉黑。返回日志附加说明。"""
    now = time.time()
    floor = info.get("floor")
    if now - _caocao_skip_hist["last_at"] >= 2.0:
        _caocao_skip_hist["last_at"] = now
        if info.get("floor") is not None and _caocao_skip_hist.get("floor") != floor:
            _caocao_skip_hist["floor"] = floor
            _caocao_skip_hist["times"] = []
        _caocao_skip_hist["times"] = [
            t for t in _caocao_skip_hist.get("times", []) if now - t <= CAOCAO_SKIP_RETRY_WINDOW
        ]
        _caocao_skip_hist["times"].append(now)
        b = info["cc_box"]
        pt = None
        for rec in reversed(_recent_battle_point_picks):
            if now - rec["ts"] > 60.0:
                continue
            if floor is None or rec.get("floor") in (None, floor):
                pt = rec
                break
        ban_txt = ""
        if pt is not None:
            key = floor if floor is not None else -1
            lst = _caocao_banned_points.setdefault(key, [])
            if not any(math.hypot(pt["cx"] - x, pt["cy"] - y) <= 25.0 for x, y in lst):
                lst.append((pt["cx"], pt["cy"]))
                _point_ban_why[(key, pt["cx"], pt["cy"])] = "曹操赠礼"
            ban_txt = (f"，已拉黑该地图战斗点位 @({pt['cx']},{pt['cy']})"
                       f"（该层累计拉黑 {len(lst)} 个，退回地图不再选它）")
        else:
            ban_txt = "（未查到对应地图点位点击记录，未拉黑具体点位）"
        print(f"{prefix}[AvoidCC] 第{floor}层赠礼面板名条认到「曹操」{list(b)} → 前15层不选曹操的赠礼，"
              f"点「再想一想」换点位{ban_txt}（本窗口第 {len(_caocao_skip_hist['times'])} 次跳过）")
        # 清理非当前层很旧的桶，防字典无限增长
        for k in list(_caocao_banned_points.keys()):
            if k not in (floor, -1) and len(_caocao_banned_points) > 20:
                _caocao_banned_points.pop(k, None)


def _map_battle_candidates(img, roi):
    """在 ROI 内找出所有「战斗.png」匹配框（阈值 0.8，NMS 去重），返回 [(bx, by, tw, th, score), ...] 按分数降序。"""
    tpl = _tpl(MAP_BATTLE_TPL)
    if tpl is None or img is None:
        return []
    x, y, w, h = [int(v) for v in roi]
    sub = img[max(0, y):max(0, y) + h, max(0, x):max(0, x) + w]
    if sub.size == 0 or sub.shape[0] < tpl.shape[0] or sub.shape[1] < tpl.shape[1]:
        return []
    r = cv2.matchTemplate(sub, tpl, cv2.TM_CCOEFF_NORMED)
    ys, xs = np.where(r >= MAP_BATTLE_TPL_THRESHOLD)
    hits = sorted(((float(r[yy, xx]), int(xx + max(0, x)), int(yy + max(0, y))) for yy, xx in zip(ys, xs)),
                  reverse=True)
    kept = []
    for score, bx, by in hits:
        if all(abs(bx - kx) > 20 or abs(by - ky) > 20 for _s, kx, ky in kept):
            kept.append((round(score, 3), bx, by))
            if len(kept) >= 30:
                break
    th_h, tw_w = tpl.shape[0], tpl.shape[1]
    return [(bx, by, tw_w, th_h, s) for s, bx, by in kept]


def _caocao_point_is_banned(floor, cx, cy):
    """判断点击位置 (cx, cy) 是否落在本层已拉黑的曹操战斗点位附近（45px 内）。"""
    lists = [_caocao_banned_points.get(floor if floor is not None else -1) or []]
    if floor is not None:
        lists.append(_caocao_banned_points.get(-1) or [])
    for lst in lists:
        for bx, by in lst:
            if math.hypot(cx - bx, cy - by) <= CAOCAO_BAN_RADIUS:
                return True
    return False


@AgentServer.custom_recognition("pick_map_battle_point")
class PickMapBattlePoint(CustomRecognition):
    """默认战斗的选点识别：找地图上「战斗.png」图标，排除本层已跳过的点位（曹操赠礼 / 虞姬赠礼 /
    速度避战 / 战斗黑名单）；选中后记录点击位置，供避让逻辑把该点位拉黑（不再重复选同一个点位）。"""

    def analyze(self, context, argv):
        try:
            img = _canvas(getattr(argv, "image", None))
            if img is None:
                img = _canvas(_grab(context))
            if img is None:
                return None
            cur_floor, _age = _cached_map_floor()
            if cur_floor is None:
                cur_floor = _map_floor_cache.get("floor")

            cands = _map_battle_candidates(img, MAP_BATTLE_ROI_DEFAULT)
            good = [c for c in cands
                    if not _caocao_point_is_banned(
                        cur_floor, c[0] + c[2] / 2.0, c[1] + c[3] / 2.0 + MAP_BATTLE_CLICK_DY)
                    and not _node_banned(int(c[0] + c[2] / 2),
                                         int(c[1] + c[3] / 2 + MAP_BATTLE_CLICK_DY))]

            if not good and (_caocao_banned_points.get(cur_floor if cur_floor is not None else -1)
                             or _caocao_banned_points.get(-1)):
                # 原 ROI 里的战斗图标都出过曹操 → 扩大到地图节点区域找其它战斗点位
                wide = _map_battle_candidates(img, MAP_BATTLE_ROI_WIDE)
                good = [c for c in wide
                        if not _caocao_point_is_banned(
                            cur_floor, c[0] + c[2] / 2.0, c[1] + c[3] / 2.0 + MAP_BATTLE_CLICK_DY)
                        and not _node_banned(int(c[0] + c[2] / 2),
                                             int(c[1] + c[3] / 2 + MAP_BATTLE_CLICK_DY))]

            if not good:
                now = time.time()
                key = cur_floor if cur_floor is not None else -1
                st = _pick_all_banned
                if cands:
                    if st["floor"] != key:
                        st["floor"], st["hits"] = key, 0
                    # 全黑兜底：第一次全黑先交回其它节点（人像/事件）一轮；下一轮（约 8s 后）还全黑
                    # 说明这张图只剩被拉黑的战斗点位 → 清本层拉黑强制放行，避免空转/流程未走通重启。
                    if now - _pick_battle_log_at["t"] > 8.0:
                        _pick_battle_log_at["t"] = now
                        st["hits"] += 1
                        if st["hits"] >= 2:
                            st["hits"] = 0
                            bx, by, tw, th, score = cands[0]
                            cx, cy = int(bx + tw / 2), int(by + th / 2 + MAP_BATTLE_CLICK_DY)
                            _caocao_banned_points.pop(key, None)
                            _caocao_banned_points.pop(-1, None)
                            for _k in [k for k in _point_ban_why if k[0] in (key, -1)]:
                                _point_ban_why.pop(_k, None)
                            # 战斗黑名单（周勃这类）：解黑该点位并置强制开打，否则面板还会点「再想一想」→ 又全黑环路
                            try:
                                kp = _me_key(cx, cy)
                                rec = _battle_block_seen.pop(kp, None)
                                with _map_event_lock:
                                    _map_event_tries.pop(kp, None)
                                if rec is not None:
                                    _battle_block_force[0], _battle_block_force[1] = True, rec[3]
                            except Exception:
                                pass
                            # 同时把曹操/虞姬防死循环计数推满 → 下一个面板直接放行「开始对局」，
                            # 不再「跳过→全黑→再等 90s」拖时间（2026-12-31 用户：别为了曹操卡住）
                            try:
                                _caocao_skip_hist["floor"] = cur_floor
                                _caocao_skip_hist["times"] = [now] * CAOCAO_SKIP_MAX_IN_WINDOW
                                _yuji_skip_hist["floor"] = cur_floor
                                _yuji_skip_hist["times"] = [now] * YUYI_SKIP_MAX_IN_WINDOW
                            except Exception:
                                pass
                            _recent_battle_point_picks.append({"cx": cx, "cy": cy, "floor": cur_floor, "ts": now})
                            del _recent_battle_point_picks[:-10]
                            try:
                                _battle_block_last[0], _battle_block_last[1] = cx, cy
                                _map_event_last[0], _map_event_last[1] = cx, cy
                            except Exception:
                                pass
                            print(f"[PickBattle] 第{cur_floor}层点位连续两轮全被跳过 → 清空本层跳过记录强制选点 "
                                  f"({cx},{cy}) [模板分 {score}]（只剩被避开的赠礼/黑名单点位时只能接受）")
                            return (int(bx), int(by), int(tw), int(th))
                        try:
                            _why = {}
                            for _c in cands:
                                _lab = _ban_why_label(key, int(_c[0] + _c[2] / 2),
                                                      int(_c[1] + _c[3] / 2 + MAP_BATTLE_CLICK_DY))
                                _why[_lab] = _why.get(_lab, 0) + 1
                            _detail = "、".join(f"{k}×{v}" for k, v in _why.items())
                        except Exception:
                            _detail = "已拉黑"
                        print(f"[PickBattle] 第{cur_floor}层 {len(cands)} 个战斗点位全被跳过（{_detail}）"
                              f"→ 交回其它节点（再一轮仍全无就强制放行）")
                return None

            bx, by, tw, th, score = good[0]
            cx, cy = int(bx + tw / 2), int(by + th / 2 + MAP_BATTLE_CLICK_DY)
            _recent_battle_point_picks.append({"cx": cx, "cy": cy, "floor": cur_floor, "ts": time.time()})
            del _recent_battle_point_picks[:-10]
            # 同步给对方的战斗黑名单/节点记录：命中黑名单点「再想一想」时按这个坐标拉黑节点
            try:
                _battle_block_last[0], _battle_block_last[1] = cx, cy
                _map_event_last[0], _map_event_last[1] = cx, cy
            except Exception:
                pass
            print(f"[PickBattle] 选择战斗点位 ({cx},{cy}) [模板分 {score}]"
                  f"（本层已跳过 {len(_caocao_banned_points.get(cur_floor if cur_floor is not None else -1) or [])} 个点位）")
            return (int(bx), int(by), int(tw), int(th))
        except Exception as e:
            print(f"[PickBattle] 选点异常：{e}")
            return None


@AgentServer.custom_recognition("avoid_caocao")
class AvoidCaoCao(CustomRecognition):
    """前15层战前赠礼面板名条有曹操 → 不选曹操赠礼：拉黑对应点位并返回「再想一想」按钮框。"""

    def analyze(self, context, argv):
        try:
            page = _all_ocr(context)
            ok, info = _caocao_evaluate(context, page)
            if not ok:
                why = info.get("why", "")
                # 只在曹操面板但被防死循环放行时打日志（层数不符等常规未命中不刷屏）
                if "防死循环" in why and time.time() - _caocao_skip_hist["last_at"] > 5:
                    _caocao_skip_hist["last_at"] = time.time()
                    print(f"[AvoidCC] {why}")
                return None
            _caocao_mark_skip_and_ban(info)
            b = info["skip_box"]
            return (int(b[0]), int(b[1]), int(b[2]), int(b[3]))
        except Exception as e:
            print(f"[AvoidCC] 识别异常：{e}")
            return None


# ==================== 所有层数避开虞姬的赠礼 ====================
# 实机案例 2026-12-24：战前赠礼三选一面板（项羽/虞姬/韩信），虞姬在第2张卡名条。
# 注意：名条下方紧跟黄色序号「壹/贰/叁」，OCR 常把整列读成一个词（实测读出「虞姬贰」，框 [460,137,37,144]），
# 因此按子串「虞姬」匹配，中心点落在名条 ROI 内即命中。与曹操不同：虞姬不限制层数，也不需要层数缓存。
YUYI_NAME_KEYS = ("虞姬",)
YUYI_SKIP_RETRY_WINDOW = 90.0           # 防死循环窗口（秒）
YUYI_SKIP_MAX_IN_WINDOW = 4             # 同一层 90 秒内最多连跳 4 次虞姬面板，第 5 次放行防整张图全是虞姬时死循环
_yuji_skip_hist = {"floor": None, "times": [], "last_at": 0.0}


def _yuji_in_name_roi(page):
    """全屏 OCR 结果里，名条 ROI 内的「虞姬」命中框（兼容「虞姬贰」「虞姬壹」等连读）。"""
    x0, y0, w0, h0 = CAOCAO_NAME_ROI
    for t, b in page:
        s = str(t or "").replace(" ", "")
        if not any(k in s for k in YUYI_NAME_KEYS):
            continue
        cx = b[0] + b[2] / 2.0
        cy = b[1] + b[3] / 2.0
        if x0 <= cx <= x0 + w0 and y0 <= cy <= y0 + h0:
            return b
    return None


def _yuji_evaluate(context, page):
    """判定当前帧是否属于「应避开的虞姬赠礼面板」（所有层数生效，不依赖层数缓存）。"""
    now = time.time()
    floor, _age = _cached_map_floor() if "_cached_map_floor" in globals() else (None, 0.0)
    info = {"floor": floor}
    # 面板特征：同时有「开始对局」和「再想一想」
    start_box = next((b for t, b in page if "开始对局" in str(t)), None)
    skip_box = next((b for t, b in page if "再想一想" in str(t)), None)
    if not start_box or not skip_box:
        info["why"] = "不是「开始对局 / 再想一想」战前赠礼面板"
        return False, info
    info["start_box"] = start_box
    info["skip_box"] = skip_box

    yj_box = _yuji_in_name_roi(page)
    if not yj_box:
        info["why"] = "三张候选卡名条里没认到「虞姬」"
        return False, info
    info["yj_box"] = yj_box

    # 防死循环：按层数分开计数（层数缓存缺失时用 -1 桶），90 秒内连跳 >=4 次后第 5 次放行
    fkey = floor if floor is not None else -1
    hist = _yuji_skip_hist
    if hist["floor"] != fkey:
        hist["floor"], hist["times"] = fkey, []
    hist["times"] = [t for t in hist["times"] if now - t <= YUYI_SKIP_RETRY_WINDOW]
    if len(hist["times"]) >= YUYI_SKIP_MAX_IN_WINDOW:
        info["why"] = (f"{('第' + str(floor) + '层') if floor else '当前层'} {YUYI_SKIP_RETRY_WINDOW:.0f}秒内已连跳 "
                       f"{len(hist['times'])} 次虞姬面板，防死循环本次放行进入战斗")
        return False, info
    return True, info


@AgentServer.custom_recognition("avoid_yuji")
class AvoidYuJi(CustomRecognition):
    """所有层数：战前赠礼面板名条有「虞姬」→ 不选虞姬赠礼：拉黑对应点位并返回「再想一想」按钮框。
    同一面板若也符合「前15层避开曹操」，优先按曹操处理（不让虞姬抢先）。"""

    def analyze(self, context, argv):
        try:
            page = _all_ocr(context)
            # 同一张面板同时满足避开曹操时：优先避开曹操（曹操拉黑/日志/计数口径优先）
            cc_ok, cc_info = _caocao_evaluate(context, page)
            if cc_ok:
                _caocao_mark_skip_and_ban(cc_info, prefix="[AvoidYJ→优先曹操] ")
                b = cc_info["skip_box"]
                return (int(b[0]), int(b[1]), int(b[2]), int(b[3]))

            ok, info = _yuji_evaluate(context, page)
            if not ok:
                why = info.get("why", "")
                if "防死循环" in why and time.time() - _yuji_skip_hist["last_at"] > 5:
                    _yuji_skip_hist["last_at"] = time.time()
                    print(f"[AvoidYJ] {why}")
                return None
            now = time.time()
            if now - _yuji_skip_hist["last_at"] >= 2.0:
                _yuji_skip_hist["last_at"] = now
                _yuji_skip_hist["times"].append(now)
                # 与曹操同一套拉黑规则：拉黑该地图战斗点位，退回后不再选同一个点位
                floor = info.get("floor")
                fkey = floor if floor is not None else -1
                pt = None
                for rec in reversed(_recent_battle_point_picks):
                    if now - rec["ts"] > 60.0:
                        continue
                    if floor is None or rec.get("floor") in (None, floor):
                        pt = rec
                        break
                ban_txt = ""
                if pt is not None:
                    lst = _caocao_banned_points.setdefault(fkey, [])
                    if not any(math.hypot(pt["cx"] - x, pt["cy"] - y) <= 25.0 for x, y in lst):
                        lst.append((pt["cx"], pt["cy"]))
                        _point_ban_why[(fkey, pt["cx"], pt["cy"])] = "虞姬赠礼"
                    ban_txt = f"，已拉黑该地图战斗点位 @({pt['cx']},{pt['cy']})（累计拉黑 {len(lst)} 个）"
                else:
                    ban_txt = "（未查到对应地图点位点击记录，未拉黑具体点位）"
                print(f"[AvoidYJ] 赠礼面板名条认到「虞姬」{list(info['yj_box'])}"
                      f"（层数缓存={info.get('floor')}）→ 不选虞姬的赠礼，点「再想一想」{ban_txt}"
                      f"（本窗口第 {len(_yuji_skip_hist['times'])} 次跳过）")
            b = info["skip_box"]
            return (int(b[0]), int(b[1]), int(b[2]), int(b[3]))
        except Exception as e:
            print(f"[AvoidYJ] 识别异常：{e}")
            return None


# ==================== 对局前按敌方速度筛选（≤ 记录武将速度） ====================
# 实机案例（2026-12-24）：
#   「小乔初嫁」面板（2敌 周瑜+6/小乔+7）：速度标签 [454,162,40,21] 数值 [556,162,25,23]、
#     标签 [846,161,50,24] 数值 [949,165,23,17]；开始对局文字 [413,600,113,24]、再想一想 [750,600,112,24]。
#   「帝王之血」面板（3敌 刘邦+1/刘备+2/刘协+5）：卡片列数与横向位置随人数变化，
#     故不写死数值列 x，按「速度」标签中心 y±10 往右找同行的 +N 数值（兼容「速度：+7」连读）。
SPEED_LABEL_Y_RANGE = (140, 190)         # 战役属性「速度」行标签中心 y 范围（下一行初始手牌中心 y≈196）
SPEED_LABEL_X_RANGE = (250, 1210)        # 各卡属性标签列 x 范围（避开左侧竖排名条）
SPEED_VALUE_MAX_DX = 95                  # 数值框左沿距标签右沿的最大间距
SPEED_SKIP_RETRY_WINDOW = 90.0           # 防死循环窗口（秒）
SPEED_SKIP_MAX_IN_WINDOW = 4             # 90 秒内最多连跳 4 次高速面板，第 5 次兜底开打
_speed_skip_hist = {"floor": None, "times": [], "last_at": 0.0}
_recorded_speed_cache = {"ts": 0.0, "val": None}
# 2026-12-26 用户要求：识别速度（敌方速度避战 + 武将属性/速度记录）增加开关。
# interface.json 的「速度避战」开关通过 pipeline_override 把 enable_speed=Yes/No 写进相关节点的
# custom_recognition_param / custom_action_param；没有传/未被替换（引擎裸跑）时不改动，保持默认开启。
_speed_feature = {"enabled": True}


def _speed_switch_sync(param):
    """同步「识别速度避战」开关，返回当前是否开启。param 里没有有效值时保持现状。"""
    if isinstance(param, dict):
        raw = param.get("enable_speed")
        if raw is not None:
            s = str(raw).strip()
            if s and "{" not in s:
                new_val = s.lower() in ("yes", "true", "1", "on", "开启", "开")
                if new_val != _speed_feature["enabled"]:
                    _speed_feature["enabled"] = new_val
                    if new_val:
                        print("[SpeedSwitch] 识别速度避战已开启：战前按敌方速度筛选、记录武将属性")
                    else:
                        print("[SpeedSwitch] 识别速度避战已关闭：不识别敌方速度、不跳过任何战斗，武将属性/速度也不再记录")
    return bool(_speed_feature["enabled"])


def _speed_feature_enabled():
    return bool(_speed_feature.get("enabled", True))


def _recorded_hero_speed():
    """读取「武将信息」记录的当前速度总值：优先 resource/hero_attr_record.json（重启不丢），其次内存缓存。

    返回数值（如吕布 8）；无记录或异常返回 None。
    """
    now = time.time()
    if now - _recorded_speed_cache["ts"] < 5.0:
        return _recorded_speed_cache["val"]
    val = None
    try:
        if os.path.exists(HERO_ATTR_FILE):
            with open(HERO_ATTR_FILE, "r", encoding="utf-8") as f:
                bank = json.load(f) or {}
            # 优先 latest.values["速度"]；若为 null（旧进程漏读覆盖过）则沿 history 从新到旧找最近一条有效速度
            recs = [bank.get("latest")] + list(reversed(bank.get("history") or []))
            for rec in recs:
                if not isinstance(rec, dict):
                    continue
                v = (rec.get("values") or {}).get("速度")
                if v is None and isinstance(rec.get("attrs"), dict):
                    v = (rec["attrs"].get("速度") or {}).get("value")
                if isinstance(v, (int, float)):
                    val = float(v)
                    break
    except Exception as e:
        print(f"[AvoidSpd] 读 hero_attr_record.json 异常：{e}")
    if val is None:
        try:
            cached = _cached_hero_attrs() or {}
            v = (cached.get("values") or {}).get("速度")
            if isinstance(v, (int, float)):
                val = float(v)
        except Exception:
            pass
    _recorded_speed_cache["ts"] = now
    _recorded_speed_cache["val"] = val
    return val


def _speed_panel_speeds(page):
    """从战前预览面板 OCR 结果解析敌方各卡速度列表（按卡片从左到右排序），如 [6, 7]。"""
    results = []  # (cx_label, cy_label, speed_val)
    for t, b in page or []:
        s = str(t or "").replace(" ", "").strip()
        if not s.startswith("速度") or b is None:
            continue
        bx, by, bw, bh = b
        lcx, lcy = bx + bw / 2.0, by + bh / 2.0
        if not (SPEED_LABEL_Y_RANGE[0] <= lcy <= SPEED_LABEL_Y_RANGE[1]):
            continue
        if not (SPEED_LABEL_X_RANGE[0] <= lcx <= SPEED_LABEL_X_RANGE[1]):
            continue
        # 1) 标签自带数字：如「速度：+7」「速度+7」
        after = s[2:].lstrip("：:：").strip()
        m_self = re.search(r"[+-]?\d+", after)
        val = None
        if m_self:
            val = int(m_self.group(0))
        else:
            # 2) 标签右侧同行找数字框：如「+6」「6」
            best = None
            for t2, b2 in page or []:
                s2 = str(t2 or "").replace(" ", "").strip()
                if not s2 or b2 is None:
                    continue
                m2 = re.fullmatch(r"[+-]?\d+", s2.rstrip("：:"))
                if not m2:
                    continue
                vx = b2[0]
                vy = b2[1] + b2[3] / 2.0
                if abs(vy - lcy) > 10:
                    continue
                if not (-5 <= vx - (bx + bw) <= SPEED_VALUE_MAX_DX):
                    continue
                if best is None or vx < best[0]:
                    best = (vx, int(m2.group(0)))
            if best is not None:
                val = best[1]
        if val is not None:
            results.append((lcx, lcy, val))
    results.sort(key=lambda p: p[0])
    dedup = []
    for lcx, lcy, val in results:
        if any(abs(lcx - p[0]) < 25 and abs(lcy - p[1]) < 12 for p in dedup):
            continue
        dedup.append((lcx, lcy, val))
    return [int(p[2]) for p in dedup]


def _speed_evaluate(context, page):
    """判定当前战前面板是否因「敌方最高速度 > 记录速度」需要点「再想一想」跳过。

    通过条件（返回 False）：非战前面板 / 读不到记录速度 / 本面板没解析到速度 / max(敌方速度) <= 记录速度（≤10 也能打）/ 防死循环第5次放行。
    返回 (是否应跳过, 信息字典)。只读计数与判断，点击计数由 AvoidSpeed.analyze 节流写入。
    """
    if not _speed_feature_enabled():
        return False, {"why": "识别速度避战已关闭（不按敌方速度拦截，直接开打）"}
    now = time.time()
    start_box = next((b for t, b in page or [] if "开始对局" in str(t)), None)
    skip_box = next((b for t, b in page or [] if "再想一想" in str(t)), None)
    info = {"start_box": start_box, "skip_box": skip_box}
    if not start_box or not skip_box:
        info["why"] = "不是「开始对局 / 再想一想」战前面板"
        return False, info
    speeds = _speed_panel_speeds(page)
    info["speeds"] = speeds
    if not speeds:
        info["why"] = "面板未解析到敌方速度（本面板不拦，放行）"
        return False, info
    threshold = _recorded_hero_speed()
    info["threshold"] = threshold
    if threshold is None:
        info["why"] = "暂无记录武将速度，速度筛选不拦"
        return False, info
    max_sp = max(speeds)
    info["max_speed"] = max_sp
    # 2026-12-26 实机（221层「药到病除」卡死）：战前面板的敌方速度是「战役属性」口径（高层的 +300~400），
    # 而 hero_attr_record 里记录的武将速度是基础属性（22/11 这种），两者不是同一把尺子；
    # 继续按数值比较会把高层所有战斗都判成「敌方更快」→ 3 个战斗点全拉黑 → 只能反复点事件最后卡死。
    # 口径明显不一致（敌方 ≥100 而记录 <100）时不拦，照常开打。
    if max_sp >= 100 and threshold < 100:
        info["why"] = (f"敌方速度 {speeds} 最高 {max_sp} 是战役属性口径(≥100)，记录速度 {threshold:g} 是基础属性，"
                       f"口径不一致 → 本次不拦、正常开打")
        return False, info
    if max_sp <= threshold:
        info["why"] = f"敌方速度 {speeds} 最高 {max_sp} <= 记录速度 {threshold:g} → 达标"
        return False, info

    floor, _age = _cached_map_floor() if "_cached_map_floor" in globals() else (None, 0.0)
    info["floor"] = floor
    fkey = floor if floor is not None else -1
    hist = _speed_skip_hist
    if hist["floor"] != fkey:
        hist["floor"], hist["times"] = fkey, []
    hist["times"] = [t for t in hist["times"] if now - t <= SPEED_SKIP_RETRY_WINDOW]
    if len(hist["times"]) >= SPEED_SKIP_MAX_IN_WINDOW:
        info["why"] = (f"敌方最高速度 {max_sp} > 记录速度 {threshold:g}，但 {SPEED_SKIP_RETRY_WINDOW:.0f}秒内"
                       f"已连跳 {len(hist['times'])} 次高速面板，防死循环本次放行开打")
        return False, info
    info["why"] = f"敌方速度 {speeds} 最高 {max_sp} > 记录速度 {threshold:g} → 跳过"
    return True, info


@AgentServer.custom_recognition("avoid_speed")
class AvoidSpeed(CustomRecognition):
    """战前确认面板中若 max(敌方速度) > 记录武将速度 → 命中并返回「再想一想」按钮框（≤ 记录速度均可打）。"""

    def analyze(self, context, argv):
        try:
            if not _speed_switch_sync(_param_dict(argv)):
                return None
            page = _all_ocr(context)
            ok, info = _speed_evaluate(context, page)
            if not ok:
                why = info.get("why", "")
                if "防死循环" in why and time.time() - _speed_skip_hist["last_at"] > 5:
                    _speed_skip_hist["last_at"] = time.time()
                    print(f"[AvoidSpd] {why}")
                elif info.get("speeds") and "达标" not in why and "暂无" not in why and "未解析" not in why:
                    pass
                return None
            # 与曹操/虞姬同一套规则：拉黑对应地图战斗点位，退回后「默认战斗」不再选同一个点位
            # 拉黑本身幂等且不受 2s 日志节流限制（避免 2 秒内连开两个高速点漏拉黑第二个）
            added_pt, ban_txt = _ban_recent_battle_point(info.get("floor"))
            now = time.time()
            if now - _speed_skip_hist["last_at"] >= 2.0 or added_pt is not None:
                _speed_skip_hist["last_at"] = now
                _speed_skip_hist["times"].append(now)
                print(f"[AvoidSpd] {info['why']} → 点「再想一想」{list(info['skip_box'])}"
                      f"{ban_txt}（本窗口第 {len(_speed_skip_hist['times'])} 次跳过，层数缓存={info.get('floor')}）")
            b = info["skip_box"]
            return (int(b[0]), int(b[1]), int(b[2]), int(b[3]))
        except Exception as e:
            print(f"[AvoidSpd] 识别异常：{e}")
            return None


@AgentServer.custom_recognition("start_battle_guard")
class StartBattleGuard(CustomRecognition):
    """替代原「开始对局」节点的纯 OCR 识别：常规照常返回「开始对局」框；
    但当前帧属于「前15层含曹操」「任意层含虞姬」或「敌方最高速度>记录速度（且未触发防死循环放行）」
    的面板时返回 None，保证任何 next 路径都不会误点进战斗。"""

    def analyze(self, context, argv):
        try:
            speed_on = _speed_switch_sync(_param_dict(argv))
            page = _all_ocr(context, CAOCAO_START_ROI)
            start_box = next((b for t, b in page if "开始对局" in str(t)), None)
            if not start_box:
                return None
            # 触发守卫时再做一次全屏判断（前15层曹操优先拦截 + 虞姬全层数拦截 + 敌方速度拦截）
            full_page = _all_ocr(context)
            ok_cc, _info = _caocao_evaluate(context, full_page)
            if ok_cc:
                return None
            ok_yj, _ = _yuji_evaluate(context, full_page)
            if ok_yj:
                return None
            if speed_on:
                ok_sp, _sp_info = _speed_evaluate(context, full_page)
                if ok_sp:
                    return None
            return (int(start_box[0]), int(start_box[1]), int(start_box[2]), int(start_box[3]))
        except Exception as e:
            print(f"[AvoidCC] 开始对局守卫异常（按放行处理）：{e}")
            return None


# ==================== 神秘修仙女：选择后记录选项 ====================
# 2026-12-24 实机流程（18层，吕布局）：
#   地图圆形头像（案例在 (737,489)）点开 → 弹窗标题「神秘修仙女」，说明「女道士在讲述修行的奥妙。」，
#   左键「选择武将」[414,598,118,28]、右键「再想一想」[749,600,112,24]。
#   点「选择武将」→ 三行竖排选项（无返回键，不选关不掉），底部写「请选择一项赠礼」[546,595,187,27]：
#     ① 百骸复生 [561,185,88,24]：每场战斗中的每个敌人阵亡后会重新登场1次：在之后的每场战斗胜利后，可以选择2次武将赠礼
#     ② 化阳为阴 [561,311,87,23]：随机失去2个武将驰援，额外获得1个摸牌阶段
#     ③ 无心修道 [557,436,92,28]：暂不修行，获得1张魏华存的武将牌
# 冲突防护：底部「请选择一项赠礼」会命中「选择赠礼」节点，而单人物赠礼 _single_gift_pick 认不出信物/驰援时
#   会兜底点最长一行（容易点进「百骸复生」让敌人复活）。已在 HandleGiftSelection 里加守卫改调本模块。
MYSTIC_WOMAN_NAME = "神秘修仙女"
MYSTIC_WOMAN_FILE = os.path.normpath(os.path.join(CONFIG_DIR, "..", "resource", "mysterious_woman_record.json"))
MYSTIC_WOMAN_OPTION_ROI = (520, 150, 680, 380)      # 三行标题+说明区域（x520~1200, y150~530）
MYSTIC_WOMAN_BANDS = ((168, 278), (290, 398), (416, 526))  # 三行各自的纵向区间（按框中心 y）
MYSTIC_WOMAN_MAX_HISTORY = 300
MYSTIC_WOMAN_DEFAULT_PICK = "__rules__"   # "__rules__" = 走禁选/避选规则；"__record_only__" = 只记录不点；其它字符串 = 强制指定选项名
# 硬禁（无条件禁止选择）：敌人复活类 + 进入回合类
MYSTIC_WOMAN_HARD_BAN_KEYS = ("百骸复生", "重新登场", "复活", "进入回合", "进人回合", "额外回合")
MYSTIC_WOMAN_REVIVE_KEYS = ("百骸复生", "重新登场", "复活")
MYSTIC_WOMAN_PICK_RETRY = 2
_mystic_woman_state = {"last_sig": None, "last_hist_at": 0.0}


def _mystic_woman_state_kind(page):
    """判断当前是神秘修仙女的哪个阶段：options=三行选项面板，intro=选择武将/再想一想弹窗，None=无关页面。"""
    if not page:
        return None
    text = " ".join(str(t or "") for t, _b in page)
    if MYSTIC_WOMAN_NAME not in text:
        return None
    if any("选择一项赠礼" in str(t or "") for t, _b in page):
        return "options"
    if any("选择武将" in str(t or "") for t, _b in page):
        return "intro"
    return None


def _mystic_woman_parse_options(page):
    """从全屏 OCR 结果里解析三行选项 → [{"index":1,"name":...,"desc":...,"box":[x,y,w,h]}, ...]。"""
    opts = []
    for bi, (y1, y2) in enumerate(MYSTIC_WOMAN_BANDS):
        row = []
        for t, b in page:
            s = str(t or "").strip()
            if not s or "请选择" in s or "背包" in s or "仓库" in s:
                continue
            cx = b[0] + b[2] / 2.0
            cy = b[1] + b[3] / 2.0
            if cx < MYSTIC_WOMAN_OPTION_ROI[0] or cx > 1220:
                continue
            if not (y1 <= cy <= y2):
                continue
            row.append((cy, b[0], s, list(b)))
        if not row:
            continue
        row.sort(key=lambda it: (it[0], it[1]))
        top_cy = row[0][0]
        # 同一水平线（相差 <=15px）的短块拼成标题，其余按行拼成效果说明
        title_parts = sorted([it for it in row if abs(it[0] - top_cy) <= 15], key=lambda it: it[1])
        body_parts = sorted([it for it in row if abs(it[0] - top_cy) > 15],
                            key=lambda it: (round(it[0] / 16), it[1]))
        title = "".join(it[2] for it in title_parts).strip()
        desc = "".join(it[2] for it in body_parts).strip()
        if not title or len(title) > 12:
            continue
        tbox = title_parts[0][3]
        opts.append({
            "index": bi + 1,
            "name": title,
            "desc": desc,
            "box": [int(v) for v in tbox],
            "click": [int(tbox[0] + tbox[2] // 2 + 40), int(tbox[1] + tbox[3] // 2)],
        })
    return opts


def _record_mystic_woman_options(options, source="node", chosen=""):
    """把本次遇到的神秘修仙女选项写入内存态与 resource/mysterious_woman_record.json，并打日志。"""
    now = time.time()
    sig = ";".join(f"{o['name']}|{o['desc']}" for o in options)
    floor, _age = _cached_map_floor() if "_cached_map_floor" in globals() else (None, 0.0)
    rec = {
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ts": round(now, 3),
        "floor": floor,
        "source": source,
        "options": options,
        "signature": sig,
        "chosen": chosen or "",
    }
    # 同一面板停留会反复触发：20 秒内相同签名只刷新 latest，不重复堆 history
    is_new_sample = (sig != _mystic_woman_state.get("last_sig")) or (now - _mystic_woman_state.get("last_hist_at", 0.0) > 20.0)
    try:
        bank = {"latest": None, "history": []}
        if os.path.exists(MYSTIC_WOMAN_FILE):
            try:
                with open(MYSTIC_WOMAN_FILE, "r", encoding="utf-8") as f:
                    old = json.load(f)
                if isinstance(old, dict) and isinstance(old.get("history"), list):
                    bank["history"] = old["history"]
            except Exception:
                pass
        if is_new_sample:
            bank["history"].append(rec)
            bank["history"] = bank["history"][-MYSTIC_WOMAN_MAX_HISTORY:]
        else:
            # latest 保留首次记录时间或刷新最新时间均可，这里刷新最新并保留历史干净
            pass
        bank["latest"] = rec
        with open(MYSTIC_WOMAN_FILE, "w", encoding="utf-8") as f:
            json.dump(bank, f, ensure_ascii=False, indent=2)
        _mystic_woman_state["last_sig"] = sig
        if is_new_sample:
            _mystic_woman_state["last_hist_at"] = now
    except Exception as e:
        print(f"[MysticWoman] 写选项记录文件失败：{e}")

    marks = ("①", "②", "③")
    brief = " | ".join(
        f"{marks[i] if i < 3 else o['index']}「{o['name']}」{o['desc']}" for i, o in enumerate(options)
    )
    print(f"[MysticWoman] 记录神秘修仙女选项（{source}，层数缓存={floor}）：{brief}")


def _mystic_woman_click_opt(context, opt):
    b = opt["box"]
    _click_box(context, b)
    time.sleep(_jitter(1.3))


def _mystic_woman_close_popups(context):
    """选项生效后若出现「恭喜获得 / 点击空白」结算提示则点掉回地图。"""
    for _ in range(3):
        page = _all_ocr(context)
        if _mystic_woman_state_kind(page):
            return
        close = next(((t, b) for t, b in page if "点击空白" in str(t) or "恭喜获得" in str(t)), None)
        if not close:
            return
        print(f"[MysticWoman] 选项后弹「{close[0]}」→ 点击关闭")
        _click_box(context, close[1])
        time.sleep(_jitter(1.0))


def _mystic_woman_high_prio_holdings(cat1_raw="", cat2_raw=""):
    """当前已拿到手的高优先级信物/驰援武将名单（基于赠礼记账 _gift_taken + UI cat1/cat2 名单）。

    高优先信物 = cat1 名单内且已拿到「信物」的武将；
    高优先驰援 = cat2 名单 ∪ 龙且/范增（8 分最高档驰援），且已拿到「驰援」的武将。
    """
    ctx = _gift_ctx_get()
    r1 = (cat1_raw or "").strip() or ctx.get("cat1") or ""
    r2 = (cat2_raw or "").strip() or ctx.get("cat2") or ""
    l1 = _parse_list(r1, CAT1_DEFAULT)
    l2 = _parse_list(r2, CAT2_DEFAULT)
    with _gift_taken_lock:
        snap = {k: set(v) for k, v in _gift_taken.items()}
    norm_snap = {}
    for k, v in snap.items():
        norm_snap[_norm_hero(_hero_alias(k)).replace(" ", "")] = v

    def _has(hero, label):
        key = _norm_hero(_hero_alias(hero)).replace(" ", "")
        return label in norm_snap.get(key, set())

    xw_holders = []
    for h in l1:
        if _has(h, "信物") and h not in xw_holders:
            xw_holders.append(h)
    cy_holders = []
    for h in list(l2) + list(CHIYUAN_TOP_XINWU):
        if _has(h, "驰援") and h not in cy_holders:
            cy_holders.append(h)
    return xw_holders, cy_holders


def _mystic_woman_choose(options, cat1_raw="", cat2_raw=""):
    """按用户禁选/避选规则挑一项，返回 (chosen_option, reason)。

    硬禁（永不主动选）：敌人复活（百骸复生/复活/重新登场）、进入回合（进入回合/额外回合）。
    软避（有高优先级信物/驰援时不选）：失去信物 / 失去驰援（如 化阳为阴）。
    防死循环兜底：全软避则放宽软避；全硬禁（理论极罕见）选不含敌人复活的第一项并大字告警。
    """
    xw_holders, cy_holders = _mystic_woman_high_prio_holdings(cat1_raw, cat2_raw)
    print(f"[MysticWoman] 当前持有高优先信物：{'、'.join(xw_holders) or '无'}；高优先驰援：{'、'.join(cy_holders) or '无'}")

    scored = []
    for idx, o in enumerate(options):
        txt = (o["name"] + o["desc"]).replace(" ", "")
        hard_why = ""
        for k in MYSTIC_WOMAN_HARD_BAN_KEYS:
            if k in txt:
                hard_why = f"硬禁词「{k}」"
                break
        lose_xw = ("失去" in txt or "丟失" in txt) and "信物" in txt
        lose_cy = ("失去" in txt or "丟失" in txt) and "驰援" in txt
        soft_why = ""
        if lose_xw and xw_holders:
            soft_why = "持有高优先信物(" + "、".join(xw_holders[:3]) + ")，避选失去信物"
        elif lose_cy and cy_holders:
            soft_why = "持有高优先驰援(" + "、".join(cy_holders[:3]) + ")，避选失去驰援"
        tag = "硬禁:" + hard_why if hard_why else ("软避:" + soft_why if soft_why else "可选")
        scored.append({"opt": o, "idx": idx, "txt": txt, "hard": hard_why, "soft": soft_why, "tag": tag})
        print(f"[MysticWoman]   第{o['index']}项「{o['name']}」→ [{tag}]")

    clean_pool = [s for s in scored if not s["hard"] and not s["soft"]]
    if clean_pool:
        # 干净候选里优先「暂不修行/无心修道」这类纯拿卡无副作用项，其余保持从上到下顺序
        clean_pool.sort(key=lambda s: (0 if ("暂不修行" in s["txt"] or "无心修道" in s["txt"]) else 1, s["idx"]))
        return clean_pool[0]["opt"], "规则首选（不触发硬禁/软避）"

    non_hard = [s for s in scored if not s["hard"]]
    if non_hard:
        non_hard.sort(key=lambda s: (0 if ("暂不修行" in s["txt"] or "无心修道" in s["txt"]) else 1, s["idx"]))
        print("[MysticWoman] ⚠ 可选池为空（非硬禁项全触发软避）→ 放宽软避，挑一项非硬禁的脱身")
        return non_hard[0]["opt"], "软避放宽（其余非硬禁项也触发避选）"

    # 三项全硬禁的极端兜底：优先不选敌人复活，避免卡死在无返回键页面
    non_revive = [s for s in scored if not any(k in s["txt"] for k in MYSTIC_WOMAN_REVIVE_KEYS)]
    pick = (non_revive or scored)[0]
    print(f"[MysticWoman] ⚠⚠ 三项全部命中硬禁，防死循环被迫选「{pick['opt']['name']}」（优先避开敌人复活）")
    return pick["opt"], "极端防死循环兜底（三项全硬禁）"


def _mystic_woman_step(context, pick_after=MYSTIC_WOMAN_DEFAULT_PICK, source="node", cat1_raw="", cat2_raw=""):
    """统一处理神秘修仙女：弹窗阶段点「选择武将」→ 读三行选项并记录 → 按禁选/避选规则选一项关面板。

    pick_after 默认 "__rules__" 走规则；"__record_only__"（或 None）只记录不点；其余非空字符串强制指定选项名（硬禁除外）。
    永远返回 True，异常只打日志不抛栈。
    """
    try:
        for _outer in range(3):
            page = _all_ocr(context)
            kind = _mystic_woman_state_kind(page)
            if kind == "intro":
                join_box = next((b for t, b in page if "选择武将" in str(t)), None)
                if join_box:
                    print("[MysticWoman] 神秘修仙女弹窗 → 点「选择武将」查看选项")
                    _click_box(context, join_box)
                    time.sleep(_jitter(1.4))
                    continue
                return True
            if kind != "options":
                # 已不在神秘修仙女界面（可能上一步已处理完）
                return True

            options = _mystic_woman_parse_options(page)
            if len(options) < 2:
                time.sleep(_jitter(0.8))
                page = _all_ocr(context)
                if _mystic_woman_state_kind(page) != "options":
                    return True
                options = _mystic_woman_parse_options(page)
            if not options:
                print("[MysticWoman] 神秘修仙女选项面板没解析到有效行，本次不盲点")
                return True

            mode = pick_after
            if mode is None or str(mode).strip() in ("", "__record_only__"):
                _record_mystic_woman_options(options, source=source, chosen="")
                print("[MysticWoman] 参数为只记录模式，不点选项（面板保持打开）")
                return True

            mode_s = str(mode).strip()
            if mode_s == MYSTIC_WOMAN_DEFAULT_PICK or mode_s == "__rules__":
                chosen_obj, reason = _mystic_woman_choose(options, cat1_raw=cat1_raw, cat2_raw=cat2_raw)
            else:
                forced = next((o for o in options if mode_s in o["name"]), None)
                if forced is not None:
                    ftxt = forced["name"] + forced["desc"]
                    if any(k in ftxt for k in MYSTIC_WOMAN_HARD_BAN_KEYS):
                        print(f"[MysticWoman] 强制指定的「{forced['name']}」命中硬禁，拒绝强选，改走规则")
                        chosen_obj, reason = _mystic_woman_choose(options, cat1_raw=cat1_raw, cat2_raw=cat2_raw)
                    else:
                        chosen_obj, reason = forced, f"参数指定「{mode_s}」"
                else:
                    print(f"[MysticWoman] 指定「{mode_s}」不在本屏选项里，改走规则")
                    chosen_obj, reason = _mystic_woman_choose(options, cat1_raw=cat1_raw, cat2_raw=cat2_raw)

            _record_mystic_woman_options(options, source=source, chosen=f"{chosen_obj['name']}（{reason}）")

            for attempt in range(1, MYSTIC_WOMAN_PICK_RETRY + 1):
                print(f"[MysticWoman] 选择「{chosen_obj['name']}」（{reason}，第 {attempt} 次）{chosen_obj['box']}")
                _mystic_woman_click_opt(context, chosen_obj)
                after = _all_ocr(context)
                if _mystic_woman_state_kind(after) != "options":
                    _mystic_woman_close_popups(context)
                    print(f"[MysticWoman] 已选「{chosen_obj['name']}」，选项面板已关闭")
                    return True
            print(f"[MysticWoman] 连点 {MYSTIC_WOMAN_PICK_RETRY} 次面板仍在，先交回 pipeline")
            return True
    except Exception as e:
        print(f"[MysticWoman] 处理异常：{e}")
    return True


@AgentServer.custom_recognition("mysterious_woman")
class MysteriousWoman(CustomRecognition):
    """命中「神秘修仙女」的选择武将弹窗或三行选项面板（纯地图不抢圆点点击，地图交给武将事件）。"""

    def analyze(self, context, argv):
        try:
            page = _all_ocr(context)
            kind = _mystic_woman_state_kind(page)
            if kind in ("intro", "options"):
                b = next((b for t, b in page if MYSTIC_WOMAN_NAME in str(t)), (520, 100, 240, 50))
                return (int(b[0]), int(b[1]), int(b[2]), int(b[3]))
            return None
        except Exception as e:
            print(f"[MysticWoman] 识别异常：{e}")
            return None


@AgentServer.custom_action("handle_mysterious_woman")
class HandleMysteriousWoman(CustomAction):
    """神秘修仙女节点动作：点进选项 → 记录三行选项到 JSON/日志 → 按硬禁/软避规则选一项脱身。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            params = json.loads(argv.custom_action_param) if isinstance(argv.custom_action_param, str) else (argv.custom_action_param or {})
        except Exception:
            params = {}
        cat1_raw = params.get("cat1_list", "") or ""
        cat2_raw = params.get("cat2_list", "") or ""
        if cat1_raw or cat2_raw:
            ctx = _gift_ctx_get()
            # 保留已登记的屏蔽/整理配置，只刷新名单上下文供优先级判断共用
            _set_gift_ctx(cat1_raw or ctx.get("cat1", ""), cat2_raw or ctx.get("cat2", ""),
                          ctx.get("blocked"), ctx.get("tidy", True))
        pick_after = params.get("pick_after", MYSTIC_WOMAN_DEFAULT_PICK)
        return _mystic_woman_step(context, pick_after=pick_after, source="mysterious_woman_node",
                                  cat1_raw=cat1_raw, cat2_raw=cat2_raw)


# 点开后按标题权重分判断：
#   对应 5 类人事件在权重面板 node_* 分值 >= 0 → 参与；< 0 → 有「再想一想」就跳过并拉黑该人像位置。
#   若全层人像都因负分被跳过拉黑，按各自权重分从高到低（负得最少优先）兜底选一个，防卡死。
# 仍在白名单的只有事件里能拿到的正面技能（制造面板万一已进、退不出去时的保底取舍）
EVENT_JOIN_KEYS = ("何以家为", "奇画策算")
_map_event_tries = {}
_map_event_seen = {}         # 本层点开过的负面节点：key -> (优先级序号, cx, cy)
_map_event_fallback_used = [False]  # 本层是否已经用过「避不开兜底」，防同层反复兜底
_map_event_fb_ts = [0.0]            # 上次执行兜底的时间戳：用 90s 冷却代替一次性死锁，允许失败重试
_map_event_lock = threading.Lock()
_map_event_last = [0, 0]     # 最近点开的人像节点位置，「跳过」两次后必须硬着头皮选
_me_log_at = [0.0]           # 圆候选调试日志的节流时间戳（识别每帧都跑，不打节流会刷屏）
_me_beat_at = [0.0]          # 「识别被调用」心跳的节流时间戳
_kaka_log = []               # [(时间, 选项名)] 小狗挡道已经选过几次，防止无限花碎银
_battle_block_seen = {}      # 本层因战斗黑名单跳过的节点：key -> (名单序号, cx, cy, 名单名, 识别名)
_battle_block_force = [False, ""]  # 全节点命中黑名单时，按名单顺序强制开打 [标志, 名单名]
_battle_block_last = [0, 0]  # 最近点开的地图战斗节点坐标，供「开始对局」入口命中黑名单时拉黑


def _me_key(cx, cy):
    """把坐标量化成格子，容忍几像素抖动"""
    return (int(cx) // 40, int(cy) // 40)


_map_sig = [None]        # 上一张地图的缩略指纹
_me_clear_at = [0.0]     # 上次清零记录的时间（防抖：地图动画别反复清）


def _me_sync_map(img, context=None, page=None):
    """换了一张地图就把节点尝试记录清空。

    节点坐标是固定候选位，跨层残留会把新地图上的真节点误判成「已试满 3 次」而跳过，
    表现就是「明明地图上有头像却一直不点」。用整块地图的 24x12 缩略指纹来判换图。

    2026-12-28 复盘（BUG-1）：奖励弹窗/结束挑战页盖住地图时，地图区指纹会突变，
    旧版据此误判「换了一张地图」并清零尝试记录 → 点满 3 次的失败计数永远攒不起来，
    每 3 秒原地空点一次直到 300s 看门狗重启。模态遮挡/非地图页一律不更新基准。
    """
    if context is not None:
        try:
            if page is None:
                page = _all_ocr(context, image=img)
            text = " ".join(t for t, _ in page)
            if _acquire_popup_box(context, page=page) is not None or "结束挑战" in text:
                return
        except Exception:  # noqa: BLE001
            pass
    x0, y0, w, h = MAP_AREA
    sub = img[y0:y0 + h, x0:x0 + w]
    if sub.size == 0:
        return
    small = cv2.resize(cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY), (24, 12)).astype("int16")
    prev = _map_sig[0]
    if prev is None:
        _map_sig[0] = small
        return
    if float(np.abs(small - prev).mean()) <= 18:
        return
    if time.time() - _me_clear_at[0] < 3:
        return
    _map_sig[0] = small
    _reset_node_records("换了一张地图")


def _reset_node_records(reason="换地图"):
    """清空节点尝试/拉黑/强制开打记录（换图、换层、新一轮都调它）。"""
    with _map_event_lock:
        _map_event_tries.clear()
        _map_event_seen.clear()
        _battle_block_seen.clear()
        _map_event_ban_at.clear()   # 我方：拉黑过期时间表随换图清空（与 _me_tries 的 TTL 解封配套）
    _battle_block_force[0], _battle_block_force[1] = False, ""
    _battle_block_last[0], _battle_block_last[1] = 0, 0
    _map_event_fallback_used[0] = False
    _map_event_fb_ts[0] = 0.0
    _me_clear_at[0] = time.time()
    print(f"[MapEvent] {reason}，节点尝试记录清零")


def _me_tries(cx, cy):
    with _map_event_lock:
        k = _me_key(cx, cy)
        n = _map_event_tries.get(k, 0)
        # v3.0.9：拉黑过期自动解封，别让一次误判把整层地图永久废掉
        if n >= MAP_EVENT_MAX_TRY and time.time() - _map_event_ban_at.get(k, 0.0) > MAP_EVENT_BAN_TTL:
            _map_event_tries.pop(k, None)
            _map_event_ban_at.pop(k, None)
            return 0
        return n


def _me_bump(cx, cy):
    # v3.0.13：这里**不再**算「地图有实质动作」。点空、点不开的节点每 1 秒也会走这里，
    # 一算动作 `map_stall` 的 idle 就被永久刷新 → 12-14 那种「原地疯狂点人像」能空转 8 小时没人发现。
    # 真正的进展在弹窗确认那一步再记（见 run() 里的 _map_poke("event")）。
    with _map_event_lock:
        k = _me_key(cx, cy)
        _map_event_tries[k] = _map_event_tries.get(k, 0) + 1


def _me_ban(cx, cy):
    """点空了（这位置根本不弹窗）就当场拉黑，别再拿它浪费次数去点。
    霍夫圆会把起点旗、塔、云认成节点，老逻辑要白点 3 次才放弃。

    v3.0.9：拉黑**带过期时间**（MAP_EVENT_BAN_TTL）。2026-12-13 13:00 实机：
    地图刚加载的一两秒内点节点是点不开的（画面还没接管触摸），4 个节点 15 秒内
    全被拉黑 → 只剩「商店门限」在原地空转 20 分钟 → 5 次重启都救不回来。
    """
    with _map_event_lock:
        k = _me_key(cx, cy)
        _map_event_tries[k] = MAP_EVENT_MAX_TRY
        _map_event_ban_at[k] = time.time()


def _node_banned(cx, cy):
    """节点是否已被拉黑：次数用满，或离「因战斗黑名单跳过」的节点 ≤60px
    （点击点和霍夫圆圆心可能差几像素，量化格子不能保证对齐）。"""
    if _me_tries(cx, cy) >= MAP_EVENT_MAX_TRY:
        return True
    with _map_event_lock:
        for _r, sx, sy, _b, _n in _battle_block_seen.values():
            if abs(sx - cx) <= 60 and abs(sy - cy) <= 60:
                return True
    return False


def _is_settle_page(img):
    """战后结算页：底部中央有一枚金色大按钮，该区域金色像素占比 >12%。

    2026-11-12 版本更新**改了结算页**：按钮从右下角的「下一步」换成居中的「确定」，
    左上多一枚「完胜」印章，右侧是「本局战绩 / 本局奖励」。两块区域都试：
      旧版「下一步」  y600~675 x520~760（实机 0.268，地图/主城/战斗 0.000~0.032）
      新版「确定」    y605~665 x540~745（实测按钮 rect 547,612,186,46 就在这块里）
    结算页上那 4 个圆形武将头像会被霍夫圆当成人像节点反复空点，必须先认出来让路。
    """
    if img is None:
        return False
    # ① 旧版结算页：纯正金（b<=110），实测占比 0.268
    for y0, y1, x0, x1 in ((600, 675, 520, 760), (605, 665, 540, 745)):
        try:
            crop = img[y0:y1, x0:x1]
            if crop.size == 0:
                continue
            b = crop[:, :, 0].astype(int)
            g = crop[:, :, 1].astype(int)
            r = crop[:, :, 2].astype(int)
            gold = (r >= 170) & (g >= 130) & (g <= 215) & (b <= 110) & ((r - b) >= 90)
            if float(gold.mean()) > 0.12:
                return True
        except Exception:
            continue
    # ② 2026-11-12 22:00 复盘：**别再用宽松金色阈值**。千里地图页底部是整片金黄沙地，
    #    b<=150/(r-b)>=50 在那一页占比 0.85，比结算页(0.45)还高 → _is_settle_page 全线误报，
    #    MapEventNode 因此以为"这是结算页，让给 pipeline"，地图人像事件再也不处理。
    #    结算页只用 ①（纯正金 b<=110，地图页实测 0.000），新版的暖金按钮改由文字判定
    #    （见 probe_settle / MapEventNode 的「本局战绩」兜底）。
    return False


def _map_event_circles(img):
    """在地图区找圆形人像节点，返回 [(cx, cy, r, 细节度), ...]（按 y 从上到下）"""
    if img is None:
        return []
    x0, y0, w, h = MAP_AREA
    roi = img[y0:y0 + h, x0:x0 + w]
    if roi.size == 0:
        return []
    gray = cv2.medianBlur(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), 5)
    try:
        found = cv2.HoughCircles(gray, cv2.HOUGH_GRADIENT, dp=1, minDist=60,
                                 param1=100, param2=25,
                                 minRadius=MAP_R_MIN, maxRadius=MAP_R_MAX)
    except cv2.error as e:
        print(f"[MapEvent] 圆检测失败: {e}")
        return []
    if found is None:
        return []
    whole = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    out = []
    for cx, cy, r in np.round(found[0]).astype(int):
        cx, cy, r = int(x0 + cx), int(y0 + cy), int(r)
        rr = max(4, int(r * 0.72))
        sub = whole[max(0, cy - rr):cy + rr, max(0, cx - rr):cx + rr]
        if sub.size == 0:
            continue
        std = float(sub.std())
        if std < MAP_MIN_STD:    # 云、塔这类背景圆内部几乎是平的，直接扔掉
            continue
        out.append((cx, cy, r, round(std, 1)))
    return sorted(out, key=lambda c: c[1])


def _me_click(context, x, y, wait_s=1.4, guard=True):
    """点击前默认先关「点击空白处关闭」这类纯提示弹窗（BUG-2 统一模态守卫），
    防止奖励弹窗盖住地图时按底层坐标空点。需要高频连点时传 guard=False。"""
    if guard:
        _dismiss_acquire(context)
    context.tasker.controller.post_click(*_jitter_pt((x, y))).wait()
    time.sleep(_jitter(wait_s))


def _me_snap(context):
    try:
        context.tasker.controller.post_screencap().wait()
        return _canvas(context.tasker.controller.cached_image)
    except Exception:  # noqa: BLE001
        return None


def _map_battle_start(img):
    # 战斗预览与事件共用「再想一想」，左键却是「开始对局」。
    start = _match(img, "map_start_battle.png", (362, 570, 220, 84), .80)
    if start and _match(img, "map_rethink.png", (703, 570, 218, 84), .78):
        return start[0]


# 2026-12-24 用户口径：战斗阵容预览页三张敌方卡的竖排名。
# 竖排白字在红底条上，直接 OCR 读不出；按字数均分竖条、切片横排拼接放大 4 倍后
# 「刘备 / 孙尚香 / 诸葛亮」实测均可读。坐标从 1280x720 实机预览图量得。
# 2026-12-24 23:5x 复盘：旧左卡 ROI x=88 起，实测名字白字在 x 76~97，
# 只框到右半 → 第 1 张卡（2字名如 关羽/子婴/刘备）总读成「贝/小/习/者自」。
# 2026-12-25 实机发现预览有**三种排版**（卡牌数量不同，位置随之变化）：
#   3 卡「帝国余晖」：名条 x≈76 / 469 / 862
#   2 卡「借荆州」  ：名条 x≈271 / 664（如 刘备 + 孙权）
#   1 卡「古城相会」：名条 x≈469（与 3 卡中卡同位置）
# 统一按 5 个候选槽位扫描；槽位里有属性文字等杂物时读出来也对不上名册 → 只保留
# 能在名册/黑名单里对上的名字。
PREVIEW_SLOTS = (
    (64, 155, 44, 95),     # 3 卡左
    (252, 155, 50, 95),    # 2 卡左
    (456, 155, 52, 95),    # 3 卡中 / 1 卡
    (654, 155, 50, 95),    # 2 卡右
    (850, 155, 50, 95),    # 3 卡右
)
PREVIEW_RETHINK_ROI = (600, 560, 320, 100)   # 战斗预览「再想一想」按钮（实机按钮 box≈742,595,136,35）


# 2026-12-24 21:3x 复盘：竖排名字 OCR 常读错 1 个字（孙尚香→孙同香、貂蝉→貂弹、
# 吕布→品布、项羽→大习/页习），根因是竖条按字数均分切片时字形高低不一、边界切到
# 笔画，加上艺术字/压缩；而且旧逻辑先试 2 段切，OCR 只要吐出 2~4 字就 break，3 字名
# 永远走错切法。改进：
#   ① 2 字 / 3 字两种切法都试，分界优先取白字行投影的谷底；
#   ② 用人工核对过的武将名池（信物归属/驰援表）+ 战斗黑名单做编辑距离 1 纠错；
#   ③ 每个敌将都给出明确判定，查无此人的标注「疑似 OCR 读错」，不再静默略过。
_BATTLE_ROSTER_CACHE = {"names": None}

# 2026-12-25 14:24 实机纠错：竖排名「季布」的禾字头在切片/压缩后常被吞，OCR 只读成
# 「子布」。旧逻辑只按编辑距离1找名册候选，子布同时等距命中 吕布/子婴/季布/英布，
# 最后按字典序误选成吕布，漏掉黑名单里的季布。这里是经实机确认的竖排名误读，
# 仅用于战斗预览，不混用赠礼标题的字号别名（赠礼里的子布是张昭）。
_PREVIEW_OCR_VISUAL_FIXES = {
    "子布": "季布",       # 禾字头被切掉；实际竖排名是季布
    "品布": "吕布",       # 实机竖排名误读，旧逻辑曾在吕布/季布同距时被黑名单偏向季布
    "龙目": "龙且",       # 末字日被读成目
    "张部": "张郃",       # 郃被读成部（与 tools/pick_ocr.py 实测表同源）
    "张邻": "张郃",
    "融夫人": "祝融夫人",  # 首字「祝」被切片吃掉，旧日志实测
    "防胜": "陈胜",
    "口雉": "吕雉",
    "羋八子": "芈八子",   # 首字异体/误识，目录标准名是芈八子
    "华八子": "芈八子",   # 竖排首字被读成华，旧日志多次出现
}

# 2026-12-25 17:03 用户提醒：千里战斗里会出现少量不在「武将目录」里的专属/彩蛋敌将。
# 这些名字不能从可选武将名单里删掉，也不能被相近的目录武将冒名顶替。
# 已确认的五关六将（今日日志也实际读到了孔秀、秦琪、卞喜）：
_SPECIAL_ENEMY_NAMES = ("孔秀", "韩福", "孟坦", "卞喜", "王植", "秦琪")


def _battle_roster():
    """战斗预览用的人工核对名池：可选武将、信物归属、黑名单以及非目录的特殊敌将。"""
    if _BATTLE_ROSTER_CACHE["names"] is not None:
        return _BATTLE_ROSTER_CACHE["names"]
    names = set()
    for n in (list(CHIYUAN_TIER.keys()) + list(XINWU_OWNER.values()) + list(HERO_ALIAS.keys())
              + list(_SPECIAL_ENEMY_NAMES)):
        n = _norm_hero(n)
        if isinstance(n, str) and 2 <= len(n) <= 4:
            names.add(n)
    _BATTLE_ROSTER_CACHE["names"] = sorted(names)
    return _BATTLE_ROSTER_CACHE["names"]


def _lev1(a, b):
    """编辑距离（只看 ≤1，超过一律返回 2）。"""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return 2
    if la == lb:
        diff = sum(1 for x, y in zip(a, b) if x != y)
        return 2 if diff > 1 else diff
    if la > lb:
        a, b, la, lb = b, a, lb, la
    i = j = gap = 0
    while i < la and j < lb:
        if a[i] == b[j]:
            i += 1
            j += 1
        else:
            gap += 1
            if gap > 1:
                return 2
            j += 1
    return 2 if gap + (lb - j) > 1 else gap + (lb - j)


def _align_roster_name(txt, extra=()):
    """把 OCR 读到的名字对齐到名册/黑名单：返回 (标准名, 原名, 是否纠错, 是否可信)。"""
    raw = _norm_hero(txt)
    if not raw:
        return "", "", False, False
    catalog = _pick_known_heroes()
    # raw 本身就是完整真实武将名（哪怕不在精简的赠礼/黑名单池里）就按真名信，
    # 不要把它当另一个人的错字。例如黑名单只收了吕布、而 OCR 正确读到吕雉时，
    # 不能因为这张精简池里没有吕雉，就把它纠成另一个候选人。
    if raw in catalog:
        return raw, raw, False, True
    pool = []
    for n in list(extra) + _battle_roster() + list(catalog):
        n = _norm_hero(n)
        if isinstance(n, str) and 2 <= len(n) <= 4 and n not in pool:
            pool.append(n)
    if raw in pool:
        return raw, raw, False, True
    known = _PREVIEW_OCR_VISUAL_FIXES.get(raw)
    if known and known in pool:
        return known, raw, True, True
    cands = []
    for n in pool:
        d = _lev1(raw, n)
        if d <= 1:
            sim = difflib.SequenceMatcher(None, raw, n).ratio()
            cands.append((d, -sim, n))
    if cands:
        cands.sort()
        best_d = cands[0][0]
        tied = [c for c in cands if c[0] == best_d]
        # 非目录的专属敌将和用户黑名单都是权威名字；同距优先它们。
        authoritative = {_norm_hero(n) for n in list(extra) + list(_SPECIAL_ENEMY_NAMES)
                         if isinstance(_norm_hero(n), str)}
        if len(tied) > 1:
            # 同分姓名只差一个字，不能靠 Unicode 顺序猜；只有唯一黑名单/特殊敌将可保守采用。
            flagged = [c for c in tied if c[2] in authoritative]
            if len(flagged) == 1:
                return flagged[0][2], raw, True, True
            return raw, raw, False, False
        candidate = tied[0][2]
        # 武将目录不完整（有卞喜等专属敌将）。两字短名若不在目录/黑名单/特殊名里，
        # 单字差异不足以证明是某位目录武将的错字，宁可标不可信也不再硬套。
        if len(raw) <= 2 and candidate in catalog and candidate not in authoritative:
            return raw, raw, False, False
        return candidate, raw, True, True
    return raw, raw, False, False


def _preview_strip(crop, n):
    """竖排名切成 n 个字横排：先按白字行投影找出文字块上下沿，再在块内按 n 等分（分界取谷底）。"""
    h, w = crop.shape[:2]
    if n <= 1 or h < n:
        return None
    b = crop[:, :, 0].astype(int)
    g = crop[:, :, 1].astype(int)
    r = crop[:, :, 2].astype(int)
    mask = (r > 190) & (g > 180) & (b > 160)
    proj = mask.astype(int).sum(axis=1).astype(float)
    rows = [i for i, v in enumerate(proj) if v >= 3]
    if len(rows) < n * 4:
        return None
    top, bot = rows[0], rows[-1] + 1
    th = bot - top
    if th < n * 4:
        return None
    cuts = []
    for k in range(1, n):
        exp = top + th * k / n
        half = max(2, int(th / (2 * n)))
        lo, hi = max(top + 1, int(exp) - half), min(bot - 1, int(exp) + half)
        if hi <= lo:
            cuts.append(int(exp))
        else:
            cuts.append(min(range(lo, hi + 1), key=lambda j: (proj[j], abs(j - exp))))
    bounds = [top] + cuts + [bot]
    parts = [crop[bounds[i]:bounds[i + 1], :] for i in range(n)]
    if any(p.size == 0 for p in parts):
        return None
    maxh = max(p.shape[0] for p in parts)
    parts = [cv2.resize(p, (p.shape[1], maxh)) for p in parts]
    return cv2.hconcat(parts)


def _ocr_preview_text(context, strip):
    up = cv2.resize(strip, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
    try:
        detail = context.run_recognition_direct(
            JRecognitionType.OCR,
            JOCR(roi=[0, 0, up.shape[1], up.shape[0]], expected=[]),
            up,
        )
    except Exception as e:
        print(f"[BattleBlock] OCR 异常: {e}")
        return ""
    txt = ""
    if detail and detail.hit:
        for r in detail.all_results or []:
            txt += (getattr(r, "text", "") or "").strip()
    return re.sub(r"[^\u4e00-\u9fa5]", "", txt)


def _preview_enemy_details(context, img=None, extra_names=()):
    """战斗阵容预览页：读三张敌方卡竖排名字。

    返回 [(标准名, 原名, 是否纠错, 是否可信), ...]；读不到名字返回空。
    """
    try:
        img = img if img is not None else _canvas(context.tasker.controller.cached_image)
    except RuntimeError:
        return []
    if img is None:
        return []
    out = []
    problems = []
    for x, y, w, h in PREVIEW_SLOTS:
        crop = img[y:y + h, x:x + w]
        if crop.size == 0:
            continue
        best = None  # (score, 标准名, 原名, 是否纠错, 是否可信)
        seen = set()
        tries = []
        for n in (2, 3):
            strip = _preview_strip(crop, n)
            if strip is None:
                continue
            txt = _ocr_preview_text(context, strip)
            tries.append(f"{n}字切={txt or '空'}")
            if not (2 <= len(txt) <= 4) or txt in seen:
                continue
            seen.add(txt)
            fixed, raw, corrected, trusted = _align_roster_name(txt, extra_names)
            score = 3.0 if (trusted and not corrected) else (2.0 if trusted else 1.0)
            if len(txt) == n:
                score += 0.5
            if best is None or score > best[0]:
                best = (score, fixed, raw, corrected, trusted)
        if best:
            out.append((best[1], best[2], best[3], best[4]))
            if not best[4]:
                problems.append(f"槽位(x={x}) 读到「{best[2]}」（不在名册/黑名单，不参与判定）")
    print(f"[BattleBlock] 预览共读到 {len(out)} 个敌将名"
          + (f"，其余槽位无名字" if not problems else ""))
    for p in problems:
        print(f"[BattleBlock] {p}")
    if problems:
        _save_preview_dbg(img)
    return out


def _save_preview_dbg(img):
    """预览判定不完整时存原图，供事后核对 ROI / OCR 切法。"""
    if img is None:
        return ""
    try:
        d = os.path.join(os.path.dirname(CONFIG_DIR), "tools", "tmp", "preview_dbg")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "preview_%s.png" % datetime.now().strftime("%Y%m%d_%H%M%S"))
        cv2.imencode(".png", img)[1].tofile(path)
        print(f"[BattleBlock] 识别不完整 → 已存预览调试图 {path}")
        return path
    except Exception as e:  # noqa: BLE001
        print(f"[BattleBlock] 存预览调试图失败 {e}")
        return ""


def _preview_enemy_names(context, img=None, extra_names=()):
    """兼容旧接口：只返回标准名列表。"""
    return [d[0] for d in _preview_enemy_details(context, img, extra_names)]


def _hit_battle_block(names, block_str):
    """预览武将名与逗号分隔黑名单互相包含即命中（兼容 OCR 多认/少认一个字）。

    按黑名单书写顺序优先匹配，返回 (名单序号, 名单名, 识别名)，序号越小越靠前。
    """
    block = [_norm_hero(x) for x in (block_str or "").split(",") if x.strip()]
    names = [_norm_hero(x) for x in (names or [])]
    for rank, b in enumerate(block):
        if len(b) < 2:
            continue
        for n in names:
            if b in n or n in b:
                return rank, b, n
    return None


def _battle_block_force_best():
    """本层节点全命中黑名单 → 按名单顺序选最前那个解除拉黑、强制开打。

    2026-12-26 03:59 复盘：这段原先只写在 _battle_gate_apply 的「再想一想回地图」
    分支里，ClickDefaultBattle 走不到 → 零识别过渡帧时无限点同一坐标 1400+ 次。
    下沉成共用函数，两条分支都能触发用户的全命中兜底。
    """
    if not _battle_block_seen:
        return False
    best = min(_battle_block_seen.values(), key=lambda x: x[0])
    _rank, bx, by, bb, _bn = best
    _battle_block_force[0], _battle_block_force[1] = True, bb
    with _map_event_lock:
        _map_event_tries[_me_key(bx, by)] = 0
        _battle_block_seen.pop(_me_key(bx, by), None)
    print(f"[BattleBlock] 本层节点全命中黑名单"
          f"→ 按名单顺序选最前「{bb}」({bx},{by}) 强制开打")
    return True


@AgentServer.custom_action("click_default_battle")
class ClickDefaultBattle(CustomAction):
    """点地图上的普通战斗节点，并记下坐标供战斗黑名单跳过时拉黑该节点。

    2026-12-25 00:17 复盘：避让点完「再想一想」回到地图后，默认战斗又匹配到
    同一个（已拉黑的）战斗节点、再次点开同一场。已拉黑的节点改为点地图上其他
    可选节点，真正实现「换节点」；全命中走共用兜底按名单顺序最前开打。
    2026-12-26 03:59 复盘：点满 MAP_EVENT_MAX_TRY=3 次仍零识别（过渡帧/非地图页）
    时绝不再交回原节点空点，直接返回 False 触发 on_error → 智能重启（3 秒）。
    """

    def run(self, context, argv):
        # 统一模态守卫：任何纯提示弹窗盖在地图上先关掉，再决定是否点地图节点
        if _dismiss_acquire(context):
            _map_sig[0] = None
        snap = _me_snap(context)
        hit = _match(snap, "战斗.png", (398, 203, 390, 349), .80) if snap is not None else None
        if not hit:
            return False
        x, y, w, h = hit[0]
        cx, cy = x + w // 2, y + h // 2 - 20
        if _node_banned(cx, cy):
            circles = _map_event_circles(snap)
            live = [c for c in circles if not _node_banned(c[0], c[1])]
            if live:
                nx, ny, _r, _std = live[0]
                _me_bump(nx, ny)
                _map_event_last[0], _map_event_last[1] = nx, ny
                # 2026-12-25 01:14 复盘：改点新节点后忘了同步 _battle_block_last，
                # 下一场再命中黑名单时把老的（已拉黑）坐标又记了一遍，
                # 新节点永远不被拉黑 → 来回点同一个关羽节点死循环。
                _battle_block_last[0], _battle_block_last[1] = nx, ny
                print(f"[BattleBlock] 战斗节点 ({cx},{cy}) 已避让 → 改点其他节点 ({nx},{ny})")
                if not _stopping():
                    _me_click(context, nx, ny)
                return True
            if circles and not _battle_block_force[0] and _battle_block_force_best():
                _battle_block_last[0], _battle_block_last[1] = cx, cy
                if not _stopping():
                    _me_click(context, cx, cy)
                return True
            # 识别到 0 个节点 = 当前根本不是地图页（纯提示弹窗/结束挑战页/未知遮挡）。
            # 按统一契约关一次纯提示弹窗，仍不是地图页就返回失败交自愈链路，绝不原地空点。
            _dismiss_acquire(context)
            print(f"[BattleBlock] 战斗节点 ({cx},{cy}) 点满 {MAP_EVENT_MAX_TRY} 次仍未离开"
                  f"（识别到 {len(circles)} 个节点）→ 返回失败交回流程/自愈，不再原地空点")
            return False
        # 2026-12-25 14:05 复盘：战斗.png 只有 14x11，会误命中普通人像脸的纹理。
        # 若点到不可点/不是战斗的节点，画面不变，下一帧又命中同一位置 → 每2~3秒
        # 点一次卡到手动停止。以前这里从不计尝试次数，_node_banned 永远是 False。
        # 现在每次实际点击前先记一次；满 MAP_EVENT_MAX_TRY 次仍没离开这张图，
        # 上面的已避让分支会挑地图上其他可用人像节点，不再原地空点。
        _me_bump(cx, cy)
        tries = _me_tries(cx, cy)
        print(f"[Battle] 点地图战斗节点 ({cx},{cy}) 第 {tries}/{MAP_EVENT_MAX_TRY} 次")
        _battle_block_last[0], _battle_block_last[1] = cx, cy
        if not _stopping():
            _me_click(context, cx, cy)
        return True


def _battle_gate_apply(context, block_str, start_box=None):
    """战斗预览页战斗黑名单判定（pipeline「开始对局」与 HandleMapEvent 共用一套）。

    只读 block_str（来自 block_battle_heroes），与信物/驰援/资助名单互不引用。
    命中 → 点「再想一想」回地图、拉黑该节点，返回 True（已避让，调用方勿再点开始）。
    未命中 / 未配置 / 全节点命中强制开打 → 点「开始对局」，返回 False（已点）。
    """
    snap = _me_snap(context)
    start = start_box
    if start is None and snap is not None:
        m = _match(snap, "map_start_battle.png", (362, 570, 220, 84), .80)
        start = m[0] if m else None
    if start is None:
        for t, box in _all_ocr(context, (350, 560, 250, 100)):
            if "开始对局" in t:
                start = box
                break
    sx = start[0] + start[2] // 2 if start else 470
    sy = start[1] + start[3] // 2 if start else 611

    def _go_battle():
        if not _stopping():
            # 进入对局需要时间，第一次点击可能被过场吞掉；固定复点一次，
            # 不额外截图判断，也不改 0.45s 等待，复点不会造成损失（BUG-7）。
            _me_click(context, sx, sy, wait_s=0.45)
            if not _stopping():
                _me_click(context, sx, sy, wait_s=0.45)
        return False

    block_str = (block_str or "").strip()
    if _battle_block_force[0]:
        name = _battle_block_force[1]
        _battle_block_force[0], _battle_block_force[1] = False, ""
        print(f"[BattleBlock] 本层节点全命中黑名单 → 按名单顺序选「{name}」开打")
        return _go_battle()

    if not block_str:
        return _go_battle()

    block_list = [_norm_hero(x) for x in block_str.split(",") if x.strip()]
    details = _preview_enemy_details(context, snap, block_list)
    names = [d[0] for d in details]
    hit = _hit_battle_block(names, block_str) if names else None
    if details:
        print(f"[BattleBlock] 预览敌将：{','.join(names)}；战斗黑名单：{block_str}")
        for fixed, raw_name, corrected, trusted in details:
            label = fixed if not corrected else f"{raw_name}→{fixed}"
            rank_i = next((i for i, b in enumerate(block_list)
                           if len(b) >= 2 and (b in fixed or fixed in b)), None)
            if rank_i is not None:
                print(f"[BattleBlock] 判定「{label}」→ 命中黑名单第 {rank_i + 1} 位「{block_list[rank_i]}」，准备避开")
            elif not trusted:
                print(f"[BattleBlock] 判定「{label}」→ 名册查无此人（疑似 OCR 读错，按未命中处理）")
            else:
                print(f"[BattleBlock] 判定「{label}」→ 不在黑名单")
    else:
        print("[BattleBlock] 预览页没有可判定的敌将名 → 按未命中处理，正常开打")
        _save_preview_dbg(snap)
    if not hit:
        return _go_battle()

    rank, b, n = hit
    cx = _battle_block_last[0] or _map_event_last[0]
    cy = _battle_block_last[1] or _map_event_last[1]
    print(f"[BattleBlock] 战斗预览含避让武将「{n}」（名单第 {rank + 1} 位「{b}」）"
          f"→ 点「再想一想」回地图换节点")
    if cx:
        _me_ban(cx, cy)
        with _map_event_lock:
            _battle_block_seen[_me_key(cx, cy)] = (rank, cx, cy, b, n)
    m = _match(snap, "map_rethink.png", PREVIEW_RETHINK_ROI, .75) if snap is not None else None
    rethink = m[0] if m else None
    rx, ry = ((rethink[0] + rethink[2] // 2, rethink[1] + rethink[3] // 2)
              if rethink else EVENT_SKIP_BTN)

    # 2026-12-27 地图稳定条件放宽（BUG-7，单节点不再白等 20 秒）：
    #   - len(cur) >= 2：连续 2 轮数量一致且坐标差 <=20px 即判稳定（保留防淡入漏看）；
    #   - len(cur) == 1：连续 2 轮一致 且 该集合已保持 >=2.0s
    #     （防多节点淡入时第 1 个圆先出来、第 2 个圆稍后才画出来被误判全命中）；
    #   - 兜底：首次离开预览页（无「再想一想」按钮）起最多观察 3.0s，到点有非空圆
    #     就用当前集合收工，一直空集也按时退出交回流程。
    # 「再想一想」按钮还在就重点它（最多 3 次），绝不在已回到地图时乱点坐标。
    circles = []
    back = None
    cur = []
    clicks = 0
    prev = None
    same_streak = 0
    stable_since = 0.0
    map_seen_at = None
    for _i in range(26):                    # 硬上限，正常 2~4 轮、兜底 3s 内退出
        if _stopping():
            return True
        back = _me_snap(context)
        if back is None:
            time.sleep(0.35)
            continue
        mm = _match(back, "map_rethink.png", PREVIEW_RETHINK_ROI, .75)
        if mm:
            rb = mm[0]
            rx, ry = rb[0] + rb[2] // 2, rb[1] + rb[3] // 2
            prev = None
            cur = []
            same_streak = 0
            map_seen_at = None
            if clicks < 3:
                _me_click(context, rx, ry)          # 内含 ~1.4s 等待
                clicks += 1
            else:
                time.sleep(0.6)
            continue
        now = time.monotonic()
        if map_seen_at is None:
            map_seen_at = now
        cur = _map_event_circles(back)
        if cur:
            pts = [(c[0], c[1]) for c in cur]
            same = (
                prev is not None and len(cur) == len(prev)
                and all(abs(a[0] - b[0]) <= 20 and abs(a[1] - b[1]) <= 20
                        for a, b in zip(pts, prev))
            )
            if same:
                same_streak += 1
            else:
                same_streak = 1
                stable_since = now
            if same_streak >= 2 and (len(cur) >= 2 or now - stable_since >= 2.0):
                circles = cur
                break
            prev = pts
        else:
            prev = None
            same_streak = 0
            # 模板失配兜底：OCR 认出「再想一想」也算还在预览页 → 点它
            # （兜底观察超时后不再跑 OCR，直接收工）
            if clicks < 3 and now - map_seen_at < 3.0:
                for t, box in _all_ocr(context, PREVIEW_RETHINK_ROI):
                    if "再想" in t or "想一想" in t:
                        rx, ry = box[0] + box[2] // 2, box[1] + box[3] // 2
                        _me_click(context, rx, ry)
                        clicks += 1
                        map_seen_at = None
                        break
        if map_seen_at is not None and now - map_seen_at >= 3.0:
            if cur:
                circles = cur
            break
        time.sleep(0.55)
    if circles:
        print(f"[BattleBlock] 回到地图稳定识别：{[ (c[0], c[1]) for c in circles ]}")

    live = [c for c in circles if not _node_banned(c[0], c[1])]
    if circles and not live and _battle_block_force_best():
        # 确认地图上眼前全是已拉黑节点 → 走共用兜底，按名单顺序选最前那个强制开打
        pass
    elif circles:
        print(f"[BattleBlock] 已回到地图：共 {len(circles)} 个节点，"
              f"{len(live)} 个可换 → 重新选另一个节点")
    elif _battle_block_seen:
        print("[BattleBlock] 点「再想一想」后没识别到地图节点 → 不强制开打，交回流程换节点")
    return True


@AgentServer.custom_action("battle_block_gate")
class BattleBlockGate(CustomAction):
    """pipeline「开始对局」入口：委托 _battle_gate_apply 按战斗黑名单过滤。

    只读 block_battle_heroes 一个参数，与信物/驰援/资助等名单互不引用。
    三节点全命中时解除名单最前那一项的拉黑并强制开打，防死循环。
    """

    def run(self, context, argv):
        _param = (
            argv.custom_action_param
            if isinstance(argv.custom_action_param, dict)
            else (json.loads(argv.custom_action_param)
                  if isinstance(argv.custom_action_param, str) and argv.custom_action_param.strip()
                  else {})
        ) or {}
        raw = str(_param.get("block_battle_heroes") or "")
        block_str = "" if ("{" in raw or "}" in raw) else raw.strip()
        _battle_gate_apply(context, block_str)
        return True


def _is_astro_text(text):
    """占星术士「卜卦」面板（2026-12-24 08:09 实机卡死复盘）：
    全程没有「选择事件 / 再想一想」，分两个阶段：
      1) 抽卦阶段：底部提示「请点击卡牌完成卜卦」，点中间卡堆 (922,352) 依次亮出上卦、下卦；
      2) 结果阶段：亮出卦名与绿字增益（如「巽为风 / 摸牌数+6」），底部变「请点击继续」。
    旧逻辑既不在戏法/墨家白名单里，又被圆检测当成地图人像乱点，最后落进「临时战斗」白等 40 秒超时。
    """
    if "完成卜卦" in text or ("点击卡牌" in text and "卦" in text):
        return True
    if ("上卦" in text and "下卦" in text and
            ("请点击继续" in text or "继续" in text or "占星术士" in text or "卜卦" in text)):
        return True
    return False


@AgentServer.custom_recognition("map_event")
class MapEventNode(CustomRecognition):
    """回答「现在有没有武将/事件要处理」：地图上还有没试过的人像节点，或者已经弹着窗"""

    def analyze(self, context, argv):
        if os.environ.get("MJS_SHOT") and time.time() - _me_beat_at[0] > 3:
            _me_beat_at[0] = time.time()
            print("[MapEvent] 识别被调用")
        incoming = getattr(argv, "image", None)
        items = _all_ocr(context, image=incoming)
        text = " ".join(t for t, _ in items)
        img = _canvas(incoming)
        if img is None:
            img = _me_snap(context)
        if img is None:
            return None
        # 重启接管时可能已经停在小铺子里（甚至盖着资源更新弹窗）。启动链
        # 到不了正常买信物动作，旧逻辑一路落到临时战斗空等40秒→重启→再空等。
        # 交给 HandleMapEvent 走商店恢复：先关提示，再正常退出回地图继续挑战。
        if _has_popup(items) or any(w in text for w in ("小铺子", "信物专区", "武将牌专区")):
            print("[Shop] 检测到当前停在商店/更新提示 → 交给启动恢复关闭回地图")
            return (380, 180, 500, 300)
        battle = _map_battle_start(img)
        if battle:
            return battle
        # 2026-11-07 23:22 实机：战后「胜利 / 阵容」页上有 4 个圆形武将头像，
        # 被 _map_event_circles 当成人像节点 → 在这里反复「点开没弹窗」空转，
        # 每 12 秒一轮，整轮停摆 2 小时。结算页底部有金色大按钮（金色占比 >12%，
        # 地图页是 0），或者整屏认到「下一步 / 点击空白 / 完胜（2026-11-12 改版）」，
        # 就不认地图，让给 pipeline。
        if _is_settle_page(img) or "点击空白" in text or "完胜" in text or (
                "本局战绩" in text) or (
                "下一步" in text and "千里单骑" not in text):
            print("[MapEvent] 这是结算/胜利页，不是地图，让给 pipeline")
            return None
        # BUG-8：赠礼三选一页有圆形武将立绘，圆检测会把它当地图节点瞎点；让给 pipeline
        if "接受谁的" in text or "选择一项赠礼" in text:
            print("[MapEvent] 这是赠礼选择页，不是地图，让给 pipeline")
            return None
        # 2026-11-13 09:37 实机：把「武将事件」提到启动链最前后，它在**战斗界面**
        # 也被匹配（战斗里的圆形武将头像被 _map_event_circles 当成人像节点），
        # 抢走「战斗内接续」→ 战斗一步不动，99 秒后整条任务失败。
        # 战斗界面统一让给 pipeline，这里先用战斗专属字样排掉。
        if any(w in text for w in ("展开手牌", "结束回合", "本回合", "离开中",
                                   "出牌阶段", "托管")):
            print("[MapEvent] 这是战斗界面，让给 pipeline")
            return None
        # 2026-12-03 实机：**大厅页**也会被误判成地图。主城的「煮酒」卡片写着
        # 「三国·斗地主开启中」，战役大厅的「虎牢关」卡片带一整幅武将立绘 ——
        # 圆检测把它们当人像节点，于是「事件三选一」跑到大厅里瞎点，
        # 两次把游戏点进「三国·斗地主」大厅（金豆差点被花）。
        # 这几屏各有固定字样，先排掉，让 pipeline 正常走 进入战役 / 进入千里。
        HALL_MARKS = ("新赛季进行中", "自由组合身份", "挑战关卡玩法", "战场机制玩法",
                      "战役商店", "单人挑战玩法", "组队挑战玩法", "试炼挑战玩法",
                      "青梅商店", "金豆商店", "本周最高连胜", "双将变阵玩法")
        if any(w in text for w in HALL_MARKS):
            print("[MapEvent] 这是主城/战役/煮酒大厅，不是地图，让给 pipeline")
            return None
        if "再想一想" in text and any(b in text for b in HandleMapEvent.JOIN_BTNS):
            print("[MapEvent] 已经有武将/事件弹窗开着，直接处理")
            return (EVENT_JOIN_BTN[0] - 120, EVENT_JOIN_BTN[1] - 40, 480, 80)

        # 戏法三选一 / 墨家制造三选一 / 小狗挡道这类面板既没有「选择事件」也没有「再想一想」，
        # 以前会掉进「去地图上找圆」的分支，在面板上瞎点；现在直接交给 action 处理
        if _is_feifei_panel(context, img, text):
            print("[MapEvent] 停在朏朏三选一，交给偶遇朏朏逻辑")
            return (400, 120, 600, 400)
        if _is_astro_text(text):
            print("[MapEvent] 停在占星术士卜卦面板，交给 action 抽卦")
            return (400, 120, 600, 400)
        if ("戏法" in text or "被卡卡拦住" in text
                or any(k in text for k in HandleMapEvent.MANU_KEYS)
                or any(k in text for k in HandleMapEvent.CAMP_KEYS)):
            print("[MapEvent] 还停在事件选择面板上，直接交给 action")
            return (400, 120, 600, 400)

        # 注意：numpy 数组不能拿来 `or`（会抛 "truth value of an array is ambiguous"），
        # 这一行以前写成 `_canvas(...) or _me_snap(...)`，识别每次都在这里炸掉，
        # 表现就是「地图上没有人像节点可点」——人像节点其实一个都没被真正扫描过。
        # img 已在上面（结算页判定）取过，这里直接用。
        # 记录当前层数（半小时截图汇报用）：能走到这里且不是战斗/结算/大厅，基本就是地图页
        if time.time() - _floor_map_read["t"] > 3:
            _floor_map_read["t"] = time.time()
            f = _read_floor(context, image=img)
            if f is not None:
                _record_floor_state(f)
        # BUG-4：战斗层/事件层分离——只取事件圆候选（剔除带双剑角标的战斗敌将圆）
        circles = _event_circle_candidates(img)
        # 2026-12-25 用户口径：「小狗挡道」不参与，且该事件不固定在同一点位 →
        # 不能靠拉黑点位，按图片识别（模板 + 橙色特征）直接把该节点从候选里剔掉。
        # （合并 v3.2.3 时 MapEventNode 换成了对方版，漏了这次调用，_filter_kaka_circles 成了死代码）
        circles, _kaka_n = _filter_kaka_circles(img, circles)
        # 2026-11-19（游戏更新后）：地图上**已通关**的节点也是圆形人像，并且带红色
        # 「已通关」印章。以前会把它们当武将节点反复去点，点开没弹窗 → 拉黑 → 换下一个，
        # 一圈点完就判「流程未走通」。已通关节点 OCR 是认得出的（实测 4 个全命中），
        # 直接用它的文字框把同位置的圆排掉。
        stamps = [b for t, b in items if ("已通关" in t or "已通过" in t)]
        if stamps:
            kept = []
            for c in circles:
                if any(b[0] - 24 <= c[0] <= b[0] + b[2] + 24
                       and b[1] - 24 <= c[1] <= b[1] + b[3] + 24 for b in stamps):
                    continue
                kept.append(c)
            if len(kept) != len(circles):
                print(f"[MapEvent] 排掉 {len(circles) - len(kept)} 个「已通关」节点，剩 {len(kept)} 个可点")
            circles = kept
        # 朏朏已独立成权重候选（node_feifei 统一权重，先拿 N 次时临时提到 100），它的圆不再交给通用人像扫描去点
        try:
            fh = _match(img, "朏朏.png", _FEIFEI_NODE_ROI, _FEIFEI_NODE_THRESHOLD)
            if fh:
                fx = fh[0][0] + fh[0][2] / 2.0
                fy = fh[0][1] + fh[0][3] / 2.0
                circles = [c for c in circles
                           if not (abs(c[0] - fx) <= 55 and abs(c[1] - fy) <= 55)]
        except Exception:  # noqa: BLE001
            pass
        _me_sync_map(img, context, page=items)
        if os.environ.get("MJS_SHOT") and time.time() - _me_log_at[0] > 3:
            _me_log_at[0] = time.time()
            print("[MapEvent] 圆候选: " + (", ".join(
                f"({c[0]},{c[1]})r{c[2]}细节{c[3]}" for c in circles[:6]) or "一个都没有"))
        live = [c for c in circles if not _node_banned(c[0], c[1])]
        w = _load_weights()
        dec = _pick_special_location(context, img, w, circles=live)
        if dec and dec.get("kind") == "icon":
            # 统一池里图标与人像同池比分，图标分更高则本轮人像让位（图标节点在 next 里自会处理）
            return None
        if not live:
            # BUG-4：纯战斗层——所有圆都带交叉双剑，不是事件节点 → 不让历史人像兜底去点战斗节点
            if _has_battle_circle(img):
                return None
            # 本层圆全被跳过拉黑：从已记录的历史候选里按权重从高到低兜底强开，防卡死
            with _map_event_lock:
                seen = sorted(_map_event_seen.values(), key=lambda x: -x[0])
            if seen and time.time() - _map_event_fb_ts[0] > 90:
                sc0, cx, cy, label0 = seen[0]
                _node_wlog(f"[MapEvent] 候选全被跳过拉黑 → 按权重从高到低兜底选「{label0}」(权重{sc0}) ({cx},{cy})", 60)
                return (cx - 25, cy - 25, 50, 50)
            return None
        if dec and dec.get("kind") == "portrait":
            dx, dy = dec["cx"], dec["cy"]
            cx, cy, r, std = min(live, key=lambda c: abs(c[0] - dx) + abs(c[1] - dy))
            _node_wlog(f"[MapEvent] 特殊地点池选中人像（{dec['label']}），点开 ({cx},{cy})", 20)
        else:
            cx, cy, r, std = live[0]
        return (cx - r, cy - r, 2 * r, 2 * r)


@AgentServer.custom_action("handle_map_event")
class HandleMapEvent(CustomAction):
    """点开人像节点 → 读标题 → 参与或跳过 → 回地图。永远返回 True，失败交给 pipeline 兜底。"""

    JOIN_BTNS = ("选择武将", "选择事件", "开始对局")
    SKIP_BTNS = ("再想一想",)
    # 「疯疯老道」= 左慈的戏法：界面只有「请选择一种戏法」三选一，
    # 既没有「选择事件」也没有「再想一想」，老逻辑把它当成"点开没弹窗"，反复空点到超时。
    # 三种戏法里只有戏法三是净赚（总属性 +4，代价只是重新随机分布），一二是拿现有属性赌。
    # v2.7.35：整句偶尔只读出半截（「一种戏法」/「戏法」），判定放宽，别为 OCR 抖一次就卡死
    DISH_MARK = "选择一种戏法"
    DISH_KEYS = ("选择一种戏法", "一种戏法", "戏法")
    DISH_ROI = (500, 140, 700, 400)
    DISH_PICK = "一"          # v2.7.36 起选「戏法一」：两项+2、两项-1，净+2，最稳
    DISH_FIRST_Y = 200        # 第一行标题中心（1280 画布），行距约 122
    DISH_LAST_Y = 200         # 上次点中的 y，方便日志里对坐标

    # 「小狗挡道 / 卡卡」这类界面是**竖向**三选一（三行，不是三列），每行写成
    # 「拒绝投喂-消耗0碎银」这种标题 + 两行效果说明，底部那句「被卡卡拦住了，要帮助他吗？」
    # 只是提示、不是按钮。这里既没有「选择事件」也没有「再想一想」，老逻辑会去点 (812,607)
    # 那个空位置，每隔几秒点一次、点到整条任务超时中止（实测连挂 5 次重启）。
    KAKA_MARK = "被卡卡拦住了"
    KAKA_ROI = (300, 120, 700, 400)
    KAKA_MAX = 3          # 最多花碎银 3 次（「慷慨解囊」有 60% 概率让界面再开一次）
    # 优先级：绝不选「拒绝投喂」（50% 概率随机删掉牌堆一半的牌，能把好局直接打废）；
    # 「慷慨解囊」只花 100 碎银、60% 还能再抽一次，性价比最好；碎银真不够再退到「出手阔绰」。
    KAKA_ORDER = ("慷慨解囊", "出手阔绰", "拒绝投喂")
    # 2026-11-08 13:33 实机：面板换了套说法，三行标题变成
    #   贪心一爪-消耗0碎银（100% 随机删牌堆 2 张）
    #   随便给点-消耗10碎银（50% 回1体力 / 50% 得小百菜，30% 再选一次）
    #   随便给点-消耗5碎银 （50% 加2张牌 / 50% 无事，20% 再选一次）
    # 老 KAKA_ORDER 一个都匹配不到 → 「三行都没认出来，不动」→ 每 2 秒空转死循环。
    # 改成按「消耗N碎银」里的数字排：愿意花钱的先选（10 > 5），0 碎银的删牌留到最后。
    KAKA_COST_RE = re.compile(r"消耗\s*(\d+)\s*碎银")

    # 「墨家巨子」点进去是「请选择一种制造」的竖向三选一（2026-11-05 22:40 实机卡死 5 次才发现）：
    #   制造一：战法增伤-1，获得技能【何以家为】
    #   制造二：杀的伤害-3，获得技能【苦肉计】
    #   制造三：摸牌-2，获得技能【奇画策算】
    # 用户口径（11-05 22:42）：「何以家为」和「奇画策算」都可以拿 → 一二三里避开制造二（苦肉计）。
    # 面板既没有「选择事件」也没有「再想一想」，旧逻辑当"点空了" → 落到「临时战斗」白等 40 秒。
    MANU_KEYS = ("选择一种制造", "一种制造", "墨子的制造")
    MANU_ROI = (330, 130, 640, 330)     # 三行标题 + 效果说明
    MANU_PREFER = ("何以家为", "奇画策算")   # 优先级：先制造一，再制造三
    MANU_BLOCK_DEFAULT = (
        "乐不思蜀", "太平要术", "飞升太虚", "美人", "运筹帷幄", "末代秦王",
        "山有扶苏", "路转峰回", "色变振恐", "耆年韧甲", "姗姗来迟", "凤落金牢", "苦肉计",
    )  # 绝对不能选的技能；界面 block_manu_skills 可随时增删
    MANU_BLOCK_SCORE = -1000000             # 黑名单扣分，确保只要还有非黑名单项就绝不会选到
    MANU_FIRST_Y = 200                  # 第一行标题中心（1280 画布），行距约 122


    # 「安营驻寨」（营帐休息）是**横排**三选一，2026-11-13 07:40 实机卡在「⏳ 等界面加载」：
    #   【广纳贤才】失去 8 枚太平百钱，随机添加 1 张武将牌至牌堆
    #   【固本培元】将体力上限变为当前体力值两倍
    #   【养精蓄锐】回复 4 点体力
    # 既没有「选择事件」也没有「再想一想」，也没有「消耗N碎银」字样 →
    # 不在 dish / manu / kaka 任一分支 → 分派到「临时战斗」后一个节点都不命中，白等。
    # 取舍：这个全屏场景把左侧武将卡盖住了，**读不到当前体力**。
    # 「固本培元」满血时是上限翻倍（9/9→18）很赚，但半血时（10/22→上限砍到 20）是亏的，
    # 读不到就不赌 —— 固定拿【养精蓄锐】(+4 体力)，任何状态下都不亏。
    CAMP_KEYS = ("安营驻寨", "安营", "驻寨")
    CAMP_ROI = (30, 495, 1230, 180)
    CAMP_PREFER = ("养精蓄锐", "固本培元", "广纳贤才")
    CAMP_FALLBACK = (934, 580)          # 第三张卡（养精蓄锐）中心，1280 画布实测

    def _is_camp(self, text):
        return any(k in text for k in self.CAMP_KEYS)

    def _pick_camp(self, context):
        """安营驻寨横排三选一：按 CAMP_PREFER 挑一张卡，点完必须复查面板是否关掉。"""
        rows = _ocr_up(context, self.CAMP_ROI)
        names = [t for t, _b in rows
                 if any(k in t for k in ("广纳贤才", "固本培元", "养精蓄锐"))]
        if names:
            print("[MapEvent] 安营驻寨三选一：" + " / ".join(names))
        hit = None
        for want in self.CAMP_PREFER:
            hit = next(((t, b) for t, b in rows if want in t), None)
            if hit:
                print(f"[MapEvent] 安营驻寨 → 拿「{want}」")
                break
        for attempt in (1, 2):
            if hit:
                cx = hit[1][0] + hit[1][2] // 2
                cy = hit[1][1] + hit[1][3] // 2 + 28
                print(f"[MapEvent] 点安营选项 ({cx},{cy})（第 {attempt} 次）")
            else:
                cx, cy = self.CAMP_FALLBACK
                print(f"[MapEvent] 三个选项都没认出来，按几何点第三张卡 ({cx},{cy})（第 {attempt} 次）")
            _me_click(context, cx, cy)
            time.sleep(_jitter(1.2))
            left = " ".join(t for t, _ in _all_ocr(context))
            if not self._is_camp(left):
                print("[MapEvent] 安营驻寨面板已关闭")
                return True
            rows = _ocr_up(context, self.CAMP_ROI)
            hit = None
            for want in self.CAMP_PREFER:
                hit = next(((t, b) for t, b in rows if want in t), None)
                if hit:
                    break
        print("[MapEvent] 安营驻寨面板两次都没点掉，交给 pipeline 兜底")
        return True

    def _is_kaka(self, text):
        return self.KAKA_MARK in text or text.count("消耗") >= 2

    def _pick_kaka(self, context):
        """竖向三选一：优先认老词（慷慨解囊/出手阔绰/拒绝投喂），
        认不到就按「消耗N碎银」的数字挑（花钱多 = 收益好，0 碎银是删牌，垫最后）。"""
        rows = _all_ocr(context, self.KAKA_ROI)
        pos = {}
        costs = []          # [(碎银, 行中心 y)]
        for t, box in rows:
            for name in self.KAKA_ORDER:
                if name in t and name not in pos:
                    pos[name] = box[1] + box[3] // 2
            m = self.KAKA_COST_RE.search(str(t).replace(" ", ""))
            if m:
                costs.append((int(m.group(1)), box[1] + box[3] // 2))
        if not pos and not costs:
            # 一行都没认出来说明已经不在这个界面了，别再拿固定坐标乱点（那是之前卡死的原因）
            print("[MapEvent] 三行选项一个都没认出来，应该已经离开这个界面，不动")
            return True
        now = time.time()
        recent = [x for x in _kaka_log if now - x[0] < 180]
        over = len(recent) >= self.KAKA_MAX
        target, label = None, ""
        if over:
            # 花够次数了：挑最便宜的一行（新版面板就是 0 碎银的「贪心一爪」）
            if costs:
                _c, target = min(costs, key=lambda x: x[0])
                label = f"消耗{_c}碎银（次数已用尽，选最低档）"
            else:
                print(f"[MapEvent] 小狗挡道已经选过 {len(recent)} 次，改走「拒绝投喂」")
        if target is None and pos:
            for name in self.KAKA_ORDER:
                if name in pos:
                    target, label = pos[name], name
                    break
        if target is None and costs:
            paid = [c for c in costs if c[0] > 0]
            _c, target = max(paid, key=lambda x: x[0]) if paid else costs[0]
            label = f"消耗{_c}碎银"
        if target is None:
            print("[MapEvent] 想要的那几行都没认出来，不动")
            return True
        print("[MapEvent] 小狗挡道三行选项：" + " / ".join(
            [f"{n}(y={y})" for n, y in pos.items()] + [f"消耗{c}碎银(y={y})" for c, y in costs]))
        recent.append((now, label))
        _kaka_log[:] = recent
        print(f"[MapEvent] 小狗挡道 → 选「{label}」@(640,{target})")
        _me_click(context, 640, target)
        return True

    def _is_dish(self, text):
        return any(k in text for k in self.DISH_KEYS)

    def _pick_dish(self, context):
        """左慈三选一：默认选「戏法一」，认不出按几何点第一行，点完必须复查。

        选一的理由（用户 11:00 定）：随机两项 +2、另两项 -1，总属性净 +2，
        三个选项里波动最小，几乎不会亏；三号（一项翻倍/一项减半）赌性太大。

        踩过的坑：以前点完就直接 return，面板其实没关，下一轮又走回来；
        连点几次后 map_event 的尝试次数用尽 → 落到「临时战斗」白等 40 秒判死。
        """
        want = "戏法" + self.DISH_PICK
        rows = _ocr_up(context, self.DISH_ROI)
        names = [t for t, _b in rows if "戏法" in t]
        if names:
            print("[MapEvent] 戏法三选一：" + " / ".join(names))
        hit = next(((t, b) for t, b in rows if want in t), None)
        if not hit:
            hit = next(((t, b) for t, b in rows if "戏法" in t and self.DISH_PICK in t), None)
        if hit:
            self.DISH_LAST_Y = hit[1][1] + hit[1][3] // 2
        # 认不出就按行距推：第一行标题约 y=200（1280 画布），行距约 122
        for attempt in (1, 2):
            if hit:
                y = hit[1][1] + hit[1][3] // 2
                print(f"[MapEvent] 疯疯老道「{hit[0]}」→ 点 (800,{y})（第 {attempt} 次）")
                _me_click(context, 800, y)
            else:
                y = self.DISH_FIRST_Y
                print(f"[MapEvent] 没认出{self.DISH_PICK}号戏法，按行距点第一行 (800,{y})（第 {attempt} 次）")
                _me_click(context, 800, y)
            time.sleep(_jitter(1.0))
            left = " ".join(t for t, _ in _all_ocr(context))
            if not self._is_dish(left):
                print("[MapEvent] 戏法面板已关闭")
                return True
            print("[MapEvent] 戏法面板还在，按几何位置再点一次")
            rows = _ocr_up(context, self.DISH_ROI)
            hit = next(((t, b) for t, b in rows if want in t), None)
        print("[MapEvent] 戏法面板两次都没点掉，交给 pipeline 兜底")
        return True

    def _is_manu(self, text):
        return any(k in text for k in self.MANU_KEYS)

    @classmethod
    def _manu_block_list(cls, argv=None):
        """读技能黑名单：优先界面参数 block_manu_skills，没传则读 profile.json，再退回默认值。"""
        raw = ""
        try:
            raw = str(_param_dict(argv).get("block_manu_skills") or "")
        except Exception:
            pass
        if "{" in raw or "}" in raw or not raw.strip():
            try:
                profile = os.path.join(os.path.dirname(CONFIG_DIR), "studio", "profile.json")
                with open(profile, encoding="utf-8-sig") as f:
                    vals = (json.load(f) or {}).get("values") or {}
                raw = str((vals.get("无尽千里单骑") or {}).get("block_manu_skills") or "")
            except Exception:
                raw = ""
        return [x.strip() for x in raw.replace("，", ",").split(",") if x.strip()] or list(cls.MANU_BLOCK_DEFAULT)

    def _pick_manu(self, context, argv=None):
        """墨家巨子三选一：逐行高倍 OCR 读出「制造X + 负面属性 + 技能名」，
        统一送进 _option_score 评分选最高分，并强制排除技能黑名单里的选项。

        只要还有非黑名单项就绝不点黑名单；三行全命中黑名单时（无法跳过面板）
        退而选属性惩罚最轻的一行，避免卡死。
        """
        blocked = self._manu_block_list(argv)
        try:
            context.tasker.controller.post_screencap().wait()
            img = context.tasker.controller.cached_image
        except RuntimeError:
            img = None

        def _read_rows():
            rows = _ocr_up_on(context, img, self.MANU_ROI) if img is not None else []
            names = [t for t, _b in rows if any(k in t for k in
                                               ("何以家为", "奇画策算", "苦肉计", "制造"))]
            if names:
                print("[MapEvent] 墨家制造三选一：" + " / ".join(names))
            scored = []
            for idx in range(3):
                y0 = self.MANU_ROI[1] + idx * 122
                sub = (_ocr_up_on(context, img, (self.MANU_ROI[0], y0, self.MANU_ROI[2], 112))
                       if img is not None else [])
                text = " ".join(t for t, _b in sub)
                label = next((b for t, b in sub if "制造" in t), None)
                cy = label[1] + label[3] // 2 if label else y0 + 70
                score = _option_score(text)
                hit = next((b for b in blocked if b in text), None)
                if hit:
                    print(f"[MapEvent] 制造{idx + 1} 命中技能黑名单「{hit}」→ 排除")
                    score = self.MANU_BLOCK_SCORE
                scored.append((score, text, cy))
            return scored

        for attempt in (1, 2):
            scored = _read_rows()
            for idx, (score, text, _y) in enumerate(scored, 1):
                print(f"[MapEvent] 制造{idx} 得分 {score} | {text[:60]}")
            all_blocked = all(s[0] == self.MANU_BLOCK_SCORE for s in scored)
            if all_blocked:
                print("[MapEvent] 三行全是黑名单技能，面板不能跳过 → 退选属性惩罚最轻的一行")
                best = max(range(3), key=lambda i: _option_score(scored[i][1]))
            else:
                best = max(range(3), key=lambda i: scored[i][0])
                if len({s[0] for s in scored}) == 1:
                    for want in self.MANU_PREFER:
                        hit_i = next((i for i, s in enumerate(scored)
                                      if want in s[1] and s[0] != self.MANU_BLOCK_SCORE), None)
                        if hit_i is not None:
                            best = hit_i
                            break
            score, text, y = scored[best]
            print(f"[MapEvent] 墨家制造 → 选制造{best + 1}（得分 {score}）点 (600,{y})（第 {attempt} 次）")
            _me_click(context, 600, y)
            time.sleep(_jitter(1.2))
            left = " ".join(t for t, _ in _all_ocr(context))
            if not self._is_manu(left):
                print("[MapEvent] 墨家制造面板已关闭")
                return True
            print("[MapEvent] 制造面板还在，重新读一遍再点")
            try:
                context.tasker.controller.post_screencap().wait()
                img = context.tasker.controller.cached_image
            except RuntimeError:
                pass
        print("[MapEvent] 墨家制造面板两次都没点掉，交给 pipeline 兜底")
        return True

    def _is_astro(self, text):
        return _is_astro_text(text)

    def _pick_astro(self, context):
        """占星术士卜卦：抽卦阶段点中间卡堆两次，结果阶段点底部「请点击继续」(640,628) 关面板。
        结果阶段绝不再点中间卡位 (922,352)，避免面板关闭后误点到地图上的武将卡打开详情页。
        """
        for step in range(1, 7):
            if _stopping():
                return True
            text = " ".join(t for t, _ in _all_ocr(context))
            if "完成卜卦" in text or ("点击卡牌" in text and "卦" in text):
                print(f"[Astro] 卜卦抽卡阶段 → 点中间卡堆 (922,352)（第 {step} 步）")
                _me_click(context, 922, 352)
                time.sleep(_jitter(0.8))
                continue
            if self._is_astro(text) or "请点击继续" in text and "上卦" in text:
                # 点底部提示文字区域，不碰上方卡牌与中间卦象区
                pt = None
                for t, b in _all_ocr(context, (420, 590, 440, 80)):
                    if "继续" in t or "卜卦" in t:
                        pt = (b[0] + b[2] // 2, b[1] + b[3] // 2)
                        break
                x, y = pt or (640, 628)
                print(f"[Astro] 卜卦结果已出 → 点「请点击继续」({x},{y}) 关闭面板（第 {step} 步）")
                _me_click(context, x, y)
                time.sleep(_jitter(0.8))
                left = " ".join(t for t, _ in _all_ocr(context))
                if not self._is_astro(left) and not ("上卦" in left and "下卦" in left):
                    print("[Astro] 卜卦面板已关闭，交回地图流程")
                    return True
                continue
            print("[Astro] 卜卦面板已关闭，交回正常流程")
            return True
        print("[Astro] 卜卦面板连点仍未关闭，交回 pipeline 兜底")
        return True

    # v3.0.13（2026-12-14 10:22~18:37 实机）：从「进入普通战斗」失败重启后画面停在**竞技场**，
    # 这里把「开始匹配」当成事件三选一选项一路乱点 8 小时，之后又飘到「个人中心」；
    # 人像节点全点不开、全被拉黑 —— 而 `map_stall` 要求能读到「当前挑战：N层」，非地图页它完全看不见。
    # 千里地图才有必要点人像：认到竞技场/个人中心就点右上回旋标退回上一层，交给 pipeline 重走入。
    # （合并 v3.2.3 时 HandleMapEvent 整段换成对方版，这段防护被漏掉，现补回）
    OFF_MAP_MARKS = (
        ("竞技场", ("开始匹配", "创建队伍", "巅峰竞技场", "竞技商店")),
        ("个人中心", ("个人中心", "收藏进度")),
    )

    def _off_map(self, text):
        for page, keys in self.OFF_MAP_MARKS:
            if any(k in text for k in keys):
                return page
        return ""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        items = _all_ocr(context)
        text = " ".join(t for t, _ in items)
        page = self._off_map(text)
        if page:
            print(f"[MapEvent] 这是「{page}」页，不是千里单骑地图 → 点右上回旋标退回，不在这里点")
            _me_click(context, *DP_QIANLI_BACK)
            time.sleep(1.4)
            return True
        if _has_popup(items):
            print("[Shop] 启动恢复：先关闭挡住界面的资源更新提示")
            items = _shop_clear_update_popup(context, items)
            text = " ".join(t for t, _ in items)
        if any(w in text for w in ("小铺子", "信物专区", "武将牌专区")):
            print("[Shop] 启动恢复：检测到已在小铺子 → 走正常关店流程回地图")
            _shop_exit_to_map(context)
            return True
        if _is_feifei_panel(context, _me_snap(context), text):
            print("[MapEvent] 识别到朏朏三选一，转交朏朏专用选择")
            return FeifeiPick().run(context, argv)
        if self._is_dish(text):
            return self._pick_dish(context)
        if self._is_manu(text):
            return self._pick_manu(context, argv)
        if self._is_camp(text):
            return self._pick_camp(context)
        if self._is_astro(text):
            return self._pick_astro(context)
        if self._is_kaka(text):
            print("[MapEvent] 这是竖向三选一（小狗挡道），按优先级选一行")
            return self._pick_kaka(context)
        popped = any(b in text for b in self.SKIP_BTNS + self.JOIN_BTNS) or _map_battle_start(_me_snap(context))
        force_take = False

        if popped:
            # 弹窗已经开着（可能是上一个动作点开的，也可能是任务启动时就停在这）
            print("[MapEvent] 弹窗已经开着，不再点地图")
        else:
            img = _me_snap(context)
            live = [c for c in _event_circle_candidates(img) if not _node_banned(c[0], c[1])]
            if not live:
                # 本层候选节点全被拉黑 = 全负分避让 → 按权重从高到低兜底选一个
                with _map_event_lock:
                    seen = sorted(_map_event_seen.values(), key=lambda x: -x[0])
                if seen and time.time() - _map_event_fb_ts[0] > 90:
                    sc0, cx, cy, label0 = seen[0]
                    _map_event_fb_ts[0] = time.time()
                    with _map_event_lock:
                        _map_event_tries[_me_key(cx, cy)] = MAP_EVENT_MAX_TRY
                    _map_event_last[0], _map_event_last[1] = cx, cy
                    opened = False
                    for tries in range(1, 4):
                        print(f"[MapEvent] 本层节点全为负分避让，避不开 → 按权重从高到低选「{label0}」(权重{sc0}) ({cx},{cy}) 第{tries}/3次")
                        _me_click(context, cx, cy)
                        time.sleep(_jitter(0.8))
                        items = _all_ocr(context)
                        text = " ".join(t for t, _ in items)
                        if (any(b in text for b in self.JOIN_BTNS + self.SKIP_BTNS)
                                or self._is_dish(text) or self._is_astro(text) or self._is_kaka(text)):
                            opened = True
                            break
                    if opened:
                        _map_event_fallback_used[0] = True
                        force_take = True
                    else:
                        print(f"[MapEvent] 兜底点「{label0}」3次仍未弹窗，20s 后允许再试")
                        _map_event_fb_ts[0] = time.time() - 70
                        return True
                else:
                    print("[MapEvent] 地图上没有人像节点可点（可能已经进事件了）")
                    return True
            else:
                cx, cy, r, std = live[0]
                _me_bump(cx, cy)
                _map_event_last[0], _map_event_last[1] = cx, cy
                # 留存点击前的干净地图帧，点开确认标题后供事件头像自学习
                _map_event_click_ctx.update({"img": img, "cx": cx, "cy": cy, "r": r, "ts": time.time()})
                print(f"[MapEvent] 点开 ({cx},{cy}) 第 {_me_tries(cx, cy)} 次")
                _me_click(context, cx, cy)
                items = _all_ocr(context)
                text = " ".join(t for t, _ in items)

        if self._is_dish(text):
            return self._pick_dish(context)
        if self._is_manu(text):
            return self._pick_manu(context, argv)
        if self._is_camp(text):
            return self._pick_camp(context)
        if self._is_astro(text):
            return self._pick_astro(context)
        if self._is_kaka(text):
            print("[MapEvent] 这是竖向三选一（小狗挡道），按优先级选一行")
            return self._pick_kaka(context)
        snap = _me_snap(context)
        battle = _map_battle_start(snap)
        if battle:
            # 2026-12-24 23:5x 修复：预览页由 HandleMapEvent 直接点「开始对局」，
            # 绕过了 pipeline「开始对局」节点的 battle_block_gate，黑名单一直不触发。
            # 现在两条入口都走 _battle_gate_apply，只认 block_battle_heroes。
            _p = argv.custom_action_param
            if not isinstance(_p, dict):
                try:
                    _p = json.loads(_p) if isinstance(_p, str) and _p.strip() else {}
                except Exception:
                    _p = {}
            raw = str((_p or {}).get("block_battle_heroes") or "")
            block_str = "" if ("{" in raw or "}" in raw) else raw.strip()
            if block_str or _battle_block_force[0]:
                print("[MapEvent] 战斗阵容预览 → 战斗黑名单判定")
                _battle_gate_apply(context, block_str, battle)
                return True
            x, y, w, h = battle
            if not _stopping():
                print("[MapEvent] 战斗阵容预览 → 开始对局")
                _me_click(context, x + w//2, y + h//2)
            return True
        has_join = any(b in text for b in self.JOIN_BTNS)

        has_skip = any(b in text for b in self.SKIP_BTNS)
        if not (has_join or has_skip) and not (
                self._is_dish(text) or self._is_manu(text)
                or self._is_camp(text)):
            # v3.0.9（2026-12-13 13:00 实机）：地图刚加载/刚换图的一两秒内点节点是
            # 点不动的（触摸还没被游戏接管），当场拉黑会把一层地图的节点 15 秒内全拉黑，
            # 之后只剩「商店门限」空转 20 分钟。这里给一次 1.5 秒的复查。
            # （合并 v3.2.3 时 HandleMapEvent 整段换成对方版，这段复查被漏掉，现补回）
            time.sleep(1.5)
            items = _all_ocr(context)
            text2 = " ".join(t for t, _ in items)
            if self._is_dish(text2):
                print("[MapEvent] 等 1.5 秒后出现戏法面板 → 接着处理")
                return self._pick_dish(context)
            if self._is_manu(text2):
                print("[MapEvent] 等 1.5 秒后出现墨家制造面板 → 接着处理")
                return self._pick_manu(context, argv)
            if self._is_camp(text2):
                print("[MapEvent] 等 1.5 秒后出现安营驻寨面板 → 接着处理")
                return self._pick_camp(context)
            if self._is_astro(text2):
                return self._pick_astro(context)
            if self._is_kaka(text2):
                return self._pick_kaka(context)
            if any(b in text2 for b in self.JOIN_BTNS) or any(b in text2 for b in self.SKIP_BTNS):
                print("[MapEvent] 等 1.5 秒弹窗才开 → 接着处理")
                text = text2
                has_join = any(b in text for b in self.JOIN_BTNS)
                has_skip = any(b in text for b in self.SKIP_BTNS)
            else:
                print("[MapEvent] 点开没有弹窗（点空了或这个节点不可选），这个位置拉黑，换下一个")
                if _map_event_last[0]:
                    _me_ban(*_map_event_last)
                return True

        # 真的弹出了事件面板 = 地图上有实质进展 → 地图空转看门狗（MapStall）计时重来。
        # （合并 v3.2.3 时 HandleMapEvent 整段换成对方版，这行 _map_poke("event") 被漏掉，
        #   地图事件再顺利推进也从不重置 _map_progress → 15 分钟硬超时误判空转，现补回）
        _map_poke("event")

        title = ""
        for t, _box in _all_ocr(context, EVENT_TITLE_ROI):
            if 2 <= len(t) <= 8 and not re.fullmatch(r"[0-9+\-/%]+", t):
                title = t
                break
        print(f"[MapEvent] 弹窗标题「{title or '没认出来'}」")
        if "神秘修仙女" in title:
            # 被动抓图留存画面的同时，把面板文字直接落日志，方便核对全部选项
            try:
                words = [t.strip() for t, _b in _all_ocr(context, (0, 0, 1280, 720)) if t.strip()]
                print(f"[MapEvent] 神秘修仙女面板文字：{' | '.join(words[:40])}")
            except Exception:
                pass
        if os.environ.get("MJS_SHOT"):
            _shot_probe(context, "event_probe", items)

        # 2026-12-26 用户口径：5 类人事件不再按写死名单跳过，改按权重面板对应项分数：
        #   score >= 0 → 参与（值越大越优先去开人像）；score < 0 → 点「再想一想」跳过并拉黑位置。
        #   全层都负分被跳过时，在 _map_event_seen 里按分数从高到低（负得最少优先）兜底。
        w = _load_weights()
        cat_key, cat_label = _event_node_cat(title)
        if cat_key is not None:
            # 点开确认标题归属 5 类后，从点击前干净帧自学习该类事件头像（战斗圆已由双剑角标排掉）
            try:
                _map_event_learn_from_click(cat_key)
            except Exception as e:  # noqa: BLE001
                print(f"[MapEventLearn] 学习异常（不影响主流程）：{e}")
            sc = _map_event_weight(cat_key, w)
            skip = sc < 0
            if skip and _map_event_last[0]:
                with _map_event_lock:
                    _map_event_seen[_me_key(*_map_event_last)] = (
                        sc, _map_event_last[0], _map_event_last[1], cat_label)
        else:
            # 不在 5 类权重项里的普通人像事件：不做名单跳过，正常按参与处理
            sc, cat_label = None, None
            skip = False
        join = any(k in title for k in EVENT_JOIN_KEYS)
        if skip and not force_take:
            if has_skip:
                print(f"[MapEvent] 「{title}」({cat_label}) 权重={sc} < 0 → 不选，点「再想一想」跳过")
                if _map_event_last[0]:
                    _me_ban(*_map_event_last)
                _me_click(context, *EVENT_SKIP_BTN)
                return True
            print(f"[MapEvent] 「{title}」权重={sc} 但无返回键，只能按稳妥规则处理")
        elif skip:
            print(f"[MapEvent] 「{title}」({cat_label}) 权重={sc} 为负，但其余节点均已避让 → 按权重兜底选它")
        elif not has_join:
            print(f"[MapEvent] 「{title}」只认到再想一想，返回地图")
        elif "开始对局" in text:
            print(f"[MapEvent] 「{title}」→ 开始对局")
        elif cat_key is not None:
            print(f"[MapEvent] 「{title}」({cat_label}) 权重={sc} ≥ 0 → 参与")
        elif join:
            print(f"[MapEvent] 「{title}」值得选（有收益）→ 参与")
        else:
            print(f"[MapEvent] 「{title}」按左侧选择按钮参与")

        if has_join:
            _me_click(context, *EVENT_JOIN_BTN)
        else:
            # 只有「再想一想」说明是纯展示界面，点它回地图
            _me_click(context, *EVENT_SKIP_BTN)
        return True
