"""agent 模块 13_fubai_cache_ocr（由 main.py 顺序加载；同命名空间，直接使用 main 的全局量）。
源码来源：原 agent/main.py 行 19133-19730。新增功能请新建文件，勿改已有文件名/序号。
"""



# ==================== 地图主页血量 / 背包自动缓存（弹窗遮挡主页时供福袋事件查询） ====================
# 2026-12-24 用户口径：「打开弹窗时是无法在主页识别的，自动记录血量和背包数据」。
# 左卡绿色竖排三行「当前体力 / 上限」的第一行数字用 ROI [264, 430, 28, 26]（实机离线 MAA OCR 验证只出当前体力），
# 左下第一行「背包 N/M」用 [180, 544, 88, 30]（排除下一行仓库 N/99）。
# 采样挂在 MapNodeGuard.analyze（地图主循环每轮必扫，且点福袋图标前刚扫过），2 秒节流、直接用当前帧零额外截屏。
MAP_HP_ROI = (263, 428, 30, 19)   # 只框第一行体力数字(y432~446)，下沿447避开下方'/'符号(y448起)，与数字颜色无关


MAP_BAG_ROI = (180, 544, 88, 30)


VITALS_CACHE_MAX_AGE = 1800.0     # 缓存最长有效 30 分钟（正常回地图后 2 秒内就会刷新）


FUBAI_HP_CHOOSE_XINGBING = 15     # 世子之争：主页缓存血量 > 15 时选「兴兵夺权」


_map_vitals = {
    "hp": None, "bag_used": None, "bag_cap": None,
    "ts": 0.0, "last_try": 0.0,
}


def _ocr_crop_on_frame(context, img, roi, zoom_h=120):
    """在已有 1280×720 帧上裁小框放大做 OCR（不重新截屏），返回 [(文本, box_逻辑坐标)]。"""
    x, y, w, h = [int(v) for v in roi]
    crop = img[max(0, y):y + h, max(0, x):x + w]
    if crop.size == 0:
        return []
    scale = float(zoom_h) / crop.shape[0]
    up = cv2.resize(crop, (max(1, int(crop.shape[1] * scale)), int(zoom_h)),
                    interpolation=cv2.INTER_CUBIC)
    detail = context.run_recognition_direct(
        JRecognitionType.OCR,
        JOCR(roi=[0, 0, up.shape[1], up.shape[0]], expected=[]),
        up,
    )
    out = []
    if detail and detail.hit:
        for r in detail.all_results or []:
            t = (getattr(r, "text", "") or "").strip().replace(" ", "")
            if t:
                bx, by, bw, bh = r.box
                out.append((t, (int(bx / scale) + x, int(by / scale) + y,
                                int(bw / scale), int(bh / scale))))
    return out


def _sample_map_vitals(context, img):
    """只在主页「当前体力」和「背包 N/M」同时清晰读到时才更新缓存（防弹窗半遮挡污染数据）。"""
    now = time.time()
    if now - _map_vitals["last_try"] < 2.0:
        return
    _map_vitals["last_try"] = now
    try:
        if img is None or img.shape[0] != 720 or img.shape[1] != 1280:
            return
        hp = None
        hp_nums = []
        for t, b in _ocr_crop_on_frame(context, img, MAP_HP_ROI, zoom_h=120):
            if str(t).isdigit():
                v = int(t)
                cy = b[1] + b[3] / 2.0
                # 不依赖绿字颜色（血量变色后白/红/黄字同样识别），只卡像素框位置：必须在第一行数字带内
                if 0 <= v <= 99 and 428 <= cy <= 444:
                    hp_nums.append((b[1], v))
        if hp_nums:
            hp_nums.sort()
            hp = hp_nums[0][1]

        bag_used = bag_cap = None
        bag_hits = []
        for t, b in _ocr_crop_on_frame(context, img, MAP_BAG_ROI, zoom_h=120):
            s = str(t).replace(" ", "")
            if "仓" in s or "库" in s:
                continue
            m = re.search(r"(\d{1,3})\s*[/|｜]\s*(\d{1,3})", s)
            if m:
                u, c = int(m.group(1)), int(m.group(2))
                if 0 <= u <= c and 1 <= c <= 200:
                    bag_hits.append((b[1], u, c))
        if bag_hits:
            bag_hits.sort()
            _, bag_used, bag_cap = bag_hits[0]

        if hp is not None and bag_used is not None:
            changed = (hp != _map_vitals["hp"] or bag_used != _map_vitals["bag_used"]
                       or bag_cap != _map_vitals["bag_cap"])
            _map_vitals.update({
                "hp": hp, "bag_used": bag_used, "bag_cap": bag_cap, "ts": now,
            })
            # 注：背包内移出信物时左下角「背包 N/M」会模糊不可读，不用 N/M 变化检测背包减少；
            # 改由 StashXinwu 的「吕布保 3 格」实际挪出信物后触发（见 StashXinwu.run 末尾）。
            if changed:
                print(f"[MapVitals] 主页缓存更新：当前体力={hp}，背包={bag_used}/{bag_cap}")
    except Exception as exc:
        print(f"[MapVitals] 采样异常（忽略，不影响地图流程）：{exc}")


