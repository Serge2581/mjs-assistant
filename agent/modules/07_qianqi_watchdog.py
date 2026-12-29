"""agent 模块 07_qianqi_watchdog（由 main.py 顺序加载；同命名空间，直接使用 main 的全局量）。
源码来源：原 agent/main.py 行 7709-8632。新增功能请新建文件，勿改已有文件名/序号。
"""



# ==================== 千骑凌雪：128 武将 × 第 128 层（v2.8.0） ====================
# 成就口径（2026-11-20 用户确认）：
#   ① 武将名单自动扫选将名册；② 打到第 128 层就收手换将；③ 阵亡先跳过，最后回头补。
# 进度写 resource/achieve_qianqi.json，外部编排脚本 tools/qianqi_achieve.py 负责起停。
ACHIEVE_STATE = os.path.normpath(os.path.join(IMAGE_DIR, "..", "achieve_qianqi.json"))
# done / skipped 由编排脚本独占写（它才判得出「这局算不算通关」），agent 只读合并
ACHIEVE_PROGRESS = os.path.normpath(os.path.join(IMAGE_DIR, "..", "achieve_progress.json"))
_floor_report = {"t": 0.0, "floor": None}


def _achieve_load():
    try:
        with open(ACHIEVE_STATE, encoding="utf-8") as f:
            st = json.load(f)
        if not isinstance(st, dict):
            st = {}
    except Exception:
        st = {}
    st.setdefault("target_floor", 128)
    st.setdefault("enabled", False)
    st.setdefault("heroes", [])
    st.setdefault("current", "")
    st.setdefault("last_floor", 0)
    st.setdefault("peak_floor", 0)      # 本局打到过的最高层（last_floor 会回跳，这个只涨）
    st.setdefault("reached", False)
    st["done"], st["skipped"] = {}, {}
    try:
        with open(ACHIEVE_PROGRESS, encoding="utf-8") as f:
            pr = json.load(f)
        if isinstance(pr, dict):
            st["done"] = dict(pr.get("done") or {})
            st["skipped"] = dict(pr.get("skipped") or {})
    except Exception:
        pass
    return st


