"""agent 模块 10_gongxing_guiyin（由 main.py 顺序加载；同命名空间，直接使用 main 的全局量）。
源码来源：原 agent/main.py 行 14289-16204。新增功能请新建文件，勿改已有文件名/序号。
"""



# ==================== 龚行天罚：极限刷局（2026-11-21 用户口径） ====================
# 主城 → 战役 → 龚行天罚 → 创建房间 → 极限 → 创建房间 → 灵智
#   → 更换伙伴（二号位年年、三号位傀儡子）→ 开始 → 选「陆」标签武将
#   → 取消换手牌 → 托管 → 结算 → 回房再来
#
# 坐标一律 canvas 1280x720（实测来源：960x540 截图 × 1.3333）。
# 面板类界面（创建房间、更换伙伴）在弹窗里，tab/按钮位置和主页面不一样，别混用。
class TianFa:
    # ---- 难度 tab：主页面 vs 创建房间弹窗，两套坐标 ----
    TAB_HOME = {"普通": (170, 204), "挑战": (170, 300), "极限": (170, 400)}
    TAB_PANEL = {"普通": (235, 240), "挑战": (235, 337), "极限": (236, 437)}

    BTN_CREATE_HOME = (1101, 633)      # 主页面底部「创建房间」
    BTN_CREATE_PANEL = (844, 571)      # 弹窗底部「创建房间」（确认）
    PANEL_CLOSE = (1096, 112)          # 弹窗右上 X

    BTN_LINGZHI = (1144, 151)          # 房间右上「灵智」（点了自动补满灵智队友）
    BTN_PARTNER = (993, 620)           # 房间右下「更换伙伴」——只在**没开亲率**时对得上
    BTN_START = (1168, 607)            # 房间右下「开始」
    BTN_QINLV = (603, 461)             # 创建房间弹窗：亲率武将勾选框（只有普通/挑战有）

    # ★ 2026-12-04：勾了亲率以后房间底部会多一个「亲率武将」按钮，把「更换伙伴」往左挤约 80px
    #   → 死坐标 BTN_PARTNER(993,620) 正好落在亲率按钮上，换伙伴点不动、年年放不上 1 号位。
    #   底部这两个按钮一律 OCR 定位（见 _tf_room_btn），找不到才退回死坐标。
    ROOM_BTN_ROI = (780, 585, 460, 95)   # 房间底部「更换伙伴 / 亲率武将」那一行

    # ---- 「亲率武将」面板（2026-12-04 实机走通）----
    # 房间页点「亲率武将」→ 3 张亲率卡（1/2/3 号位）→ 点一张卡从底部名册挑人 → 下拉收名册 → 保存
    QINLV_CARDS = (407, 607, 807)        # 三张卡中心 canvas x（y 统一 327）
    QINLV_CARD_Y = 327
    QINLV_SAVE = (537, 505)              # 面板底部「保存」（名册展开时被盖住，要先下拉收起）
    QINLV_CLOSE = (920, 193)             # 面板右上 X
    QINLV_TITLE_ROI = (430, 150, 420, 60)      # 面板标题「亲率武将」
    QINLV_HINT_ROI = (330, 355, 620, 40)       # 「消耗1点统率可以在游戏选将阶段选择亲率武将」
    # ---- 统率 / 虎符（2026-12-04 挖出的根因）----
    # 亲率卡只是「配置」，选将阶段每选一次要扣 1 点统率；统率靠虎符 1:1 换（上限 5）。
    # 统率 0 的时候卡配得再对，选将阶段也点不出亲率 → 游戏随机给将（用户看到的「不能选」）。
    QINLV_TS_ROI = (1100, 70, 145, 34)         # 面板右上「统率 0/5」
    QINLV_TS_PLUS = (1211, 86)                 # 「统率 x/5」右边的加号 → 弹虎符兑换框
    QINLV_HUFU_TITLE_ROI = (560, 160, 200, 50)  # 兑换框标题「提示」
    QINLV_HUFU_TEXT_ROI = (540, 245, 380, 90)   # 「消耗1个虎符可以获得1点统率值…」
    QINLV_HUFU_MIN = (501, 445)                # 「最小」
    QINLV_HUFU_MAX = (778, 445)                # 「最大」
    QINLV_HUFU_OK = (504, 496)                 # 「确定」
    QINLV_HUFU_CANCEL = (773, 496)             # 「取消」
    # 名册（「选择亲率武将」）：14 列 × 2 行可见，头像 56x56、列距 79、行距 83
    QINLV_GRID_X0, QINLV_GRID_DX, QINLV_GRID_N = 117, 79, 14
    QINLV_GRID_Y = (544, 627)                  # 两行头像中心 y
    QINLV_GRID_ROI = (40, 505, 1220, 175)      # 名册两行（名字在头像下方，横排，能 OCR）

    # 伙伴面板左侧三个槽位按钮（实测中心：一号位 y≈200、二号位 y≈254、三号位 y≈309）
    SLOT = {1: (300, 200), 2: (300, 254), 3: (300, 309)}
    PET_ALIAS = {"年年": ("年年", "黄毛", "年兽"), "傀儡子": ("傀儡子", "傀儡"),
                 "混沌": ("混沌", "糊涂蛋"), "九尾": ("九尾", "漩涡鸣人"),
                 "麒麟": ("麒麟", "腻哥腻哥腻")}
    # 伙伴网格（2026-11-22 实测：头像方块 56x56，列距 74、行距 77）
    # 旧值按 58.5 的列距推，第 4 列起就点空了 → 永远认到默认那只，白点「确定」。
    # 注意：类体里的推导式拿不到类变量，这里必须写死。
    PET_COLS = (429, 503, 577, 651, 725)
    PET_ROWS = (213, 290, 360)
    PET_CELLS = (
        (429, 213), (503, 213), (577, 213), (651, 213), (725, 213),
        (429, 290), (503, 290), (577, 290), (651, 290), (725, 290),
        (429, 360),
    )   # 共 11 只，第三行只有 1 只
    PET_NAME_ROI = (790, 155, 300, 90)   # 伙伴面板右侧名字区（名字 + 命盘等级那一块）
    OK_TEXT_ROI = (640, 520, 175, 42)    # 面板底部按钮文字：「确定」能点，「替换」不能点
    PARTNER_OK = (722, 540)              # 伙伴面板「确定」
    PARTNER_CLOSE = (1058, 133)          # 伙伴面板右上 X

    PICK_CARDS = [(157, 187), (313, 187), (157, 353), (313, 353)]   # 选将：我方 4 张卡
    PICK_OK = (237, 451)                # 选将左下「确定」

    FLOWER = (1220, 80)                 # 战斗右上花形菜单
    TUOGUAN = (1220, 160)               # 花菜单里的「托管」
    TUOGUAN_HINT = (430, 545, 520, 95)   # 「托管中...点击取消托管」提示

    NOTICE_ROI = (600, 300, 460, 200)    # 战斗内技能询问弹窗（确定/取消）


# 天罚回合内的临时状态（进程级，别写文件）
_tf_state = {"tg_on": False, "tg_ts": 0.0, "pick_done": False}


def _tf_tap(context, pt, delay=0.9):
    context.tasker.controller.post_click(*_jitter_pt(pt)).wait()
    time.sleep(_jitter(delay))


def _tf_text(context, roi, zoom=300):
    return "".join(t for t, _ in _ocr_up(context, roi, zoom_h=zoom) or [])


def _tf_param(argv):
    try:
        p = getattr(argv, "custom_action_param", None)
        if p is None:
            p = getattr(argv, "custom_recognition_param", None)
        if isinstance(p, str):
            p = json.loads(p) if p.strip() else {}
        return p or {}
    except Exception:
        return {}


# ---------- 伙伴头像模板（resource/pet/*.png，56x56） ----------
# 2026-11-22：绝不再「逐格盲点」。用户在面板里点一只已装备的伙伴会立刻换位/顶掉，
# 盲扫 11 格就是「所有伙伴被取消」的元凶。改成按图找格子，找不到就不动。
_PET_TMPL = {}


def _tf_pet_templates():
    if _PET_TMPL:
        return _PET_TMPL
    base = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                         "..", "resource", "pet"))
    try:
        files = glob.glob(os.path.join(base, "*.png"))
    except Exception:
        files = []
    for f in files:
        name = os.path.splitext(os.path.basename(f))[0]
        try:
            img = cv2.imdecode(np.fromfile(f, np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                _PET_TMPL[name] = cv2.resize(img, (56, 56))
        except Exception as e:  # noqa: BLE001
            print(f"[TianFa] 伙伴模板读不了 {f}: {e}")
    return _PET_TMPL


def _tf_ncc(a, b):
    a = a.astype(np.float32)
    b = b.astype(np.float32)
    a = (a - a.mean()) / (a.std() + 1e-6)
    b = (b - b.mean()) / (b.std() + 1e-6)
    return float((a * b).mean())


def _tf_find_pet(context, want, img=None):
    """在伙伴网格里按头像找 want，返回格位坐标；找不到返回 None。

    只认分数最高且领先第二名 0.1 以上的那一格，模棱两可就放弃——
    宁可不换，也不能点错格子把别的槽位伙伴顶掉。
    """
    aliases = TianFa.PET_ALIAS.get(want, (want,))
    tmpls = [t for k, t in _tf_pet_templates().items()
             if any(a in k or k in a for a in aliases)]
    if not tmpls:
        return None
    if img is None:
        img = _grab(context)
        if img is None:
            return None
    img = _canvas(img)
    if img is None:
        return None
    scores = []
    for pt in TianFa.PET_CELLS:
        x, y = pt
        crop = img[max(0, y - 28):y + 28, max(0, x - 28):x + 28]
        if crop.shape[0] != 56 or crop.shape[1] != 56:
            continue
        scores.append((max(_tf_ncc(crop, t) for t in tmpls), pt))
    if len(scores) < 2:
        return None
    scores.sort(key=lambda s: s[0], reverse=True)
    top, second = scores[0], scores[1]
    print(f"[TianFa] 找「{want}」：最高 {top[0]:.2f} {top[1]}，次高 {second[0]:.2f}  {second[1]}")
    if top[0] < 0.5 or top[0] - second[0] < 0.10:
        return None
    return top[1]


def _tf_std_pet(raw):
    """把面板读到的「命盘等级64级糊涂蛋」变成标准名「混沌」；认不出就返回去掉前缀的原串。"""
    txt = (raw or "").replace(" ", "")
    for k, als in TianFa.PET_ALIAS.items():
        if k in txt or any(a in txt for a in als):
            return k
    idx = txt.rfind("级")
    name = txt[idx + 1:] if idx >= 0 else txt
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fa5]", "", name)


def _tf_slot_now(context):
    """当前高亮的是哪个槽位按钮（金色 r-b≈+95，未选中的青灰 r-b≈-22）。"""
    img = _grab(context)
    if img is None:
        return None
    img = _canvas(img)
    if img is None:
        return None
    best = (-999, None)
    for slot, (x, y) in TianFa.SLOT.items():
        patch = img[max(0, y - 18):y + 18, max(0, x - 55):x + 55]
        if patch.size == 0:
            continue
        b, _g, r = patch.mean(axis=(0, 1))
        if r - b > best[0]:
            best = (r - b, slot)
    return best[1] if best[0] > 40 else None


# 上次找到的格位（网格会重排，所以每次点开还要读名字复核，对了才用）
_PET_POS_PATH = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                              "..", "resource", "tianfa_pet_pos.json"))
_PET_POS = None