def _cached_hp():
    """返回 (当前体力, 缓存多少秒前记录的)；没有新鲜缓存返回 (None, 0.0)。"""
    if _map_vitals["hp"] is None or not _map_vitals["ts"]:
        return None, 0.0
    age = time.time() - _map_vitals["ts"]
    if age > VITALS_CACHE_MAX_AGE:
        return None, age
    return _map_vitals["hp"], age


def _cached_bag():
    """返回 (已用格数, 总容量, 缓存多少秒前记录的)；没有新鲜缓存返回 (None, None, 0.0)。"""
    if _map_vitals["bag_used"] is None or _map_vitals["bag_cap"] is None or not _map_vitals["ts"]:
        return None, None, 0.0
    age = time.time() - _map_vitals["ts"]
    if age > VITALS_CACHE_MAX_AGE:
        return None, None, age
    return _map_vitals["bag_used"], _map_vitals["bag_cap"], age


def _boost_fubai_option(opts, key):
    """把指定选项提到当前层第一位（分数给 0 = 最小最优先；只调当前可见 opts，不改全局静态配置）。"""
    boosted = [(0 if o[1] == key else o[0], o[1], o[2], o[3]) for o in opts]
    return sorted(boosted, key=lambda x: (x[0], len(x[3])))


# ========== 福袋事件全屏 OCR 采集（只读，不改识别/点击逻辑） ==========
# 2026-12-25：重金买计事故暴露出 pick 词表用的是用户给的简称（换人/砍价/散财），
# 与实机选项标题（如【忍痛散财】）对不上；只修一个事件不够，需要把所有 28 个事件
# 的真实选项页 OCR 全量留档，再逐事件核对补正 pick 键与优先级。
# 每次 _fubai_options 拿到的全屏 OCR 都会按「当前画面命中标题」归档并去重落盘。
FUBAI_OCR_CAPTURE_FILE = os.path.normpath(os.path.join(CONFIG_DIR, "..", "resource", "fubai_option_ocr.jsonl"))


_fubai_capture_seen = set()


_fubai_capture_lock = threading.Lock()


def _fubai_capture_progress():
    """返回 (已采到选项页的事件数, 总事件数, 是否 28 个全采齐)。

    选项页必须无「确认」按钮且有效行里出现【】选项标题；结果页/无【】弹窗不算完成。
    """
    try:
        done = set()
        if os.path.exists(FUBAI_OCR_CAPTURE_FILE):
            for line in open(FUBAI_OCR_CAPTURE_FILE, encoding="utf-8"):
                if not line.strip():
                    continue
                rec = json.loads(line)
                if not rec.get("has_confirm") and _fubai_has_bracket_line(rec.get("lines", [])):
                    done.add(rec.get("event"))
        total = len(FUBAI_EVENTS)
        return len(done & set(FUBAI_EVENTS)), total, set(FUBAI_EVENTS) <= done
    except Exception:
        return 0, len(FUBAI_EVENTS), False


def _fubai_has_bracket_line(lines):
    """有效行（或传入字典列表的 ok 行）里是否出现【】/[] 标签。"""
    for l in lines:
        if isinstance(l, dict) and not l.get("ok", True):
            continue
        s = l["t"] if isinstance(l, dict) else str(l[0])
        if ("【" in s and "】" in s) or ("[" in s and "]" in s):
            return True
    return False


