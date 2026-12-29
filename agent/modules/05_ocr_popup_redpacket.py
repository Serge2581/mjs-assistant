"""agent 模块 05_ocr_popup_redpacket（由 main.py 顺序加载；同命名空间，直接使用 main 的全局量）。
源码来源：原 agent/main.py 行 5569-6793。新增功能请新建文件，勿改已有文件名/序号。
"""



# ==================== v1.0.9：放大 OCR / 太平百钱门限 / 选将 ====================

IMAGE_DIR = os.path.normpath(os.path.join(CONFIG_DIR, "..", "resource", "image"))
_TPL_CACHE = {}
_TPL_LOCK = threading.Lock()

# 地图页右上角货币区（1280x720 画布）；绿铜钱=太平百钱，数字右对齐
MONEY_ROI_MAP = (1000, 45, 190, 70)
SHOP_MIN_MONEY = 60        # 太平百钱低于此数不进商店
SHOP_MARKS = ("小铺子", "行囊", "专区")   # 只有进了小铺子才会出现的字
# 小铺子商品详情弹窗的关闭图标（无文字，OCR 读不到）：实测吕不韦/巴清都在这里
SHOP_POPUP_X = (857, 215)
_last_money = None
# 上一次「该进店」时匹配到的门面位置 (x, y, w, h) 和时间。
# 选完节点马上就点进店，界面还在切，第一次点击经常被动画吞掉，留在手里好补点。
_last_shop_box = None
_last_shop_ts = 0.0


def _save_shot(context, tag):
    """无条件存一张现场图到 studio/logs/<tag>.png（固定名，只留最近一次）。

    日志只能说"点了什么"，卡住/买不到时没有图就只能靠猜。卡点、买不到、弹窗关不掉
    这几个地方都留一张，事后直接翻图。
    """
    try:
        context.tasker.controller.post_screencap().wait()
        img = _canvas(context.tasker.controller.cached_image)
        if img is None:
            return ""
        d = os.path.join(os.path.dirname(CONFIG_DIR), "studio", "logs")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "%s.png" % tag)
        cv2.imencode(".png", img)[1].tofile(path)
        print(f"[Shot] 已存图 {path}")
        return path
    except Exception as e:  # noqa: BLE001
        print(f"[Shot] 存图失败 {e}")
        return ""


def _shot_probe(context, tag, items=None):
    """调试用：设了 MJS_SHOT 环境变量时把当前画面存一张，方便量坐标 / 留证据。"""
    if not os.environ.get("MJS_SHOT"):
        return
    try:
        img = _canvas(context.tasker.controller.cached_image)
        if img is None:
            return
        d = os.path.join(CONFIG_DIR, "logs")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "%s_%s.png" % (tag, datetime.now().strftime("%H%M%S")))
        cv2.imencode(".png", img)[1].tofile(path)
        print(f"[probe] {path} | 文字: " + " | ".join(t for t, _ in (items or []))[:220])
    except Exception as e:  # noqa: BLE001
        print(f"[probe] 截图失败 {e}")


def _shop_probe(context, items=None):
    """调试用：设了 MJS_SHOT 环境变量时把商店画面存一张，方便量坐标。"""
    _shot_probe(context, "shop_probe", items)


# ==================== 游戏弹窗兜底：新资源更新提示 ====================
# 实机（1280x720 画布）：游戏会冷不丁弹「提示 / 检测到有新资源可下载是否更新？」，
# 正好盖在赠礼、地图、结算上面，助手完全看不到底下的武将卡和按钮，
# 于是每 5 秒空点一次、20 秒判「流程未走通」。2026-10-30 这轮连着中止 3 次就是它。
POPUP_CHECKBOX = (468, 407)   # 「本次登录不再提示」左边那个小方框
POPUP_CANCEL = (611, 452)     # 「取消」= 不更新，不影响当前游戏体验
POPUP_MARKS = ("有新资源可下载", "是否更新", "不影响当前游戏体验",
               "重启更新", "需要重启", "更新资源",
               "顶号", "重连失败", "断开连接", "不在房间内")


def _has_popup(items):
    text = " ".join(t for t, _ in (items or ()))
    return any(m in text for m in POPUP_MARKS)


def _dismiss_popup(context, items=None):
    """发现「新资源可下载」提示框 → 点「确定」让它更新（游戏会自己下载并重启）。
    2026-12-16 改口径：以前是勾「本次登录不再提示」+ 点「取消」= 跳过更新，
    用户要的是「有更新就更新」。只点确定，不勾「不再提示」（勾了下次更新就不弹了）。
    关过返回 True。"""
    if items is None:
        try:
            items = _all_ocr(context)
        except Exception:  # noqa: BLE001
            return False
    if not _has_popup(items):
        return False
    print("[Update] 弹出资源更新提示框 → 点确定，开始更新（游戏会自己下载并重启）")
    ok = next(((t, b) for t, b in items if "确定" in t and b[1] > 400), None)
    if ok:
        _click_box(context, ok[1])
    else:
        context.tasker.controller.post_click(*POPUP_OK).wait()
    time.sleep(2.0)
    return True


def _shop_clear_update_popup(context, items=None, tries=2):
    """商店里突发「新资源可下载」时，先勾不再提示并取消，再重新读无遮挡的画面。

    2026-12-25 16:11 实机：更新提示盖在巴清小铺子上，背景小铺子文字仍能 OCR 到；
    旧商店动作不认这个弹窗，把弹窗的确定/取消当商品、关店点击全落在遮罩下，
    空转到任务中止；重启后又只认临时战斗，直接卡到人工介入。所有商店 OCR 入口
    统一走这里，清掉提示后再继续正常购买/退出。
    """
    items = list(items or []) if items is not None else (_all_ocr(context) or [])
    for _ in range(max(1, tries)):
        if not _has_popup(items):
            return items
        print("[Shop] 检测到「新资源可下载」提示盖住商店 → 勾选不再提示并取消")
        _dismiss_popup(context, items)
        time.sleep(_jitter(0.35))
        items = _all_ocr(context) or []
    if _has_popup(items):
        print("[Shop] ⚠ 资源更新提示仍未消失，暂不乱点商店")
    return items


@AgentServer.custom_action("dismiss_popup")
class DismissPopup(CustomAction):
    def run(self, context, argv):
        _dismiss_popup(context)
        after = _all_ocr(context) or []
        if any(m in " ".join(t for t, _ in after) for m in SHOP_MARKS):
            print("[Popup] 更新提示关掉后仍在小铺子 → 自动关店回地图")
            _shop_exit_to_map(context)
        return True


@AgentServer.custom_action("settle_confirm")
class SettleConfirm(CustomAction):
    """结算页「确定」失灵专用：反复点 + 每次复核，最多 8 轮（约 15 秒）。

    2026-11-25 现场：07:34 和 07:45 两次都卡在「本局战绩」结算页。
    日志证明「结算点空白兜底」只点了一次就去评估「下一步」，12 秒后被 Maa
    判成 error handling loop，整局任务直接中止，一夜白跑。
    这里改成：OCR 找「确定」的方框，按框中心点；点完复核本局战绩还在不在，
    还在就再点，直到页面关掉或用完轮次。OCR 原文会打出来，方便复盘。
    """
    def run(self, context, argv):
        for i in range(14):
            items = _all_ocr(context, (420, 570, 460, 150))
            print(f"[Settle] 第{i+1}次 OCR: {[(t, tuple(b)) for t, b in items][:6]}")
            box = None
            for t, b in items:
                if "确定" in t:
                    box = tuple(b)
                    break
            if box is None:
                for t, b in items:
                    if "下一步" in t or "点击空白" in t:
                        box = tuple(b)
                        break
            if box is None:
                print("[Settle] 底部没认到按钮，交给流程兜底")
                return True
            cx, cy = _click_box(context, box)
            print(f"[Settle] 点了 ({cx}, {cy})")
            time.sleep(1.3)
            txt = "".join(t for t, _ in _all_ocr(context, (560, 55, 660, 200)))
            if ("本局战绩" not in txt) and ("本局奖励" not in txt):
                print("[Settle] 结算页已关掉 ✓")
                return True
        print("[Settle] 连点 14 次还在，交给流程兜底")
        return True