def _tf_pos_load():
    global _PET_POS
    if _PET_POS is None:
        try:
            with open(_PET_POS_PATH, encoding="utf-8") as f:
                _PET_POS = json.load(f)
        except Exception:
            _PET_POS = {}
    return _PET_POS


def _tf_pos_get(want):
    pos = _tf_pos_load().get(want)
    if isinstance(pos, list) and len(pos) == 2:
        return (int(pos[0]), int(pos[1]))
    return None


def _tf_pos_set(want, pt):
    _tf_pos_load()[want] = [int(pt[0]), int(pt[1])]
    try:
        with open(_PET_POS_PATH, "w", encoding="utf-8") as f:
            json.dump(_PET_POS, f, ensure_ascii=False, indent=2)
    except Exception as e:  # noqa: BLE001
        print(f"[TianFa] 伙伴位置记不下来: {e}")


@AgentServer.custom_recognition("tianfa_probe_pick")
class TfProbePick(CustomRecognition):
    """选将界面：左上角标题「武将选择」。"""

    def analyze(self, context, argv):
        txt = _tf_text(context, (30, 40, 260, 60), 220)
        if "武将选择" in txt or "选择本局" in _tf_text(context, (400, 480, 500, 60), 220):
            return [1, 1, 1, 1]
        return None


@AgentServer.custom_recognition("tianfa_probe_room")
class TfProbeRoom(CustomRecognition):
    """房间页：右下「更换伙伴」+「开始」。"""

    def analyze(self, context, argv):
        # ★ 2026-12-04：勾了亲率后房间底部多一个「亲率武将」，把「更换伙伴」往左挤到
        #   canvas x≈880，旧 ROI(930..1190) 正好把它切掉 → 房间页认不出来，任务报「流程未走通」。
        txt = _tf_text(context, (790, 580, 470, 95), 240).replace(" ", "")
        if "更换伙伴" in txt or "亲率武将" in txt:
            return [1, 1, 1, 1]
        return None


@AgentServer.custom_recognition("tianfa_probe_qinlv_hero")
class TfProbeQinlvHero(CustomRecognition):
    """房间页（底部有「亲率武将」按钮）且这次要亲率 → 命中一次，去选亲率武将。"""

    def analyze(self, context, argv):
        p = _tf_param(argv)
        if str(p.get("qinlv", "")).strip().lower() not in ("true", "1", "yes"):
            return None
        want = (p.get("hero") or "").strip()
        if not want or "{" in want:
            return None
        if _tf_state.get("qinlv_hero_done") == want:
            return None
        if _tf_state.get("qinlv_hero_tried") == want:
            return None
        if _tf_room_btn(context, "亲率武将") is None:
            return None
        return [1, 1, 1, 1]


@AgentServer.custom_recognition("tianfa_probe_battle")
class TfProbeBattle(CustomRecognition):
    """战斗中：左上「第 1 轮」。"""

    def analyze(self, context, argv):
        txt = _tf_text(context, (30, 45, 190, 60), 240)
        if "轮" in txt:
            return [1, 1, 1, 1]
        return None


# ---------- 选将界面的「亲率武将」入口（2026-12-04 用户口径）----------
# ★ 房间页那个「亲率武将」是**编辑**（配 1/2/3 号位亲率卡 + 宠物）；
#   开始游戏后的选将界面底部还有一个「亲率武将」，那个才是**选择**，
#   点开是「三格亲率卡面板（第一格 = 房间配的 1 号位）」+「确认」。
#   实测链路：亲率武将 → 点第一格卡 → 弹出「武将选择」小窗（点第一张卡 + 确定，连着弹就接着选）
#   → 回三格面板点「确认」→ 游戏提示「已完成武将选择，不可更换」→ 等队友 → 开局。
TF_PICK_QINLV_BTN = (403, 426)       # 选将界面底部「亲率武将」
TF_PICK_QINLV_CARD1 = (519, 233)     # 三格面板第一格亲率卡
TF_PICK_QINLV_OK = (687, 375)        # 三格面板「确认」
TF_PICK_QINLV_OK_ROI = (630, 350, 110, 55)
TF_PICK_SUB_TITLE = (570, 165, 150, 45)   # 小窗标题「武将选择」
TF_PICK_SUB_CARD1 = (440, 287)       # 小窗第一张卡
TF_PICK_SUB_OK = (490, 500)          # 小窗「确定」


def _tf_on_pick_screen(context):
    txt = _tf_text(context, (30, 40, 260, 60), 220)
    if "武将选择" in txt:
        return True
    return "选择本局" in _tf_text(context, (400, 480, 500, 60), 220)


@AgentServer.custom_recognition("tianfa_probe_qinlv_pick")
class TfProbeQinlvPick(CustomRecognition):
    """选将界面 + 开了亲率 + 这一局还没选过 → 命中一次。"""

    def analyze(self, context, argv):
        p = _tf_param(argv)
        if str(p.get("qinlv", "")).strip().lower() not in ("true", "1", "yes"):
            return None
        hero = (p.get("hero") or "").strip()
        if not hero or "{" in hero:
            return None
        if _tf_state.get("pick_qinlv_done") == hero:
            return None
        if _tf_on_pick_screen(context):
            return [1, 1, 1, 1]
        return None


@AgentServer.custom_action("tianfa_qinlv_pick")
class TfQinlvPick(CustomAction):
    """选将界面：亲率武将 → 第一格卡 → 小窗连着选 → 确认。"""

    def run(self, context, argv):
        p = _tf_param(argv)
        hero = (p.get("hero") or "").strip()
        if not hero or "{" in hero:
            return True
        if _tf_state.get("pick_qinlv_done") == hero:
            return True
        _tf_tap(context, TF_PICK_QINLV_BTN, 1.3)
        open_panel = "确认" in _tf_text(context, TF_PICK_QINLV_OK_ROI, 260)
        if not open_panel:
            print("[TianFa] 选将界面没看到亲率三格面板（可能极限难度没有），跳过")
            _tf_state["pick_qinlv_done"] = hero
            return True
        _tf_tap(context, TF_PICK_QINLV_CARD1, 1.0)
        for _ in range(4):
            if "武将选择" not in _tf_text(context, TF_PICK_SUB_TITLE, 260):
                break
            _tf_tap(context, TF_PICK_SUB_CARD1, 0.6)
            _tf_tap(context, TF_PICK_SUB_OK, 0.8)
        if "确认" in _tf_text(context, TF_PICK_QINLV_OK_ROI, 260):
            _tf_tap(context, TF_PICK_QINLV_OK, 1.2)
            print(f"[TianFa] 选将界面已选亲率（1 号位 {hero}）并点了确认")
        else:
            print("[TianFa] 亲率面板确认按钮没认到，先不动（保持原样）")
        _tf_state["pick_qinlv_done"] = hero
        _tf_state["pick_done"] = True     # 游戏已「不可更换」，后面选将节点不要再点
        return True


@AgentServer.custom_action("tianfa_pick_hero")
class TfPickHero(CustomAction):
    """选将：优先挑名字里带「陆」的卡，认不出来就点第一张（用户的极限定式）。

    选将界面有进度条，拖久了会被系统随机选走，所以这里只做一次轻量 OCR。
    """

    def run(self, context, argv):
        # 2026-11-21 用户口径：「不用管标签，就正常选将」→ 默认直接点第一张，
        # 不做 OCR（选将界面有进度条，拖久了会被系统随机选走）。
        # 只有参数里真填了武将名（非空、非"任意"）才去认卡面文字。
        if _tf_state.get("pick_done"):
            return True
        # ★ 调试：把选将界面整屏存下来（认「亲率」入口要用），存在 pick_hold.txt 时先停 14 秒
        try:
            _dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "tmp")
            os.makedirs(_dir, exist_ok=True)
            _img = context.tasker.controller.post_screencap().wait().get()
            cv2.imencode(".jpg", _img, [int(cv2.IMWRITE_JPEG_QUALITY), 92])[1].tofile(
                os.path.join(_dir, "pick_cap.jpg"))
            _hold = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agent", "pick_hold.txt")
            if os.path.isfile(_hold):
                try:
                    _sec = int((open(_hold, encoding="utf-8").read() or "60").strip() or 60)
                except Exception:
                    _sec = 60
                print(f"[TianFa] 选将界面已存图，停 {_sec} 秒等人工看")
                time.sleep(_sec)
        except Exception as _e:
            print(f"[TianFa] 选将存图失败: {_e}")
        p = _tf_param(argv)
        label = (p.get("label") or "").strip()
        if "{" in label:          # 占位符没被替换（studio 没传值）→ 当作留空
            label = ""
        hit = None
        if label and label not in ("*", "任意", "随便", "0"):
            try:
                for pt in TianFa.PICK_CARDS:
                    x, y = pt
                    txt = _tf_text(context, (x - 45, y - 75, 90, 150), 480).replace(" ", "")
                    if txt and label in txt:
                        hit = pt
                        print(f"[TianFa] 选将命中「{label}」：{txt}")
                        break
            except Exception as e:
                print(f"[TianFa] 选将 OCR 异常: {e}")
        if hit is None:
            hit = TianFa.PICK_CARDS[0]
            print("[TianFa] 选将：直接点第一张")
        _tf_tap(context, hit, 0.6)
        _tf_tap(context, TianFa.PICK_OK, 1.1)
        _tf_state["pick_done"] = True
        return True


# ---------- 亲率武将（2026-12-04 用户要求）----------
# 极限难度弹窗里没有「亲率武将」这一行；挑战 / 普通有。
# ★ 必须读勾选框状态再决定点不点：游戏会记住上一次的选择，闭眼点一下会把**已经勾上的取消掉**，
#   「勾亲率」就变成「取消亲率」。看不懂状态就一律不动（不盲点）。
TF_QINLV_ROI = (600, 395, 400, 62)       # 弹窗里「亲率武将」整行（文字 864..932 + 左边方框）
TF_QINLV_TEXT = "亲率武将"
# ★ 2026-12-04 用 rapidocr 量过：文字框 canvas (864,410,68,17)，方框实测 canvas (837,410,20,20)。
#   旧值 (46,6,34,30) 算出 (818,416) → 中心 (835,431) 正好落在方框**左下角外面**，
#   点了不勾（用户看到的「亲率武将点不上」）。改成 (27,0,24,24) → 方框 (837,410) 中心 (849,422)。
TF_QINLV_BOX_OFF = (27, 0, 24, 24)
TF_QINLV_ON = 0.18                        # 框内「亮且有彩」像素占比超过它 = 已勾
TF_QINLV_NOTE = {"warned": False, "last": None}