def _fubai_capture_page(page, probe_event):
    """把福袋事件选项页/结果页的全屏 OCR 原文（文本+box+过滤标记）去重落盘。

    无「确认」按钮的画面必须出现【】选项标签才按选项页采集（挡掉换手牌弹窗、
    技能面板等无【】的误命中）；事件标题也只在 ok 有效行内匹配。
    只读旁路：不返回任何值、不影响识别结果和点击动作；采集失败也不抛异常。
    """
    try:
        if not page:
            return
        flat = [(str(t).replace(" ", "").replace("\u3000", ""), box) for t, box in page]
        lines = []
        sig_parts = []
        for s, box in flat:
            x, y, w, h = (int(v) for v in box)
            cx, cy = x + w // 2, y + h // 2
            ok = (len(s) <= 40 and 90 <= cy <= 650
                  and not (cx > 985 and cy < 570) and not (cx < 125 and cy < 520))
            lines.append({"t": s, "box": [x, y, w, h], "c": [cx, cy], "ok": ok, "len": len(s)})
            if ok:
                sig_parts.append(f"{s}@{x},{y}")
        has_confirm = any(l["t"] == "确认" for l in lines)
        if not has_confirm and not _fubai_has_bracket_line(lines):
            return
        ok_flat = [(l["t"], l["box"]) for l in lines if l["ok"]]
        # 从有效行文字判定画面实际属于哪个事件（28 个事件标题互查，不依赖当前 pipeline 探针）
        hits = []
        for ev, conf in FUBAI_EVENTS.items():
            for title in conf["titles"]:
                if any(title in s for s, _ in ok_flat):
                    hits.append((len(title), ev, title))
                    break
        if not hits:
            return
        hits.sort(reverse=True)
        actual = hits[0][1]
        sig = actual + "|" + "|".join(sig_parts)
        with _fubai_capture_lock:
            if sig in _fubai_capture_seen:
                return
            _fubai_capture_seen.add(sig)
            os.makedirs(os.path.dirname(FUBAI_OCR_CAPTURE_FILE), exist_ok=True)
            rec = {
                "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                "event": actual,
                "titles": sorted({h[2] for h in hits}),
                "probe_event": probe_event,
                "has_confirm": has_confirm,
                "lines": lines,
            }
            with open(FUBAI_OCR_CAPTURE_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            print(f"[FubaiCapture] 采集 {actual} 全屏OCR {len(lines)} 行"
                  f"（{'结果页' if rec['has_confirm'] else '选项页'}，探针={probe_event}）")
    except Exception as exc:
        print(f"[FubaiCapture] 采集异常（不影响识别）: {type(exc).__name__}: {exc}")


def _fubai_norm_text(s):
    """福袋 OCR 文本归一化：去空白 + 形近缺笔字归位（□/囗 → 口，如「【一□答应】」=「一口答应」）。"""
    return str(s).replace(" ", "").replace("\u3000", "").replace("□", "口").replace("囗", "口")


_FUBAI_EFFECT_WORDS = ("速度", "删除", "添加", "失去", "获得", "太平百钱", "牌堆",
                       "体力", "伤害", "战法", "回合", "信物", "武将牌", "每场",
                       "之后", "随机", "持续", "与更强")


def _fubai_title_line(s):
    """是不是带【】的选项标题行（如【还是走吧】）；含标点或效果说明词的副作用行不算。"""
    if not (("【" in s and "】" in s) or ("[" in s and "]" in s)):
        return False
    if len(s) > 16 or any(w in s for w in _FUBAI_EFFECT_WORDS):
        return False
    return not any(ch in s for ch in ("，", ",", "。", "：", ":"))


_page_ocr_cache = {"ts": 0.0, "data": None}


def _page_ocr(context, img=None, ttl=0.65):
    """给同一轮 pipeline 的多个福袋识别节点共享的「短时效整屏 OCR」。

    28 个福袋事件节点在同一轮 next 扫描里画面相同，以前每个节点各自截屏 + 全屏 OCR 2~3 次，
    一轮下来 50~80 次 OCR 要 14~17 秒；现在 0.65 秒窗口内只截屏+OCR 一次，其余节点纯字符串匹配。
    优先复用框架识别时传进来的 argv.image 当前帧（零额外 ADB 截图）。
    仅用于 FubaiEvent.analyze 识别；点击后的复核仍由 handle_fubai_event 走 _all_ocr 现截现认。
    """
    now = time.time()
    if _page_ocr_cache["data"] is not None and now - _page_ocr_cache["ts"] < ttl:
        return _page_ocr_cache["data"]
    try:
        if img is None:
            context.tasker.controller.post_screencap().wait()
            raw = context.tasker.controller.cached_image
        else:
            raw = img
        canvas = _canvas(raw)
        detail = context.run_recognition_direct(
            JRecognitionType.OCR, JOCR(roi=[0, 0, 1280, 720], expected=[]), canvas
        )
    except Exception as e:
        print(f"[FubaiOCR] 整屏 OCR 异常: {e}")
        return []
    out = []
    if detail and detail.hit:
        for r in detail.all_results or []:
            text = (getattr(r, "text", "") or "").strip().replace(" ", "")
            if text:
                out.append((text, tuple(r.box)))
    _page_ocr_cache["ts"] = time.time()
    _page_ocr_cache["data"] = out
    return out


def _fubai_options(context, event, page=None):
    """当前屏幕上属于该事件的可见选项 [(分数, 名称, box, 原文)]，按分数升序（分越低越优先）。"""
    conf = FUBAI_EVENTS.get(event)
    if not conf:
        return []
    found = {}
    title_found = {}
    plain_found = {}
    # 分数低的词排前面（分越低越优先）：一条 OCR 长句若同时含多个选项词，优先认低分那个
    picks = sorted(conf["pick"].items(), key=lambda kv: kv[1])
    if page is None:
        page = _all_ocr(context)
    # 全量留档所有福袋事件的选项页/结果页 OCR，供后续补正 pick 词表（保留 OCR 原文）
    _fubai_capture_page(page, event)
    # 结果页保护：点完选项进入结果页并弹出「确认」时，说明行（如「忍痛散财，失去40太平百钱…」）
    # 常含选项子串，不能再当可点选项反复点，返回空让 recognition 不命中，交给 next 里的「事件确认」收尾
    if any(_fubai_norm_text(t) == "确认" for t, _ in page):
        return []
    for t, box in page:
        s = _fubai_norm_text(t)
        if event == "治国之道":
            # 只认卡顶的【法】【仁】【武】标签（或独立短行「武：…」），防止单字「法」匹配到「战法伤害」
            matched_key = None
            for bare, tag in (("武", "【武】"), ("仁", "【仁】"), ("法", "【法】")):
                if tag in s and s.find(tag) <= 4:
                    matched_key = bare
                    break
                if re.match(r"^[【\[]?" + bare + r"[】\]]?[，,、：:]", s):
                    matched_key = bare
                    break
            if not matched_key:
                continue
            score = conf["pick"][matched_key]
            prev = found.get(matched_key)
            if prev is None or len(s) < len(prev[3]):
                found[matched_key] = (score, matched_key, box, s)
            continue
        if not s or len(s) > 40:
            continue
        cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2
        # 排除顶部状态栏、右侧武将卡/装备栏、左侧导航、底部系统栏
        if cy < 90 or cy > 650 or (cx > 985 and cy < 570) or (cx < 125 and cy < 520):
            continue
        bucket = title_found if _fubai_title_line(s) else plain_found
        for key, score in picks:
            if key in s:
                prev = bucket.get(key)
                # 一个词认到多条时，取最短的那条（通常就是选项标题本身）
                if prev is None or len(s) < len(prev[3]):
                    bucket[key] = (score, key, box, s)
                break
    if event != "治国之道":
        # 带【】的标题行优先：中间层没有「确认」按钮，上一层结果说明行仍留屏且含旧选项词
        # （如「还是走吧，速度+1，删除牌堆中1张青龙偃月刀…」），若混进候选会先误点说明行白点一次。
        # 本层读到标题行就只用标题行；一个都没读到时才回退普通行，防止 OCR 漏读【】。
        ignored = [k for k in plain_found if k not in title_found]
        if title_found and ignored:
            print(f"[Fubai] 优先带【】标题行，忽略说明行误命中：{'、'.join(ignored)}")
        found = title_found or plain_found
    return sorted(found.values(), key=lambda x: (x[0], len(x[3])))


def _fubai_title(context, event, page=None):
    conf = FUBAI_EVENTS.get(event)
    if not conf:
        return False
    if page is None:
        page = _all_ocr(context)
    text = " ".join(_fubai_norm_text(t) for t, _ in page)
    return any(k in text for k in conf["titles"])


def _fubai_sig(opts):
    return "|".join(sorted(o[1] for o in opts))


def _fubai_frame_diff(a, b):
    if a is None or b is None or a.shape != b.shape:
        return 999.0
    try:
        ga = cv2.resize(cv2.cvtColor(a, cv2.COLOR_BGR2GRAY), (32, 18)).astype("int16")
        gb = cv2.resize(cv2.cvtColor(b, cv2.COLOR_BGR2GRAY), (32, 18)).astype("int16")
        return float(np.abs(ga - gb).mean())
    except Exception:
        return 999.0


@AgentServer.custom_recognition("fubai_event")
class FubaiEvent(CustomRecognition):
    """福袋点开后的三类事件：认到事件标题或本事件至少两个选项词才命中"""

    def analyze(self, context, argv):
        event = _param_dict(argv).get("event", "")
        if event not in FUBAI_EVENTS:
            return None
        try:
            page = _page_ocr(context, img=getattr(argv, "image", None))
            text = " ".join(t for t, _ in page)
            # 治国之道的【武】效果说明自带「手牌上限-1」，不能拿「手牌」当战斗页特征把它排掉
            not_three = tuple(k for k in EVENT_NOT_THREE
                              if not (event == "治国之道" and k == "手牌"))
            if any(k in text for k in not_three):
                return None
            if sum(1 for k in CITY_KEYS if k in text) >= 2:
                return None
            opts = _fubai_options(context, event, page=page)
            if not opts:
                return None
            if event == "仙人来访":
                # 「径直离去」原在汉家集市也有，不能仅凭它抢先命中；
                # 要么看到「不予搭理」，要么看到本事件标题且当层确有可点项
                hit = any(o[1] == "不予搭理" for o in opts) or _fubai_title(context, event, page=page)
            else:
                # 汉家集市只剩 3 个专属选项词，认到 1 个即可命中（标题漏读也不卡）；
                # 其余事件需标题或 ≥2 个选项词，避免「无视」这类共用词误抢流程
                need = 1 if event == "汉家集市" else 2
                if all(o[1] in FUBAI_SHARED_OPTIONS for o in opts):
                    return None
                hit = _fubai_title(context, event, page=page) or len(opts) >= need
            if not hit:
                return None
            # 命中 FUBAI_STOP_EVENTS 中的事件时先请求停止、不返回识别框，避免停止生效前误点任何选项
            if _fubai_stop_once(event):
                return None
            return (0, 90, 1280, 580)
        except Exception as exc:
            _fubai_bug_stop(event, f"识别异常 {type(exc).__name__}: {exc}")
            return None


@AgentServer.custom_action("handle_fubai_event")
class HandleFubaiEvent(CustomAction):
    """多级选项树：每帧只点当前层分数最低（最优先）的一项，点完复核画面是否变化"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        event = _param_dict(argv).get("event", "")
        try:
            return self._run_event(context, event)
        except Exception as exc:
            _fubai_bug_stop(event, f"动作异常 {type(exc).__name__}: {exc}")
            return True

    def _run_event(self, context: Context, event: str) -> bool:
        opts = _fubai_options(context, event)
        if not opts:
            print(f"[Fubai] {event} 识别命中却没读到选项")
            _fubai_bug_stop(event, "本层没读到选项（OCR/排版疑似变化）")
            return True
        if event == "蜀汉二杰":
            # 固定速度路线：还是走吧(10) → 连夜抓紧赶路(40) → 给钱(100)，不读钱数、不切硬刚
            print(f"[Fubai] 蜀汉二杰 固定速度路线 → 本层优先「{opts[0][1]}」")

        # ---------- 2026-12-24 用户定制福袋特殊规则 ----------
        # （醉酒奉孝已按 一口回绝10 > 表示质疑20 > 请他喝酒30 静态分数排好（越低越优先），直接走默认逻辑即可）
        if event == "世子之争":
            # 血量 > 15 时选「兴兵夺权」；弹窗里主页血条被盖，用主页循环自动缓存的当前体力
            hp, age = _cached_hp()
            if hp is not None and hp > FUBAI_HP_CHOOSE_XINGBING:
                opts = _boost_fubai_option(opts, "兴兵夺权")
                print(f"[Fubai] 世子之争 主页缓存血量={hp}（>{FUBAI_HP_CHOOSE_XINGBING}，{age:.0f}秒前记录）"
                      f" → 优先选「兴兵夺权」")
            elif hp is not None:
                print(f"[Fubai] 世子之争 主页缓存血量={hp}（≤{FUBAI_HP_CHOOSE_XINGBING}，{age:.0f}秒前记录）"
                      f" → 按默认顺序 静待时机>远逃海外>兴兵夺权")
            else:
                print("[Fubai] 世子之争 暂无有效主页血量缓存 → 保守按默认顺序（不赌兴兵夺权）")
        elif event == "战前痛饮":
            # 背包满（已用 == 容量，如 8/8）选「连夜离开」拿新行囊扩格（变成 8/9）
            used, cap, age = _cached_bag()
            if used is not None and cap is not None and used >= cap:
                opts = _boost_fubai_option(opts, "连夜离开")
                print(f"[Fubai] 战前痛饮 主页缓存背包已满 {used}/{cap}（{age:.0f}秒前记录）"
                      f" → 优先选「连夜离开」拿新行囊扩格")
            elif used is not None and cap is not None:
                print(f"[Fubai] 战前痛饮 主页缓存背包未满 {used}/{cap}（{age:.0f}秒前记录）"
                      f" → 按默认顺序 痛饮>规劝>连夜离开")
            else:
                print("[Fubai] 战前痛饮 暂无有效主页背包缓存 → 保守按默认顺序")

        # ---------- 2026-12-24 严格禁选规则（候选先过滤干净，连「点不动换下一项」也不会碰禁用项） ----------
        # 老将之忧：上书绝对不选（只在 吃喝 / 披甲 里选）
        # 火噬连营：点火已删除不选（只在 换计策 / 逆风突袭 里选）
        # 三顾茅庐：只能选「叫醒」，允许多次重复点，另寻他人/等待 绝不点
        strict_ev = event in FUBAI_STRICT_ONLY
        if strict_ev:
            raw_opts = opts
            opts = _fubai_strict_filter(event, opts)
            if not opts:
                # 允许项暂时一个都没 OCR 到（或首选还没刷出来）：原地重读，绝不拿禁用项凑数、也不立即停任务
                now_w = time.time()
                if now_w - _fubai_strict_wait.get("log_ts", 0.0) > 8.0:
                    _fubai_strict_wait["log_ts"] = now_w
                    print(f"[Fubai] {event} 当前可见「{', '.join(o[1] for o in raw_opts)}」"
                          f"里没有允许点的选项，严格不乱点，原地等下一轮重读")
                return True
            _fubai_strict_wait["log_ts"] = 0.0
            dropped = [o[1] for o in raw_opts if o not in opts]
            if dropped:
                print(f"[Fubai] {event} 严格规则已剔除禁选项 {dropped}，本次只在 {[o[1] for o in opts]} 中选择")

        _map_poke("fubai")
        print(f"[Fubai] {event} 可见选项：" + " / ".join(f"{o[1]}({o[0]})" for o in opts))
        sig = _fubai_sig(opts)
        if _fubai_stuck[1] == sig:
            _fubai_stuck[0] += 1
        else:
            _fubai_stuck[0], _fubai_stuck[1] = 1, sig
        # 三顾茅庐允许多次点「叫醒」，不受默认连点 4 次未推进就停任务的限制（放宽到 80 轮兜底防死循环）
        stuck_max = 80 if event == "三顾茅庐" else _FUBAI_STUCK_MAX
        if _fubai_stuck[0] > stuck_max:
            print(f"[Fubai] 同一层「{sig}」连点 {_fubai_stuck[0]} 次没推进")
            _fubai_bug_stop(event, f"同层连点 {_fubai_stuck[0]} 次无进展")
            return True

        before = _me_snap(context)
        candidates = opts if strict_ev else opts[:3]
        for score, name, box, raw in candidates:
            cx = max(20, min(1260, box[0] + box[2] // 2))
            cy = max(20, min(690, box[1] + box[3] // 2 + 10))
            print(f"[Fubai] {event} → 选「{name}」({cx},{cy}) 得分 {score} | {raw}")
            _me_click(context, cx, cy)
            time.sleep(_jitter(0.9))
            after_opts = _fubai_options(context, event)
            if strict_ev:
                after_opts = _fubai_strict_filter(event, after_opts)
            after = _me_snap(context)
            if _fubai_sig(after_opts) != sig or _fubai_frame_diff(before, after) > 6.0:
                print(f"[Fubai] 画面已推进，{event} 本层处理完成")
                return True
            print(f"[Fubai] 画面没变化，" + ("保留允许项等下轮继续点" if strict_ev else "改试下一项"))
        if strict_ev:
            # 严格禁选事件：允许项都没点动时绝不拿禁选项兜底，交回 pipeline 下一轮继续重读/重点「叫醒」
            print(f"[Fubai] {event} 本轮允许选项点完画面未变，保留面板等下一轮继续点允许项（不碰禁选项）")
            return True
        print(f"[Fubai] {event} 本层三项都没点动")
        _fubai_bug_stop(event, "本层三项都没点动（疑似选项坐标/OCR 失效）")
        return True


# 游戏「检测到有新资源可下载是否更新？」弹窗（2026-12-14 19:49 实机）：
# 弹在「领取奖励」上面，`领取奖励` 节点是 OCR 命中就 Click + next 指回自己，
# 结果每 21 秒点一次被弹窗挡住的按钮，转了 4 分钟没人管；更新本身又必须点「确定」。
# 这里把「领取奖励」的动作换成自定义：先认更新弹窗（认到就点「确定」，等同用户口径「更新」），
# 再点领取奖励。
UPDATE_DLG_KEYS = ("新资源", "是否更新")


UPDATE_OK_PT = (532, 475)        # 弹窗「确定」（1280x720 画布）


CLAIM_REWARD_PT = (640, 627)     # 「领取奖励」按钮中心（roi 544,596,192,62 的正中）


@AgentServer.custom_action("claim_reward")
class ClaimReward(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        all_items = _all_ocr(context)
        text = " ".join(t for t, _ in all_items)
        _note_xiyuan_if_seen([t for t, _ in all_items], source="ClaimReward")
        if all(k in text for k in UPDATE_DLG_KEYS):
            print("[Update] 认到「检测到有新资源可下载」→ 点确定，让它更新（游戏会自己重启）")
            context.tasker.controller.post_click(*_jitter_pt(UPDATE_OK_PT)).wait()
            time.sleep(4.0)
            return True
        context.tasker.controller.post_click(*_jitter_pt(CLAIM_REWARD_PT)).wait()
        time.sleep(_jitter(1.0))
        return True


# —— 好友送花（2026-12-16 新增）：每天给好友（小号）送 100 朵「油菜花」（= 用户说的鲜花）——
# 实机标定（20:xx 画布 1280x720）：主城底栏好友 (714,622) → 好友面板左栏送礼 (136,501)
# → 右下「我的道具」：先点油菜花卡片（金框）→ 点「赠送×100」→ 把油菜花拖到好友头像 (229,235)。
FLOWER_FRIEND_BTN = (714, 622)     # 主城底栏「好友」


FLOWER_GIFT_BTN = (136, 501)       # 好友面板左栏「送礼」


FLOWER_GIFT100_BTN = (1157, 628)   # 送礼面板「赠送×100」（OCR 找不到按钮时的兜底）


FLOWER_AVATAR = (229, 235)         # 好友行头像中心；拖拽落点必须压在头像上（落名字区不算）


FLOWER_ITEM = "油菜花"              # 鲜花道具（黄色花束，剩余 6 万+）


FLOWER_FRIEND_DEFAULT = ""          # 好友昵称不写死在代码里；由界面「送花好友」传入（留空=不核对，送给列表第一位）


# 通用「提示」小弹窗（标题「提示」+ 一段话 + 确定/取消）。2026-12-11 实机：
# 黄金转盘抽到皮肤满仓会弹「…会替换成丹青券×6，是否继续？」，转盘步和回主城都不认它，
# 整轮日常就卡在活动页（回主城连败 2 次，靠人工点掉才继续）。取消键画布 (725,476)。
DP_PROMPT_CANCEL = (725, 476)


# 千里单骑三个页面（地图 → 主页 → 战役大厅）右上角同一个金色回旋标，
# 点它一层层退：地图→主页→战役大厅→主城。G 图标(1245,85) 和 X 在这三层都不管用
# （2026-12-11 实机逐点验证过），BACK 在地图页还会「结束本局」。
DP_QIANLI_BACK = (1231, 88)

# 注意：原来这里残留着旧单体 main.py 的 `if __name__ == "__main__": main()` 入口。
# 模块是 exec 进 agent/main.py 的 globals（此时 __name__ 就是 "__main__"），
# 加载到本模块就会立刻进入 main() 的 AgentServer.join() 阻塞，
# 导致排在后面的 14_score_table / 15_score_bridge / 16_pick_log 根本没被加载。
# 入口统一由 agent/main.py 在所有模块加载完之后调用。