def _wait_shop(context, tries=4):
    """点完进店后等界面真的变成小铺子，最多等 tries 秒。
    实测点击后 1 秒内截图常常还是地图（能读到「背包 6/15」「战斗·商店」），
    这时判「没看到行囊」是误判，会白退出去再进一次。"""
    global _last_shop_box
    items = _all_ocr(context)
    for i in range(tries):
        if _has_popup(items):
            # 更新提示盖在店铺上时，背景仍能读到「小铺子/专区」，必须先清提示，
            # 否则后面会把弹窗按钮当商品、退店点击被遮罩吞掉。
            items = _shop_clear_update_popup(context, items)
        text = " ".join(t for t, _ in items)
        if any(m in text for m in SHOP_MARKS):
            _shop_probe(context, items)
            return items
        # 只有确认「还停在地图上」才补点：界面正在过场时乱点会点到店里的商品
        on_map = ("背包" in text) or ("结束挑战" in text) or ("战斗商店" in text)
        if i == 0 and on_map and _last_shop_box and time.time() - _last_shop_ts < 20:
            bx, _last_shop_box = _last_shop_box, None
            context.tasker.controller.post_click(
                *_jitter_pt((bx[0] + bx[2] // 2, bx[1] + bx[3] // 2))).wait()
            print("[ShopBag] 屏幕还在地图，上一跳的点击被动画吞了，照着门面再点一次")
        time.sleep(_jitter(1.1))
        items = _all_ocr(context)
    return items


def _param_dict(argv):
    try:
        p = getattr(argv, "custom_recognition_param", None)
        if p is None:
            p = getattr(argv, "custom_action_param", None)
        if isinstance(p, str):
            p = json.loads(p) if p.strip() else {}
        if isinstance(p, dict):
            return p
    except Exception:
        pass
    return {}


def _canvas(image):
    if image is None:
        return None
    try:
        img = np.asarray(image)
    except Exception:
        return None
    if img.ndim != 3:
        return None
    if img.shape[1] != 1280 or img.shape[0] != 720:
        img = cv2.resize(img, (1280, 720), interpolation=cv2.INTER_LANCZOS4)
    return img


def _tpl(name):
    with _TPL_LOCK:
        if name in _TPL_CACHE:
            return _TPL_CACHE[name]
        path = os.path.join(IMAGE_DIR, name)
        tpl = None
        try:
            tpl = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        except Exception as e:
            print(f"[Tpl] 读取失败 {name}: {e}")
        _TPL_CACHE[name] = tpl
        return tpl


def _match(img, name, roi, threshold=0.8):
    """在 roi 内做模板匹配，返回 (box, score) 或 None"""
    tpl = _tpl(name)
    if tpl is None or img is None:
        return None
    x, y, w, h = [int(v) for v in roi]
    x = max(0, x)
    y = max(0, y)
    sub = img[y:y + h, x:x + w]
    if sub.size == 0 or sub.shape[0] < tpl.shape[0] or sub.shape[1] < tpl.shape[1]:
        return None
    r = cv2.matchTemplate(sub, tpl, cv2.TM_CCOEFF_NORMED)
    _, mx, _, ml = cv2.minMaxLoc(r)
    if mx < threshold:
        return None
    return (x + ml[0], y + ml[1], tpl.shape[1], tpl.shape[0]), round(float(mx), 3)


def _ocr_up(context, roi, zoom_h=720):
    """把 roi 放大到指定高度再做 OCR（小字号必须放大，否则识别不出来）
    返回 [(文本, box_in_canvas), ...]"""
    try:
        context.tasker.controller.post_screencap().wait()
        raw = context.tasker.controller.cached_image
    except RuntimeError:
        return []
    return _ocr_up_on(context, raw, roi, zoom_h)


def _ocr_up_on(context, image, roi, zoom_h=720):
    """同 _ocr_up，但复用已有的一帧（不重新截屏）。"""
    img = _canvas(image)
    if img is None:
        return []
    x, y, w, h = [int(v) for v in roi]
    parts = ((x, y, w, h), float(zoom_h))
    cached = _ocr_cache_get(img, "ocr_up", parts)
    if cached is not None:
        return list(cached)
    crop = img[max(0, y):y + h, max(0, x):x + w]
    if crop.size == 0:
        return []
    scale = float(zoom_h) / crop.shape[0]
    up = cv2.resize(crop, (max(1, int(crop.shape[1] * scale)), int(zoom_h)),
                    interpolation=cv2.INTER_CUBIC)
    try:
        detail = context.run_recognition_direct(
            JRecognitionType.OCR,
            JOCR(roi=[0, 0, up.shape[1], up.shape[0]], expected=[]),
            up,
        )
    except Exception as e:
        print(f"[OCR+] 识别异常: {e}")
        return []
    out = []
    if detail and detail.hit:
        for r in detail.all_results or []:
            t = (getattr(r, "text", "") or "").strip().replace(" ", "")
            if not t:
                continue
            bx, by, bw, bh = r.box
            out.append((t, (int(bx / scale) + x, int(by / scale) + y,
                            int(bw / scale), int(bh / scale))))
    _ocr_cache_put(img, "ocr_up", parts, out)
    return out


ORDERS_ROI = (1092, 54, 46, 54)     # 任务面板右上角「军令状」数量（数字在 + 号左边）
# 实测：数字 "0" 占 x 1097~1130，金色「＋」从 1140 起。ROI 盖到 + 的话 OCR 会把 + 认成 1，
# 「0 +」读成 01 变成 1 个可刷；而切到 1114 又会把数字切一半、直接识别不出（v2.0.37 踩过）。
# 碎银角标（v2.7.32 重做）：数字只有 19x11，OCR 放大后会把 60 读成 40（实测），
# 1 倍双模板 TM_CCOEFF_NORMED 也分不开——「40 / 60」的分差只有 0.005，49 分的 40 被当成 60，
# 于是「独占鳌头 40 银」这种卡永远排不进刷新队列。
# 改成：角标图像和模板都放大 2 倍再比，六张卡的分差拉开到 0.09~0.34，实测全部判对。
# 2026-11-16 又踩一次：版本更新后卡片整体左移＋变宽，旧的固定角标坐标 (607,798,990)
# 前两列直接采到空白，「碎银角标 第1行: None / None / None」→ 40 银的卡永远排不进队列
# （用户当场问「怎么还有 40 银的任务没刷新呢」，20:02 那轮刷新 0 次就是这个）。
# 改成**先找紫色碎银图标再取它右下角数字**，卡片怎么挪都不怕。
BADGE_ICON_PURPLE = ((120, 60, 60), (160, 255, 255))   # 紫底图标 HSV 范围
BADGE_ICON_MIN_AREA = 1800   # 图标实测约 72x72；暗紫底 ~3500px，亮一档的旧版 ~2200px
BADGE_ROW_SPLIT = 380        # 图标 y 小于它算第 1 行（实测行1 y=227，行2 y=448）
BADGE_SCALES = (1.2, 1.35, 1.5)   # 数字只有 19x11，实测 1.35 倍最准，三个尺度取最高分
BADGE_PAD = 4                # 图标宽高差一两像素会让裁剪整体偏 1px，留个容差窗口再滑着比
BADGE_MIN = 0.55             # 低于这个分当作空位 / 没解锁
BADGE_MARGIN = 0.06          # 40 要比 60 高这么多才算真的是 40
CARD_CX = (398, 689, 979)    # 三列卡片中心 x（2026-11-16 实测：卡宽 270，左缘 263/554/844）
CARD_ROW_SPLIT = 386         # 按钮中心 y 小于它算第 1 行卡片（行1 底 378，行2 顶 394）

# 刷新按钮（2026-10-30 实机截图确认）：面板上原本没有「刷新」二字，它长在
# **任务卡最底部**，是一颗蓝底按钮「刷新 + 军令状图标 ×1」，而且只有「可刷新」的卡才有
# （六张卡里常常只有一两张有，位置也随卡片状态变）——所以固定坐标点不中，只能 OCR 现找。
# 点它会弹「刷新任务 / 是否消耗军令状 1 立即获得 1 个新的任务？」，再点「确定」才生效。
DAILY_BTN_BANDS = ((240, 320, 900, 66),    # 第 1 行卡片底部（2026-11-16 实测卡底 y=378）
                   (240, 540, 900, 70))    # 第 2 行卡片底部（卡底 y≈600）
DAILY_MSG_ROI = (390, 200, 500, 300)       # 「刷新任务」确认弹窗
DAILY_ROW_DY = 220                         # 第 2 行卡片的碎银角标相对第 1 行的 y 偏移

# 卡片右上角那颗圆形按钮：**「更换任务」**，免费，每张卡每 8 小时 1 次。
# 弹窗原文（2026-11-05 21:00 实测）：「未完成的任务每8小时可以手动更换1次，是否确定更换？」
# 它和底部的「刷新×1」是两回事：底部那个要花 1 个军令状，而且军令状为 0 时按钮直接消失；
# 这颗免费的不吃军令状，40 银的卡优先用它救，救不回来再花军令状。
DAILY_SWAP_DX = 112                        # 圆标中心 x = 卡片中心 x + 112（2026-11-16 实测 510-398）
DAILY_SWAP_Y = (196, 418)                  # 第 1 / 2 行圆标中心 y（卡顶 172 / 394 + 24）
DAILY_SWAP_OK = (539, 473)                 # 「更换任务」弹窗的「确定」（画布坐标，OCR 认不到时兜底）
_swap_cd = {}                              # {(列,行): 上次「8 小时内已用过」的时间戳}，别每场都白点一次


def _ncc(a, b):
    """归一化互相关（-1~1）。比 matchTemplate 单块调用便宜，也不用担心搜索区域"""
    a = a.astype(np.float32) - float(a.mean())
    b = b.astype(np.float32) - float(b.mean())
    d = float(np.sqrt(float((a * a).sum()) * float((b * b).sum())))
    return float((a * b).sum() / d) if d > 0 else -1.0


def _read_orders(context):
    """读任务面板上的军令状数量，读不到返回 None（调用方按 0 处理，绝不瞎刷）"""
    for zoom in (480, 720):
        items = _ocr_up(context, ORDERS_ROI, zoom)
        digits = ""
        for t, _box in items:
            digits += re.sub(r"[^0-9]", "", t)
        if digits and len(digits) <= 4:
            print(f"[BattleDaily] 军令状读数: {digits}")
            return int(digits)
    print("[BattleDaily] 军令状区域 OCR 没结果")
    return None


def _badge_icons(img):
    """找任务面板上六张卡里的紫色碎银图标，返回按 (行, 列) 排好的 [(x,y,w,h), ...]。

    2026-11-16 起不再用固定坐标：版本更新后卡片会整体左移/变宽，
    写死的角标坐标会把「40」采成空白。图标本身是稳定的紫色方块（72x72），
    先认它、再取它右下角那颗数字，卡片怎么挪都对得上。
    """
    if img is None:
        return []
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    lo, hi = BADGE_ICON_PURPLE
    mask = cv2.inRange(hsv, lo, hi)
    n, _lab, stats, _cent = cv2.connectedComponentsWithStats(mask, 8)
    boxes = []
    for i in range(1, n):
        x, y, w, h, a = stats[i]
        if (a > BADGE_ICON_MIN_AREA and 60 <= w <= 95 and 60 <= h <= 95
                and abs(int(w) - int(h)) <= 14):
            boxes.append((int(x), int(y), int(w), int(h)))
    boxes.sort(key=lambda b: (0 if b[1] < BADGE_ROW_SPLIT else 1, b[0]))
    return boxes[:6]


def _daily_card_rects(img):
    """任务面板六张卡的矩形 (x,y,w,h)，按 (行, 列) 排好。认不到就返回空列表。

    卡底是浅米色（低饱和高亮度），实测 270x206，两行 y=172 / 394。
    用来算右上角「更换任务」圆标的位置——这个位置跟着卡片走，写死会点空。
    """
    if img is None:
        return []
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (8, 10, 180), (40, 90, 255))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, _lab, stats, _cent = cv2.connectedComponentsWithStats(mask, 8)
    rects = []
    for i in range(1, n):
        x, y, w, h, a = stats[i]
        if w >= 230 and h >= 170:
            rects.append((int(x), int(y), int(w), int(h)))
    rects.sort(key=lambda r: (0 if r[1] < BADGE_ROW_SPLIT else 1, r[0]))
    return rects[:6]


def _swap_marks(img):
    """读六张卡右上角「更换任务」圆标，返回 {(列, 行): (cx, cy, 是否可换)}。

    2026-11-17 实测（新版本）：点圆标**不再弹确认框，直接就把任务换掉**，
    换完圆标由亮金变成灰暗 —— 圆内平均亮度 V 从 ~220 掉到 ~70（实测 69.7），
    区分度极大。所以「圆标亮不亮」就是最可靠的「这一格还能不能免费换」判据，
    不必再靠时间戳猜。老的「没弹框 = 8 小时内已用过」正是 40 银换不掉的根因。
    """
    if img is None:
        return {}
    icons = _badge_icons(img)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    out = {}
    if icons:
        # 2026-11-21 改：不再靠 `_daily_card_rects` 推卡片矩形。
        # 实测第二行的卡片会被 HSV 连通域粘成一整块（5 个矩形里第二行只有 2 个、
        # 其中一个宽 572 跨了两张卡），圆标算出来的位置会跑到隔壁卡上甚至卡外，
        # 于是「圆标已灰」被误判 → 40 银的卡一整天都换不掉。
        # 改成以紫色碎银图标为锚点：图标中心 x 与卡片中心对齐，圆标在图标上方 31px、
        # 右侧 112px（实测卡片 (263,172,270) → 图标 (363,227) 中心 399 → 圆标 (510,196)）。
        for i, (ix, iy, iw, ih) in enumerate(icons):
            row, col = divmod(i, 3)
            cx, cy = ix + iw // 2 + 112, iy - 31
            m = np.zeros(img.shape[:2], np.uint8)
            cv2.circle(m, (cx, cy), 9, 255, -1)
            vals = hsv[:, :, 2][m > 0]
            if vals.size == 0:
                continue
            out[(col, row)] = (cx, cy, float(vals.mean()) > 150)
        return out
    rects = _daily_card_rects(img)
    if not rects:
        return {}
    for (x, y, w, _h) in rects:
        cx, cy = x + w - 23, y + 24          # 实测圆心 (1090,192) / 卡片 (844,172,270)
        col = 0 if x < 550 else (1 if x < 840 else 2)
        row = 0 if y < 380 else 1
        m = np.zeros(img.shape[:2], np.uint8)
        cv2.circle(m, (cx, cy), 9, 255, -1)
        vals = hsv[:, :, 2][m > 0]
        if vals.size == 0:
            continue
        out[(col, row)] = (cx, cy, float(vals.mean()) > 150)
    return out


def _badge_value(img, box):
    """读一颗紫色图标右下角的碎银数字，返回 40 / 60 / None。"""
    tpl = {}
    for v in (40, 60):
        t = _tpl("碎银%d数字.png" % v)
        if t is not None:
            tpl[v] = cv2.cvtColor(t, cv2.COLOR_BGR2GRAY).astype(np.float32)
    if len(tpl) < 2:
        return None
    ix, iy, iw, ih = box
    # 72x72 图标实测：数字左上角在图标的 (34, 40)，数字块 52x30（1.35 倍模板 26x15 落在里面）。
    # 按图标实际宽度等比缩放，再往外放 BADGE_PAD 让模板滑动搜索——
    # 图标 71 和 72 宽差 1px 就会让裁剪整体偏 1px，正好把「60」切成 0.46 的低分（2026-11-16 踩过）。
    k = iw / 72.0
    x0 = ix + int(round(34 * k)) - BADGE_PAD
    y0 = iy + int(round(40 * k)) - BADGE_PAD
    pw = max(20, int(round(52 * k))) + 2 * BADGE_PAD
    ph = max(16, int(round(30 * k))) + 2 * BADGE_PAD
    patch = cv2.cvtColor(img[y0:y0 + ph, x0:x0 + pw], cv2.COLOR_BGR2GRAY).astype(np.float32)
    if patch.shape[0] < 12 or patch.shape[1] < 16:
        return None
    score = {}
    for v, t in tpl.items():
        best = -2.0
        for s in BADGE_SCALES:
            tt = cv2.resize(t, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC)
            if tt.shape[0] > patch.shape[0] or tt.shape[1] > patch.shape[1]:
                continue
            best = max(best, float(cv2.matchTemplate(patch, tt, cv2.TM_CCOEFF_NORMED).max()))
        score[v] = best
    if max(score.values()) < BADGE_MIN:
        return None
    return 40 if score[40] > score[60] + BADGE_MARGIN else 60


def _badge_grid(img):
    """{(列, 行): 40/60/None}，直接按图标位置推格子，缺的格子补 None。"""
    grid = {(c, r): None for r in (0, 1) for c in range(3)}
    icons = _badge_icons(img)
    for i, box in enumerate(icons):
        row, col = divmod(i, 3)
        if row > 1:
            break
        grid[(col, row)] = _badge_value(img, box)
    return grid, len(icons)


def _silver_badges(img, dy=0):
    """读出任务列表某一行三张卡片上碎银角标的数字，返回 [40, 60, 40]（空位是 None）。

    角标数字只有 19x11，整块图标拿去比不行（紫底+碎银图案占八成，40/60 只差 0.008），
    只比数字那一小块、并且放大到 1.35 倍再比（实测分差拉到 0.15~0.25，六张卡全判对）。
    dy=0 读第 1 行，dy>0 读第 2 行。
    """
    grid, _n = _badge_grid(img)
    row = 0 if dy == 0 else 1
    return [grid.get((c, row)) for c in range(3)]


def _badge_values(context, dy=0):
    """任务列表三张卡上的碎银角标数字，如 [60, 60, 40]（空位是 None），dy 用来读第二行"""
    try:
        context.tasker.controller.post_screencap().wait()
        img = _canvas(context.tasker.controller.cached_image)
        if img is None:
            return []
        vals = _silver_badges(img, dy)
        if vals:
            print("[BattleDaily] 碎银角标: " + " / ".join(str(v) for v in vals))
        else:
            print("[BattleDaily] 任务列表上没认出碎银角标")
        return vals
    except Exception as e:
        print(f"[BattleDaily] 碎银角标识别异常: {e}")
        return []


def _daily_refresh_buttons(context, items=None):
    """找出面板上**所有**「刷新 ×1」按钮，返回 [(文字, box), ...]（按从上到下、从左到右）。

    六张卡里只有「可刷新」的那几张才有这颗蓝底按钮，位置随卡片状态变；
    同一颗按钮可能被 OCR 拆成两条，按 y 去重。
    """
    pool = list(items or []) or _all_ocr(context)
    hits = [(t, b) for t, b in pool
            if "刷新" in t and "任务" not in t and "不再提示" not in t]
    if not hits:
        for band in DAILY_BTN_BANDS:
            for t, b in _ocr_up(context, band, 480):
                if "刷新" in t and "任务" not in t and "不再提示" not in t:
                    hits.append((t, b))
    out = []
    for t, b in sorted(hits, key=lambda x: (x[1][1], x[1][0])):
        if any(abs(b[1] - u[1][1]) < 20 and abs(b[0] - u[1][0]) < 60 for u in out):
            continue
        out.append((t, b))
    if out:
        print("[BattleDaily] 刷新按钮 " + "、".join("(%d,%d)" % (b[0] + b[2] // 2, b[1] + b[3] // 2)
                                                  for _t, b in out))
    return out


def _btn_slot(box):
    """刷新按钮属于哪张卡：(列 0~2, 行 0/1)"""
    cx = box[0] + box[2] / 2.0
    cy = box[1] + box[3] / 2.0
    col = min(range(len(CARD_CX)), key=lambda i: abs(cx - CARD_CX[i]))
    return col, (0 if cy < CARD_ROW_SPLIT else 1)


def _daily_claim_buttons(context, items=None):
    """返回带「领取奖励」的 OCR 结果；找不到就重拍 + 放大卡片底部带兜底。

    2026-11-05 实机：任务面板刚点开时还有一段入场动画，整屏 OCR 抢在动画中
    就读不到「领取奖励」（同一帧存图放大后是读得出的）。旧代码只认第一次快照，
    拿不到就 break，于是每天「妙手回春 / 四海升平」这类已达成的任务一次都没领过。
    """
    pool = list(items or [])
    if not pool or not any("领取奖励" in t for t, _ in pool):
        time.sleep(_jitter(0.8))
        pool = _all_ocr(context)
    if not any("领取奖励" in t for t, _ in pool):
        for band in DAILY_BTN_BANDS:
            for t, b in _ocr_up(context, band, 480):
                if "领取奖励" in t:
                    pool.append((t, b))
    return pool


def _find_daily_refresh(context, items=None):
    """找任务卡最底部的「刷新 ×1」按钮（只有可刷新的卡才有，位置不固定）。

    托管中实机截图证明全屏 OCR 就能认到这颗按钮（蓝底白字，比想象的大），
    认不到再放大扫两条卡片底部带兜底。
    「刷新任务」是确认弹窗的标题，必须排掉，否则会点到弹窗标题上。
    返回 (文字, box) 或 None。
    """
    pool = list(items or []) or _all_ocr(context)
    hit = next(((t, b) for t, b in pool if "刷新" in t and "任务" not in t), None)
    if hit:
        print(f"[BattleDaily] 找到刷新按钮「{hit[0]}」@ {hit[1]}")
        return hit
    for band in DAILY_BTN_BANDS:
        for t, b in _ocr_up(context, band):
            if "刷新" in t and "任务" not in t:
                print(f"[BattleDaily] 放大后找到刷新按钮「{t}」@ {b}")
                return t, b
    return None


def _read_daily_cards(context):
    """一次截图读出六张任务卡的碎银档位，返回 {(列, 行): 40/60/None}"""
    try:
        context.tasker.controller.post_screencap().wait()
        img = _canvas(context.tasker.controller.cached_image)
    except Exception:  # noqa: BLE001
        return {}
    if img is None:
        return {}
    grid, n = _badge_grid(img)
    print("[BattleDaily] 碎银角标 第1行: " + " / ".join(str(grid.get((c, 0))) for c in range(3))
          + "   第2行: " + " / ".join(str(grid.get((c, 1))) for c in range(3))
          + f"（认出 {n} 张卡）")
    if n == 0:
        print("[BattleDaily] 没找到紫色碎银图标，可能不在任务面板")
    return grid


# 卡片底部状态行的偏移（相对紫色碎银图标）：实测图标 72x72，行1 y=227、行2 y=448，
# 状态文字「已完成：3/4」/「领取奖励」在图标下方 25~80px、水平居中。
STATUS_DY = 25
STATUS_H = 55
STATUS_PAD_X = 50


def _read_daily_status(context):
    """读出六张任务卡的**完成状态 + 奖励档位**。

    2026-11-28 实机确认（任务面板）：每张卡底部固定显示
      · 「已完成：3/4」——括号里是进度，x==y 就是做完了
      · 「领取奖励」——做完且没领（会带红点）
    返回 {(列, 行): {"value": 40/60/None, "done": bool, "text": 原文}}
    卡面移动时靠紫色碎银图标定位，不写死坐标。
    """
    try:
        context.tasker.controller.post_screencap().wait()
        img = _canvas(context.tasker.controller.cached_image)
    except Exception:  # noqa: BLE001
        return {}
    if img is None:
        return {}
    boxes = _badge_icons(img)
    out = {}
    for i, (x, y, w, h) in enumerate(boxes[:6]):
        row, col = divmod(i, 3)
        crop = img[y + h + STATUS_DY:y + h + STATUS_DY + STATUS_H,
                   max(0, x - STATUS_PAD_X):x + w + STATUS_PAD_X]
        txt = ""
        if crop.size:
            up = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
            try:
                detail = context.run_recognition_direct(
                    JRecognitionType.OCR,
                    JOCR(roi=[0, 0, up.shape[1], up.shape[0]], expected=[]),
                    up,
                )
                if detail and detail.hit:
                    txt = "".join((getattr(r, "text", "") or "").replace(" ", "")
                                  for r in detail.all_results or [])
            except Exception:  # noqa: BLE001
                txt = ""
        done = False
        m = re.search(r"(\d+)/(\d+)", txt)
        # 2026-11-28 实机：任务**做完并领完奖**后，卡片底部会从「已完成：13/16」
        # 变成一颗「刷新x1」按钮（就是花军令状换新任务那颗），所以「刷新」
        # 和「领取奖励」都是「这张卡已经做完了」的标志。
        if "领取奖励" in txt or "刷新" in txt:
            done = True
        elif m and int(m.group(2)) > 0 and int(m.group(1)) >= int(m.group(2)):
            done = True
        out[(col, row)] = {"value": _badge_value(img, (x, y, w, h)), "done": done, "text": txt}
    if out:
        print("[BattleDaily] 卡片状态 第1行: " + " / ".join(
            f"{out.get((c, 0), {}).get('value')}{'完' if out.get((c, 0), {}).get('done') else ''}"
            for c in range(3))
              + "   第2行: " + " / ".join(
            f"{out.get((c, 1), {}).get('value')}{'完' if out.get((c, 1), {}).get('done') else ''}"
            for c in range(3)))
        print("[BattleDaily] 卡片原文: " + " | ".join(
            f"{r + 1}-{c + 1}:{(out.get((c, r), {}).get('text') or '?')[:10]}" for r in (0, 1) for c in range(3)))
    return out


def _has_silver40(context):
    """任务列表里有没有「碎银 40」的奖励——数字太小 OCR 认不出，只能靠双模板比对。"""
    return 40 in [v for v in _badge_values(context) if v]


_money_log_state = {"ts": 0.0, "text": ""}


def _money_log(msg):
    """太平百钱读取日志节流：值变了或隔 30 秒才打印，避免地图循环每帧刷屏把日志缓冲顶满。"""
    now = time.time()
    if msg == _money_log_state["text"] and now - _money_log_state["ts"] < 30.0:
        return
    _money_log_state["ts"] = now
    _money_log_state["text"] = msg
    print(msg)


def _read_money(context, verbose=False):
    """读地图页右上角太平百钱（取最右侧那个纯数字，避免把左边钱袋数当成本币）"""
    items = _ocr_up(context, MONEY_ROI_MAP)
    if not items:
        if verbose:
            print("[Money] 放大 OCR 没结果")
        else:
            _money_log("[Money] 放大 OCR 没结果")
        return None
    if verbose:
        print("[Money] 读到: " + " | ".join(f"{t}@{b[0]}" for t, b in items)[:200])
    best = None
    for t, box in items:
        digits = re.sub(r"[^0-9]", "", t)
        if not digits or len(digits) > 5:
            continue
        if best is None or box[0] >= best[0]:
            best = (box[0], int(digits))
    if best:
        if verbose:
            print(f"[Money] 太平百钱 = {best[1]}")
        else:
            _money_log(f"[Money] 太平百钱 = {best[1]}")
        return best[1]
    return None


# ==================== 战斗中自动抢红包 ====================
# 实机校准（1280x720 画布）：战斗界面左侧竖排按钮里，第三个是「聊天」，
# 有红包时按钮右上方会多出一枚红色圆角角标（红底 + 红包图标）。
# 领取路径：点聊天 → 点左上「全部频道」展开频道 → 点「公会」→ 点红包下的「点击领取」
#          → 弹窗里点「拆开」→ 关弹窗 → 点面板右侧「<」收起聊天，回到托管。
RED_CHAT_ROI = (18, 428, 120, 110)   # 聊天按钮 + 角标所在区域
RED_CHAT_BTN = (48, 485)             # 聊天按钮中心
RED_COLLAPSE = (707, 340)            # 聊天面板右侧「<」收起箭头
RED_POPUP_CLOSE = (855, 129)         # 红包详情弹窗右上角关闭 X
RED_LIST_ROI = (150, 120, 530, 480)  # 聊天面板里消息列表范围
RED_RAIL_ROI = (0, 100, 150, 360)    # 频道竖排（综合/系统/东汉/公会/模式/房间）
RED_TAB_ROI = (0, 275, 200, 45)      # 左上「全部频道」标签
RED_POPUP_ROI = (540, 130, 300, 500)  # 红包弹窗
RED_MIN_AREA = 150
RED_MAX_AREA = 900
RED_MIN_SIDE = 14                    # 角标宽高（画布像素）
RED_MAX_SIDE = 44
RED_SAT_MIN = 120
RED_VAL_MIN = 90
RED_COOLDOWN = 90.0   # 抢过一次后，这么多秒内不再去抢（角标常亮时避免反复开关聊天）
RED_QUIET = 300.0     # 翻完聊天没红包时安静这么久；角标一旦变了（可能是新红包）立刻恢复
# 聊天面板开着时才有的特征文字（战斗画面上不会出现）。
# 「收到抢红包上线提示 → 抢完 → 面板必须关干净」全靠它验收。
# 2026-10-31 实机教训：进了公会频道后「全部频道/弹幕显示/屏蔽全部」都会消失，
# 只剩「房间」一个词，在线 OCR 一漏就把开着的服务判成已关 → 面板挡住整场战斗。
# 补上左侧频道栏的 综合/系统/东汉/公会/模式 和发言条的「发言」——任何频道下都在。
RED_CHAT_MARKS = ("全部频道", "弹幕显示", "屏蔽全部", "房间", "发送",
                  "综合", "系统", "东汉", "公会", "模式", "发言")
# 2026-11-07 08:10 实机：旧判定「整屏出现 系统/公会/模式/房间 任意一个」误报率太高——
# 战斗画面偶尔就有「系统」这类字 → 判成「面板没收起」→ 去点画面中央 (707,340)
# 和右上角 (855,129) → 把战斗点乱 → 掉「临时战斗」→ 中止（当夜就是这样停了 47 分钟）。
# 现在分两级：HARD 只有聊天面板才有；SOFT 只作辅助，且要同时命中两个才算。
RED_CHAT_HARD = ("全部频道", "弹幕显示", "屏蔽全部")
RED_CHAT_SOFT = ("房间", "发送", "发言", "东汉")
# 战斗内聊天面板（「快捷短语」那一版）关闭方式：点面板外的战斗空白处。
# 2026-11-07 08:11 实测：这一版**没有左侧频道栏、没有右上角 X、返回键完全无效**，
# 点 (707,340) 落在白框里半点用没有；只有点画面右上方的水面 (933,160) 才收得起来。
RED_BATTLE_BLANK = (933, 160)
# 本次进程内的状态：上次尝试时间 / 是否已到今日领取上限 / 安静期与当时的角标位置
_red_state = {"last": 0.0, "capped": False, "quiet_until": 0.0, "quiet_badge": None}


# 地图/战斗页左侧竖排频道栏（公会聊天面板）：同样没有可用的 X、不吃返回键。
# 2026-11-07 23:29 实机：点面板外水面 (933,160) 一下就收起来了（和快捷短语版一样）。
CHAT_RAIL_ROI = (20, 70, 120, 420)
CHAT_RAIL_WORDS = ("综合", "系统", "东汉", "公会", "模式", "房间", "同袍")


def _red_rail_chat(context):
    """左侧竖排频道栏在不在：限定左侧竖条 ROI，命中 3 个词才认。

    以前只认「全部频道/屏蔽全部/弹幕显示」那一版（快捷短语），公会聊天面板 HARD 全不中，
    于是走「收起箭头 → 面板 X → 返回键」全失败 → 面板一直盖住左上角「第N轮」→
    战斗内接续认不到 → 掉临时战斗 20 秒超时（2026-11-07 20:52 卡了 2 小时）。
    """
    try:
        texts = [t for t, _ in _all_ocr(context, CHAT_RAIL_ROI)]
    except Exception:
        return False
    joined = "|".join(texts)
    return sum(1 for m in CHAT_RAIL_WORDS if m in joined) >= 3


def _red_battle_chat(context):
    """战斗内的聊天面板（快捷短语版）：顶部横排「全部频道 / 屏蔽全部 / 弹幕显示」。

    这一版和地图页的公会聊天不是一回事：没有左侧竖排频道栏、没有面板 X、不吃返回键，
    只能点面板外的战斗空白收起。命中两个以上标签才认，避免单字误判。
    """
    try:
        texts = [t for t, _ in _all_ocr(context)]
    except Exception:
        return False
    joined = "|".join(texts)
    return sum(1 for m in RED_CHAT_HARD if m in joined) >= 2


def _red_chat_open(context):
    """聊天面板（含发言条）是否还开着。

    以前收起只点一下「<」从不验证，偶尔关不掉，面板就一直挡着战斗，
    后面临时战斗全识别不了（老毛病）。现在关完必须用特征文字验一遍。
    """
    try:
        texts = [t for t, _ in _all_ocr(context)]
    except Exception:
        return False
    joined = "|".join(texts)
    if any(m in joined for m in RED_CHAT_HARD):
        return True
    # 软特征要同时命中两个（「系统」这种常见词已从清单删除）
    return sum(1 for m in RED_CHAT_SOFT if m in joined) >= 2


@AgentServer.custom_recognition("chat_panel_open")
class ChatPanelOpen(CustomRecognition):
    """聊天面板正挡着画面时命中（两种版本都认）。

    面板会盖住左上角「第N轮」，导致「战斗内接续」认不到 → 掉「临时战斗」空转到超时。
    """

    def analyze(self, context, argv):
        if _red_battle_chat(context) or _red_rail_chat(context):
            return (0, 60, 500, 520)
        return None


# 2026-11-12 教训：新版结算页一度被误判为「不接受 adb 触摸」，于是加了
#   mouse_click 自定义动作去抢鼠标点模拟器窗口。实际原因是**坐标估错了**——
#   按看图估的是 (557,577)，真实按钮中心是 (640,635)，点在「本局奖励」横条上。
#   adb 点击一直是有效的。抢鼠标的代码已删除，别再复活：
#   以后凡是「点了没反应」，先量坐标（在 1280x720 原图上做形态学找金色块），
#   不要去动鼠标。

@AgentServer.custom_action("close_chat_panel")
class CloseChatPanel(CustomAction):
    """收起聊天面板：先点面板外水面，不行再点聊天按钮。永远返回 True，失败交给 pipeline。"""

    def run(self, context, argv):
        if time.time() < _red_state.get("chat_quiet", 0):
            return True
        for (x, y), name in ((RED_BATTLE_BLANK, "面板外空白"), (RED_CHAT_BTN, "聊天按钮")):
            try:
                context.tasker.controller.post_click(*_jitter_pt((x, y))).wait()
            except Exception as exc:  # noqa: BLE001
                print(f"[ChatClose] 点 {name} 失败: {exc}")
                continue
            print(f"[ChatClose] 点 {name} ({x},{y})")
            time.sleep(_jitter(1.0))
            if not (_red_battle_chat(context) or _red_rail_chat(context)):
                print("[ChatClose] 聊天面板已收起")
                return True
        # 都点不掉就先消停 60 秒，别整场在战斗画面上反复点
        _red_state["chat_quiet"] = time.time() + 60
        print("[ChatClose] 面板还在，交给后续节点（60 秒内不再试）")
        return True


def _red_blobs(img, roi, min_area=RED_MIN_AREA, max_area=RED_MAX_AREA):
    """在 ROI 内找鲜艳的红色实心小块，返回 [((x,y,w,h), area), ...]，面积从大到小。
    只认「实心、方正」的红块——角标和红包图标都长这样，细长的红线（血条/边框）会被过滤掉。"""
    if img is None:
        return []
    x, y, w, h = [int(v) for v in roi]
    x, y = max(0, x), max(0, y)
    crop = img[y:y + h, x:x + w]
    if crop.size == 0:
        return []
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (0, RED_SAT_MIN, RED_VAL_MIN), (8, 255, 255))
    mask |= cv2.inRange(hsv, (172, RED_SAT_MIN, RED_VAL_MIN), (180, 255, 255))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in cnts:
        area = cv2.contourArea(c)
        if area < min_area or area > max_area:
            continue
        bx, by, bw, bh = cv2.boundingRect(c)
        if bh <= 0 or bw <= 0:
            continue
        ratio = bw / float(bh)
        if ratio < 0.35 or ratio > 2.8:
            continue
        if area / float(bw * bh) < 0.45:   # 实心度不够，多半是描边或文字
            continue
        out.append(((x + bx, y + by, bw, bh), area))
    out.sort(key=lambda it: -it[1])
    return out


@AgentServer.custom_recognition("probe_red_packet")
class ProbeRedPacket(CustomRecognition):
    """战斗界面左下角聊天按钮上是否冒出红包角标"""

    def analyze(self, context, argv):
        param = _param_dict(argv)
        roi = param.get("roi") or list(RED_CHAT_ROI)
        if _red_state["capped"]:
            return None
        if time.time() - _red_state["last"] < RED_COOLDOWN:
            return None
        if param.get("force"):
            # 调试开关：画面里能看到「聊天」两个字就当成有红包，用来验证领取流程
            if any("聊天" in t for t, _ in _all_ocr(context, (0, 470, 150, 100))):
                print("[RedPacket] 强制触发（调试用）")
                return [700, 300, 40, 40]
            return None
        img = _canvas(getattr(argv, "image", None))
        blobs = _red_blobs(
            img,
            roi,
            int(param.get("minArea") or RED_MIN_AREA),
            int(param.get("maxArea") or RED_MAX_AREA),
        )
        for box, area in blobs:
            # 角标是一枚小方块：太大的是立绘/装饰，太扁的是血条
            if not (RED_MIN_SIDE <= box[2] <= RED_MAX_SIDE):
                continue
            if not (RED_MIN_SIDE <= box[3] <= RED_MAX_SIDE):
                continue
            # 同一枚角标刚翻过、里面没红包：安静几分钟再试，别每场战斗都开关一次聊天。
            # 角标位置一变（很可能是真来了新红包）就立刻恢复。
            if time.time() < _red_state["quiet_until"] and tuple(box) == _red_state["quiet_badge"]:
                return None
            print(f"[RedPacket] 聊天按钮红包角标 {box} 面积{area:.0f} → 去抢")
            _red_state["quiet_badge"] = tuple(box)
            return box
        return None


@AgentServer.custom_action("grab_red_packet")
class GrabRedPacket(CustomAction):
    """聊天 → 全部频道 → 公会 → 点击领取 → 拆开 → 关弹窗 → 收起聊天"""

    def _tap(self, context, x, y, what):
        context.tasker.controller.post_click(*_jitter_pt((x, y))).wait()
        print(f"[RedPacket] 点击 {what} @({int(x)},{int(y)})")

    def _click_text(self, context, words, what, roi=None, exclude=()):
        """按文字点按钮。exclude 里的词命中就跳过（避免「领取」点到「点击领取」）。"""
        items = _all_ocr(context) if roi is None else _all_ocr(context, roi)
        for t, b in items:
            if not any(w in t for w in words):
                continue
            if any(x in t for x in exclude):
                continue
            self._tap(context, b[0] + b[2] // 2, b[1] + b[3] // 2, f"{what}（{t}）")
            return True
        return False

    @staticmethod
    def _popup_open(context):
        """红包详情弹窗是否还开着（固定 ROI 里找弹窗特征词，聊天栏不在这一块）。"""
        try:
            for t, _ in _all_ocr(context, RED_POPUP_ROI):
                if any(w in t for w in ("拆开", "立即领取", "开红包", "红包详情", "已领取", "总共")):
                    return True
        except Exception:
            pass
        return False

    def _close_popup(self, context, popup_close):
        """关红包详情弹窗：点 X → 验证 → 没关掉按返回键再试，最多三轮。"""
        for i in range(3):
            self._tap(context, popup_close[0], popup_close[1], f"关红包弹窗（第{i + 1}次）")
            time.sleep(_jitter(0.9))
            if not self._popup_open(context):
                return True
            context.tasker.controller.post_press_key(4).wait()
            time.sleep(_jitter(0.9))
            if not self._popup_open(context):
                print("[RedPacket] 红包弹窗已关闭（返回键兜底）")
                return True
        print("[RedPacket] 警告：红包弹窗可能还开着，收聊天时再剥一次")
        return False

    def _close_chat(self, context, collapse, tries=3):
        """收起聊天面板：点「<」→ 验证 → 没关掉再点 → 还不行按返回键兜底。

        收到抢红包上线提示来抢完后，面板必须自动关干净，
        否则一直挡着战斗画面，后续节点全识别不了。
        第一格先验证「面板是否真开着」——没开就什么都不点，
        （以前没开也去点 (707,340)，那一下会点到战斗画面上）。
        """
        pop_tries = 0
        for i in range(tries):
            if not _red_chat_open(context):
                if i:
                    print(f"[RedPacket] 聊天面板已关闭（第 {i} 次尝试后）")
                return True
            # 战斗内的「快捷短语」版聊天：没有收起箭头、没有 X、不吃返回键，
            # 只有点面板外的战斗空白才收得起来（2026-11-07 08:11 实测）。
            if _red_battle_chat(context) or _red_rail_chat(context):
                print("[RedPacket] 战斗内聊天面板 → 点面板外空白收起")
                self._tap(context, RED_BATTLE_BLANK[0], RED_BATTLE_BLANK[1], "点面板外空白")
                time.sleep(_jitter(1.0))
                if not _red_chat_open(context):
                    print("[RedPacket] 聊天面板已关闭（点空白）")
                    return True
                continue
            # 有弹窗压在聊天上面时，点收起会被弹窗吃掉——先剥弹窗。
            # 但「弹窗」是看图猜的，会误判：2026-11-01 00:20 那场连续 3 次都说
            # 「还压着红包弹窗」，返回键按了 3 下、收起一次都没点，聊天一直开着挡战斗。
            # 所以最多信两次，第三次不管它，直接点收起。
            if pop_tries < 2 and self._popup_open(context):
                pop_tries += 1
                print("[RedPacket] 聊天上面还压着红包弹窗，先按返回键剥掉")
                context.tasker.controller.post_press_key(4).wait()
                time.sleep(_jitter(0.9))
                continue
            self._tap(context, collapse[0], collapse[1], f"收起聊天（第{i + 1}次）")
            time.sleep(_jitter(1.0))
            if not _red_chat_open(context):
                print("[RedPacket] 聊天面板已关闭")
                return True
            try:
                context.tasker.controller.post_press_key(4).wait()   # 安卓返回键兜底
                print("[RedPacket] 点收起没关掉，补按返回键")
            except Exception:
                pass
            time.sleep(_jitter(0.9))
        still = _red_chat_open(context)
        if not still:
            print("[RedPacket] 聊天面板已关闭")
            return True
        # 战斗内聊天面板：再点一次空白；还收不起来就认输，**绝不再去点画面里的坐标**
        # （那几下全落在战斗画面上，只会把牌桌点乱 → 掉临时战斗 → 中止）。
        if _red_battle_chat(context) or _red_rail_chat(context):
            self._tap(context, RED_BATTLE_BLANK[0], RED_BATTLE_BLANK[1], "点面板外空白（补一次）")
            time.sleep(_jitter(1.2))
            if not _red_chat_open(context):
                print("[RedPacket] 聊天面板已关闭（点空白补一次）")
                return True
            print("[RedPacket] 战斗内聊天面板收不起来 → 静音 5 分钟，别整场反复开关聊天")
            _red_state["quiet_until"] = time.time() + RED_QUIET
            _red_state["quiet_badge"] = None
            return False
        # 2026-11-01 实机（v2.7.3）：公会频道下弹出的「N封待领取」红包列表**没有「<」收起箭头**，
        # 点 (707,340) 全落在消息行上、返回键也剥不掉 → 面板一直压着左上角「第N轮」，
        # 战斗内接续的 OCR 认不到 → 掉进临时战斗 → 20 秒超时「流程未走通」。
        # 这个面板右上角自己有个小 X（OCR 实测 (852,116) 26x25，中心 865,128），点它才关得掉。
        for name, pt in (("面板X", RED_POPUP_CLOSE), ("OCR-X", self._find_close_x(context))):
            if not pt:
                continue
            self._tap(context, pt[0], pt[1], f"关聊天（{name}）")
            time.sleep(_jitter(1.0))
            if not _red_chat_open(context):
                print("[RedPacket] 聊天面板已关闭（面板自己的 X）")
                return True
        # 2026-11-07 23:20 实机：地图/结算页的公会聊天面板（左侧 综合/系统/东汉/公会/模式/房间）
        # 既没有「<」也没有面板 X，返回键也剥不掉 → 一直盖住左上角「第N轮」，
        # 「战斗内接续」认不到 → 掉进临时战斗、那个节点又在 next 队尾超时 → 整轮停摆。
        # 补两条：再点一次聊天按钮切换、点面板外空白。
        for name, pt in (("聊天按钮切换", RED_CHAT_BTN), ("面板外空白", RED_BATTLE_BLANK)):
            self._tap(context, pt[0], pt[1], f"关聊天（{name}）")
            time.sleep(_jitter(1.0))
            if not _red_chat_open(context):
                print(f"[RedPacket] 聊天面板已关闭（{name}）")
                return True
        print("[RedPacket] 警告：聊天面板疑似还开着，下个节点前会再验一次")
        return False

    @staticmethod
    def _find_close_x(context):
        """在左侧面板区域里找那个单独的小「X」——不同聊天/列表面板的关闭钮位置不一样，
        但 OCR 都能把它认成一个单独的 X 字符，比写死坐标稳。"""
        best = None
        for t, b in _all_ocr(context):
            if t.strip().upper() not in ("X", "×", "✕"):
                continue
            cx, cy = b[0] + b[2] // 2, b[1] + b[3] // 2
            if cx > 1000 or cy > 300 or b[2] > 60:
                continue
            if best is None or cx > best[0]:      # 取最靠右的那个（面板的关闭钮在右上角）
                best = (cx, cy)
        return best

    @staticmethod
    def _screen_kind(context):
        """当前画面属于哪一类：battle（战斗中）/ settle（结算/胜利页）/ other（地图、主城、各种弹窗）。

        2026-10-31 实机教训：主城左下角那块红布料会被认成红包角标，
        机器人就拿着「聊天」和「频道」的坐标去盲点主城，几下把千里跑点没了，
        之后所有节点都匹配不上，报 `最后卡在：抢红包`。
        所以抢之前必须先确认自己真的还在战斗里，不然一律不点。
        """
        try:
            texts = [t for t, _ in _all_ocr(context)]
        except Exception:
            return "other"
        joined = "".join(texts)
        # 注意：战斗中的「离开中…点击取消离开状态」是托管状态提示，不能当成结算页
        # 2026-11-12 版本更新：结算页标题从「胜利」改成「完胜」，右侧写着「本局战绩」，
        # 底部按钮是「确定」——这几个词都要算结算页，否则抢红包会拿着战斗坐标去点结算页。
        if any(w in joined for w in ("胜利", "完胜", "本局战绩", "失败", "点击空白")):
            return "settle"
        if any(w in joined for w in ("托管", "回合", "手牌", "第", "结束回合", "离开中")):
            return "battle"
        return "other"

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _param_dict(argv)
        chat = tuple(param.get("chatPoint") or RED_CHAT_BTN)
        collapse = tuple(param.get("collapsePoint") or RED_COLLAPSE)
        popup_close = tuple(param.get("popupClose") or RED_POPUP_CLOSE)
        print("[RedPacket] 开始抢红包")

        # 0. 先确认还在战斗里（角标可能是主城/结算页的红色像素误判）
        kind = self._screen_kind(context)
        if kind != "battle":
            # 万一是「聊天面板压在别的界面上」，按一次返回键把它剥掉，绝不去点坐标
            if _red_chat_open(context):
                print("[RedPacket] 不在战斗界面且聊天面板开着，按返回键收起")
                try:
                    context.tasker.controller.post_press_key(4).wait()
                    time.sleep(_jitter(0.8))
                except Exception:
                    pass
            print(f"[RedPacket] 当前不是战斗界面（{kind}），这次不抢，交回给后续节点")
            _red_state["quiet_until"] = time.time() + RED_QUIET
            _red_state["quiet_badge"] = None
            return True

        _red_state["last"] = time.time()

        # 1. 打开聊天
        self._tap(context, chat[0], chat[1], "聊天按钮")
        time.sleep(_jitter(1.2))

        # 误触保护：面板没真打开就直接退出，别打断战斗
        if not _red_chat_open(context) and not any(
                ("公会" in t) or ("频道" in t) or ("综合" in t) or ("系统" in t)
                for t, _ in _all_ocr(context)):
            print("[RedPacket] 没打开聊天面板（大概是误判红色块），退出")
            return True

        # 2. 展开频道列表 → 3. 进公会
        if self._click_text(context, ("全部频道", "全部"), "频道列表", roi=RED_TAB_ROI):
            time.sleep(_jitter(1.0))
        if not self._click_text(context, ("公会",), "公会频道", roi=RED_RAIL_ROI):
            print("[RedPacket] 没看到「公会」，本次放弃")
            self._close_chat(context, collapse)
            return True
        time.sleep(_jitter(1.5))

        # 4. 有「N封待领取」横幅先点一下，把红包消息顶到可见处
        if self._click_text(context, ("待领取",), "待领取横幅", roi=RED_LIST_ROI):
            time.sleep(_jitter(1.5))

        # 5. 逐个点「点击领取」
        claimed = 0
        done = set()
        for _ in range(3):
            entry = None
            for t, b in _all_ocr(context, RED_LIST_ROI):
                if "点击领取" not in t:
                    continue
                key = (b[0] // 80, b[1] // 80)
                if key in done:
                    continue
                done.add(key)
                entry = (t, b)
                break
            if entry is None:
                print("[RedPacket] 聊天里没有可点的红包了")
                break
            self._tap(context, entry[1][0] + entry[1][2] // 2,
                      entry[1][1] + entry[1][3] // 2, f"红包（{entry[0]}）")
            time.sleep(_jitter(0.9))
            # 点完立刻看一眼：可能是「已达今日领取上限」的飘字，也可能是红包详情窗
            screen = _all_ocr(context)
            if any("上限" in t for t, _ in screen):
                print("[RedPacket] 收到抢红包上限提示 → 关闭抢红包任务（今天不再触发，重启程序才恢复）")
                _red_state["capped"] = True
                break
            open_box = next(((t, b) for t, b in screen
                             if any(w in t for w in ("拆开", "立即领取", "开红包"))), None)
            popup_open = False
            if open_box:
                self._tap(context, open_box[1][0] + open_box[1][2] // 2,
                          open_box[1][1] + open_box[1][3] // 2, f"拆红包（{open_box[0]}）")
                claimed += 1
                popup_open = True
                print("[RedPacket] 已领取一个红包")
                time.sleep(_jitter(1.3))
            elif any(("已领取" in t) or ("总共" in t) or ("碎银" in t) for t, _ in screen):
                print("[RedPacket] 这个红包已经抢完了（只弹了详情）")
                popup_open = True
            else:
                print("[RedPacket] 点红包后没看到弹窗，先当没抢到")
            # 只要确认弹了窗就无条件关干净（2026-10-31 实机踩坑：原来关之前还要
            # 再 OCR 复核一次，复核没认出来弹窗就留着，把收起聊天/返回键全挡住，
            # 任务直接断链）。点 X → 验证 → 返回键兜底。
            if popup_open:
                self._close_popup(context, popup_close)

        if claimed:
            print(f"[RedPacket] 本次领到 {claimed} 个红包")
        else:
            print("[RedPacket] 本次没领到新红包")
            # 角标亮着却没有可领的红包：记住这枚角标，接下来几分钟不再反复开关聊天
            _red_state["quiet_until"] = time.time() + RED_QUIET
        # 抢完（或抢完没抢到）都必须把聊天面板关干净，别挡住后面的战斗
        self._close_chat(context, collapse)
        return True