def _tf_qinlv_box(text_box):
    x, y, _w, _h = text_box
    dx, dy, bw, bh = TF_QINLV_BOX_OFF
    return (max(0, int(x - dx)), max(0, int(y + dy)), int(bw), int(bh))


def _tf_box_bright(img, box):
    """勾选框内「亮且有彩」的像素占比（勾上是金/绿，空框是暗灰）。取不到图返回 None。"""
    if img is None:
        return None
    x, y, w, h = [int(v) for v in box]
    crop = img[y:y + h, x:x + w]
    if crop.size == 0:
        return None
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    sat, val = hsv[:, :, 1], hsv[:, :, 2]
    return float(((val > 150) & (sat > 60)).mean())


def _tf_qinlv_probe(context):
    """→ (文字在不在, 勾选框矩形, 框内亮色占比)"""
    hits = _ocr_up(context, TF_QINLV_ROI, zoom_h=280)
    box = None
    for t, b in hits:
        if TF_QINLV_TEXT in t:
            box = b
            break
    if box is None:
        return (False, None, None)
    bb = _tf_qinlv_box(box)
    return (True, bb, _tf_box_bright(_gx_frame(context), bb))


@AgentServer.custom_recognition("tianfa_probe_qinlv")
class TfProbeQinlv(CustomRecognition):
    """创建房间弹窗里「亲率武将」要不要勾。

    返回命中框 = 去点一下；返回 None = 什么都不做（开关关着 / 极限难度 / 已经勾着）。
    """

    def analyze(self, context, argv):
        p = _tf_param(argv)
        want = str(p.get("qinlv", "")).strip().lower() in ("true", "1", "yes")
        diff = (p.get("difficulty") or "").strip()
        if not want:
            return None
        if diff == "极限":
            if not TF_QINLV_NOTE["warned"]:
                TF_QINLV_NOTE["warned"] = True
                print("[TianFa] 极限难度没有亲率武将，跳过（想亲率就用挑战/普通）")
            return None
        ok, box, bright = _tf_qinlv_probe(context)
        if not ok:
            return None
        if bright is None:
            print("[TianFa] 亲率勾选框读不到，保持原样（不盲点）")
            return None
        if bright > TF_QINLV_ON:
            if TF_QINLV_NOTE["last"] != "on":
                TF_QINLV_NOTE["last"] = "on"
                print(f"[TianFa] 亲率武将已经是勾上的（亮 {bright:.2f}），不动")
            return None
        TF_QINLV_NOTE["last"] = "off"
        print(f"[TianFa] 亲率武将未勾（亮 {bright:.2f}），去勾上")
        return [int(v) for v in box]