def _achieve_save(st):
    """原子写：先写 .tmp 再 replace，编排脚本不会读到半个文件。

    done / skipped 归编排脚本，这里剔掉，免得来回覆盖。
    """
    out = {k: v for k, v in st.items() if k not in ("done", "skipped")}
    out["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        tmp = ACHIEVE_STATE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        os.replace(tmp, ACHIEVE_STATE)
    except Exception as e:
        print(f"[Achieve] 写进度失败：{e}")


def _achieve_progress_load():
    try:
        with open(ACHIEVE_PROGRESS, encoding="utf-8") as f:
            pr = json.load(f)
        if not isinstance(pr, dict):
            pr = {}
    except Exception:
        pr = {}
    pr.setdefault("done", {})
    pr.setdefault("skipped", {})
    return pr


def _achieve_progress_save(pr):
    try:
        tmp = ACHIEVE_PROGRESS + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(pr, f, ensure_ascii=False, indent=2)
        os.replace(tmp, ACHIEVE_PROGRESS)
    except Exception as e:
        print(f"[Achieve] 写完成度失败：{e}")


def _achieve_mark_done(name, note):
    pr = _achieve_progress_load()
    name = (name or "").strip()
    if not name or name in pr["done"]:
        return
    pr["done"][name] = {"at": time.strftime("%Y-%m-%d %H:%M"), "note": note}
    pr["skipped"].pop(name, None)
    _achieve_progress_save(pr)
    done, total = len(pr["done"]), len(_achieve_load().get("heroes") or [])
    print(f"[Achieve] ✓ 通关 {name}（{note}） → {done}/{total}")


def _achieve_mark_skip(name, note):
    pr = _achieve_progress_load()
    name = (name or "").strip()
    if not name or name in pr["done"]:
        return
    old = pr["skipped"].get(name) or {}
    pr["skipped"][name] = {
        "at": time.strftime("%Y-%m-%d %H:%M"),
        "note": note,
        "n": int(old.get("n") or 0) + 1,
    }
    _achieve_progress_save(pr)
    print(f"[Achieve] × 跳过 {name}（{note}，第 {pr['skipped'][name]['n']} 次）")


def _achieve_next_hero(st):
    """取下一个武将：先按名册顺序取「没做过也没跳过」的，全做完才回头补跳过的。"""
    done, skipped = st.get("done") or {}, st.get("skipped") or {}
    for name in st.get("heroes") or []:
        if name not in done and name not in skipped:
            return name
    for name in list(skipped.keys()):
        if name not in done:
            return name
    return ""


def _achieve_report(floor):
    """把当前层数写进进度文件（层数没变就不写，省 IO）。"""
    if floor is None:
        return
    if _floor_report["floor"] == floor and time.time() - _floor_report["t"] < 30:
        return
    _floor_report["t"], _floor_report["floor"] = time.time(), floor
    st = _achieve_load()
    if not st.get("current"):
        return                      # 不在成就模式，不折腾
    if st.get("last_floor") == floor:
        return
    st["last_floor"] = floor
    if floor > int(st.get("peak_floor") or 0):
        st["peak_floor"] = floor        # 一局的最高层，用来事后判断「这局死在几层」
    target = int(st.get("target_floor") or 128)
    if floor > target:
        # 层数已经越过目标层（进入下一层）= 第 target 层确实过了
        _achieve_mark_done(st.get("current"), f"通关第{floor - 1}层")
        st["reached"] = True
    elif floor >= target:
        st["reached"] = False       # 正在打第 target 层，还没过
    _achieve_save(st)


# 选将：名册字号太小，原生 OCR 认不出（祖逖会被读成 115），先放大再识别 + 模糊匹配。
# 2026-11-01 实机踩坑：名册是**可上下翻的网格**（一屏 2~3 行、约 30 人）。
# 00:00 那次卡死「进入千里单骑」就是因为武将会重排——祖逖从第一页跑到了最后一页，
# 代码只认当前这一屏，翻 20 秒全是「没找到」。所以这里必须自己翻页找名册。
_pick_page_hint = {}     # {武将名: 上次在第几屏找到}，重复调用时直接跳那一屏
_pick_ok = {"want": "", "n": 0, "t": 0.0}   # 连续选同一个人时，第二次就不许再翻名册了


def _adb_swipe(adb, serial, x1, y1, x2, y2, ms=500):
    """按 1280x720 画布坐标滑动（adb 只能吃设备坐标）。"""
    w, h = _adb_dev_size(adb, serial)
    sx, sy = int(x1 * w / 1280), int(y1 * h / 720)
    ex, ey = int(x2 * w / 1280), int(y2 * h / 720)
    return _adb_shell(adb, serial, f"input swipe {sx} {sy} {ex} {ey} {ms}")


def _adb_drag(adb, serial, x1, y1, x2, y2, steps=6):
    """按 1280x720 画布坐标**分步拖动**（DOWN → 多个 MOVE → UP）。

    ★ 2026-12-04 实测：这台 1080p MuMu 上 `input swipe` 对「放逐归隐」面板**完全没有位移**
      （相位相关算出来 0~1px），于是每屏填满就报「已到底」，面板上留一大片空位。
      换成 motionevent 分步拖动，同一段距离实测位移 117px（≈ 0.7 行），滚动正常。
    """
    w, h = _adb_dev_size(adb, serial)
    sx, sy = int(x1 * w / 1280), int(y1 * h / 720)
    ex, ey = int(x2 * w / 1280), int(y2 * h / 720)
    cmds = [f"input motionevent DOWN {sx} {sy}"]
    for i in range(1, steps + 1):
        cmds.append("input motionevent MOVE %d %d" % (sx + (ex - sx) * i // steps,
                                                     sy + (ey - sy) * i // steps))
    cmds.append(f"input motionevent UP {ex} {ey}")
    return _adb_shell(adb, serial, "; ".join(cmds))


# 选将面板当前是否开着。用来判断「新一局开始」：由关→开的那一次要清本局状态。
_pick_panel_state = [False]

# 2026-11-21 血泪：只靠「面板由关到开」判新局不可靠——实测整夜 279 场、27 局，
# 每局都还是郭嘉，progress 里 skipped 一条都没有。原因是 _panel_open 在竞态下
# 常常返回 True（截图缓存还没刷新），new_round 恒 False，_achieve_prepare 直接
# 把 current 原样返回，从不 mark_skip、也从不换将。
# 改用「点过开始挑战」这个真事件做记号：一局只在选将之后点一次开始挑战，
# 它置位 → 下次进选将必是新局；同局内选将重试不会重复置位。
_round_new = [True]        # 进程启动后第一局也算新局
_pick_last = [0.0]         # 上次真正点中武将的时刻（超时兜底用）
_PICK_KNOWN_CACHE = {"names": None}


def _pick_known_heroes():
    """已知真实武将名集合（胜率表 + 品阶表 + 战斗名册）。

    用来禁止把「另一个确实存在的武将」当做目标名的 OCR 近似错字：
    例如目标是吕布、候选是吕雉——二者都是真名，绝不能因为同姓就模糊选中吕雉。
    """
    if _PICK_KNOWN_CACHE["names"] is not None:
        return _PICK_KNOWN_CACHE["names"]
    names = set()
    resource_dir = os.path.normpath(os.path.join(CONFIG_DIR, "..", "resource"))
    try:
        with open(os.path.join(resource_dir, "winrate.json"), "r", encoding="utf-8") as fp:
            names.update((json.load(fp).get("heroes") or {}).keys())
    except Exception:  # noqa: BLE001
        pass
    try:
        with open(os.path.join(resource_dir, "grades.json"), "r", encoding="utf-8") as fp:
            for group in json.load(fp).get("grades") or []:
                names.update(group.get("heroes") or [])
    except Exception:  # noqa: BLE001
        pass
    try:
        names.update(_battle_roster())
    except Exception:  # noqa: BLE001
        pass
    names = {str(n).strip() for n in names if isinstance(n, str) and n.strip()}
    _PICK_KNOWN_CACHE["names"] = names
    return names


@AgentServer.custom_recognition("pick_hero")
class PickHero(CustomRecognition):
    ROW = (0, 495, 1280, 225)          # 武将名册区域（含名字）
    # 2026-12-25 16:45 另一台机器反馈选吕布却选了吕雉：旧阈值0.5 + 同姓奖励0.15
    # 让「吕布 vs 吕雉」拿到0.65直接通过，于是第一页有吕雉、吕布在后面的页时误选。
    # 现在：真名不同的候选直接排除；2字名只接受精确命中；3/4字未知错字需更高相似度。
    MIN_RATIO = 0.85
    TITLE_ROI = (500, 392, 320, 76)    # 面板标题「武将选择」：判断选将面板开没开
    CARD_PT = (1109, 397)              # 地图页右侧「选择 / 开始挑战」卡片 → 点开选将面板
    # 名册是「一屏一页」的分页列表（一页约 2 行、30 人），不是自由滚动。
    # 2026-11-01 实测：**慢拖**（1.5 秒）刚好翻一页；快甩（100~400ms）会一次跳 2 页，
    # 中间那页的武将就被整个跳过（祖逖就是在被跳过的那页上，白翻 10 屏没找到）。
    SCROLL_FROM = (640, 667)           # 往上拖 = 看后面的武将（慢拖，1 页/次）
    SCROLL_TO = (640, 533)
    SCROLL_MS = 1500
    RESET_FROM = (640, 520)            # 往下拖 = 回前一页，用来先回到第一页
    RESET_TO = (640, 673)
    RESET_TIMES = 7                    # 全部武将约 6~7 页，多拖几下保证到顶
    MAX_PAGES = 10

    def _panel_open(self, context):
        return any("武将选择" in t or "选择武将" in t
                   for t, _b in _all_ocr(context, self.TITLE_ROI))

    def _scan(self, context):
        """截当前这一屏，把名册那一带放大后 OCR，返回 [(名字, canvas_box)]。"""
        try:
            context.tasker.controller.post_screencap().wait()
            img = _canvas(context.tasker.controller.cached_image)
        except RuntimeError:
            return []
        if img is None:
            return []
        x0, y0, w0, h0 = self.ROW
        crop = img[y0:y0 + h0, x0:x0 + w0]
        if crop.size == 0:
            return []
        scale = 720.0 / h0
        up = cv2.resize(crop, (int(w0 * scale), 720), interpolation=cv2.INTER_CUBIC)
        try:
            detail = context.run_recognition_direct(
                JRecognitionType.OCR,
                JOCR(roi=[0, 0, up.shape[1], 720], expected=[]),
                up,
            )
        except Exception as e:
            print(f"[PickHero] OCR 异常: {e}")
            return []
        cands = []
        if detail and detail.hit:
            for r in detail.all_results or []:
                t = (getattr(r, "text", "") or "").strip().replace(" ", "")
                if len(t) < 2 or len(t) > 5:
                    continue
                if re.fullmatch(r"[0-9+/\-.]+", t):
                    continue
                bx, by, bw, bh = r.box
                cands.append((t, (int(bx / scale) + x0, int(by / scale) + y0,
                                  int(bw / scale), int(bh / scale))))
        return cands

    def _best(self, cands, want):
        """在候选里挑最像 want 的那个，返回 (ratio, 文本, box) 或 None。"""
        best = None
        known = _pick_known_heroes() if want else set()
        for t, box in cands:
            if want and t != want and t in known:
                # 候选本身是另一个合法武将：这是选错人，不是 OCR 错字，不参与模糊匹配。
                continue
            ratio = difflib.SequenceMatcher(None, want, t).ratio() if want else 1.0
            if want and t == want:
                ratio = 1.15
            elif want and len(want) >= 3 and (want[0] in t or t[0] in want):
                ratio += 0.15
            if best is None or ratio > best[0]:
                best = (ratio, t, box)
        return best

    def _reset_top(self, adb, serial):
        """慢拖回第一页（快甩会跳页，回顶也会跳，所以这里用慢拖 + 多拖几下）。"""
        for _ in range(self.RESET_TIMES):
            _adb_swipe(adb, serial, *self.RESET_FROM, *self.RESET_TO, 400)
            time.sleep(0.55)

    # ---- 扫描整本名册（千骑凌雪成就用：一次扫全，之后按名单轮换） ----
    ROSTER_STOP = ("已拥有", "未拥有", "已上阵", "上阵中", "升星", "觉醒", "详情",
                   "全部", "筛选", "排序", "武将选择", "选择武将", "搜索", "确定",
                   "取消", "返回", "战力", "等级", "品质", "营", "阵", "技")

    def _scan_roster(self, context):
        """慢拖翻完整个名册，收集所有武将名。返回去重后的名字列表（按名册顺序）。"""
        adb, serial = _adb_target()
        names, seen = [], set()

        def _take():
            for t, _b in self._scan(context):
                t = t.strip()
                if not (2 <= len(t) <= 4):
                    continue
                if t in seen or t in self.ROSTER_STOP:
                    continue
                if any(k in t for k in ("拥有", "上阵", "选择", "武将", "等级")):
                    continue
                seen.add(t)
                names.append(t)

        if not adb:
            _take()
            print(f"[Achieve] 没有 adb，只读到当前一页 {len(names)} 个")
            return names
        self._reset_top(adb, serial)
        for page in range(self.MAX_PAGES):
            before = len(names)
            _take()
            print(f"[Achieve] 名册第{page + 1}页 +{len(names) - before}（累计 {len(names)}）")
            if page + 1 >= self.MAX_PAGES:
                break
            _adb_swipe(adb, serial, *self.SCROLL_FROM, *self.SCROLL_TO, self.SCROLL_MS)
            time.sleep(1.1)
        self._reset_top(adb, serial)
        return names

    def _scan_pages(self, context, adb, serial, want, skip=0):
        """从第 skip 页开始往后一页一页找，找到返回 box，找不到返回 None。"""
        page = 0
        for page in range(skip, self.MAX_PAGES):
            cands = self._scan(context)
            if not cands:
                print("[PickHero] 名册这一页没读到文字")
            else:
                print("[PickHero] 第%d页: " % (page + 1)
                      + " | ".join(t for t, _ in cands)[:280])
                best = self._best(cands, want)
                if best and best[0] >= self.MIN_RATIO:
                    ratio, text, box = best
                    print(f"[PickHero] 选中「{text}」≈「{want}」({ratio:.2f}) "
                          f"第{page + 1}页 box={box}")
                    _pick_page_hint[want] = page
                    now = time.time()
                    if _pick_ok["want"] != want or now - _pick_ok["t"] > 120:
                        _pick_ok.update(want=want, n=0, t=now)
                    _pick_ok["n"] += 1
                    _pick_ok["t"] = now
                    return box
                elif best:
                    ratio, text, _box = best
                    if text != want:
                        print(f"[PickHero] 第{page + 1}页最像「{text}」({ratio:.2f})，"
                              f"低于阈值 {self.MIN_RATIO:.2f} 或不是真名误读；不拿它代替「{want}」，继续找")
            if not adb or page + 1 >= self.MAX_PAGES:
                break
            _adb_swipe(adb, serial, *self.SCROLL_FROM, *self.SCROLL_TO, self.SCROLL_MS)
            time.sleep(1.1)
        print(f"[PickHero] 翻到第 {page + 1} 页也没找到「{want}」")
        return None

    def _achieve_prepare(self, context, new_round):
        """成就模式：新一局面板就换下一个武将，同一局里重入就沿用已定的那个。

        返回要选的武将名；名单全做完返回空串。
        """
        st = _achieve_load()
        if new_round:
            # 这一局刚开头（进来时面板还是关的）：上一局的 current / 层数作废。
            # 上一局停在目标层之前 → 阵亡或中途退出，按用户口径先跳过，最后回头补。
            prev = (st.get("current") or "").strip()
            # last_floor 会回跳（层数还没稳定就读到了下一层），峰值才代表这局真打到哪
            prev_floor = max(int(st.get("peak_floor") or 0), int(st.get("last_floor") or 0))
            target = int(st.get("target_floor") or 128)
            # prev_floor 为 0 也要跳过：说明上一局在地图页一次都没上报成功
            # （开局即阵亡，或者层数读失败）。不跳过就会原样再选同一个人，
            # 整夜 27 局全打同一个武将——2026-11-21 就是这么白跑一晚的。
            if prev and prev_floor <= target:
                _achieve_mark_skip(
                    prev,
                    f"停在{prev_floor}层" if prev_floor > 0 else "层数未记录",
                )
                st = _achieve_load()    # 重新读，把刚写的 skipped 合并进来
            st["current"] = ""
            st["last_floor"] = 0
            st["peak_floor"] = 0
            st["reached"] = False
        want = (st.get("current") or "").strip()
        if want:
            return want
        if not st.get("heroes"):
            print("[Achieve] 名册还没扫过，先整本扫一遍")
            heroes = self._scan_roster(context)
            if heroes:
                st["heroes"] = heroes
                print(f"[Achieve] 名册共 {len(heroes)} 个武将："
                      + " | ".join(heroes[:12]) + (" …" if len(heroes) > 12 else ""))
        want = _achieve_next_hero(st)
        if not want:
            _achieve_save(st)
            print("[Achieve] 名单已全部完成，没有要打的武将了")
            return ""
        st["current"] = want
        st["last_floor"] = 0
        st["peak_floor"] = 0
        st["reached"] = False
        _achieve_save(st)
        print(f"[Achieve] 本局武将：{want}"
              f"（已完成 {len(st.get('done') or {})}/{len(st.get('heroes') or [])}）")
        return want

    def analyze(self, context, argv):
        param = _param_dict(argv)
        want = str(param.get("name") or "").strip()
        achieve = str(param.get("achieve") or "").strip().lower() in ("1", "true", "yes", "on")
        if not achieve:
            # 进度文件里 enabled=true 就让成就模式接管选将（编排脚本负责开关）
            try:
                achieve = bool(_achieve_load().get("enabled"))
            except Exception:
                achieve = False
        was_open = _pick_panel_state[0]
        panel_now = self._panel_open(context)   # 进来这一刻面板是否已经开着
        if not panel_now:
            # 识别阶段只读：面板没开直接判「不命中」，绝不点屏幕。
            # 2026-12-26 05:15 复盘：pick_hero 挂在「千里总入口 / 启动过渡等待」的 next 里，
            # Maa 每轮都按顺序调它；旧代码在这里 _open_panel → 连点右侧 (1109,397) 两次、
            # 每次再睡 1.6s，结果结算页/战斗页被误点、一轮被拖成 8 秒空转 → 频繁「流程未走通」。
            _pick_panel_state[0] = False
            return None
        _pick_panel_state[0] = True
        if not was_open:
            # 选将面板「由关到开」= 这一局真的开始了：清掉上一局的赠礼四类记账、
            # 已领取武将、信物待办和战斗场次（这些原本没有任何地方清，跨局一直累积）。
            _reset_gift_state("开始选将")
        if achieve:
            # 新局判定三条任一命中：
            #   ① 这次进来面板是关的（由关到开）
            #   ② 上一局已经点过「开始挑战」（_round_new 由 ClickStartChallenge 置位）
            #   ③ 距上次点中武将超过 4 分钟（一局怎么都得打这么久，说明中间换了局）
            gap = time.time() - _pick_last[0]
            new_round = (not panel_now) or _round_new[0] or (gap > 240)
            _round_new[0] = False
            want = self._achieve_prepare(context, new_round)
            if not want:
                return None
        adb, serial = _adb_target()
        # 刚选过一次又进来 = 上一步没把面板关掉；再从头翻一遍名册纯属白等 20 秒。
        # 但**不能直接返回 None**：新一局面板重新打开时，这一屏上是没选中的状态，
        # 直接返回会让流程走到「关掉选将」→ 开始挑战一直是灰的。所以先看当前这屏。
        if (_pick_ok["want"] == want and _pick_ok["n"] >= 2
                and time.time() - _pick_ok["t"] < 120):
            best = self._best(self._scan(context), want)
            if best and best[0] >= self.MIN_RATIO:
                print(f"[PickHero] 「{want}」刚选过，当前这屏就有，点一下不翻页")
                self._click_card(context, best[2])
                return best[2]
            print(f"[PickHero] 「{want}」刚选过但当前这屏没有，还是要翻名册")
        if not adb:
            print("[PickHero] 找不到 adb，名册没法翻页，只认当前这一页")
            box = self._scan_pages(context, None, None, want)
            if box:
                self._click_card(context, box)
            return box
        # 先走搜索（一步定位）；搜不到/输入法不可用再退回翻页
        box = self._search_pick(context, want)
        if box:
            return box
        self._reset_top(adb, serial)
        skip = min(_pick_page_hint.get(want, 0), self.MAX_PAGES - 2)
        box = None
        if skip > 0:
            for _ in range(skip):
                _adb_swipe(adb, serial, *self.SCROLL_FROM, *self.SCROLL_TO, self.SCROLL_MS)
                time.sleep(1.1)
            box = self._scan_pages(context, adb, serial, want, skip=skip)
        if not box:
            if skip:
                self._reset_top(adb, serial)      # 上次的位置不灵了，从头完整扫一遍
            box = self._scan_pages(context, adb, serial, want)
        if box:
            self._click_card(context, box)
        elif achieve and want:
            # 名册 OCR 有错字（张部 / 壹绍 / 吉术 / 公孙聯 …），搜不到也翻不到，
            # 「开始挑战」就会一直灰着、连点 5 分钟然后报「流程未走通」，
            # 重开后还是同一个人 → 死循环。直接记 skipped，下一局换人。
            _achieve_mark_skip(want, "名册里搜不到")
            st = _achieve_load()
            st["current"] = ""
            st["peak_floor"] = 0
            _achieve_save(st)
            print(f"[Achieve] 「{want}」名册里搜不到（OCR 错字），跳过，下一局换人")
        return box

    # ---- 搜索选将（推荐路径：一步定位，不用翻 6 页） ----
    SEARCH_BOX = (961, 483)        # 「请输入文字」输入框
    SEARCH_BTN = (1159, 483)       # 「搜索」按钮
    ADB_IME = "com.android.adbkeyboard/.AdbIME"

    @staticmethod
    def _adb_out(adb, serial, cmd):
        try:
            r = _adb_subprocess_run([adb, "-s", serial, "shell", cmd], timeout=25)
            return (r.stdout or "").strip()
        except Exception:
            return ""

    @classmethod
    def _tap_pt(cls, context, pt):
        context.tasker.controller.post_click(*_jitter_pt(pt)).wait()

    def _search_pick(self, context, want):
        """用名册右上角的搜索框直接搜武将名，省掉翻 6 页（2026-11-01 实机标定）。

        三个坑（都实测过）：
          1. 游戏只认中文 —— 输 `zuti` 点搜索只会显示「暂无搜索结果」，因此不能靠拼音。
          2. `adb shell input text` 只能发 ASCII —— 中文走 ADBKeyboard 的
             `am broadcast -a ADB_INPUT_B64 --es msg <base64>`（输入法要临时切过去）。
          3. 结果卡点**名字**不算选中（右侧大卡不出、开始挑战还是灰的），
             必须点名字上方约 50px 的**头像**才选中。
        返回选中武将的 box（成功）或 None（搜索不可用/没搜到，交给翻页兜底）。
        """
        adb, serial = _adb_target()
        if not adb:
            return None
        old_ime = self._adb_out(adb, serial, "settings get secure default_input_method")
        if self.ADB_IME not in old_ime:
            self._adb_out(adb, serial, f"ime enable {self.ADB_IME}")
            self._adb_out(adb, serial, f"ime set {self.ADB_IME}")
            time.sleep(0.7)
            if self.ADB_IME not in self._adb_out(
                    adb, serial, "settings get secure default_input_method"):
                print("[PickHero] 没有 ADBKeyboard 输入法，搜索跳过（走翻页）")
                return None
        try:
            self._tap_pt(context, self.SEARCH_BOX)
            time.sleep(0.9)
            # 清掉上次残留（点框后光标在末尾，连按 20 次退格）
            _adb_shell(adb, serial, "input keyevent " + " ".join(["67"] * 20))
            b64 = base64.b64encode(want.encode("utf-8")).decode()
            _adb_shell(adb, serial, f"am broadcast -a ADB_INPUT_B64 --es msg {b64}")
            time.sleep(0.9)
            # 输入法的「确定」= 收键盘提交（有就点，没有也不影响）
            for t, b in _all_ocr(context):
                if (t or "").strip() in ("确定", "完成"):
                    self._tap_pt(context, (b[0] + b[2] // 2, b[1] + b[3] // 2))
                    break
            time.sleep(0.7)
            self._tap_pt(context, self.SEARCH_BTN)
            time.sleep(1.6)
            cands = self._scan(context)
            best = self._best(cands, want) if cands else None
            if not best or best[0] < self.MIN_RATIO:
                if best:
                    print(f"[PickHero] 搜索候选「{best[1]}」({best[0]:.2f}) 不够匹配「{want}」"
                          f"（阈值 {self.MIN_RATIO:.2f}）→ 不选它，清空搜索走翻页")
                # 搜索条件留着会把名册过滤成只剩这些结果，翻页兜底前必须清空
                self._tap_pt(context, self.SEARCH_BOX)
                time.sleep(0.7)
                _adb_shell(adb, serial, "input keyevent " + " ".join(["67"] * 20))
                time.sleep(0.4)
                self._tap_pt(context, self.SEARCH_BTN)
                time.sleep(1.2)
                print(f"[PickHero] 搜索「{want}」没结果（读到 {len(cands)} 条），改走翻页")
                return None
            ratio, text, box = best
            self._click_card(context, box)
            print(f"[PickHero] 搜索到「{text}」({ratio:.2f}) 并点选 box={box}")
            return box
        finally:
            if old_ime and self.ADB_IME not in old_ime:
                self._adb_out(adb, serial, f"ime set {old_ime}")

    @staticmethod
    def _click_card(context, box):
        """识别完先自己点一下卡片（点头像区，不是名字）。

        2026-11-01 实机：第二局重开时日志明明「选中「祖逖」box=(189,617,...)」，
        界面却一直停在「请选择武将」、「开始挑战」灰着点不动（连点 6 次没进去）。
        原因是点击交给 pipeline 那一下没落准：翻页后名册还有惯性，OCR 那一刻的位置
        和 0.3 秒后点击的位置差几十像素。这里识别完先等半秒、自己点一次，
        pipeline 那次点击就变成第二次兜底（同一张卡连点不会取消选中）。
        """
        time.sleep(0.5)
        cx = box[0] + box[2] // 2
        cy = max(300, box[1] + box[3] // 2 - 50)
        context.tasker.controller.post_click(*_jitter_pt((cx, cy))).wait()
        _pick_last[0] = time.time()     # 新局判定的超时兜底就从这一刻算
        print(f"[PickHero] 点卡片 @({cx},{cy})")
        time.sleep(0.6)


FLOOR_STATE_FILE = os.path.join(os.path.dirname(CONFIG_DIR), "tools", "tmp", "floor_state.json")
_floor_map_read = {"t": 0.0}


def _record_floor_state(floor):
    """把最近读到的层数写到 tools/tmp/floor_state.json（最近/本轮最高），供半小时截图汇报。"""
    if not floor:
        return
    try:
        st = {}
        try:
            with open(FLOOR_STATE_FILE, encoding="utf-8") as f:
                st = json.load(f)
                if not isinstance(st, dict):
                    st = {}
        except Exception:
            st = {}
        old = st.get("floor")
        peak = int(st.get("peak") or 0)
        if old is not None and floor != old:
            # 2026-12-25 01:17 复盘：换层后地图整体构图几乎一样，
            # _me_sync_map 的缩略指纹差 <=18 判不出「换图」→ 上一层的拉黑记录残留，
            # 新层三个节点同坐标全被当成已拉黑 → 直接强制开打黑名单武将，没机会换节点。
            # 层数变化是最可靠的换图信号，这里一并清零。
            try:
                _reset_node_records(f"层数变化 {old}→{floor}层")
            except Exception:
                pass
        if old is not None and floor < old:
            peak = floor                   # 层数回跳（新一轮）就重算本轮最高
        if floor == old and st.get("updated"):
            return
        st.update({
            "floor": floor,
            "peak": max(peak, floor),
            "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
        os.makedirs(os.path.dirname(FLOOR_STATE_FILE), exist_ok=True)
        tmp = FLOOR_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
        os.replace(tmp, FLOOR_STATE_FILE)
        print(f"[Floor] 读到当前挑战：{floor}层（本轮最高 {st.get('peak')} 层）")
    except Exception as e:
        print(f"[Floor] 写层数状态失败：{e}")


@AgentServer.custom_recognition("report_floor")
class ReportFloor(CustomRecognition):
    """只做副作用：记录当前层数，永远返回「未命中」不打断流程。

    挂在「战斗内接续」的 next 首位，战斗/地图每绕一圈都会经过这里；
    内部按节流，不会真的每步都截屏。
    - 层数写 tools/tmp/floor_state.json（最近/本轮最高/时间），供半小时截图汇报；
    - 成就模式下再把层数写进进度文件（_achieve_report）。
    """

    THROTTLE = 2.0

    def analyze(self, context, argv):
        now = time.time()
        if now - _floor_report["t"] < self.THROTTLE and _floor_report["floor"] is not None:
            return None
        st = _achieve_load()
        # 复用 MAA 交给本次识别的同一帧，省掉一次只为读层数的额外截屏。
        floor = _read_floor(context, image=getattr(argv, "image", None))
        if floor is None:
            if now - _floor_report["t"] > 10:
                _floor_report["t"] = now
            if FLOOR_NOISE_LOG and st.get("current") and now - _floor_report.get("warn_t", 0) > 60:
                _floor_report["warn_t"] = now
                print("[Achieve] 层数没读到（当前界面没有「当前挑战：N层」）")
            return None
        _floor_report["t"] = now
        _floor_report["floor"] = floor
        _record_floor_state(floor)
        if st.get("current"):
            _achieve_report(floor)
        return None


def _invitation_controls(image):
    """1280×720 画布，标题、邀请文案、忽略按钮必须同时匹配。

    2026-12-25 用户口径：碰到邀请界面**直接点忽略**，不再去勾「本次登录不再
    接受游戏邀请」。勾选框只用于日志说明。返回 (忽略按钮中心点, 是否已勾选)。
    """
    img = _canvas(image)
    title = _match(img, "invite_title.png", (500, 160, 280, 146), .78)
    if not title:
        return None
    x, y, _, _ = title[0]
    label = _match(img, "invite_label.png", (x+63, y+168, 229, 58), .72)
    button = _match(img, "invite_ignore.png", (x+85, y+214, 148, 68), .78)
    if not label or not button:
        return None
    lx, ly, _, _ = label[0]
    bx, by, bw, bh = button[0]
    checked = _match(img, "invite_checked.png", (lx-38, ly-11, 46, 43), .78)
    return (bx + bw//2, by + bh//2), bool(checked)


def _jinlan_close(image):
    """金兰奖励会遮住地图，单凭「点击空白」也可能是战斗结算。"""
    img = _canvas(image)
    if not _match(img, "jinlan_item.png", (568, 292, 144, 148), .80):
        return None
    if not _match(img, "jinlan_title.png", (500, 155, 280, 112), .72):
        return None
    close = _match(img, "jinlan_close.png", (510, 490, 260, 78), .74)
    if close:
        x, y, w, h = close[0]
        return x + w//2, y + h//2


@AgentServer.custom_recognition("endless_popup")
class EndlessPopup(CustomRecognition):
    """只识别、不点击。

    2026-12-24 事故：以前在 analyze 回调里直接 post_click / post_screencap，
    触发 Maa 底层 access violation reading 0xFFFFFFFFFFFFFFFF，识别器回调抛异常后
    返回结构未正确写入，导致 guard 节点被误判命中并反复 JumpBack，任务卡死后中止。
    点击全部挪到 handle_endless_popup 动作里执行。
    """

    def analyze(self, context, argv):
        if _stopping():
            return None
        img = _canvas(argv.image)
        if img is None:
            return None
        if _jinlan_close(img):
            return (0, 0, 1, 1)
        if _invitation_controls(img):
            return (0, 0, 1, 1)
        return None


def _safe_canvas_click(context, x, y, log_tag="[Invite]"):
    """点击 1280×720 画布坐标：先走 Maa controller，失败（经典
    'access violation' OSError）就退回 ADB input tap，保证这一下一定点得下去。"""
    if _stopping():
        return False
    try:
        context.tasker.controller.post_click(*_jitter_pt((x, y))).wait()
        return True
    except Exception as e:  # noqa: BLE001
        print(f"{log_tag} controller 点击失败：{e} → 改用 adb tap 兜底")
    try:
        adb, serial = _adb_cached()
        if adb:
            w, h = _adb_dev_size(adb, serial)
            dx, dy = int(x * w / 1280), int(y * h / 720)
            return _adb_shell(adb, serial, f"input tap {dx} {dy}")
    except Exception as e:  # noqa: BLE001
        print(f"{log_tag} adb 点击兜底也失败：{e}")
    return False


@AgentServer.custom_action("handle_endless_popup")
class HandleEndlessPopup(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            if _stopping():
                return True
            if _jinlan_close(_me_snap(context)):
                point = _jinlan_close(_grab(context))
                if point and not _stopping():
                    _safe_canvas_click(context, *point, "[Jinlan]")
                    print("[Jinlan] 恭喜获得金兰，已点击空白处关闭")
                return True
            controls = _invitation_controls(_me_snap(context))
            if not controls:
                return True
            # 2026-12-25 用户口径：直接点「忽略」，不碰「本次登录不再接受游戏邀请」。
            ignore, checked = controls
            _safe_canvas_click(context, *ignore, "[Invite]")
            print(f"[Invite] 检测到游戏邀请（{'已勾选不再接受' if checked else '未勾选不再接受'}）"
                  f"→ 已直接点击「忽略」，继续原流程")
            for _ in range(5):
                time.sleep(0.4)
                if _stopping():
                    return True
                again = _invitation_controls(_grab(context))
                if not again:
                    break
                _safe_canvas_click(context, *again[0], "[Invite]")
                print("[Invite] 邀请弹窗还在 → 再点一次「忽略」")
            return True
        except Exception as e:  # noqa: BLE001
            # 守卫动作绝不能把异常抛回 Maa，否则任务会卡死等重启
            print(f"[Invite] 处理邀请/金兰时异常（已忽略，继续原流程）：{e}")
            return True


# ==================== 战斗卡死看门狗 ====================
# 2026-11-24 事故：11:00 之后日志只剩「战斗中，接替操作」+ 两条 OCR 噪音，
# 连续 8 小时一局都没推进，用户早上看到的就是「卡了」。当时一张图没留，事后没法定位。
# 这里做三件事：
#   ① 整屏帧比对（960x540 → 48x27），连续 3 分钟画面一动不动 = 界面冻死；
#   ② 存图到 tools/tmp/stall_*.jpg（最多 6 张，够看现场）；
#   ③ 轻推一下——点屏幕中心空白。结算/胜负/领奖这类盖住战斗的面板，
#      流水线里也是靠「点空白」过去的，所以这一下是安全且有效的；
#      推满 4 轮（约 12 分钟）还冻就只打 ⚠ 日志，不再乱点。
_stall = {"px": None, "t": 0.0, "round": 0, "shots": 0, "marked": False,
          "otxt": "", "otxt_t": 0.0, "otxt_since": 0.0}


@AgentServer.custom_recognition("battle_stall")
class BattleStall(CustomRecognition):
    FREEZE_SEC = 180.0      # 画面一动不动 3 分钟
    TEXT_SEC = 240.0        # 画面在动、但「第N轮」4 分钟没变（战斗不推进）
    MAX_ROUND = 4
    MAX_SHOT = 6
    OCR_GAP = 20.0          # 轮数 OCR 至少隔 20 秒一次，别每圈都识别
    SHOT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "tools", "tmp")

    def _save(self, img, tag):
        try:
            os.makedirs(self.SHOT_DIR, exist_ok=True)
            p = os.path.join(self.SHOT_DIR,
                             f"stall_{time.strftime('%m%d_%H%M%S')}_{tag}.jpg")
            cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 85])[1].tofile(p)
            _stall["shots"] += 1
            return p
        except Exception:
            return ""

    @staticmethod
    def _round_text(context, img):
        """读左上角「第N轮」那行字（raw 图，画布 roi ×0.75）。读不到返回空串。"""
        # 「第N轮」在 canvas(1280x720) 的 x 65~115、y 50~75；旧 roi(41,34,84,30)
        # 只盖到 y34~64 切掉下半截，OCR 读不到 → 2026-12-24 16:45 卡战斗时轮数兜底空转
        x, y, w, h = 55, 42, 90, 44
        crop = img[y:y + h, x:x + w]
        if crop.size == 0:
            return ""
        up = cv2.resize(crop, (crop.shape[1] * 5, h * 5), interpolation=cv2.INTER_CUBIC)
        try:
            detail = context.run_recognition_direct(
                JRecognitionType.OCR,
                JOCR(roi=[0, 0, up.shape[1], up.shape[0]], expected=[]),
                up,
            )
        except Exception:
            return ""
        if not (detail and detail.hit):
            return ""
        return "".join((getattr(r, "text", "") or "").replace(" ", "")
                       for r in (detail.all_results or []))

    def analyze(self, context, argv):
        try:
            img = _grab(context)
            if img is None:
                return None
            now = time.time()
            small = cv2.resize(img, (48, 27), interpolation=cv2.INTER_AREA).astype(np.int16)
            prev = _stall["px"]
            if prev is None or prev.shape != small.shape:
                _stall["px"], _stall["t"] = small, now
                return None
            diff = float(np.abs(small - prev).mean())
            _stall["px"] = small
            if diff > 2.0:                  # 画面在动 → 冻结计时重来
                _stall["t"] = now
                _stall["marked"] = False    # 有进展后允许再次标记
            # 先按最新画面重算 frozen，否则换屏那一帧会拿旧计时直接判「冻结」误写 client_frozen
            frozen = now - _stall["t"] >= self.FREEZE_SEC
            # 画面在动也可能是「战斗不推进」（托管开着原地转），用轮数文字兜一层
            if now - _stall["otxt_t"] >= self.OCR_GAP:
                _stall["otxt_t"] = now
                txt = self._round_text(context, img)
                if txt != _stall["otxt"]:
                    _stall["otxt"], _stall["otxt_since"] = txt, now
                    if txt:
                        _stall["round"] = 0     # 轮数推进/首次识别才算真进展，才清计数
            text_stuck = bool(_stall["otxt"]) and (now - _stall["otxt_since"] >= self.TEXT_SEC)
            if not (frozen or text_stuck):
                return None
            # 2026-12-17 05:00 实机（我方保留）：战斗里弹「提示 / 客户端需要重启更新资源 / 确定」，
            # 旧逻辑只会点空白，整整卡了近 2 小时。认到更新类弹窗 → 点确定（游戏自己重启下载）。
            if frozen:
                try:
                    if _dismiss_popup(context):
                        _stall["t"], _stall["otxt_since"] = now, now
                        _stall["round"] = 0
                        return None
                except Exception:
                    pass
                # 连推 4 轮（≥12 分钟）画面还冻着 = 客户端真卡死 → 留标记给外部看门狗重启客户端
                if _stall["round"] >= self.MAX_ROUND and not _stall.get("marked"):
                    _stall["marked"] = True
                    try:
                        mark = os.path.join(self.SHOT_DIR, "client_frozen.txt")
                        with open(mark, "w", encoding="utf-8") as fp:
                            fp.write("%s 战斗画面冻结 %ds，已推 %d 轮无效\n"
                                     % (time.strftime("%Y-%m-%d %H:%M:%S"),
                                        int(now - _stall["t"]), self.MAX_ROUND))
                        print("[Stall] ⚠⚠ 已写 tools/tmp/client_frozen.txt（外部看门狗会重启客户端）")
                    except Exception as exc:
                        print(f"[Stall] 写标记失败：{exc}")
            why = "画面不动" if frozen else f"轮数一直是「{_stall['otxt']}」"
            _stall["t"], _stall["otxt_since"] = now, now
            if _stall["round"] >= self.MAX_ROUND:
                if _stall["shots"] < self.MAX_SHOT:
                    p = self._save(img, "giveup")
                    print(f"[Stall] ⚠ {why}，已推 {self.MAX_ROUND} 轮仍没进展，不再乱点（图 {p}）")
                return None
            _stall["round"] += 1
            p = self._save(img, f"r{_stall['round']}") if _stall["shots"] < self.MAX_SHOT else ""
            print(f"[Stall] ⚠ {why}（第 {_stall['round']} 次），点一下空白看能不能推过去（图 {p}）")
            context.tasker.controller.post_click(*_jitter_pt((640, 360))).wait()
            time.sleep(_jitter(0.9))
        except Exception as exc:
            print(f"[Stall] 看门狗自身异常（忽略）：{exc}")
        return None