@AgentServer.custom_action("tianfa_qinlv")
class TfQinlv(CustomAction):
    """点一下亲率勾选框，然后复核一次。已经勾着就绝不点。"""

    def run(self, context, argv):
        ok, box, bright = _tf_qinlv_probe(context)
        if not ok or box is None:
            return True
        if bright is not None and bright > TF_QINLV_ON:
            return True
        x, y, w, h = box
        context.tasker.controller.post_click(*_jitter_pt((x + w // 2, y + h // 2))).wait()
        time.sleep(_jitter(0.9))
        ok2, _, bright2 = _tf_qinlv_probe(context)
        if ok2 and bright2 is not None:
            if bright2 > TF_QINLV_ON:
                print(f"[TianFa] 亲率武将已勾上（亮 {bright2:.2f}）")
            else:
                print(f"[TianFa] 亲率武将点了没勾上（亮 {bright2:.2f}），下一轮再看")
        return True


def _tf_room_btn(context, want):
    """房间页底部按钮（更换伙伴 / 亲率武将 / 开始）真实位置 —— OCR 定位，找不到返回 None。

    2026-12-04 用户报「亲率武将不能选」时挖出来的坑：勾了亲率以后底部多出一个
    「亲率武将」按钮，把「更换伙伴」往左挤了 ~80px，死坐标 BTN_PARTNER 就点到亲率上了。
    这一行只有两个字样，OCR 稳定，直接按文字找中心点最省事。
    """
    hits = _ocr_up(context, TianFa.ROOM_BTN_ROI, zoom_h=260) or []
    for t, b in hits:
        if want in t.replace(" ", ""):
            x, y, w, h = b
            return (x + w // 2, y + h // 2)
    return None


@AgentServer.custom_action("tianfa_qinlv_hero")
class TfQinlvHero(CustomAction):
    """房间页「亲率武将」：点进面板 → 第 1 张卡 → 名册里挑指定武将 → 收起名册 → 保存。

    ★ 2026-12-04 实机走通的流程（普通/挑战才有，极限没有这个按钮）：
        房间页底部「亲率武将」→ 三张亲率卡（各占 1 点统率）→ 点第 1 张卡
        → 底部弹出「选择亲率武将」名册（朝代页签 + 14 列 × 2 行）
        → 点中目标 → **把名册往下拉收起**（不收起来「保存」被盖住，点不到）
        → 点「保存」。
      坑：同一张卡再点一次会重新展开名册并回到「全部」页签，所以只用「下拉」收。
    """

    def _panel_ready(self, context):
        t = _tf_text(context, TianFa.QINLV_TITLE_ROI, 280).replace(" ", "")
        h = _tf_text(context, TianFa.QINLV_HINT_ROI, 260).replace(" ", "")
        return ("亲率武将" in t) or ("统率" in h)

    def _sheet_open(self, context):
        t = _tf_text(context, (60, 470, 1160, 50), 240).replace(" ", "")
        return "选择亲率武将" in t

    # ---- 统率 / 虎符 ----------------------------------------------------
    def _read_tongshuai(self, context):
        """读面板右上「统率 x/5」→ (当前, 上限)；读不到返回 None。"""
        raw = _tf_text(context, TianFa.QINLV_TS_ROI, 300).replace(" ", "")
        raw = raw.replace("O", "0").replace("o", "0").replace("／", "/").replace("|", "/")
        m = re.search(r"(\d+)\s*/\s*(\d+)", raw)
        if not m:
            return None
        return int(m.group(1)), int(m.group(2))

    def _ensure_tongshuai(self, context, need, use_hufu):
        """统率不够就用虎符换（1 虎符 = 1 统率，上限 5）。

        ★ 这是「亲率武将选了也没用」的真正原因：亲率卡只是配置，选将阶段每选一次要扣
          1 点统率；统率 0 的时候点「亲率武将」只会提示要选己方武将，最后游戏随机给将。
        """
        got = self._read_tongshuai(context)
        if got is None:
            print("[TianFa] 读不到「统率 x/5」，这一步跳过")
            return None
        cur, cap = got
        if cur >= need:
            print(f"[TianFa] 统率 {cur}/{cap}，够用")
            return cur
        if not use_hufu:
            print(f"[TianFa] 统率 {cur}/{cap} 不够，且「虎符换统率」是关的 → 这局亲率用不了")
            return cur
        print(f"[TianFa] 统率 {cur}/{cap} 不够，用虎符换到 {need} 点")
        for _ in range(max(1, need - cur)):
            now = self._read_tongshuai(context)
            if now and now[0] >= need:
                break
            _tf_tap(context, TianFa.QINLV_TS_PLUS, 1.4)
            txt = _tf_text(context, TianFa.QINLV_HUFU_TEXT_ROI, 240).replace(" ", "")
            if "虎符" not in txt and "统率" not in txt:
                print("[TianFa] 没弹出虎符兑换框，不瞎点")
                break
            _tf_tap(context, TianFa.QINLV_HUFU_MIN, 0.7)     # 数量压到 1，按需换
            _tf_tap(context, TianFa.QINLV_HUFU_OK, 1.3)
            time.sleep(_jitter(0.6))
        after = self._read_tongshuai(context)
        if after:
            print(f"[TianFa] 兑换后统率 {after[0]}/{after[1]}")
            return after[0]
        return None

    def _card_name(self, context, idx):
        """读第 idx 张亲率卡的竖排名字（竖排 OCR 只认得出一两个字，够判同一个人）。"""
        cx = TianFa.QINLV_CARDS[idx]
        hits = _ocr_up(context, (cx - 35, 260, 70, 105), zoom_h=320) or []
        return "".join(t for t, _ in hits).replace(" ", "")

    def _card_is(self, context, idx, name):
        got = self._card_name(context, idx)
        if not got:
            return False
        return (name in got) or (len(name) >= 2 and sum(1 for c in name if c in got) >= max(2, len(name) - 1))

    def _find_in_grid(self, context, name):
        """在名册当前这一屏里找出目标名字，返回点击点（名册两行，名字横排能 OCR）。"""
        hits = _ocr_up(context, TianFa.QINLV_GRID_ROI, zoom_h=320) or []
        best = None
        for t, b in hits:
            tt = t.replace(" ", "")
            if not tt:
                continue
            score = 2 if name in tt else (1 if any(c in tt for c in name) else 0)
            if score and (best is None or score > best[0]):
                best = (score, b)
        if not best:
            return None
        _s, (x, y, w, h) = best
        return (x + w // 2, max(0, y - 26))          # 名字在头像下方，往上 26 点头像

    def run(self, context, argv):
        p = _tf_param(argv)
        want = (p.get("hero") or "").strip()
        if "{" in want or not want:
            return True
        if _tf_state.get("qinlv_hero_done") == want:
            return True
        if _tf_state.get("qinlv_hero_tried") == want:
            return True                      # 这局已经试过且没成功，别在房间里反复开面板
        # 面板可能已经被上一轮流下了；没开才去点按钮
        if not self._panel_ready(context):
            btn = _tf_room_btn(context, "亲率武将")
            if btn is None:
                print("[TianFa] 房间页没看到「亲率武将」按钮（极限没有），跳过")
                return True
            _tf_tap(context, btn, 1.8)
            if not self._panel_ready(context):
                _tf_tap(context, btn, 1.8)
        if not self._panel_ready(context):
            print("[TianFa] 亲率面板没打开，保持原样（不动）")
            return True
        # ★ 统率不够就先换：统率 0 时亲率卡配了也用不了（选将阶段扣不到统率 → 随机给将）
        use_hufu = str(p.get("hufu", "true")).strip().lower() in ("true", "1", "yes")
        self._ensure_tongshuai(context, 1, use_hufu)
        # ★ 先认卡面：1 号位本来就是目标就不动（换卡会把别人顶掉，白折腾）
        if self._card_is(context, 0, want):
            print(f"[TianFa] 亲率 1 号位本来就是「{want}」，不动")
            _tf_tap(context, TianFa.QINLV_CLOSE, 1.2)
            _tf_state["qinlv_hero_done"] = want
            return True
        print(f"[TianFa] 亲率面板已开，目标「{want}」放 1 号位（当前 {self._card_name(context, 0) or '空'}）")
        _tf_tap(context, (TianFa.QINLV_CARDS[0], TianFa.QINLV_CARD_Y), 1.4)
        spot = None
        for page in range(12):
            if not self._sheet_open(context):
                _tf_tap(context, (TianFa.QINLV_CARDS[0], TianFa.QINLV_CARD_Y), 1.2)
            spot = self._find_in_grid(context, want)
            if spot:
                break
            # 名册往下翻：起手落在头像上（落在缝里 ScrollRect 不接管）
            context.tasker.controller.post_swipe(640, 625, 640, 545, 420).wait()
            time.sleep(_jitter(0.8))
            if page == 5:
                print(f"[TianFa] 亲率名册已翻 {page + 1} 屏，还没看到「{want}」")
        if not spot:
            print(f"[TianFa] 亲率名册里没找到「{want}」，保持原样（不瞎点）")
            _tf_state["qinlv_hero_tried"] = want
            _tf_tap(context, TianFa.QINLV_CLOSE, 1.2)
            return True
        _tf_tap(context, spot, 1.2)
        # 名册必须在「保存」上面收起来，否则保存点不到
        context.tasker.controller.post_swipe(640, 455, 640, 690, 380).wait()
        time.sleep(_jitter(0.9))
        _tf_tap(context, TianFa.QINLV_SAVE, 1.5)
        if self._card_is(context, 0, want) or self._panel_ready(context) is False:
            _tf_state["qinlv_hero_done"] = want
            print(f"[TianFa] 亲率 1 号位已设成「{want}」并保存")
        else:
            _tf_state["qinlv_hero_tried"] = want
            print(f"[TianFa] 点了「{want}」但 1 号位没变（当前 {self._card_name(context, 0) or '空'}），先这样")
        return True


@AgentServer.custom_action("tianfa_room_setup")
class TfRoomSetup(CustomAction):
    """房间页：灵智补人 → 更换伙伴（二号位年年、三号位傀儡子）→ 开始。"""

    def _read_pet_name(self, context):
        return _tf_text(context, TianFa.PET_NAME_ROI, 260).replace(" ", "")

    def _panel_ready(self, context):
        """伙伴面板真开了没：右侧信息区一定有「命盘等级」。

        2026-11-21 踩坑：点「创建房间」后 2 秒就进房间配置，面板还没刷出来，
        后面的点击全落在房间界面上，日志就是「2 号位没找到年年」。
        2026-11-22 补：房间页队友卡上也有「22级 灵智-荀彧」这种字，读到「灵智」就不是面板。
        """
        txt = self._read_pet_name(context)
        if "命盘" in txt:
            return True
        return ("等级" in txt) and ("灵智" not in txt) and ("级" in txt)

    def _open_panel(self, context):
        """确保伙伴面板开着：关着就点房间右下「更换伙伴」，最多试 3 次。"""
        if self._panel_ready(context):
            return True
        for _ in range(3):
            # 「更换伙伴」点下去到面板刷出来要 1.5~2.5 秒，短了就会点在房间空地上
            btn = _tf_room_btn(context, "更换伙伴") or TianFa.BTN_PARTNER
            _tf_tap(context, btn, 1.3)
            if self._panel_ready(context):
                return True
        return False

    def _pick_pet(self, context, slot, want):
        """切槽位 → 找到目标伙伴的格子点开（只是预览）→ 只有「确定」才点。

        2026-11-22 用户口径（连踩两次）：
        · 一号位本来就带混沌，之前每次又点一遍按钮，伙伴被换下去／被取消；
        · 底部按钮只有两种：「确定」（把选中的伙伴装到该槽位）和「替换」（点它会回滚）；
        · 切槽位后名字区要 2 秒才刷新，所以不判断「当前是谁」，直接看按钮状态最稳。
        """
        if not want:
            return False
        aliases = TianFa.PET_ALIAS.get(want, (want,))
        if not self._open_panel(context):
            print(f"[TianFa] {slot} 号位：伙伴面板没开出来，这次跳过")
            return False
        _tf_tap(context, TianFa.SLOT[slot], 1.0)
        for _ in range(3):                      # 等高亮真切过来，别点到上一个槽位
            if _tf_slot_now(context) == slot:
                break
            time.sleep(_jitter(0.5))
        order = []
        known = _tf_pos_get(want)
        if known in TianFa.PET_CELLS:
            order.append(known)
        order += [c for c in TianFa.PET_CELLS if c not in order]
        for pt in order:
            _tf_tap(context, pt, 0.8)
            name = self._read_pet_name(context)
            if not any(a in name for a in aliases):
                continue
            _tf_pos_set(want, pt)
            btn = _tf_text(context, TianFa.OK_TEXT_ROI, 260).replace(" ", "")
            if "确定" in btn:
                _tf_tap(context, TianFa.PARTNER_OK, 1.0)
                print(f"[TianFa] {slot} 号位换成「{want}」（{name}，点了确定）")
            else:
                print(f"[TianFa] {slot} 号位本来就是「{want}」（按钮「{btn}」），不动")
            return True
        print(f"[TianFa] {slot} 号位没找到「{want}」，保持原样（绝不点替换）")
        return False

    def run(self, context, argv):
        p = _tf_param(argv)
        pet1 = (p.get("pet1") or "混沌").strip()
        pet2 = (p.get("pet2") or "年年").strip()
        pet3 = (p.get("pet3") or "傀儡子").strip()
        _tf_state["tg_on"] = False
        _tf_state["tg_ts"] = 0.0
        _tf_state["qinlv_hero_done"] = None      # 每局重建房间后都要重新确认亲率位
        _tf_state["qinlv_hero_tried"] = None
        print(f"[TianFa] 房间配置：灵智补人 → 一号位 {pet1}、二号位 {pet2}、三号位 {pet3}")
        _tf_tap(context, TianFa.BTN_LINGZHI, 2.0)      # 点灵智，队友自动补满
        if not self._open_panel(context):
            print("[TianFa] 伙伴面板打不开，按房间默认伙伴开局")
        try:
            self._pick_pet(context, 1, pet1)
            self._pick_pet(context, 2, pet2)
            self._pick_pet(context, 3, pet3)
        except Exception as e:
            print(f"[TianFa] 伙伴设置异常（继续开局）: {e}")
        # 关面板（别点「替换」，那条路会回滚）；有些槽位点过确定后面板自己就关了
        for _ in range(2):
            if not self._panel_ready(context):
                break
            _tf_tap(context, TianFa.PARTNER_CLOSE, 1.0)
        if self._panel_ready(context):
            print("[TianFa] 伙伴面板没关掉，按返回键兜底")
            context.tasker.controller.post_press_key(4).wait()
            time.sleep(_jitter(1.0))
        _tf_state["pick_done"] = False
        _tf_state["pick_qinlv_done"] = None            # 每局重新确认一次选将界面的亲率
        _tf_tap(context, TianFa.BTN_START, 2.5)        # 开始 → 进选将
        print("[TianFa] 已点开始")
        return True


@AgentServer.custom_action("tianfa_tuoguan")
class TfTuoguan(CustomAction):
    """战斗里开托管；已经托管就什么都不做。"""

    def run(self, context, argv):
        # 2026-11-21：提示文字「托管中…」带白色描边，OCR 经常读不出来，
        # 结果每轮循环都去点一次花菜单 → 菜单被反复开关，战斗里点空。
        # 改成内存标志 + 时间窗：点过一次就 4 分钟内不再动，回房间时清零。
        now = time.time()
        if _tf_state["tg_on"] and now - _tf_state["tg_ts"] < 240:
            return True
        hint = _tf_text(context, TianFa.TUOGUAN_HINT, 240)
        if "托管中" in hint or "取消托管" in hint:
            _tf_state["tg_on"] = True
            _tf_state["tg_ts"] = now
            return True
        _tf_tap(context, TianFa.FLOWER, 1.1)
        _tf_tap(context, TianFa.TUOGUAN, 0.9)
        _tf_state["tg_on"] = True
        _tf_state["tg_ts"] = now
        print("[TianFa] 已开托管")
        return True


# ==================== 自动归隐（放逐归隐）====================
# 2026-11-29 新增。按公众号《名将杀·武将胜率》把每个模式的 33 个归隐位填成指定武将。
# 入口：主城 → 武将 → 点任意武将 → 「查看归隐」 → 「放逐归隐」面板（左栏 = 模式页签）
#
# 坐标基准：下面所有常量都是 **canvas 1280x720**。
# 现场是 adb 960x540 抓图量的，已按 ×4/3 换算过，改之前先看清是哪个空间。
#   武将底栏 (963,621)｜筛选 (1115,629)｜筛选里「重置」(747,561)「确定」(960,561)
#   武将列表第一张卡 (309,327)｜详情页「查看归隐」(623,603)｜面板关闭 X (1057,152)
#   页签 x=292：身份模式 208｜楚汉争霸 256｜兵临城下 305｜龚行天罚 353
#               山河争锋 403｜巅峰楚汉 451｜巅峰双龙 500｜虎牢关 548
#   格子 5 列 x=464/595/725/857/988，首行 y=248，行距 177
#
# 页签列表比面板高，模式要滚动才看得全 → 定位一律走 _gx_tab_pt（OCR + 滚动搜索），
# 不要再写死 y 坐标：换分辨率后旧常量会点到「武将放逐」大页签上。
GX_MODE_ORDER = ["巅峰楚汉", "巅峰双龙", "楚汉争霸", "身份模式", "兵临城下", "龚行天罚", "山河争锋", "虎牢关"]
GX_MODES = set(GX_MODE_ORDER)
GX_COL_X = (464, 595, 725, 857, 988)
# ★ v2.9.26 实测：归隐格子中心 canvas y = 270（第一行）/ 427（第二行），行距 ~160
GX_ROW_Y0 = 270
GX_ROW_PITCH = 160
GX_VIEW = (430, 150, 1262, 482)      # 网格区（3~4 行露在外面，靠滚动看完全部 7 行）
GX_PICK = (0, 540, 1280, 180)         # 底部选将网格：第一行名字 y≈563，第二行 y≈648
GX_TABROW = (60, 465, 1220, 34)      # 网格上方的朝代页签行（本身要横向滚动）
# 选将面板 OCR 的固定错字（2026-11-29 实测整理的，左边是认错的、右边是游戏里的真名）
GX_ALIAS = {
    "侯赢": "侯嬴", "赢政": "嬴政", "荀助": "荀勖", "金日碑": "金日磾",
    "早文君": "卓文君", "郭害人": "郭舍人", "终车": "终军",
    "庞媛": "庞煖",   # v2.9.27：胜率表写「庞媛」，游戏里真名「庞煖」（赵页签）
    "主父": "主父偃",  # v2.9.27：OCR 常把「主父偃」认成「主父」（西汉页签）
    "羊枯": "羊祜", "王溶": "王濬", "贾翊": "贾诩", "荀助": "荀勖",
    "傅玄": "傅玄", "峤": "温峤", "华存": "魏华存",   # v2.9.29 西晋/东晋 OCR 错字兜底
    # ★ v2.9.24 删掉 "钟无艳": "钟离眛" —— 游戏里这两个是不同的武将
    #   （齐页签有钟无艳，钟离眛在另一页），这条别名导致身份模式把钟无艳归隐了。
    # ★ v2.9.55：把「形近字只错一个字」的常见错认一次性登记。
    #   两个字的短名错一个字，相似度只有 0.50，低于 0.62 的线 → 认不出 → 那一格空着。
    "曹不": "曹丕", "夏侯怀": "夏侯惇", "荀或": "荀彧", "候嬴": "侯嬴",
    "甄实": "甄宓", "曹值": "曹植", "张春华": "张春华",
    "王蒲": "王濬", "羊佑": "羊祜", "卫介": "卫玠", "贾羽": "贾诩",
}
GX_TAB_FILE = os.path.normpath(os.path.join(IMAGE_DIR, "..", "guixiang_tabs.json"))
GX_TPL_DIR = os.path.normpath(os.path.join(IMAGE_DIR, "..", "guixiang_tpl"))
GX_CFG = os.path.normpath(os.path.join(IMAGE_DIR, "..", "guixiang.json"))
# 名单/胜率表（2026-12-03 用户改名：guixiang.xlsx → 归隐名单及胜率表.xlsx）
GX_XLSX = os.path.normpath(os.path.join(IMAGE_DIR, "..", "归隐名单及胜率表.xlsx"))
GX_XLSX_OLD = os.path.normpath(os.path.join(IMAGE_DIR, "..", "guixiang.xlsx"))
# 六合品阶名单（2026-11-29 实机逐档筛出）：初/壹/贰/叁/肆 = 非六合（归隐对象），伍备选，陆=六合
GX_GRADES = os.path.normpath(os.path.join(IMAGE_DIR, "..", "grades.json"))
GX_PYLIBS = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools", "pylibs"))
# 停止标记：Maa 的 /api/stop 打断不了正在跑的自定义动作（2026-11-29 实测会变成
# 两个实例同时点屏幕）。所以外面停任务时先建这个文件，动作每步自己检查。
GX_STOP = os.path.normpath(os.path.join(CONFIG_DIR, "..", "tools", "tmp", "guix.stop"))


def _gx_xlsx():
    """表格路径：优先新名字「归隐名单及胜率表.xlsx」，旧名 guixiang.xlsx 兜底。"""
    for p in (GX_XLSX, GX_XLSX_OLD):
        if os.path.exists(p):
            return p
    return GX_XLSX


def _gx_sheet(wb, *prefixes):
    """按前缀找 sheet 名（用户会改 sheet 名，别写死整串）。

    2026-12-03 用户把第一张表改成「归隐名单(自定义）」—— 注意它是半角 ( + 全角 ），
    所以只认前面的「归隐名单」四个字。
    """
    for p in prefixes:
        for s in wb.sheetnames:
            if str(s).strip().startswith(p):
                return s
    return None


def _gx_stopped():
    if os.path.exists(GX_STOP):
        print("[GuiX] 检测到停止标记，退出")
        return True
    return False


def _gx_split(text):
    """界面里手填的名单 → 名字列表。逗号（中英文）、顿号、空格、换行都当分隔。"""
    s = str(text or "").replace("，", ",").replace("、", ",").replace("；", ",")
    s = s.replace(";", ",").replace("\n", ",").replace("\r", ",").replace(" ", ",")
    out = []
    for x in s.split(","):
        x = x.strip()
        if x and x not in out:
            out.append(x)
    return out


GX_TOP_N = 33


def _gx_rank_rows(rows, key, desc=False, n=GX_TOP_N):
    """按某列胜率排名取前 n 个名字。
    ★ 和 Excel 里的名次公式等价：值相同的按表内行序排（RANK + COUNTIF 的唯一化写法），
    这样表格里看到的名次和助手跑出来的名单永远一致。"""
    items = [(i, r[key]) for i, r in enumerate(rows)
             if isinstance(r.get(key), (int, float))]
    items.sort(key=lambda x: (-x[1] if desc else x[1], x[0]))
    return [rows[i]["name"] for i, _v in items[:n]]


def _gx_non_liuhe():
    """非六合武将 = 六合品阶 初/壹/贰/叁/肆（2026-11-29 实机逐档筛出，共 30 个）。

    优先级：胜率表的「品阶」列（用户改表就直接生效）→「六合品阶」sheet → grades.json。
    """
    names = []
    try:
        _xlsx = _gx_xlsx()
        if os.path.exists(_xlsx):
            if GX_PYLIBS not in sys.path:
                sys.path.insert(0, GX_PYLIBS)
            import openpyxl
            wb = openpyxl.load_workbook(_xlsx, read_only=True, data_only=True)
            data = None
            for s in wb.sheetnames:
                if s.startswith("武将胜率"):
                    data = wb[s]
                    break
            if data is not None:
                rows = list(data.iter_rows(values_only=True))
                hdr = [str(c or "").strip() for c in rows[0]]
                col = next((i for i, h in enumerate(hdr)
                            if h in ("品阶", "六合品阶")), None)
                if col is not None:
                    for row in rows[1:]:
                        if col >= len(row):
                            continue
                        g = str(row[col] or "").strip()
                        if g not in ("初", "壹", "贰", "叁", "肆"):
                            continue
                        n = str(row[0] or "").strip()
                        if n and n not in names:
                            names.append(n)
                    if names:
                        print(f"[GuiX] 品阶列读到非六合 {len(names)} 个")
            _sh6 = _gx_sheet(wb, "六合品阶")
            if not names and _sh6:
                for row in wb[_sh6].iter_rows(min_row=2, values_only=True):
                    if not row:
                        continue
                    g = str(row[0] or "").strip()
                    if g not in ("初", "壹", "贰", "叁", "肆"):
                        continue
                    for n in re.split(r"[、,，\s]+", str(row[2] or "")):
                        n = n.strip()
                        if n and n not in names:
                            names.append(n)
            wb.close()
    except Exception as e:
        print(f"[GuiX] 六合品阶 sheet 读不了（{e}），改用 grades.json")
    if not names:
        try:
            d = json.load(open(GX_GRADES, encoding="utf-8"))
            for it in d.get("grades", []):
                if it.get("grade") in ("初", "壹", "贰", "叁", "肆"):
                    for n in it.get("heroes", []):
                        if n and n not in names:
                            names.append(n)
        except Exception as e:
            print(f"[GuiX] grades.json 也读不了（{e}）")
    print(f"[GuiX] 非六合（初~肆）{len(names)} 个")
    return names


def _gx_read_xlsx():
    """读 resource/guixiang.xlsx 的「胜率」sheet，按口径现算 8 个模式名单 → {模式: [武将]}

    2026-11-29 用户重新排了表：第一个 sheet「归隐名单」全是 Excel 公式（给人看），
    第二个 sheet 才是数据源。openpyxl 读不到公式的缓存值，所以这里直接读胜率列、
    用和表格公式完全一样的口径自己算 —— 用户在表里改一个胜率，助手名单立刻跟着变。

    表结构：A=武将名，B~E=身份/楚汉争霸/巅峰楚汉/巅峰双龙，F=城主综合，
    G~L=三城城主/联军，M=六合标记（非空 = 六合武将）。
    """
    if not os.path.exists(_gx_xlsx()):
        return None
    try:
        if GX_PYLIBS not in sys.path:
            sys.path.insert(0, GX_PYLIBS)
        import openpyxl
        # ★ data_only=False：公式原样返回（用来识别「这一格还是自动的」），
        #   胜率是写死在单元格里的数字，照样读得到。
        wb = openpyxl.load_workbook(_gx_xlsx(), data_only=False)
    except Exception as e:
        print(f"[GuiX] 表格读不了（{e}），改用 json 名单")
        return None
    ws = None
    for s in wb.worksheets:             # 优先「武将胜率…」这种命名的数据 sheet
        if s.title.startswith("武将胜率"):
            ws = s
            break
    if ws is None:
        for s in wb.worksheets:
            if s.title.startswith(("归隐", "六合", "说明", "胜率排名")):
                continue
            ws = s
            break
    if ws is None:
        print("[GuiX] 表格里没有胜率 sheet，改用 json 名单")
        return None

    # 表头 → 列号（按关键字找，用户调列序也不怕）
    col = {}
    for c in ws[1]:
        t = str(c.value or "").replace(" ", "")
        if not t:
            continue
        if "名次" in t or "序号" in t:      # N~S 是计算列，别被「身份名次」抢了「身份」这个词
            continue
        if "武将" in t or t == "模式":
            col.setdefault("name", c.column)
        elif "身份" in t:
            col["身份模式"] = c.column
        elif "楚汉争霸" in t:
            col["楚汉争霸"] = c.column
        elif "巅峰楚汉" in t:
            col["巅峰楚汉"] = c.column
        elif "巅峰双龙" in t:
            col["巅峰双龙"] = c.column
        elif "城主综合" in t:
            col["综合"] = c.column
        elif "荆州" in t and "联军" in t:
            col["荆州联军"] = c.column
        elif "荆州" in t:
            col["荆州城主"] = c.column
        elif "徐州" in t and "联军" in t:
            col["徐州联军"] = c.column
        elif "徐州" in t:
            col["徐州城主"] = c.column
        elif "巨鹿" in t and "联军" in t:
            col["巨鹿联军"] = c.column
        elif "巨鹿" in t:
            col["巨鹿城主"] = c.column
        elif t in ("六合", "六合武将"):
            col["六合"] = c.column
    if "name" not in col or "身份模式" not in col:
        print(f"[GuiX] 胜率表表头认不出来（{list(col)}），改用 json 名单")
        return None

    rows = []
    for r in ws.iter_rows(min_row=2, max_row=min(ws.max_row, 500)):
        def g(k):
            c = col.get(k)
            if not c or c > len(r):
                return None
            v = r[c - 1].value
            if isinstance(v, (int, float)):
                return float(v)
            if isinstance(v, str):
                try:
                    return float(v.strip().replace("%", ""))
                except ValueError:
                    return None
            return None

        name = str((r[col["name"] - 1].value if col["name"] - 1 < len(r) else "") or "").strip()
        if not name:
            continue
        rec = {"name": name}
        for k in ("身份模式", "楚汉争霸", "巅峰楚汉", "巅峰双龙",
                  "荆州城主", "荆州联军", "徐州城主", "徐州联军", "巨鹿城主", "巨鹿联军"):
            v = g(k)
            if v is not None:
                rec[k] = v
        # 城主综合：表里是公式，读不到就现算（三城城主平均）
        comp = g("综合")
        if comp is None:
            vals = [rec[k] for k in ("荆州城主", "徐州城主", "巨鹿城主") if k in rec]
            if vals:
                comp = sum(vals) / len(vals)
        if comp is not None:
            rec["综合"] = comp
        if col.get("六合"):
            c = col["六合"] - 1
            rec["六合"] = str((r[c].value if c < len(r) else "") or "").strip()
        rows.append(rec)

    if not rows:
        print("[GuiX] 胜率表是空的，改用 json 名单")
        return None

    out = {
        "身份模式": _gx_rank_rows(rows, "身份模式"),
        "楚汉争霸": _gx_rank_rows(rows, "楚汉争霸"),
        "巅峰楚汉": _gx_rank_rows(rows, "巅峰楚汉", desc=True),
        "巅峰双龙": _gx_rank_rows(rows, "巅峰双龙"),
        "兵临城下": _gx_rank_rows(rows, "综合"),
    }
    # 三模式口径（2026-11-29 用户当面纠正）：归隐「非六合」= 六合品阶 初/壹/贰/叁/肆。
    # 「陆」才是真六合武将，不归隐；「伍」是备选，也不归隐。
    non_liuhe = _gx_non_liuhe()
    for m in ("龚行天罚", "山河争锋", "虎牢关"):
        out[m] = list(non_liuhe)
    out = {m: hs for m, hs in out.items() if hs}
    out = _gx_override(wb, out)
    print(f"[GuiX] 从胜率表现算名单："
          + "，".join(f"{m}{len(hs)}" for m, hs in out.items()))
    return out or None


def _gx_override(wb, out):
    """把「归隐名单」sheet 里手改的格子盖到自动名单上。

    用户在表里把某一格的名字直接改掉（公式被替换成文字），就以他改的为准；
    还是公式/空着的位置，用胜率算出来的那个。这样「换一期胜率自动更新」
    和「临时自定义某人」可以共存。
    """
    sh = _gx_sheet(wb, "归隐名单")
    if not sh:
        return out
    ws = wb[sh]
    changed = 0
    for c in range(1, 12):
        mode = str(ws.cell(1, c).value or "").strip()
        if mode not in GX_MODES:
            continue
        base = out.get(mode) or []
        names = []
        for i in range(GX_TOP_N):
            v = ws.cell(i + 2, c).value
            pick = None
            if isinstance(v, str):
                v = v.strip()
                if not v.startswith("="):      # 手改的名字
                    pick = v
            if pick is None:                    # 公式格 / 空格 → 用自动的
                pick = base[i] if i < len(base) else None
            if pick and pick not in names:
                names.append(pick)
        if names:
            if names != base:
                changed += 1
            out[mode] = names
    if changed:
        print(f"[GuiX] 归隐名单里有 {changed} 个模式被你手改过，按表里的来")
    return out


def _gx_cfg():
    modes = _gx_read_xlsx()
    if modes:
        print(f"[GuiX] 名单来自表格 {os.path.basename(_gx_xlsx())}（{len(modes)} 个模式）")
        return {"modes": {m: {"heroes": hs} for m, hs in modes.items()}}
    try:
        with open(GX_CFG, encoding="utf-8") as f:
            return json.loads(f.read())
    except Exception as e:
        print(f"[GuiX] 读不到 {GX_CFG}: {e}")
        return {"modes": {}}


def _gx_tap(context, pt, wait=1.2, tag=""):
    context.tasker.controller.post_click(*_jitter_pt(pt)).wait()
    if tag:
        print(f"[GuiX] 点{tag} {tuple(int(v) for v in pt)}")
    time.sleep(_jitter(wait))


def _gx_frame(context):
    try:
        context.tasker.controller.post_screencap().wait()
        return _canvas(context.tasker.controller.cached_image)
    except Exception:
        return None


def _gx_swipe(context, p1, p2, ms=420, wait=0.9):
    """归隐面板里的滑动。

    ★ v2.9.55（2026-11-30 实测）：Maa 的 post_swipe 在这台 1080p 的 MuMu 上**完全不生效** ——
      同一起止点、同一时长，用 adb `input swipe` 画面能滚，走 Maa 则位移恒为 0，
      于是归隐「填满第一屏就报已到底」，面板上留一大片空位。所以这里优先走 adb。
    """
    adb, serial = _adb_cached()
    done = False
    if adb and serial:
        # ★ 2026-12-04：`input swipe` 对归隐面板无效（位移 0~1px），必须用分步拖动
        done = _adb_drag(adb, serial, p1[0], p1[1], p2[0], p2[1])
    if not done:
        context.tasker.controller.post_swipe(p1[0], p1[1], p2[0], p2[1], ms).wait()
    time.sleep(_jitter(wait))


def _gx_text(context, roi, zoom=420):
    return " ".join(t for t, _b in _ocr_up(context, roi, zoom_h=zoom))


def _gx_view(context):
    """返回 (整帧, 网格区裁剪)；拿不到帧返回 (None, None)"""
    img = _gx_frame(context)
    if img is None:
        return None, None
    x0, y0, x1, y1 = GX_VIEW
    crop = img[y0:y1, x0:x1]
    if crop.size == 0:
        return img, None
    return img, crop


def _gx_sign(context):
    """网格区指纹，用来判断滚动到底没到底"""
    _img, crop = _gx_view(context)
    if crop is None:
        return None
    small = cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (64, 32),
                       interpolation=cv2.INTER_AREA)
    return small.tobytes()


def _gx_empty_slots(context):
    """当前视图里的空归隐位（青色方块 + 金色加号）。返回 [(cx, cy)]，先上后左。
    点击 y 取 by+min(bh//2,42)：相邻两行会被闭运算粘成一块（实测 100 高 / 155 高两种框），
    取几何中心会点到两行之间的缝里，所以固定往框顶下方 42px 点。"""
    _img, crop = _gx_view(context)
    if crop is None:
        return []
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    # ★ 实测空位 = 深绿卡面 + 金色十字，绿色饱和度只有 40~160，
    #   老阈值 S>=105/V>=50 太严，一个都认不出 → 一直走「替换已占用」兜底，
    #   空着的格子从不被填（v2.9.17 用户当场指出如姬那行右边 4 个全空）。
    mask = cv2.inRange(hsv, np.array([72, 40, 30]), np.array([102, 190, 180]))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    cnt, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    x0, y0 = GX_VIEW[0], GX_VIEW[1]
    out = []
    for c in cnt:
        bx, by, bw, bh = cv2.boundingRect(c)
        if bw < 45 or bh < 50:          # 被视窗切掉一半的框不点（实测空位 82x117 @960x540）
            continue
        out.append((bx + bw // 2 + x0, by + min(bh // 2, 42) + y0))
    out.sort(key=lambda p: (p[1] // 60, p[0]))
    return out


def _gx_teal_at(img, pt):
    """pt 周围 24x24 是不是还空着（青色）—— 用来验证「这一下到底放进去没有」"""
    if img is None:
        return False
    x, y = int(pt[0]), int(pt[1])
    patch = img[max(0, y - 12):y + 12, max(0, x - 12):x + 12]
    if patch.size == 0:
        return False
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    m = cv2.inRange(hsv, np.array([75, 105, 50]), np.array([96, 215, 170]))
    return float(m.mean()) > 60


GX_QUIET = {}          # 一次性提示去重（避免每格刷同一行）


def _gx_cell_sig(img, pt, half=46):
    """格子里那一块的灰度小图，用来判断「这一下到底放进去了没有」。

    ★ 2026-12-04 用户抓到身份模式填完还空一格：老代码只统计「点击没报错」就记成功，
      面板里其实没落上。落地与否只能看格子本身变没变 —— 空槽是纯绿卡面，
      放入后会出现武将立绘 + 竖排名字 + 数字，灰度差非常大。
    """
    if img is None:
        return None
    x, y = int(pt[0]), int(pt[1])
    patch = img[max(0, y - half):y + half, max(0, x - half):x + half]
    if patch.size == 0:
        return None
    return cv2.resize(cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY), (40, 40),
                      interpolation=cv2.INTER_AREA)


def _gx_cell_diff(a, b):
    if a is None or b is None:
        return None
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean())


# 格子滚动：起点必须落在网格内容区（y 190~470）。落在标题栏 / 面板下缘 Unity 的 ScrollRect
# 根本不接管，滑多少次都原地不动——v2.9.10 清空只清到 4 个就是这么来的。
GX_SCROLL_X = 530                            # 列缝（464 与 595 中间）：压卡片上滑不动
GX_SCROLL_UP = ((GX_SCROLL_X, 200), (GX_SCROLL_X, 452))      # 回到前面的行（内容下移）
GX_SCROLL_DOWN = ((GX_SCROLL_X, 452), (GX_SCROLL_X, 200))    # 看后面的行（内容上移）


def _gx_audit(context, tag):
    """填完后自检：从头小步滚到尾，看面板里还有没有空位（青色方块）。

    ★ v2.9.41：加了这条，是因为 07:54 那轮日志报「33/33，缺 0」，
      但同屏反复出现「新行y=[226, 404]」= 最后 10 个格子被反复覆盖，
      实际名单根本不满。只看汇总数字会被骗，必须回面板里数一遍空位。
    """
    try:
        _gx_scroll_top(context)
        worst, prev = 0, None
        for _ in range(14):
            if _gx_stopped():
                return
            n = len(_gx_empty_slots(context))
            worst = max(worst, n)
            sig = _gx_sign(context)
            if sig == prev:
                break
            prev = sig
            if not _gx_scroll_down(context):
                break
            time.sleep(0.35)
        if worst > 2:
            print(f"[GuiX] {tag} 自检：面板还剩 {worst} 个空槽"
                  f"（面板 35 格，末尾 2 个空位算正常，超过说明真漏了）")
        elif worst:
            print(f"[GuiX] {tag} 自检：末尾 {worst} 个空位（面板 35 格 − 名单人数），正常 ✓")
        else:
            print(f"[GuiX] {tag} 自检：面板没有空位 ✓")
    except Exception as e:
        print(f"[GuiX] {tag} 自检异常：{e}")


def _gx_scroll_top(context):
    """一路滚到顶：连续两次画面指纹一样就认为到顶了。
    ★ v2.9.27：归隐网格只有 7 行（约 2 屏），5 次足够到底；
      原来 8 次 × 1.2s = 12s 空转，用户看到的就是「一直在上面滚」。
      指纹用等停稳后取，滑完多等 0.35s。"""
    prev, same = None, 0
    for _ in range(10):
        _gx_scroll_step(context, 452, down=False)
        cur = _gx_sign(context)
        if cur is not None and cur == prev:
            same += 1
            if same >= 2:
                return
        else:
            same = 0
        prev = cur


def _gx_scroll_down(context):
    """往下滚一屏；返回 False = 画面没变（已到底），调用方应立刻停。
    ★ v2.9.23：原来只滚不判断，_gx_first_empty 要空划 14 次才放弃，
      用户当场骂「划拉一下不就知道到顶了吗」。"""
    # ★ v2.9.35（用户「你就不能模拟鼠标滚动吗，怎么每次都滚多」）：
    #   ADB 控制器不支持 Maa post_scroll（只有 Win32/自定义控制器支持），
    #   所以用**小步 swipe 模拟滚轮逐格滚**：每次只滑 80px canvas(=60 adb)/250ms，
    #   等 0.9s 停稳。原来一次滑 252px canvas 幅度太大，一下跳过好几行 → 用户看到「滚多了」。
    #   实测小步 60adb 每次画面差 36~50（真滚动），约 6~7 步到底。
    before = _gx_sign(context)
    _gx_scroll_step(context, 420, down=True, tries=3)
    after = _gx_sign(context)
    return after is None or before is None or after != before


def _gx_end_buttons(context):
    """当前视图里的「结束归隐」按钮 bbox，先上后左"""
    items = _ocr_up(context, GX_VIEW, zoom_h=560)
    out = [b for t, b in items if "结束归隐" in t or ("结束" in t and "归隐" in t)]
    out.sort(key=lambda b: (b[1] // 60, b[0]))
    return out


def _gx_grid_img(context):
    """网格区的灰度 float32 图（给相位相关用）"""
    img = _gx_frame(context)
    if img is None:
        return None
    v = GX_VIEW
    crop = img[v[1]:v[1] + v[3], v[0]:v[0] + v[2]]
    if crop.size == 0:
        return None
    return cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.float32)


def _gx_shift(prev, cur):
    """两张网格图之间内容上移了多少像素（正=内容向上走了，也就是往下翻）。

    ★ v2.9.42：原来「这一行处理过没有」是拿行 y 值直接比 —— 网格是连续滚动，
      同一行会从 403 → 303 → 203 一路变小，被当成三行反复填，后面的武将覆盖前面的，
      汇总还照报满。改成用相位相关量出**真实位移**做累计坐标，行号才稳定。
    """
    if prev is None or cur is None or prev.shape != cur.shape:
        return 0.0
    try:
        (_dx, dy), resp = cv2.phaseCorrelate(prev, cur)
    except Exception:
        return 0.0
    if resp < 0.15 or abs(dy) > 260:
        return 0.0
    return -float(dy)      # 内容上移时 dy<0，翻页量取正


GX_SCROLL_GAPS = (530, 660, 790, 920)   # 四条列缝（列心 464/595/725/857/988）


def _gx_scroll_step(context, sy, down=True, tries=5):
    """滚一步，并确认**真的动了**（相位相关量位移）。

    ★ 2026-12-04 血泪：这台 1080p MuMu 上归隐面板的滚动极其看脸 ——
      · `input swipe` 完全无效（位移恒 0），必须用 motionevent 分步拖动；
      · 同样的手势落在卡片上会被卡片吃掉，必须从**列与列之间的缝**起手；
      · 选将面板刚关、UI 还在动的时候触摸也会被丢掉，得先歇 0.45s。
      所以这里：等 → 拖 → 量，没动就换下一条缝，最多 5 次。0 = 真的到顶/到底。
    """
    time.sleep(_jitter(0.45))
    prev = _gx_grid_img(context)
    if prev is None:
        return 0.0
    for i in range(tries):
        x = GX_SCROLL_GAPS[i % len(GX_SCROLL_GAPS)]
        y2 = max(150, sy - 170) if down else min(470, sy + 170)
        _gx_swipe(context, (x, sy), (x, y2), 380, 0.6)
        cur = _gx_grid_img(context)
        d = _gx_shift(prev, cur)
        if abs(d) >= 6:
            return d
        prev = cur
    return 0.0


def _gx_btn_rows(context):
    """HSV 直接找金色「结束归隐」按钮 → 行中心（按钮中心 - 56）。

    ★ v2.9.41：原来靠 OCR 找「结束归隐」四个字，字被遮/被裁时返回一堆假坐标
      （实测同一屏给出 y=[251,302]，两行真实间距 177，把行判错 → 点空 + 漏行）。
      金色按钮块本身很好认：实测 120x40 的亮金色矩形，一屏 5 个一排、x 正好
      对齐 GX_COL_X。比 OCR 稳。
    """
    img = _gx_frame(context)
    if img is None:
        return []
    v = GX_VIEW
    crop = img[v[1]:v[1] + v[3], v[0]:v[0] + v[2]]
    if crop.size == 0:
        return []
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array([12, 90, 150]), np.array([38, 255, 255]))
    n, _l, st, _c = cv2.connectedComponentsWithStats(mask)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a < 1500 or not (60 < w < 220) or not (20 < h < 60):
            continue
        out.append(v[1] + y + h // 2 - 56)
    return out


def _gx_grid_rows(context):
    """动态检测归隐网格当前可见的「行 y 中心」。

    网格滚动是连续像素级，写死 y 必点空。两个来源合并：
      1) 已归隐格的「结束归隐」金色按钮（HSV，比 OCR 稳）→ 行中心 = 按钮中心 - 56
      2) 空格的青色方块中心（_gx_empty_slots 返回的就是点击点）
    合并后按 100px 容差聚类（真实行距 177，任何小于 100 的两个值都是同一行的噪声）。
    """
    rows = list(_gx_btn_rows(context))
    for _x, y in _gx_empty_slots(context):
        rows.append(y)
    if not rows:
        return []
    rows.sort()
    grouped = []
    for y in rows:
        if grouped and abs(y - grouped[-1][-1]) <= 100:
            grouped[-1].append(y)
        else:
            grouped.append([y])
    centers = [int(sum(g) / len(g)) for g in grouped]
    return [y for y in centers if 180 <= y <= 480]


def _gx_tap_cell(context, x, y):
    """点归隐格子并确认弹出了选将面板；没弹就在 y 邻域探测。

    ★ v2.9.32：网格滚动是连续像素级，格子中心 y 每次都变，靠按钮推算的偏移
      对第 1 行(-56)和第 2 行(-103)不同，写死必点空（用户「我都能看见却没弹面板」）。
      实测格子可点区是连续段（第1行 200~260、第2行 300~420），所以点主坐标后
      若没弹面板，就在 y±20/40/60 邻域试，总能落到可点段里。返回实际命中的 y 或 None。
    """
    # 探测偏移优先向上/小范围：格子下方就是「结束归隐」按钮（中心下方约 45~56px），
    #   大正偏移会误触结束归隐，所以重点在 0/-20/-40，+20/+40 只兜底。
    # ★ v2.9.38：上限从 440 放到 455 —— 最下面一行的空格中心实测就在 441，
    #   原来 441 直接被 continue 掉，那一行永远点不开。
    for dy in (0, -20, -40, 20, 40):
        yy = y + dy
        if not (170 <= yy <= 455):
            continue
        _gx_tap(context, (x, yy), 0.7)
        if _gx_picker_open(context):
            return yy
    return None


GX_LANE = (205, 300, 195, 275)          # 左栏当前可见的模式项（顶部时从「身份模式」开始）


def _gx_lane_sign(context):
    img = _gx_frame(context)
    if img is None:
        return None
    x, y, w, h = GX_LANE
    crop = img[y:y + h, x:x + w]
    if crop.size == 0:
        return None
    return cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (32, 48),
                      interpolation=cv2.INTER_AREA).tobytes()


def _gx_lane_top(context):
    """左栏拉回顶部。

    ★ v2.9.55 关键发现：左栏是**一个**滚动列表 —— 两个大页签（武将放逐/武将归隐）
      和 8 个模式项在同一个列表里。往下滚，页签会一起滚出画面；而且滚到尾部会卡住，
      整块左栏变成空白（面板看上去「页签全没了」）。所以每次找模式前先拉回顶部。
    """
    for _ in range(4):
        _gx_swipe(context, (292, 340), (292, 560), 350, 0.45)


def _gx_tab_pt(context, mode):
    """左栏找模式项坐标：先回顶，当前屏没有就往下滚，找不到返回 None。

    ★ v2.9.55（2026-11-30 事故）：以前认不到就点常量 (292,208) 兜底 —— 那位置在
      回顶后是「武将放逐」大页签，一点整个面板就切去放逐，5 个武将当场被放逐
      （日志还照报 5/33 成功）。现在找不到就返回 None，由调用方跳过，绝不再瞎点。
    ★ v2.9.18：ROI 必须卡在左栏内（canvas x 200~405），宽到 435 会把右边格子的
      「西周/樊哙/陈平」也框进来，「巅峰楚汉」被匹配成「楚汉争霸」。
    """
    from difflib import SequenceMatcher
    if _gx_picker_open(context):        # 选将面板会盖住 y>350 的区域
        _gx_close_picker(context)
    _gx_lane_top(context)

    def scan(y0):
        best, box = 0.0, None
        for t, b in _ocr_up(context, (205, y0, 195, 575 - y0), zoom_h=420):
            t = t.strip()
            if not (3 <= len(t) <= 5) or not all("\u4e00" <= c <= "\u9fff" for c in t):
                continue
            if t in ("武将放逐", "武将归隐"):
                continue
            r = 1.0 if t == mode else SequenceMatcher(None, mode, t).ratio()
            if r > best:
                best, box = r, b
        return best, box

    best, box = scan(300)
    if box is not None and best >= 0.85:
        return (box[0] + box[2] // 2, box[1] + box[3] // 2)

    prev = None
    for _ in range(6):                  # 往下滚找后 3 个模式（巅峰楚汉/巅峰双龙/虎牢关）
        _gx_swipe(context, (292, 545), (292, 385), 380, 0.7)
        best, box = scan(175)           # 页签已滚走，整列都可用
        if box is not None and best >= 0.85:
            return (box[0] + box[2] // 2, box[1] + box[3] // 2)
        sig = _gx_lane_sign(context)
        if sig is not None and sig == prev:
            break
        prev = sig
    print(f"[GuiX] 左栏滚遍也没找到「{mode}」(最高 {best:.2f})，跳过该模式")
    _gx_lane_top(context)
    return None


GX_TAB_RECT = {"放逐": (240, 205, 350, 238), "归隐": (240, 262, 350, 296)}


def _gx_active_tab(context):
    """左上两个大页签哪个高亮：选中的是黄底(V≈205)，没选的是青底(V≈128)。

    只有在左栏拉回顶部时才准（页签本身就是左栏列表的前两项，滚下去就不在原位了）。
    """
    img = _gx_frame(context)
    if img is None:
        return None
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    vals = {}
    for k, (x0, y0, x1, y1) in GX_TAB_RECT.items():
        box = hsv[y0:y1, x0:x1]
        if box.size:
            vals[k] = float(box[:, :, 2].mean())
    if len(vals) < 2:
        return None
    return max(vals, key=vals.get)


def _gx_count_slots(context):
    """滚一遍数「结束归隐」按钮总数（= 这个模式当前已归隐多少人）"""
    _gx_scroll_top(context)
    n, idle = 0, 0
    for _ in range(16):
        if _gx_stopped():
            break
        btns = _gx_end_buttons(context)
        if not btns:
            idle += 1
            if idle >= 2:
                break
        else:
            idle = 0
            n += len(btns)
        _gx_scroll_down(context)
    _gx_scroll_top(context)
    return n


def _gx_clear(context, tag, dry=False, keep=1, total=None):
    """把这个模式现有的归隐武将「结束归隐」，但**至少留 keep 个**。

    ★ 2026-11-29 实测的硬约束：「查看归隐」入口只挂在**有归隐记录的武将**详情页上
      （没归隐过的武将，详情页底部只有「查看皮肤」）。所以归隐位一个都不留的话，
      下次就再也进不了「放逐归隐」面板了 —— 每个模式必须保留至少 1 个。
    """
    n = 0
    _gx_scroll_top(context)
    idle = 0
    for _ in range(24):
        if _gx_stopped():
            return n
        btns = _gx_end_buttons(context)
        if not btns:
            # ★ v2.9.28：滚动后等动画停稳再取指纹判断到底；
            #   原来直接在滚动帧里 _gx_end_buttons，OCR 认不到按钮 → idle 累加提前停，
            #   顶部/中间残留「结束归隐」没清掉（用户抓到过），后续空格不够用。
            before = _gx_sign(context)
            _gx_scroll_down(context)
            time.sleep(0.35)
            after = _gx_sign(context)
            if before is not None and after is not None and before == after:
                idle += 1
                if idle >= 2:
                    break
            else:
                idle = 0
            continue
        idle = 0
        if dry:
            print(f"[GuiX] {tag} 演练：这一屏还有 {len(btns)} 个归隐位")
            return len(btns)
        for i, b in enumerate(btns):
            if _gx_stopped():
                return n
            if keep > 0 and total and n >= max(0, total - keep):
                print(f"[GuiX] {tag} 已清到只剩 {keep} 个（入口用），不再清")
                return n
            _click_box(context, b)
            n += 1
            time.sleep(_jitter(0.75))
        # 点完这一屏的按钮，可能重排出新的按钮 → 下一轮循环重新检测当前屏而不翻屏
        # （循环顶部会直接 _gx_end_buttons 再取一次）
    if not dry:
        print(f"[GuiX] {tag} 清掉 {n} 个归隐位（保留 {keep} 个当入口）")
    return n


def _gx_picker_open(context):
    """底部「选择武将归隐」面板在不在（标题条 canvas y≈415~455）"""
    txt = _gx_text(context, (430, 405, 420, 55), 300)
    if "选择武将" in txt or "武将归隐" in txt:
        return True
    txt = _gx_text(context, (0, 495, 1280, 80), 300)
    return "选择武将" in txt


def _gx_close_picker(context):
    # ★ v2.9.32：只用点标题栏空白关面板（实测 canvas 640,130 必然关闭）。
    #   原来兜底「上拖 (640,500)→(640,350)」：y=500 其实在选将面板上方（面板 y540-720），
    #   这一拖滚的是**归隐网格**不是选将面板 → 网格被滚乱 → 后续固定/动态格子坐标全错位，
    #   用户看到「我都能看见格子却没弹面板」。去掉上拖，改为点多处空白。
    for pt in ((640, 130), (640, 110), (200, 130)):
        _gx_tap(context, pt, 0.7)
        if not _gx_picker_open(context):
            return True
    return False


def _gx_names(context, zoom_h=430):
    """选将面板当前这一屏的武将名 → 点击坐标（点名字上方 30px 的头像）

    ★ v2.9.39：zoom 可调。2 字名（李广、左棻）在 430 高度下时而整块认不出来，
      找不到时换 600/720 再读同屏，能救回一部分（不猜，只认精确/近似命中）。
    """
    out = {}
    for t, b in _ocr_up(context, GX_PICK, zoom_h=zoom_h):
        t = GX_ALIAS.get(t.strip(), t.strip())
        if not (2 <= len(t) <= 5):
            continue
        if not all("\u4e00" <= ch <= "\u9fff" for ch in t):
            continue
        out[t] = (b[0] + b[2] // 2, b[1] + b[3] // 2 - 30)
    return out


def _gx_tpl_match(context, name):
    """OCR 死活读不出来的名字（实测：李广、左棻）用模板兜底定位。

    ★ v2.9.39：这两个两字名的字条 Maa OCR 直接漏检（放大到 600/720 也不认，
      整页名字池里根本没有它们），但字条长得一模一样，所以存一份字条小图
      resource/guixiang_tpl/<名字>.png（canvas 尺寸），用 matchTemplate 找。
      阈值 0.72：同一套字体渲染分数 0.95+，误匹配到别的名字的风险很低。
    """
    p = os.path.join(GX_TPL_DIR, name + ".png")
    if not os.path.exists(p):
        return None
    img = _gx_frame(context)
    if img is None:
        return None
    x, y, w, h = GX_PICK
    crop = img[max(0, y):y + h, max(0, x):x + w]
    tpl = cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)
    if tpl is None or crop.size == 0:
        return None
    if tpl.shape[0] > crop.shape[0] or tpl.shape[1] > crop.shape[1]:
        return None
    # 多尺度：同一行文字在滚动后可能落在半像素上，抗锯齿会变一点，1.0 倍不一定最高
    best, bloc = 0.0, None
    for sc in (1.0, 0.96, 1.04):
        t2 = tpl if abs(sc - 1.0) < 1e-3 else cv2.resize(
            tpl, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA)
        if t2.shape[0] > crop.shape[0] or t2.shape[1] > crop.shape[1]:
            continue
        r = cv2.matchTemplate(crop, t2, cv2.TM_CCOEFF_NORMED)
        _mn, mx, _ml, loc = cv2.minMaxLoc(r)
        if mx > best:
            best, bloc = mx, (loc, t2.shape)
    if bloc is None or best < 0.70:
        return None
    loc, shp = bloc
    return (x + loc[0] + shp[1] // 2, y + loc[1] + shp[0] // 2 - 30)


def _gx_scroll_pick(context):
    """选将网格往上翻，一次只翻一行。
    ★ v2.9.38（2026-11-30 实测改正，两次踩坑都在这）：
      1) 底部这个「选择武将归隐」网格是**每行 15 个、只露两行**，第二行的名字
         被屏幕底边裁掉一半（只有 19~21 个武将时第二行才需要滚出来）。
         所以「一屏 26 个」的旧说法不对，必须滚。
      2) 一次滑 80px canvas 会带惯性冲过 ~200px（两行多），正好把中间那行
         跳过去 ——「主父偃 / 赵婕妤」就是被这样漏掉的（用户骂「每次都滚多」）。
         实测 40px canvas(=30 adb)/300ms 只走 ~1 行，每行都能停在完整可见的位置。
    """
    _gx_swipe(context, (640, 600), (640, 560), 300, 0.5)


def _gx_pick_scan(context, pages=6):
    """把一个朝代页签下的武将全部读出来（每屏 15 个，翻到不再新增为止）"""
    out, seen = {}, set()
    for _ in range(pages):
        cur = _gx_names(context)
        fresh = 0
        for h, pt in cur.items():
            if h in seen:
                continue
            seen.add(h)
            out[h] = pt
            fresh += 1
        if _gx_stopped():
            break
        _gx_scroll_pick(context)
        after = [t.strip() for t in _gx_names(context)]
        if not after or not fresh and set(after) <= seen:
            break
    return out


def _gx_pick_find(context, name, pages=10):
    """在当前朝代页签下滚动找某个武将，找到返回**当前屏内**的点击坐标，找不到返回 None。

    ★ v2.9.39：原来两段几乎重复的循环（v2.9.31 主循环 + v2.9.36 兜底）合并成一段；
      并把「2 字名换放大倍率重读同一屏」做进逐屏判定 —— 李广、左棻 这种两字名
      在 zoom=430 下会被整块漏认（3 字名错 1 个字相似度 0.67 还能过 0.62 的线，
      2 字名错 1 个字只有 0.5，直接判否），所以 430 认不到就换 600/720 再读。
    """
    seen_pool = set()

    def scan():
        cur = _gx_names(context)
        seen_pool.update(cur)
        hit = _gx_match(cur, name)
        if hit:
            return cur, hit
        if len(name) <= 2:
            for z in (600, 720):
                c2 = _gx_names(context, zoom_h=z)
                seen_pool.update(c2)
                h2 = _gx_match(c2, name)
                if h2:
                    return c2, h2
        return cur, None

    def to_top(times, gap):
        prev = None
        for _ in range(times):
            _gx_swipe(context, (640, 540), (640, 645), 380, gap)   # 从上往下=回顶
            cur = tuple(sorted(_gx_names(context)))
            if cur == prev:
                break
            prev = cur

    to_top(3, 0.45)
    idle = 0
    for _ in range(pages):
        cur, hit = scan()
        if hit:
            return cur[hit]
        tpl = _gx_tpl_match(context, name)      # OCR 漏检的两字名兜底
        if tpl:
            print(f"[GuiX]「{name}」OCR 没认出来，用字条模板定位到了")
            return tpl
        before = tuple(sorted(cur))
        if _gx_stopped():
            return None
        _gx_scroll_pick(context)
        time.sleep(0.45)   # 等惯性停稳
        after = tuple(sorted(_gx_names(context)))
        if after == before:
            idle += 1
            if idle >= 2:
                break
        else:
            idle = 0
    # 兜底：回顶再滚一遍，等得更久（v2.9.36 那条独立路径）
    if not _gx_stopped():
        to_top(4, 0.5)
        idle = 0
        for _ in range(14):
            cur, hit = scan()
            if hit:
                return cur[hit]
            before = tuple(sorted(cur))
            _gx_scroll_pick(context)
            time.sleep(0.55)
            after = tuple(sorted(_gx_names(context)))
            if after == before:
                idle += 1
                if idle >= 2:
                    break
            else:
                idle = 0
    print(f"[GuiX] 整页翻完没有「{name}」，这页认到的名字：" + " ".join(sorted(seen_pool)))
    return None


def _gx_match(pool, name):
    """目标名 → 候选池里的真实名字；对不上返回 None（宁可跳过也绝不猜错人）。

    ★ v2.9.24：删掉原来「等长且首字相同就匹配」的规则 —— 那会把
      钟离眛→钟无艳、左思→左慈、马隆→马超 等一堆不同武将错配，
      用户当场抓到身份模式把钟无艳归隐了。
      现在只接受：精确命中 → GX_ALIAS 命中 → 相似度>=0.80 的唯一候选。
      相似度并列多个（如两个都姓钟）一律不猜，返回 None。
    """
    from difflib import SequenceMatcher
    if name in pool:
        return name
    alias = GX_ALIAS.get(name)
    if alias and alias in pool:
        return alias
    # ★ v2.9.55：三字名末尾的生僻字（惇/偃/眛）OCR 常年吃掉，只剩前两个字。
    #   「是前缀且名单里只有一个人符合」就认下（夏侯→夏侯惇、主父→主父偃）；
    #   有歧义的一律不猜（司马→司马懿/司马炎/司马睿/司马相如 直接放弃）。
    if 2 <= len(name) <= 3:
        pfx = [c for c in pool if len(c) > len(name) and c.startswith(name)]
        if len(pfx) == 1:
            return pfx[0]
    scored = []
    for c in pool:
        # 候选是另一个真实武将（例如把「曹操」当成「曹丕」的错字）时绝不猜；
        # 只有字面本就是完整真名的才允许信任，这属于选错人而不是识错字。
        if c != name and c in _pick_known_heroes():
            continue
        if abs(len(c) - len(name)) > 1:
            continue
        r = SequenceMatcher(None, name, c).ratio()
        scored.append((r, c))
    scored.sort(reverse=True)
    if not scored:
        return None
    top, c = scored[0]
    # ★ v2.9.29：0.80 太严，OCR 认错一个字（主父偃→主父 0.80 卡边界、
    #   赵奢→赵著 0.50）就漏填。降到 0.62 覆盖单字错配；
    #   钟无艳/钟离眛 只有 0.33、左思/左慈 0.50，远低于阈值，仍不会错配。
    if top < 0.62:
        return None
    # 有两个及以上同样高的候选 = 有歧义，不猜（收紧到 0.08，防降阈值后误配）
    if len(scored) > 1 and abs(scored[1][0] - top) < 0.08:
        return None
    return c
