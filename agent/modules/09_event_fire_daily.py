"""agent 模块 09_event_fire_daily（由 main.py 顺序加载；同命名空间，直接使用 main 的全局量）。
源码来源：原 agent/main.py 行 11042-14288。新增功能请新建文件，勿改已有文件名/序号。
"""



# ==================== 事件三选一：跟着游戏自己标的颜色选 ====================
# 事件界面底下三个选项，游戏会把效果说明染成绿色（净收益）或红色（有损失）。
# 以前是硬编码关键词列表 + 点第一个命中的，没列出的事件整页卡 20 秒，
# 列出来的顺序也纯靠运气 —— 「拒绝投喂」那种 50% 删掉一半牌的就是这么被点中的。
EVENT_BAR = (60, 540, 1160, 90)     # 底部三个选项条（标题 + 效果说明）
EVENT_EFFECT_Y = (583, 626)         # 效果说明那一行，判色只看它
EVENT_TAP_Y = 588                   # 点选项时用的纵坐标（框内中线）
EVENT_GREEN = 15                    # G-R 大于它算绿：实测绿 +49 / 红 -118，中间空得很
# 这些字样只在战斗界面出现。战斗底部手牌区同样是「三段都有字」，不排除会把手牌当选项点
EVENT_NOT_THREE = ("离开中", "托管", "结束回合", "本回合", "投降", "手牌", "下一步", "温馨提示")
# 2026-12-26 06:17 复盘：刚进对局那一两秒手牌/HUD 还没渲染全，底部只有「B / 温馨提示：装备轩辕剑，在打出 / 0」，
# EVENT_NOT_THREE 一个都没命中，整屏被当成三选一，乱点左列 (213,588)。真实事件三选一的标题
# 一律带【】括号（历史日志里 40 多个事件标题全如此），据此再加一道结构校验。
# 主城底部同样是「三段都有字」（好友/伙伴/武将/任务 + 公会聊天），实测整页被当成三选一，
# 反复点中部四张卡（竞技/房间/战役/煮酒），2026-11-14 08:47 就这么空转 164 秒起不了千里。
# 主城专属词命中 2 个以上就判定为主城、不参与三选一。
CITY_KEYS = ("竞技", "房间", "煮酒", "招募")
# 绿字里也常夹着代价，按最重的那条扣分（"失去全部"比"失去5太平百钱"狠得多）
EVENT_BAD = (
    ("失去全部", 70), ("删除全部", 70),
    ("失去一半", 45),
    ("随机删除", 28),
    ("删除", 22), ("失去", 12), ("减少", 15), ("降低", 15),
    ("无法", 60), ("不能", 40),
)

# 2026-12-24 用户口径（事件选项 / 火堆选项通用）：
# 优先选「增加杀的伤害」，坚决避开「减少杀的伤害」或「减少出杀次数」。
OPTION_SHA_ADD_RE = re.compile(
    r"(?:【?杀】?[的时]?伤害|出杀伤害|「杀」伤害)\s*(?:\+\s*\d+|增加|提升|提高)"
    r"|(?<!出)杀\s*\+\s*\d+"
)
OPTION_SHA_SUB_RE = re.compile(
    r"(?:【?杀】?[的时]?伤害|出杀伤害|「杀」伤害)\s*(?:[-－−—]\s*\d+|减少|降低|下降)"
    r"|(?<!出)杀\s*[-－−—]\s*\d+"
    r"|(?:出杀次数|出杀)\s*(?:[-－−—]\s*\d+|减少|降低|限制)"
    r"|(?:减少|降低|限制)\s*出杀"
    r"|将【?杀】?的伤害全部转移至战法伤害"
    r"|(?:无法|不能|禁止)\s*出杀"
)
OPTION_SHA_BONUS = 1000       # 加杀伤害：压过一切绿字/小代价
OPTION_SHA_PENALTY = -1000    # 减杀伤害/出杀次数：一票否决

# 2026-12-26 05:25 用户口径：
#   - 减少初始手牌和减少杀的伤害一样不可接受（同样 -1000 否决）；
#   - 增加初始手牌权重仅次于出杀次数、杀的伤害（+800，低于出杀次数900/杀伤害1000）；
#   - 获得武将牌得分为 -100（尽量少拿额外武将牌）。
OPTION_ATTACK_ADD_BONUS = 900
OPTION_HAND_ADD_BONUS = 800
OPTION_HERO_CARD_SCORE = -100
# 2026-12-26 06:41 用户口径：墨家巨子「选择技能/制造」附带的负面属性也按权重评估
# （战法增伤-1 / 摸牌-2 / 杀的伤害-3 统一送进 _option_score）。
# 「杀的伤害-N」已有 OPTION_SHA_SUB_RE 一票否决 -1000；战法增伤与摸牌按每点扣 200，
# 三项都有代价时量化比较，避免只靠硬编码技能白名单。
OPTION_ATTR_MINUS_UNIT = 200
OPTION_ZHANFA_SUB_RE = re.compile(
    r"(?:战法增伤|战法伤害|增伤)\s*(?:[-－−—]\s*(\d+)|减少|降低|下降)"
)
OPTION_DRAW_SUB_RE = re.compile(
    r"(?:每回合)?摸牌(?:数)?\s*(?:[-－−—]\s*(\d+)|减少|降低|下降)"
)


# 2026-12-26 11:25 用户口径：按「武将信息」面板的 8 项战役属性逐个分开计分
# （速度 / 初始手牌 / 摸牌 / 手牌上限 / 体力上限 / 杀的伤害 / 战法增伤 / 出杀次数），
# 每项增、减各一档；往牌堆加牌按 战法 / 行动 / 装备 分开，行动里的 杀 / 易 单独列出。
_ATTR_SUFFIX_ADD = r"(?:\s*[+＋]\s*\d+|\s*加\s*\d+|增加|提升|提高)"
_ATTR_SUFFIX_SUB = r"(?:\s*[-－−—]\s*\d+|\s*减\s*\d+|减少|降低|下降|削减|限制|降为)"
_ATTR_PREFIX_ADD = r"(?:增加|提升|提高)\s*(?:\d+\s*[张枚次点]?\s*)?"
_ATTR_PREFIX_SUB = r"(?:减少|降低|下降|削减|限制)\s*(?:\d+\s*[张枚次点]?\s*)?"
_ATTR_WORDS = {
    "speed": r"速度",
    "hand": r"初始手牌",
    "draw": r"(?:每回合)?摸牌(?:数)?",
    "handlimit": r"手牌上限",
    "hplimit": r"体力上限",
    "sha_damage": r"(?:【?杀】?[的时]?伤害|出杀伤害|「杀」伤害|(?<!出)杀(?=\s*[+＋\-－−—]))",
    "zhanfa_damage": r"(?:战法增伤|战法伤害|增伤)",
    "sha_count": r"(?:每回合)?出杀次数|出杀",
}
_ATTR_RE_ADD = {
    k: re.compile(r"(?:" + w + r")\s*" + _ATTR_SUFFIX_ADD + r"|" + _ATTR_PREFIX_ADD + w)
    for k, w in _ATTR_WORDS.items()
}
_ATTR_RE_SUB = {
    k: re.compile(r"(?:" + w + r")\s*" + _ATTR_SUFFIX_SUB + r"|" + _ATTR_PREFIX_SUB + w
                  + (r"|(?:无法|不能|禁止)\s*出杀" if k == "sha_count" else ""))
    for k, w in _ATTR_WORDS.items()
}


def _matched_num(text):
    m = re.search(r"\d+", str(text or ""))
    return int(m.group(0)) if m else 1


def _attr_add_score(text, W):
    """逐项统计 8 项战役属性增加带来的加分。"""
    return sum(W[f"attr_{k}_add"] for k, rx in _ATTR_RE_ADD.items() if rx.search(text))


def _attr_sub_penalty(text, W):
    """返回 (扣分正数, 否决分或 None)。

    权重 0（或正数）不扣；负数按每点扣分（最多 4 点）；≤-1000 固定视为一票否决。
    否决线固定 -1000，不随 option_veto_score 默认值变化（避免减少权重默认 0 时把负数全判成否决）。
    """
    pen = 0
    for k, rx in _ATTR_RE_SUB.items():
        m = rx.search(text)
        if not m:
            continue
        val = W[f"attr_{k}_sub"]
        if val >= 0:
            continue
        if val <= -1000:
            return 0, val      # 一票否决：不乘点数、不叠加其它加分
        pen += (-val) * max(1, min(_matched_num(m.group(0)), 4))
    return pen, None
OPTION_HAND_ADD_RE = re.compile(
    r"初始手牌\s*(?:[+＋]\s*\d+|增加|提升|提高)"
    r"|(?:增加|提升|提高)\s*(?:\d+\s*[张枚]?\s*)?初始手牌"
)
OPTION_HAND_SUB_RE = re.compile(
    r"初始手牌\s*(?:[-－−—]\s*\d+|减少|降低|下降|削减)"
    r"|(?:减少|降低|下降|削减)\s*(?:\d+\s*[张枚]?\s*)?初始手牌"
)
OPTION_ATTACK_ADD_RE = re.compile(
    r"(?:每回合)?出杀次数\s*(?:[+＋]\s*\d+|增加|提升|提高)"
    r"|(?:增加|提升|提高)\s*(?:\d+\s*次?\s*)?(?:每回合)?出杀次数"
)
OPTION_HERO_CARD_RE = re.compile(
    r"(?:获得|添加|得到|加入|赠送|给予)\s*.{0,10}?武将牌"
    r"|武将牌\s*(?:加入|进入|放进)\s*牌堆"
)

# 2026-12-26 09:32 用户口径：往牌堆添加「战法 / 杀 / 易」以外的牌，选项权重变 -60
# （装备牌、武将牌、行动牌、桃、酒、符水、随机牌等一律扣分；
#   识破、狐鸣、烈火焚城、七星祭风、夺粮劫营都是战法牌，与杀、易一样不受影响）
OPTION_DECK_ADD_SCORE = -60
OPTION_DECK_ADD_CLAUSE_RE = re.compile(
    r"(?:添加|加入|放进|放入|置入)\s*(?:[\d一二三四五六七八九十]+\s*张\s*)?"
    r"([^，。；、]{0,24}?)\s*(?:至|进|入|到)\s*(?:你与敌方|敌方|自己|己方)?牌堆"
)
OPTION_DECK_COPY_RE = re.compile(
    r"复制\s*(?:并添加\s*)?牌堆中(?:的)?\s*[\d一二三四五六七八九十]*\s*张?\s*([^，。；、]{0,16})"
)
OPTION_DECK_ADD_ALLOW = ("战法", "杀", "易", "识破", "烈火焚城", "七星祭风", "夺粮劫营", "狐鸣",
                         "太公六韬")   # 2026-12-26 用户确认：张良的太公六韬也是战法牌
OPTION_DECK_ADD_BAD = ("装备", "武器", "防具", "武将", "行动", "桃", "酒",
                       "符水", "闪", "无类型")


_DECK_ZHANFA_NAMES = ("识破", "烈火焚城", "七星祭风", "夺粮劫营", "狐鸣", "太公六韬")


def _card_category(card):
    """往牌堆加牌的类别：战法 / 装备 / 杀 / 易 / 行动（含桃、酒、符水、闪等未分类牌）。"""
    c = str(card or "").replace(" ", "")
    if not c:
        return "xingdong"
    if "战法" in c or any(w in c for w in _DECK_ZHANFA_NAMES):
        return "zhanfa"
    if any(w in c for w in ("装备", "武器", "防具")):
        return "equip"
    has_sha = "杀" in c
    has_yi = "易" in c
    if has_sha and not has_yi:
        return "sha"
    if has_yi and not has_sha:
        return "yi"
    return "xingdong"


def _deck_add_score(text, W):
    """按牌类别累加往牌堆加牌的权重（含复制牌堆里的牌）。"""
    t = str(text or "").replace(" ", "")
    clauses = list(OPTION_DECK_ADD_CLAUSE_RE.finditer(t))
    if not clauses:
        clauses = list(OPTION_DECK_COPY_RE.finditer(t))
    return sum(W["deck_" + _card_category(m.group(1)) + "_score"] for m in clauses)

# 2026-12-25 16:18 用户口径（通用三选一 + 火堆共用）：
#   +战役属性（速度/初始手牌/手牌上限/体力上限/摸牌数/出杀次数/增伤/伤害等）+100分；
#   「转移属性」不吃这项奖励，反而按硬否决处理（哪怕游戏标了绿字也不选）。
OPTION_CAMPAIGN_BONUS = 100
OPTION_ATTR_TRANSFER_PENALTY = -1000
_ATTR_WORD = (r"(?:(?<![火水木金土雷风冰毒光暗])属性|速度|初始手牌|手牌上限|体力上限|"
              r"每回合摸牌数|摸牌数|每回合出杀次数|出杀次数|战法增伤|"
              r"杀的伤害|出杀伤害|战法伤害|伤害)")
OPTION_CAMPAIGN_ADD_RE = re.compile(
    r"(?:" + _ATTR_WORD + r")\s*(?:[+＋]\s*\d+|增加|提升|提高)"
)
_ATTR_MOVE_WORD = r"(?:转移|转给|转至|转成|转换成|交换|重新分配|随机分配)"
OPTION_ATTR_TRANSFER_RE = re.compile(
    r"(?:" + _ATTR_MOVE_WORD + r").{0,12}" + _ATTR_WORD
    + r"|" + _ATTR_WORD + r".{0,12}(?:" + _ATTR_MOVE_WORD + r")"
)

# 2026-12-26 11:31 用户口径：去掉「奸雄相邀」的特殊性，不再对「获得30太平百钱」单独加分，所有事件统一按属性/牌堆/绿字评分。

# 2026-12-26 用户口径：获得/失去太平百钱按每枚权重计分，权重在面板可调：
#   option_money_gain（默认+10/枚）：获得X太平百钱 / 太平百钱+X → +X×gain
#   option_money_loss（默认-10/枚）：失去X太平百钱 / 太平百钱-X → +X×loss（负数即扣分）
#   带「持续Y场」时失去总额再乘 Y（如失去5持续3场、loss=-10 → 5×3×(-10)=-150）。
# 「失去全部/失去一半太平百钱」无具体枚数，不套此规则，仍按 EVENT_BAD 原扣分。
COIN_LOSS_RE = re.compile(r"失去(\d+)枚?太平百钱|太平百钱[-－−](\d+)")
COIN_GAIN_RE = re.compile(r"获得(\d+)枚?太平百钱|太平百钱[+＋](\d+)")
COIN_ROUNDS_RE = re.compile(r"持续(\d+)场")
MONEY_ALL_LOSS_RE = re.compile(r"失去全部太平百钱")
MONEY_HALF_LOSS_RE = re.compile(r"失去一半太平百钱")
MONEY_DOUBLE_RE = re.compile(
    r"(?:太平百钱|百钱)[^，。；]{0,8}(?:翻倍|双倍)|(?:翻倍|双倍)[^，。；]{0,8}(?:太平百钱|百钱)"
)


def _money_score_delta(t, w):
    """太平百钱净增减分（正加负扣）、明细列表、需从 EVENT_BAD 剔除的重复扣分词。t 需已去空格。"""
    delta = 0
    details = []
    skip_bad = set()
    gain_w = w.get("option_money_gain", 10)
    loss_w = w.get("option_money_loss", -10)
    for m in COIN_GAIN_RE.finditer(t):
        n = int(m.group(1) or m.group(2))
        pts = n * gain_w
        delta += pts
        details.append(f"得{n}×{gain_w}={pts:+d}")
    for m in COIN_LOSS_RE.finditer(t):
        n = int(m.group(1) or m.group(2))
        tail = t[m.end():m.end() + 20]
        rm = COIN_ROUNDS_RE.search(tail)
        rounds = int(rm.group(1)) if rm else 1
        pts = n * rounds * loss_w
        delta += pts
        details.append(f"失{n}×{rounds}场×{loss_w}={pts:+d}")
        if loss_w < 0:
            skip_bad.add("失去")
    if MONEY_ALL_LOSS_RE.search(t):
        v = w.get("option_money_all_loss", -70)
        delta += v
        details.append(f"失去全部{v:+d}")
        skip_bad.update(("失去全部", "失去"))
    if MONEY_HALF_LOSS_RE.search(t):
        v = w.get("option_money_half_loss", -45)
        delta += v
        details.append(f"失去一半{v:+d}")
        skip_bad.update(("失去一半", "失去"))
    if MONEY_DOUBLE_RE.search(t):
        v = w.get("option_money_double", 100)
        delta += v
        details.append(f"百钱翻倍{v:+d}")
    return delta, details, skip_bad


def _option_score(text, green=False):
    """选项综合得分（各项权重来自 studio/weights.json，改完即时生效）。

    8 项战役属性（速度/初始手牌/摸牌/手牌上限/体力上限/杀的伤害/战法增伤/出杀次数）
    增、减各按独立权重计分；减分权重 <0 按点扣分，≤-1000 时一票否决；
    往牌堆加牌按 战法 / 杀 / 易 / 行动 / 装备 分类计分；
    另有 绿字、获得武将牌、转移属性、获得/失去太平百钱（每枚权重×场数）与 EVENT_BAD 代价扣分。
    """
    t = str(text).replace(" ", "")
    w = _load_weights(verbose=True)
    green_bonus = w["option_green_bonus"] if green else 0
    if OPTION_ATTR_TRANSFER_RE.search(t):
        return w["option_veto_score"] + green_bonus
    sub_pen, veto = _attr_sub_penalty(t, w)
    if veto is not None:
        return veto + green_bonus
    if OPTION_HERO_CARD_RE.search(t):
        return w["option_hero_card_score"]
    # 往牌堆加装备/行动等负分牌时直接返回该分类分（不吃绿字），沿用既有抑制口径
    deck = _deck_add_score(t, w)
    if deck < 0:
        return deck
    money_delta, _md, skip_bad = _money_score_delta(t, w)
    # 已按独立百钱权重计分的项，不再重复吃 EVENT_BAD 里的「失去/失去全部/失去一半」
    bad = max([s for w_, s in EVENT_BAD if w_ in t and w_ not in skip_bad] or [0])
    return _attr_add_score(t, w) + deck + money_delta + green_bonus - bad - sub_pen


def _event_color(img, x1, x2):
    """选项框效果文字的绿红倾向：G-R 越大越绿"""
    sub = img[EVENT_EFFECT_Y[0]:EVENT_EFFECT_Y[1], x1:x2]
    if sub.size == 0:
        return 0.0
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    mask = (hsv[:, :, 1] > 90) & (hsv[:, :, 2] > 110)
    px = sub[mask]
    if len(px) < 30:
        return 0.0
    return float(px[:, 1].astype(int).mean() - px[:, 2].astype(int).mean())


@AgentServer.custom_recognition("event_three")
class EventThree(CustomRecognition):
    """底部三等分的三个选项框：三段各自都有字才算三选一"""

    def analyze(self, context, argv):
        incoming = getattr(argv, "image", None)
        page = _all_ocr(context, image=incoming)
        if not page:
            return None
        text = " ".join(t for t, _ in page)
        # 2026-12-24 09:12 实机：伙伴（宠物）界面底部按钮 + 右栏「技能触发概率提升3%」被当成三选一乱点，
        # 地图页底部按钮也有同样风险；这两类界面一律不当事件三选一。
        top_left = "".join(t for t, _ in _all_ocr(context, (40, 40, 240, 60), image=incoming))
        is_guo = "治国之道" in text
        if "伙伴" in top_left or "技能触发概率" in text or (
                not is_guo and ("当前挑战" in text or "千里单骑" in text)):
            return None
        if _is_feifei_panel(context, _canvas(incoming), text):
            return None     # 朏朏三选一交给专门的「偶遇朏朏」，不抢
        # 战斗界面底部也是「三段都有字」的手牌区，不排除的话会疯狂点手牌，
        # 实测能连点一分多钟把整场战斗卡死
        if not is_guo and not any("坚持留下" in t for t, _ in page) and any(k in text for k in EVENT_NOT_THREE):
            return None
        if sum(1 for k in CITY_KEYS if k in text) >= 2:
            return None
        y1, y2 = EVENT_BAR[1], EVENT_BAR[1] + EVENT_BAR[3]
        width = 1280
        hit = [0, 0, 0]
        titles = [0, 0, 0]
        for _t, box in page:
            if not (y1 <= box[1] + box[3] // 2 <= y2):
                continue
            cx = box[0] + box[2] // 2
            b = min(2, max(0, int(cx * 3 // width)))
            hit[b] += 1
            if "【" in _t and "】" in _t:
                titles[b] += 1
        if sum(1 for n in hit if n) < 3:
            return None
        if sum(1 for n in titles if n) < 2 and not any("坚持留下" in t for t, _ in page):
            return None     # 至少两个选项带【】标题才算真事件（项羽事件等无括号选项除外），排除战斗 HUD/提示条
        return (EVENT_BAR[0], EVENT_BAR[1], EVENT_BAR[2], EVENT_BAR[3])


@AgentServer.custom_action("event_choice")
class EventChoice(CustomAction):
    """底部三选一：绿字优先，绿字之间挑代价最小的"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        img = _me_snap(context)
        items = _all_ocr(context, EVENT_BAR)
        if not items:
            print("[Event] 底部没读到文字，交给后续节点")
            return True
        page_text = " ".join(t for t, _ in _all_ocr(context))
        top_left = "".join(t for t, _ in _all_ocr(context, (40, 40, 240, 60)))
        is_guo = "治国之道" in page_text
        if "伙伴" in top_left or "技能触发概率" in page_text or (
                not is_guo and ("当前挑战" in page_text or "千里单骑" in page_text)):
            print("[Event] 这是伙伴/地图界面，不当三选一处理")
            return True
        if not is_guo and not any("坚持留下" in t for t, _ in items) and any(k in page_text for k in EVENT_NOT_THREE):
            print("[Event] 这是战斗界面（底部是手牌区），不当三选一处理")
            return True
        if sum(1 for k in CITY_KEYS if k in page_text) >= 2:
            print("[Event] 这是主城（竞技/房间/战役/煮酒 + 底栏），不当三选一处理")
            return True

        width = 1280
        buckets = {0: [], 1: [], 2: []}
        for t, box in items:
            cx = box[0] + box[2] // 2
            buckets[min(2, max(0, int(cx * 3 // width)))].append((box[1], t))
        filled = [i for i in range(3) if buckets[i]]
        if len(filled) < 2:
            print(f"[Event] 只读到 {len(filled)} 个选项框，不像三选一，跳过")
            return True
        if (sum(1 for i in filled if any("【" in t and "】" in t for _y, t in buckets[i])) < 2
                and not any("坚持留下" in t for t, _ in items)):
            print("[Event] 选项标题没有【】括号（不是真事件三选一），跳过，不点屏幕")
            return True

        mark = ("①", "②", "③")
        names = {}
        scores = {}
        best = None
        print("[Event] 事件三选一，三个选项：")
        for i in range(3):
            if not buckets[i]:
                continue
            # 每列里 y 最小的那条是标题，其余是效果说明（评分用全文，别截断漏掉杀伤害描述）
            rows = sorted(buckets[i])
            title = rows[0][1]
            desc = "".join(t for _y, t in rows[1:])
            names[i] = title[:14]
            joined = title + desc
            x1 = int(i * width / 3) + 8
            x2 = int((i + 1) * width / 3) - 8
            gr = _event_color(img, x1, x2) if img is not None else 0.0
            green = gr > EVENT_GREEN
            w_ev = _load_weights()
            jt_clean = joined.replace(" ", "")
            money_delta, coin_desc, skip_bad = _money_score_delta(jt_clean, w_ev)
            pen = max([s for w, s in EVENT_BAD if w in joined and w not in skip_bad] or [0]) + max(0, -money_delta)
            score = _option_score(joined, green)
            scores[i] = score
            tag = ""
            jt = joined.replace(" ", "")
            w = _load_weights()
            if OPTION_SHA_ADD_RE.search(jt):
                tag = " ★加杀伤害"
            elif OPTION_HAND_SUB_RE.search(jt) or OPTION_SHA_SUB_RE.search(jt):
                tag = " ✘减初始手牌" if OPTION_HAND_SUB_RE.search(jt) else " ✘减杀伤害/出杀次数"
            elif OPTION_HERO_CARD_RE.search(jt):
                tag = " ✘武将牌"
            elif OPTION_HAND_ADD_RE.search(jt):
                tag = " ★加初始手牌"
            elif OPTION_ATTACK_ADD_RE.search(jt):
                tag = " ★加出杀次数"
            coin_log = f"（百钱{money_delta:+d}:{'+'.join(coin_desc)}）" if coin_desc else ""
            print(f"[Event]   {mark[i]} {'绿' if green else '红'} G-R={gr:+.0f} 代价扣{pen}{coin_log} 得分{score}{tag}"
                  f" | {title[:14]}" + (f"：{desc[:30]}" if desc else ""))
            if best is None or score > best[0]:
                best = (score, i, joined)

        score, idx, text = best
        others = " / ".join(f"{mark[i]}{names[i]}" for i in range(3) if i != idx and i in names)
        print(f"[Event] → 选 {mark[idx]}「{names[idx]}」（得分 {score}）"
              + (f"，另两个是 {others}" if others else ""))
        # 点击位置取该列识别框的中位中心（比固定 1/6 网格更准，兼容治国之道卡片偏中间排布）
        col_cxs = sorted(b[0] + b[2] / 2.0 for _t, b in items
                         if min(2, max(0, int((b[0] + b[2] // 2) * 3 // width))) == idx)
        tap_x = int(col_cxs[len(col_cxs) // 2]) if col_cxs else int((idx + 0.5) * width / 3)
        tap_x = max(int(idx * width / 3) + 20, min(int((idx + 1) * width / 3) - 20, tap_x))
        _me_click(context, tap_x, EVENT_TAP_Y)
        time.sleep(_jitter(0.8))
        if not is_guo and _event_three_visible(context):
            # 点完必须复核面板有没有关：动画吞掉一次点击时改点次优，别原地死循环
            # （合并 v3.2.3 时 EventChoice 整段换成对方权重版，这段复核被漏掉，现补回）
            alt = sorted((i for i in scores if i != idx and i in names),
                         key=lambda i: scores[i], reverse=True)
            if alt:
                pick = alt[0]
                print(f"[Event] 三选一面板还在，改点次优 {mark[pick]}「{names.get(pick, '')}」")
                col_cx2 = sorted(b[0] + b[2] / 2.0 for _t, b in items
                                 if min(2, max(0, int((b[0] + b[2] // 2) * 3 // width))) == pick)
                tap_x2 = int(col_cx2[len(col_cx2) // 2]) if col_cx2 else int((pick + 0.5) * width / 3)
                tap_x2 = max(int(pick * width / 3) + 20, min(int((pick + 1) * width / 3) - 20, tap_x2))
                _me_click(context, tap_x2, EVENT_TAP_Y)
                time.sleep(_jitter(0.8))
                if _event_three_visible(context):
                    print("[Event] 两次都没点掉，交给 pipeline 兜底")
        if is_guo:
            # 治国之道选完卡还会翻出一个「确认」按钮，顺手点掉（pipeline「事件确认」节点作兜底）
            time.sleep(_jitter(0.9))
            for t, b in _all_ocr(context):
                if t.strip() == "确认" and b[2] < 200:
                    cx, cy = b[0] + b[2] // 2, b[1] + b[3] // 2
                    print(f"[Event] 治国之道 → 点确认 ({cx},{cy})")
                    _me_click(context, cx, cy)
                    break
        return True


# ==================== 火堆三选一：按效果选，优先加杀伤害 ====================
# 2026-12-26 13:30 实测原图修正：「安营驻寨」底部实际是【3 张】等宽横条卡片（不是 4 列！），
# 三张卡范围约为 x=[65,465] / [465,862] / [862,1265]，标题带【】在 y≈540~566，绿色效果说明在 y≈583~605。
# 旧代码抄了老 pipeline 偏左 ROI [85,533,519,44] 再均分 4 列 (150,280,409,539)，
# 导致：① 第 3 张真卡（标题在 x≈882）完全没被扫到；② 第 2/3 列切在卡片缝隙里读到描述碎片「百钱V」或空。
FIRE_TITLES = ("秣马厉兵", "劫营速战", "养精蓄锐", "研读兵法", "稳中求进",
               "积草屯粮", "以逸待劳", "广纳贤才", "固本培元")
FIRE_BAR_ROI = (60, 525, 1160, 105)                         # 三张横条卡片整体区域
FIRE_CARD_X = ((65, 465), (465, 862), (862, 1265))          # 三张卡片各自 x 边界
FIRE_TAP_Y = EVENT_TAP_Y                                    # 卡片内点击纵坐标 588


@AgentServer.custom_recognition("fire_choice")
class FireChoice(CustomRecognition):
    """火堆「安营驻寨」面板识别：底部三卡区域读到任一篝火选项标题即命中"""

    def analyze(self, context, argv):
        items = _all_ocr(context, FIRE_BAR_ROI)
        hits = sum(1 for t, _b in items if any(k in t for k in FIRE_TITLES))
        if hits >= 1:
            return FIRE_BAR_ROI
        return None


@AgentServer.custom_action("fire_pick")
class FirePick(CustomAction):
    """火堆三选一：逐张卡片 OCR（标题+完整说明），用 _option_score 选最优，优先杀伤害"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        img = _me_snap(context)
        scored = []
        for i, (x0, x1) in enumerate(FIRE_CARD_X):
            cx_card = (x0 + x1) // 2
            # 整卡宽度近 400px，普通 OCR 即可完整读到标题与整行描述（不再截断/串到邻列）
            rows = _all_ocr(context, (x0, 528, x1 - x0, 100))
            texts = sorted(rows, key=lambda r: (r[1][1], r[1][0]))
            full = "".join(t for t, _ in texts).replace(" ", "")

            # 标题只从「已知火堆标题」或「标题行带【】」里认，绝不拿描述碎片冒充选项名
            name = next((k for k in FIRE_TITLES if k in full), "")
            title_box = None
            if not name:
                for t, b in texts:
                    cy = b[1] + b[3] // 2
                    if 534 <= cy <= 576 and "【" in t and "】" in t:
                        name = t.split("【", 1)[1].split("】", 1)[0]
                        title_box = b
                        break
            else:
                for t, b in texts:
                    if name in t and b[1] + b[3] // 2 <= 576:
                        title_box = b
                        break

            gr = _event_color(img, x0 + 15, x1 - 15) if img is not None else 0.0
            green = gr > EVENT_GREEN
            if name:
                score = _option_score(full, green)
            else:
                score = -99999      # 本栏没认出标题视为无效，绝不误点碎片
            jt = full
            tag = ""
            money_delta, coin_desc, _sb = _money_score_delta(jt.replace(" ", ""), _load_weights())
            if money_delta:
                tag += f" 百钱{money_delta:+d}({'/'.join(coin_desc)})"
            if OPTION_SHA_ADD_RE.search(jt):
                tag = " ★加杀伤害"
            elif OPTION_HAND_SUB_RE.search(jt) or OPTION_SHA_SUB_RE.search(jt):
                tag = " ✘减初始手牌" if OPTION_HAND_SUB_RE.search(jt) else " ✘减杀伤害/出杀次数"
            elif OPTION_HERO_CARD_RE.search(jt):
                tag = " ✘武将牌"
            elif OPTION_HAND_ADD_RE.search(jt):
                tag = " ★加初始手牌"
            elif OPTION_ATTACK_ADD_RE.search(jt):
                tag = " ★加出杀次数"
            else:
                tag = ""
            disp_name = name or f"未识别({full[:12] or '空'})"
            print(f"[Fire]   {i+1}「{disp_name}」{'绿' if green else ''}得分{score}{tag} | {full[:48]}")
            # 点击位置：优先标题文字中心（实测有效），否则卡片中线
            if title_box is not None:
                tap_x = int(title_box[0] + title_box[2] // 2)
                tap_y = int(title_box[1] + title_box[3] // 2) + 28
                tap_y = max(560, min(606, tap_y))
            else:
                tap_x, tap_y = cx_card, FIRE_TAP_Y
            scored.append((score if name else -99999, -i, name, cx_card, FIRE_TAP_Y, tap_x, tap_y, disp_name))

        valid = [s for s in scored if s[2]]
        if not valid:
            print(f"[Fire] 三张卡都没认出标题，兜底点第 1 张卡片中心 ({scored[0][3]},{FIRE_TAP_Y})")
            _me_click(context, scored[0][3], FIRE_TAP_Y)
            return True
        valid.sort(key=lambda x: (x[0], x[1]), reverse=True)
        score, _ni, _name, _cx, _cty, tx, ty, disp_name = valid[0]
        print(f"[Fire] → 选「{disp_name}」（得分 {score}）({tx},{ty})")
        _me_click(context, tx, ty)
        return True


# ==================== 开局「开始挑战」：按钮灰着时别傻点 ====================
# 2026-11-04 实机事故：千里单骑第 117 层开局，右下角「挑战所需 118/1」，
# 「开始挑战」是灰的（资源不够/条件不满足），节点 next 第一位就是它自己 → 自循环，
# 13:00 点到 14:29 点了 289 次、一个多小时，看门狗也不会救（因为流程没"中止"）。
# 现在改成：点一次看不出效果就记账，连续 6 次还在原地就认输停手，并把界面上的
# 「挑战所需 N/M」写进日志，让人一眼知道是资源不够而不是脚本抽风。
START_BTN_ROI = (1023, 590, 178, 54)     # 「开始挑战」按钮
START_BTN_PT = (1112, 617)               # 按钮中心（1280 画布）
START_COST_ROI = (1000, 528, 250, 42)    # 「挑战所需 N/M」那一行
START_MAX_TRY = 6                        # 连续点 6 次没反应就放弃
START_RETRY_AFTER = 300                  # 放弃后隔 5 分钟再给一次机会（别永久锁死）
_start_tries = [0]
_start_giveup_at = [0.0]
_start_wait_log = [0.0]
PICK_ENTRY_PT = (1109, 397)              # 主页右侧武将卡（空位写「选择武将」）→ 点开选将面板


# ==================== 千里单骑：无尽模式守护 ====================
# 2026-12-05 用户反馈：千里单骑有两套玩法，「无尽」和「普通」，入口主页左上角切换。
# 助手只支持无尽（层数、战斗内计数、千骑凌雪成就全按无尽算），进局前必须校到无尽。
# 实机标定（1280x720 画布，2026-12-05）：
#   · 主页底部圆形徽章 = 当前模式：显示「无尽 + 层数」= 无尽；显示大写汉字（壹…捌）= 普通难度
#   · 点左上角同形状徽章 (77,166) 一次，两个模式互换（普通↔无尽 各实测一次，稳定）
#   · 左右箭头只管普通难度 壹~捌，切不到无尽，别拿它兜底
MODE_BADGE_ROI = (852, 526, 118, 86)     # 底部徽章：读当前模式
MODE_SWITCH_PT = (77, 166)               # 左上徽章：点一下切模式
MODE_NUMERALS = "壹贰叁肆伍陆柒捌"


def _qianli_mode(context):
    """读千里主页底部徽章：'endless' / 'normal' / None（读不到就不猜）"""
    try:
        items = _ocr_up(context, MODE_BADGE_ROI, zoom_h=220)
        txt = "".join((t or "") for t, _b in items).replace(" ", "")
    except Exception as e:
        print(f"[Endless] 模式读取异常：{e}")
        return None
    if "无尽" in txt:
        return "endless"
    if any(c in txt for c in MODE_NUMERALS):
        return "normal"
    return None


def _ensure_endless(context, tries=3):
    """把千里主页切到无尽模式，返回是否成功。

    只有明确读到「普通」才点；读不到就重读，绝不盲点——
    盲点会把它切反，反向再切又来回折腾，最后可能还停在普通。
    """
    for i in range(tries):
        mode = _qianli_mode(context)
        if mode == "endless":
            if i:
                print("[Endless] ◆ 已切到无尽模式")
            return True
        if mode is None:
            time.sleep(0.9)
            mode = _qianli_mode(context)
            if mode == "endless":
                print("[Endless] ◆ 已切到无尽模式")
                return True
            if mode is None:
                print("[Endless] 模式徽章读不出来，不盲切")
                return False
        print(f"[Endless] ⏳ 当前是普通模式，点左上徽章切无尽（第 {i + 1} 次）")
        context.tasker.controller.post_click(*_jitter_pt(MODE_SWITCH_PT)).wait()
        time.sleep(1.4)
    ok = _qianli_mode(context) == "endless"
    print(f"[Endless] {'◆ 已切到无尽模式' if ok else '✗ 切了 3 次仍不是无尽，照常开（日志留证）'}")
    return ok


@AgentServer.custom_recognition("start_endless_run")
class StartEndlessRunNode(CustomRecognition):
    """「开始挑战」按钮在 → 顺手把千里模式校到无尽，再交给 action 去点。

    替换掉 `千里开局` 原来那条纯 OCR 的识别，所有 next 引用它的地方自动获得校正。
    """

    def analyze(self, context, argv):
        if not any("开始挑战" in t for t, _b in _all_ocr(context, START_BTN_ROI)):
            return None
        _ensure_endless(context)
        return START_BTN_ROI


@AgentServer.custom_recognition("start_challenge")
class StartChallengeNode(CustomRecognition):
    """按钮在就算命中。

    2026-12-26 06:03 复盘：以前冷却期直接返回 None，结果「关掉选将」的 next
    （开始挑战/退出选将）全不命中 → 20 秒超时「流程未走通」→ 智能重启 6 连 →
    整套重启。冷却改由 action 原地等待，识别始终命中，流程永远有落脚点。
    """

    def analyze(self, context, argv):
        if not any("开始挑战" in t for t, _b in _all_ocr(context, START_BTN_ROI)):
            return None
        return START_BTN_ROI


@AgentServer.custom_action("click_start_challenge")
class ClickStartChallenge(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        now = time.time()
        if _start_giveup_at[0]:
            left_wait = START_RETRY_AFTER - (now - _start_giveup_at[0])
            if left_wait > 0:
                if now - _start_wait_log[0] >= 30:
                    _start_wait_log[0] = now
                    print(f"[Start] 冷却等待中，还有 {int(left_wait)} 秒再试（不卡流程）")
                time.sleep(3)
                return True
            _start_giveup_at[0] = 0.0
            _start_tries[0] = 0
            print("[Start] 冷却结束，再试一次开始挑战")
        _start_tries[0] += 1
        context.tasker.controller.post_click(*_jitter_pt(START_BTN_PT)).wait()
        time.sleep(_jitter(1.8))
        left = " ".join(t for t, _ in _all_ocr(context))
        if "开始挑战" not in left:
            print(f"[Start] 开始挑战生效，进入对局（点了 {_start_tries[0]} 次）")
            _start_tries[0] = 0
            _round_new[0] = True        # 一局只点一次，下次选将必是新局
            # 2026-11-28：新一局必须在这里清账。之前只靠「选将面板由关到开」触发，
            # 一旦 _pick_panel_state 卡在 True（上一局没走「关掉选将」），整局都不清，
            # 赠礼/信物记账跨局累积 → 第二局起大量「已拿过，跳过」→ 强度崩、二三十层就完蛋。
            _reset_gift_state("开始挑战")
            _pick_panel_state[0] = False
            return True

        # 2026-12-26 05:58：按钮灰不是资源不够，是武将卡空着（弹「请先选择武将」）。
        # 这时别再傻点，点右侧武将卡重开选将面板，交给 next 里的「自定义选将」重选。
        if "请先选择武将" in left or "选择武将" in left:
            print("[Start] 界面提示「请先选择武将」→ 点右侧武将卡重开选将")
            context.tasker.controller.post_click(*_jitter_pt(PICK_ENTRY_PT)).wait()
            time.sleep(1.3)
            _start_tries[0] = 0
            return True

        cost = ""
        for t, _b in _ocr_up(context, START_COST_ROI, zoom_h=240):
            m = re.search(r"(\d+)\s*/\s*(\d+)", t)
            if m:
                cost = m.group(0)
                break
        if _start_tries[0] >= START_MAX_TRY:
            _start_giveup_at[0] = time.time()
            print(f"[Start] ⚠ 开始挑战连点 {START_MAX_TRY} 次没反应，按钮是灰的"
                  f"，界面显示「挑战所需 {cost or '读不到'}」")
            print("[Start] ⚠ 基本是资源不够或条件未满足（不是脚本抽风）。"
                  "已停手 5 分钟，请到游戏里补足再来；补不了就会报「流程未走通」")
        else:
            print(f"[Start] 点了没进（第 {_start_tries[0]}/{START_MAX_TRY} 次）"
                  f"，界面显示「挑战所需 {cost or '读不到'}」")
        return True


# ==================== 每日日常（商店扫货 + 邮件一键领取） ====================
# 2026-10-31 新任务：主城日常购买。流程=公会商店→活动→商店→丹青阁→战役商店→青梅商店→战令商店。
# 界面标定（1280x720 画布，实机 2026-10-31）：
#   · 主城右上圆钮排：活动≈(943,152)、商店≈(1000,152)、丹青阁≈(1060,152)、招募≈(1117,152)
#   · 主城中部卡：战役≈(990,405)、煮酒≈(1117,416)；底栏公会≈(623,627)；右下角龙标=战令≈(1211,600)
#   · **G 图标(1245,85)=退出子界面回主城**（公会/活动/战役/战令的返回键都被吞，全靠它）
#   · 购买弹窗固定：最大(778,444)、「N购买」(521,496)、取消(773,495)、弹窗X(1050,139)
#   · 获得/奖励弹窗：点空白处关闭 → 点 (400,400)
#   · 商店左栏页签：礼包(112,214) 黄金(112,271) 碎银(112,328) 铜钱(112,386) 金兰(112,440)
#   · 黄金转盘：活动页左栏文字找入口；「N转动转盘」按钮 OCR 定位（首次 2 折最便宜，只转一次）
#   · 军需月令：活动列表随时间轮换，可能不在——文字扫描找到才领，找不到跳过
# 所有商品购买统一走 OCR：找到商品名 → 点卡片 → 弹窗(限购:0 就取消) → 最大 → N购买 → 关获得弹窗。

DP_MAIN_MARKS = ("煮酒", "竞技", "好友", "武将")     # 主城特征文字
DP_G_EXIT = (1245, 85)
DP_GUILD_BTN = (623, 627)
DP_GUILD_SHOP = (72, 250)
DP_ACT_BTN = (910, 188)   # 2026-12-18：新版主城多了「问策」图标，活动左移；改点图标下方文字中心（实测 1365,284 设备）
DP_SHOP_BTN = (1000, 152)
DP_PAINT_BTN = (1060, 152)
DP_CAMPAIGN_BTN = (990, 405)
DP_COOK_BTN = (1117, 416)
DP_PASS_BTN = (1211, 600)
DP_SHOP_TAB_GOLD = (112, 271)
DP_SHOP_TAB_COPPER = (112, 386)
DP_SHOP_TAB_JINLAN = (112, 440)
DP_CAMPAIGN_SHOP = (67, 191)
# 青梅商店入口：2026-11-23 实测老值 (67,191) 落在图标下方的空地上，商店根本没开，
# 但「青梅商店」四个字在煮酒页左上角常驻 → _open 的验证假通过 → 整段商品全「不在货架」。
# 新值 = adb (45,125) 换算成画布（960→1280 是 ×4/3）。
DP_COOK_SHOP = (66, 165)
DP_PASS_SHOP = (50, 175)
# 商店面板标题/内容区（x 范围）。用来验证「面板真的开了」——左侧常驻入口文字不在这段里。
DP_SHOP_AREA_X = (280, 1010)
# 商店商品网格（画布坐标）：判断滚动是否生效的取景区
DP_SHOP_GRID = (250, 130, 780, 420)
# 丹青阁左下角「每日礼包」（有红点=今天可领）。2026-11-01 实机：礼包按钮在左下角 x≈45,y≈470(设备)，
# 老值 (60,520) 落在左栏「丹青月令」上，所以这一步一直是空跑；领到的是碎银×10。
DP_DAILY_GIFT = (60, 630)
# 丹青阁左栏「丹青月令」页签（2026-11-01 踩坑记录：老值 (60,520) 落在这上面而不是礼包）。
# 用户 2026-11-05：月令要买了才有丹青令可领，做成开关，默认关 → 不开就完全不碰这块。
DP_MONTH_TAB = (60, 520)
# 活动页左栏菜单（列表可滚动）：文字都在 x<160；滚一屏 = 从 (90,600) 划到 (90,260)
ACT_LIST_X = (0, 220)
ACT_SCROLL_FROM = (90, 600)
ACT_SCROLL_TO = (90, 260)
DP_POPUP_X = (1050, 139)
DP_STORE_X = (1050, 137)        # 整屏商店弹层自己的 X（战令/公会/战役/青梅商店通用，OCR 实测 1034,121 中心）
DP_DAILY_CLAIM = (824, 533)     # 丹青阁右下「每日领取」（旁边 68元续费 是付费键，必须避开）
# 丹青阁「丹青月令」弹层的关闭 X。2026-11-06 实机标定：物理 (828,121) → 画布 (1104,161)。
# 这一层盖在丹青阁主页上时，G 退出 (1245,85) 和返回键都无效，只有这个 X 能关
# —— 昨天就是因为只点 G，6 次全失败，后面战役/煮酒/战令整段被跳过。
DP_MONTH_X = (1104, 161)
DP_POPUP_MAX = (778, 444)
DP_POPUP_BUY = (521, 496)
DP_POPUP_CANCEL = (773, 495)
DP_POPUP_TITLE_ROI = (330, 240, 280, 50)   # 购买弹窗左上角商品名（画布坐标，1280x720）
DP_POPUP_BODY_ROI = (304, 176, 676, 400)   # 购买弹窗整块面板（读里面写没写「黄金」，挡掉左栏页签）
DP_BLANK = (400, 400)

# ---------- 主城红点（用户 2026-11-07：「主界面上有什么红点也可以点一点」）----------
# 实机标定（主城 1280x720 画布，2026-11-07 13:26 那张 city12）：
#   红点是 12x12 的亮红圆点，**固定贴在按钮图标的右上角**，位置跟按钮一一对应。
#   点「红点 + (-18, +14)」必然落在按钮本体上（邮件/签到/赠礼/开开箱/结缘寻/公会/任务
#   七个实测全中）。所以不需要维护一张入口坐标表，红点在哪就点哪。
# 只扫这三个安全区。中部四卡（竞技/房间/煮酒/战役）**不扫**——那里点进去是建房、
# 进战斗、斗地主，不是「顺手点一下」的东西；左侧竖排（聊天/阵营/整理）和底部聊天区
# 也不扫，那一片的红色是聊天气泡装饰，实测会误报 2 个假红点。
DP_RED_ZONES = (
    ("顶栏", (1080, 30, 200, 90)),      # 邮件
    ("图标排", (560, 110, 680, 100)),   # 签到/问卷/活动/赠礼/开开箱/结缘寻/兑奖
    ("底栏", (540, 560, 720, 120)),     # 公会/好友/伙伴/武将/任务
)
DP_RED_TAP_OFF = (-18, 14)              # 红点在右上角 → 往左下压到按钮本体
# 邮件页（「我的信件」）关闭 X：整屏页，G 和返回键都无效，只有右上角这个 X 管用
# （2026-11-07 13:38 实测：点它一次就回主城）。物理 (890,95) → 画布 (1187,127)
DP_MAIL_X = (1187, 127)
DP_MAIL_BTN = (1179, 83)     # 主城顶栏信封图标（点它进「我的信件」）
# 邮件页左侧「一键领取」：只点这一个，绝不逐封点「领取」（2026-11-30 用户口径）
DP_MAIL_CLAIM_WORDS = ("一键领取", "键领取", "全部领取")
# 点进去之后能顺手领掉的东西（按优先级）。带付费词的绝不碰。
DP_CLAIM_WORDS = ("一键领取", "全部领取", "领取奖励", "立即领取", "签到", "领取", "免费")
DP_CLAIM_PAY = ("购买", "充值", "续费", "元", "钻石", "礼包")
# 这些是**说明文字**不是按钮，点了浪费时间（2026-11-07 实机：公会页那句
# 「公会任务完成后请及时领取赤玉」被当成按钮连点 3 次）。另外按钮文字都很短，
# 超过 10 个字的一律不当按钮。
DP_CLAIM_SKIP = ("请及时", "完成后", "可领取", "可获得", "每日奖励", "任务奖励", "前往")

# 2026-11-05 用户口径：**只买白名单里的东西，名单外一律跳过**。
# 战令币就是被战令商店那 21 次「灵犀宝盒」（50 币/个）清空的，所以白名单 + 分店白名单两道闸。
# 2026-11-10 用户要求：公会商店顺便买「天命令」（货架第二行第二个，今日剩余 5）。
# 2026-11-14 用户要求：公会商店再加「天罚令」（和天命令同档，都受「购买天命令」开关控制）。
# 2026-12-01 事故：白名单里的「兵力」在商店「黄金页」也有同名商品（用**黄金**买），
# _buy_item 又默认点「最大」→ 一次把 792 黄金全换成兵力。兵力从此永不入白名单，
# 任何用黄金结算的商品也只准买 1 份、绝不点「最大」。
DAILY_BUY_ALLOW = "军令状,名将册,灵犀宝盒,天命令,天罚令,每日招募,兵力"
# 战令商店（花战令币）只买军令状，宝盒一个都不买。
PASS_SHOP_ALLOW = "军令状"

# 公会商店货架（2026-11-10 实拍 tools/d_guildshop.png，5 列 × 2 行）：
#   第一行 更元定号 / 重整山河 / 换将令×10赤玉 / 变阵令×10赤玉 / 名将册
#   第二行 问鼎令 / 天命令 / 天罚令 / 军令状 / **10灵犀宝盒**
# 注意宝盒在货架上叫「10灵犀宝盒」（名字前面带数量），所以匹配一律用**包含**
# （"灵犀宝盒" in "10灵犀宝盒"），别改成精确相等。
GUILD_BUY_ITEMS = (("名将册", 3), ("军令状", 6), ("灵犀宝盒", 21))
GUILD_BUY_TIANMING = ("天命令", 5)      # 开关关掉就不买
GUILD_BUY_TIANFA = ("天罚令", 5)        # 2026-11-14 新增，同样受「购买天命令」开关控制


def _same_item(item, title):
    """弹窗标题和想买的商品名是不是同一个（忽略数字/空白，双向包含）。

    用来拦「点 A 的卡片、弹出来的却是 B」——战令商店这种货架密集的地方，
    点歪半格就会买到隔壁（曾经就是这样把战令币买成灵犀宝盒的）。
    """
    a = re.sub(r"[\d\s:：·]", "", item or "")
    b = re.sub(r"[\d\s:：·]", "", title or "")
    if not a or not b:
        return True
    return a in b or b in a


def _dp_flag(params, key, default=False):
    """开关参数：占位符裸跑（{xxx} 字面量）或空值时用默认。"""
    v = str(params.get(key, "") or "")
    if not v or "{" in v:
        return default
    return v.strip().lower() in ("true", "1", "yes", "on")


def _dp_on_main_city(context, items=None):
    """主城判定：只认 y>340 的特征文字（顶部标题栏属于子页面，一律不算主城）。

    2026-11-01 实机踩坑：煮酒页标题也是「煮酒」(y≈52)、战役页标题也是「战役」(y≈50)，
    原来只按文字判定 → 从青梅商店退出时把煮酒页当成了主城，后面点战令的 3 次全打在
    煮酒页的「斗地主」卡片上，整步战令丢失（日志里表现为「日常购买完成」但战令没买）。
    主城特征的位置：中部卡片「竞技/房间/战役/煮酒」y≈387，底栏「公会/好友/伙伴/武将/任务」y≈623。
    """
    for t, b in (items if items is not None else _all_ocr(context)):
        t = (t or "").strip()
        if not t:
            continue
        cx = b[0] + b[2] // 2
        cy = b[1] + b[3] // 2
        # 左下聊天框是全局的（子页面也有），里面的「公会招新」之类会把子页面刷成主城
        if cy < 340 or cx < 380:
            continue
        # 2026-11-05 踩坑：战役页卡片「山河争锋·战役进行中」含「战役」，
        # 被当成主城中部卡片 → _recover_to_city 直接返回 True，煮酒/战令全在战役页上瞎点。
        # 主城那四张卡的标题都只有 2 个字（竞技/房间/战役/煮酒），所以卡死长度 ≤4。
        if len(t) > 4:
            continue
        if cy <= 450 and any(m in t for m in ("竞技", "房间", "煮酒", "战役")):
            return True
        if cy >= 580 and any(m in t for m in ("好友", "伙伴", "武将", "任务", "公会")):
            return True
    return False


# ==================== 登录页 / 主城活动弹窗恢复（v3.0.20） ====================
# 2026-12-17 05:00 实机：游戏弹「客户端需要重启更新资源」→ 点确定 → 客户端自己重启下载 →
# 回到登录页「点击登录」→ 进主城连弹一串活动弹窗（恭喜获得 / 嘉集献礼 / 三国天意 /
# 岁华嘉宴 / 周年养成礼 / 穷奇制胜）。以前这些界面一个都不认，只能等人手动清完。
# 这里统一在 `in_main_city` 里兜：不是主城但认到这些 → 点掉一个；清干净了才判主城。
LOGIN_CLICK = (635, 517)      # 登录页「点击登录」兜底坐标（1280x720 画布）
AD_POPUP_X = {               # 活动弹窗标题 → 右上角 X（画布坐标）
    "嘉集献礼": (1000, 193),
    "三国天意": (1025, 192),
    "岁华嘉宴": (1013, 194),
    "岁华嘉集": (1013, 195),
    "水茗有鱼": (1013, 195),
    "水茗有名": (1013, 195),
    "穷奇制胜": (997, 192),
    "周年养成": (1153, 148),
}
AD_POPUP_X_FIXED = (1013, 195)  # 主城活动大弹窗右上角 X 的通用坐标（实测多期活动一致）


def _recover_blocking(context, items=None):
    """认到登录页 / 活动弹窗 / 获得奖励弹窗 → 关掉一个并返回 True。"""
    if items is None:
        items = _all_ocr(context)
    if not items:
        return False
    text = " ".join((t or "") for t, _ in items)
    if "点击登录" in text:
        box = next((b for t, b in items if "点击登录" in (t or "")), None)
        if box is not None:
            _click_box(context, box)
        else:
            context.tasker.controller.post_click(*LOGIN_CLICK).wait()
        print("[Recover] 登录页 → 点「点击登录」")
        time.sleep(2.5)
        return True
    # 2026-12-29 08:04 实机：提示框「提示 / 不在房间内 / 确定」（底部也写「点击空白处关闭」）
    # 被下面的「点击空白」分支当成奖励弹窗，连点空白 20 多次都关不掉 → 卡在启动识别。
    # 带「确定」按钮的提示框必须点确定本身。
    if "不在房间内" in text or ("提示" in text and "确定" in text):
        box = next((b for t, b in items
                    if "确定" in (t or "")
                    and 440 <= b[0] + b[2] // 2 <= 840
                    and 360 <= b[1] + b[3] // 2 <= 600), None)
        if box is not None:
            _click_box(context, box)
            print("[Recover] 提示框（不在房间内/提示）→ 点确定")
            time.sleep(1.2)
            return True
    if "点击空白" in text or "恭喜获得" in text:
        box = next((b for t, b in items
                    if ("点击空白" in (t or "")) or ("恭喜获得" in (t or ""))), None)
        if box is not None:
            _click_box(context, box)
            print("[Recover] 奖励弹窗 → 点空白关闭")
            time.sleep(1.2)
            return True
    for name, pt in AD_POPUP_X.items():
        if name in text:
            context.tasker.controller.post_click(*_jitter_pt(pt, 2)).wait()
            print(f"[Recover] 活动弹窗「{name}」→ 点 X {pt}")
            time.sleep(1.5)
            return True
    # 主城活动大弹窗每周换皮（岁华嘉集 / 水茗有鱼 / …）：标题表认不全就按共性兜底——
    # 底部中央有金色大按钮「前往活动 / 前往获得 / 前往领取」→ 点右上角固定 X。
    for t, b in items:
        t = t or ""
        if not any(k in t for k in ("前往活动", "前往获得", "前往领取")):
            continue
        cx = b[0] + b[2] // 2
        cy = b[1] + b[3] // 2
        if 400 <= cx <= 860 and 520 <= cy <= 660:
            context.tasker.controller.post_click(*_jitter_pt(AD_POPUP_X_FIXED, 2)).wait()
            print(f"[Recover] 主城活动弹窗（{t} @{cx},{cy}）→ 点 X {AD_POPUP_X_FIXED}")
            time.sleep(1.5)
            return True
    return False


@AgentServer.custom_recognition("in_main_city")
class InMainCityReco(CustomRecognition):
    """主城判定，复用日常那套 `_dp_on_main_city`（已排除子页面标题与左下聊天框）。

    2026-12-12 实机：`进入战役` 原来的判据是底部栏的「伙伴」，可**战役大厅底部也有
    「公会/好友/伙伴/武将/任务」**，于是它在大厅里又命中一次，拿主城坐标 (990,386)
    去点大厅的卡 —— 点进虎牢关/煮酒，`进入千里` 认不到「千里单骑」，整轮卡死重启。
    改用主城专属判据后，大厅里不会再重复触发。
    v3.0.20：不在主城时顺手把登录页 / 活动弹窗清掉（更新重启后要），清干净再判主城。
    """

    def analyze(self, context, argv):
        for _ in range(16):
            items = _all_ocr(context)
            if _recover_blocking(context, items):
                time.sleep(0.8)
                continue
            if _dp_on_main_city(context, items):
                return (400, 240, 860, 260)
            break
        return None


@AgentServer.custom_action("click_main_card")
class ClickMainCard(CustomAction):
    """在主城中部卡片区按文字找人卡片再点，坐标自适应（不再写死 990,386）。"""

    def run(self, context, argv):
        param = getattr(argv, "custom_action_param", None)
        if isinstance(param, str):          # Maa 传过来的是 JSON 字符串，不是 dict
            try:
                param = json.loads(param or "{}")
            except Exception:               # noqa: BLE001
                param = {}
        if not isinstance(param, dict):
            param = {}
        want = str(param.get("text") or "战役").strip()
        best = None
        for t, b in _all_ocr(context):
            t = (t or "").strip()
            if not t or len(t) > 4 or want not in t:
                continue
            cy = b[1] + b[3] // 2
            if 300 <= cy <= 500 and b[0] + b[2] // 2 >= 380:
                best = b
                break
        if best is None:
            # 宁可不点也不乱点：主城认不到「战役」卡，说明不是主城布局（或界面还在动画），
            # 点固定坐标会落进隔壁卡片（12-12 21:47 就是这么点进煮酒页卡死一整轮的）。
            print(f"[MainCity] 没认到「{want}」卡片，本次不点击（交给后续节点重试）")
            return True
        cx = best[0] + best[2] // 2
        cy = best[1] + best[3] // 2
        print(f"[MainCity] 点「{want}」卡 ({cx},{cy})")
        context.tasker.controller.post_click(*_jitter_pt((cx, cy), 3)).wait()
        return True


def _reddot_points(img, zones=None, min_area=40, max_area=800, min_wh=6,
                   ar=(0.55, 1.8), fill=0.45):
    """在画布图上找「红点」角标，返回 [(x, y)]（画布坐标）。

    判据：亮红（HSV 双段，S/V 都 ≥150）的连通块，规整正方形、实心。
    游戏的红点就是这种圆点；背景里的红色装饰要么太大、要么形状/填充率不合格。

    参数默认值是**主城**的（红点 12px，只在 DP_RED_ZONES 三个安全区里认）；
    二级页面（活动大厅/任务面板）的红点大一号（17~18px），传
    zones=全屏 + min_wh=9 + ar=(0.7,1.45) + fill=0.6 来扫，实测零误报。
    """
    if img is None:
        return []
    zones = zones or DP_RED_ZONES
    # 区域可以写成 (x,y,w,h)，也可以写成 ("名字", (x,y,w,h))——两种都收
    ranges = []
    for z in zones:
        if len(z) == 2 and isinstance(z[1], (tuple, list)):
            ranges.append(tuple(z[1]))
        else:
            ranges.append(tuple(z))
    try:
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        mask = cv2.bitwise_or(
            cv2.inRange(hsv, (0, 150, 150), (8, 255, 255)),
            cv2.inRange(hsv, (172, 150, 150), (180, 255, 255)),
        )
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        n, _lab, stats, cents = cv2.connectedComponentsWithStats(mask, 8)
    except Exception as e:  # noqa: BLE001
        print(f"[Daily] 红点检测失败: {e}")
        return []
    out = []
    for i in range(1, n):
        _x, _y, w, h, area = stats[i]
        if area < min_area or area > max_area or w < min_wh or h < min_wh:
            continue
        if not (ar[0] <= w / float(h) <= ar[1]):
            continue
        if area / float(w * h) < fill:
            continue
        cx, cy = int(cents[i][0]), int(cents[i][1])
        for (_zx, _zy, zw, zh) in ranges:
            if _zx <= cx <= _zx + zw and _zy <= cy <= _zy + zh:
                out.append((cx, cy))
                break
    out.sort()
    return out


@AgentServer.custom_action("handle_daily_purchase")
class HandleDailyPurchase(CustomAction):
    """每日日常：把各处商店的免费/限购资源扫一遍，最后把邮件一键领取掉。

    开关：wheel=黄金转盘（默认开，只转 20 黄金的 2 折）、recruit=每日招募（20 黄金，默认开）。
    每一步都独立容错：某一步卡住只记日志，不影响后面步骤。
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            return self._run(context, argv)
        except _StopSignal:
            print("[Daily] 收到停止信号 → 立刻收手")
            return True
        except Exception as e:
            print(f"[Daily] 异常: {e}")
            return True

    # ---------- 基础动作 ----------
    @staticmethod
    def _tap(context, pt, delay=1.0, tag=""):
        context.tasker.controller.post_click(*_jitter_pt(pt)).wait()
        if tag:
            print(f"[Daily] {tag}")
        time.sleep(_jitter(delay))

    @staticmethod
    def _shot(context, tag):
        """存一张现场图到 studio/logs/daily_<tag>.png（有争议时翻图）。"""
        return _save_shot(context, "daily_" + tag)

    # 恢复动作序列：点空白（关获得弹窗）→ 各处弹窗 X → 丹青月令 X → G 退出 → 返回键
    _RECOVER_ACTIONS = (
        ("点空白", DP_BLANK),
        ("关弹窗X", DP_POPUP_X),
        ("关月令X", DP_MONTH_X),
        ("G退出", DP_G_EXIT),
    )

    _qianli_battle_note = False       # 「还在战斗里」只提示一次，别每轮刷屏

    @classmethod
    def _screen_sig(cls, context):
        """当前屏的文字指纹（排序后的全文），用来判断某个点击到底有没有推进画面。"""
        return "|".join(sorted((t or "").strip() for t, _ in _all_ocr(context)))[:400]

    @classmethod
    def _leave_qianli(cls, context):
        """千里单骑的退出链：地图 →(回旋标)→ 主页 →(回旋标)→ 战役大厅 →(回旋标)→ 主城。

        2026-12-11 实机逐点验证：这三个页面右上角是同一个金色回旋标 (1231,88)；
        G 图标 (1245,85) 和 X 在这三层完全没反应；BACK 在地图页等于「结束本局」。
        返回 True = 认出来了并点了一下（交给恢复循环继续剥下一层）。
        """
        blob = " ".join((t or "") for t, _ in _all_ocr(context))
        if "当前挑战" in blob:                                  # 地图页
            cls._tap(context, DP_QIANLI_BACK, 1.9, "恢复:千里地图→主页")
            return True
        if "继续挑战" in blob or "难度选择" in blob:              # 千里主页
            cls._tap(context, DP_QIANLI_BACK, 1.9, "恢复:千里主页→战役大厅")
            return True
        if "千里单骑" in blob and any(w in blob for w in
                                  ("武侯讲武", "龚行天罚", "虎牢关", "山河争锋")):
            cls._tap(context, DP_QIANLI_BACK, 1.9, "恢复:战役大厅→主城")   # 战役大厅
            return True
        if ("离开中" in blob or "托管" in blob) and "轮" in blob:
            if not cls._qianli_battle_note:
                cls._qianli_battle_note = True
                print("[Daily] 还在千里的战斗里（战斗内退不出去），等这一场打完再退")
        return False

    @classmethod
    def _close_city_notice(cls, context):
        """关掉主城上的公告/战令升级/活动弹窗。

        2026-12-27 12:14 实机：主城挂着「公会招新 / 战令升级 / 确定」弹窗，
        但弹窗没挡住 y>340 的主城卡片和底栏字，_dp_on_main_city 直接判「已回到主城」，
        于是公会/活动/商店/丹青阁/战役/煮酒/战令/邮件/好友 9 个入口各点 2~3 次全打在弹窗上，
        整轮日常一个都没买成。这里在恢复循环开头先把这类遮挡弹窗剥掉。
        """
        items = _all_ocr(context)
        text = " ".join((t or "") for t, _ in items)
        # 战令升级 / 公会招新公告 / 服务器公告：模态框，带中部「确定 / 我知道了 / 关闭」按钮。
        # 必须要求按钮在 x>380 且 y>200，避免误点左下聊天框里的「公会招新」+ 别处的「确定」。
        if any(k in text for k in ("战令升级", "公会招新", "服务器公告", "停服公告", "版本更新")):
            for word in ("我知道了", "确定", "关闭"):
                box = next((b for t, b in items
                            if word in (t or "")
                            and b[0] + b[2] // 2 > 380 and b[1] + b[3] // 2 > 200), None)
                if box is not None:
                    _click_box(context, box)
                    print(f"[Daily] 主城遮挡弹窗 → 点「{word}」")
                    time.sleep(1.4)
                    return True
        # 活动大弹窗（嘉集献礼 / 三国天意 / 岁华嘉宴 …）：沿用登录恢复那套右上角 X
        for name, pt in AD_POPUP_X.items():
            if name in text:
                context.tasker.controller.post_click(*_jitter_pt(pt, 2)).wait()
                print(f"[Daily] 主城活动弹窗「{name}」→ 点 X {pt}")
                time.sleep(1.5)
                return True
        return False

    @classmethod
    def _recover_to_city(cls, context, tries=10):
        """万能回主城：由内到外剥层，并且**每一步都验证画面有没有变，不变就换下一招**。

        2026-11-01 两个实机结论（v2.7.2 重写的原因）：
          1. 主城「商店」是**整屏页**，点右上角那个 X(1050,137) 一点反应都没有 —— 它是
             公会/战役/青梅/战令那种**弹层**商店的 X。旧代码只要屏上出现「商店」二字就
             一直点它并 continue，永远轮不到 G 退出 → 原地循环 10 次、后面 4 步全跳过。
          2. 旧代码判「购买弹窗」用的是 `取消 + 购买`，可商店货架上的价格按钮本来就叫
             「800购买」，于是整屏商店页被误判成弹窗，点 (773,495) 的取消也点空。
             现在必须同时看到「最大」或「拥有」这类**只有购买弹窗才有**的字才算弹窗。

        所以现在改成"点了没变化就记一次失败、失败两次就换招"的自适应顺序：
        取消 → 点空白(关获得) → 商店自己的 X → G 退出(1245,85) → 返回键。
        任何一招被吃掉两次就自动跳过，不会再有死循环。
        """
        fails = {}

        def attempt(name, pt, delay, text):
            before = cls._screen_sig(context)
            cls._tap(context, pt, delay, f"恢复:{text}")
            if cls._screen_sig(context) == before:
                fails[name] = fails.get(name, 0) + 1
                print(f"[Daily] 恢复:{text} 点了没变化（{fails[name]}/2）")

        for i in range(tries):
            # 0.-1) 先剥主城遮挡弹窗（战令升级/公会招新公告/活动大弹窗）：
            #       它们不遮住主城特征字，必须先关掉再判主城，否则九个入口全点空。
            if fails.get("遮挡弹窗", 0) < 3 and cls._close_city_notice(context):
                fails["遮挡弹窗"] = fails.get("遮挡弹窗", 0) + 1
                continue
            if _dp_on_main_city(context):
                if i:
                    print("[Daily] 已回到主城")
                return True
            # 0) 千里单骑里（地图/主页/战役大厅）：只有右上角回旋标能退，一层一层剥
            if cls._leave_qianli(context):
                continue
            # 0.5) 通用「提示」小弹窗（例如转盘「皮肤奖励已满…是否继续」）：点取消
            if fails.get("提示", 0) < 2 and cls._find(context, "是否继续"):
                attempt("提示", DP_PROMPT_CANCEL, 1.2, "关提示(取消)")
                continue
            # 1) 购买弹窗：必须有「最大/拥有」（货架页只有「N购买」，不会误判）
            if fails.get("取消", 0) < 2 and cls._find(context, "购买") \
                    and (cls._find(context, "最大") or cls._find(context, "拥有")):
                attempt("取消", DP_POPUP_CANCEL, 1.2, "点取消")
                continue
            # 2) 获得/奖励弹窗：点「点击空白处关闭」那行字本身
            if fails.get("空白", 0) < 2 and (cls._find(context, "点击空白") or cls._find(context, "恭喜获得")):
                before = cls._screen_sig(context)
                cls._close_acquire(context, tries=1)
                if cls._screen_sig(context) == before:
                    fails["空白"] = fails.get("空白", 0) + 1
                    print(f"[Daily] 恢复:点空白 没关掉（{fails['空白']}/2）")
                continue
            # 2.5) 丹青阁「丹青月令」弹层（68元续费 / 累计可得 / 连续30日这些字只有它有）：
            #      这层会把 G 退出和返回键都吃掉，只有右上角 X 能关掉（2026-11-06 实测）。
            #      11-06 就因为它，G 连点 6 次全失败 → 战役/煮酒/战令整段被跳过。
            if fails.get("月令X", 0) < 2 and (
                    cls._find(context, "续费") or cls._find(context, "累计可得")
                    or cls._find(context, "连续30日")):
                attempt("月令X", DP_MONTH_X, 1.7, "关月令X")
                continue
            # 2.6) 邮件页「我的信件」：整屏页，G(1245,85) 和返回键**都关不掉**
            #      （2026-11-07 13:36 实机：红点扫到邮件，领完「一键领取」后连点 5 次 G
            #      画面纹丝不动 → 整轮日常卡死在这里）。只有右上角金色 X 管用。
            if fails.get("邮件X", 0) < 2 and cls._find(context, "我的信件"):
                attempt("邮件X", DP_MAIL_X, 1.6, "关邮件X")
                continue
            # 2.7) 秦诏罚令「伐令榜」弹窗：模态框，G 和返回键都关不掉，只有右上角 X 管用
            if fails.get("伐令榜", 0) < 2 and cls._find(context, "伐令榜"):
                attempt("伐令榜", cls.QZ_CLOSE_BTN, 1.5, "关伐令榜X")
                continue
            # 3) 弹层商店自己的 X（只对弹层有效，整屏页点它没用，两次没变化就交给 G）
            if fails.get("商店X", 0) < 2 and cls._find(context, "商店", y_range=(90, 170)):
                attempt("商店X", DP_STORE_X, 1.5, "关商店X")
                continue
            # 4) G 退出：整屏子页面（商店/武将/战役/活动…）唯一可靠的退出口
            if fails.get("G", 0) < 3:
                attempt("G", DP_G_EXIT, 1.6, f"G退出({i + 1})")
                continue
            # 5) 兜底：安卓返回键（子界面里基本无效，只能当最后一招），再不行点一下空白
            if fails.get("返回", 0) < 2:
                fails["返回"] = fails.get("返回", 0) + 1
                try:
                    context.tasker.controller.post_press_key(4).wait()
                except Exception:
                    pass
                time.sleep(_jitter(0.9))
                continue
            cls._tap(context, DP_BLANK, 1.2, "恢复:点空白(兜底)")
        if _dp_on_main_city(context):
            return True
        glimpse = " | ".join(t for t, _ in _all_ocr(context))[:120]
        print(f"[Daily] 回主城失败，当前屏幕: {glimpse}")
        return False

    @classmethod
    def _open(cls, context, pt, expect, tag, x_range=None, tries=3, delay=2.2):
        """点入口并验证预期文字出现；没出现就再点（先恢复一次）。"""
        for i in range(tries):
            cls._tap(context, pt, delay, f"{tag}（第{i + 1}次）")
            if cls._find(context, expect, x_range=x_range):
                return True
            if i < tries - 1:
                cls._recover_to_city(context, tries=4)
        print(f"[Daily] {tag}失败：始终没看到「{expect}」，跳过这一步")
        return False

    @classmethod
    def _find(cls, context, word, x_range=None, y_range=None):
        """整屏 OCR 找包含 word 的文字框，返回中心点或 None。"""
        for t, b in _all_ocr(context):
            if word in (t or ""):
                cx, cy = b[0] + b[2] // 2, b[1] + b[3] // 2
                if x_range and not (x_range[0] <= cx <= x_range[1]):
                    continue
                if y_range and not (y_range[0] <= cy <= y_range[1]):
                    continue
                return (cx, cy)
        return None

    @classmethod
    def _find_any(cls, context, words, x_range=None, y_range=None):
        """多候选词，任意一个命中就返回它的中心点。

        2026-11-23：验证「商店面板开了没」不能用店名（左侧入口常驻同名文字），
        要用面板里才有的商品名，而且货架会随日期变化，所以给一组候选。
        """
        for t, b in _all_ocr(context):
            t = t or ""
            for w in words:
                if w and w in t:
                    cx, cy = b[0] + b[2] // 2, b[1] + b[3] // 2
                    if x_range and not (x_range[0] <= cx <= x_range[1]):
                        continue
                    if y_range and not (y_range[0] <= cy <= y_range[1]):
                        continue
                    return (cx, cy)
        return None

    @classmethod
    def _exit_to_city(cls, context, tries=4):
        """兼容入口：万能恢复回主城。"""
        return cls._recover_to_city(context, tries=tries + 4)

    @classmethod
    def _close_acquire(cls, context, tries=3):
        """关「恭喜获得/点击空白处关闭」弹窗。

        2026-11-01 实机：盲点 DP_BLANK(400,400) 有时正落在道具图标上，点两下都关不掉；
        「点击空白处关闭」这行字本身就是可点区域，点它的框中心一击必中。
        """
        for _ in range(tries):
            pt = cls._find(context, "点击空白") or cls._find(context, "恭喜获得")
            if not pt:
                return True
            cls._tap(context, pt, 1.0, "关获得弹窗")
        return True

    @classmethod
    def _popup_guard(cls, context):
        """弹窗里若显示限购为 0/已购完 → 点取消，返回 False（不用买了）。"""
        for t, _b in _all_ocr(context):
            if re.search(r"限购[:：]\s*0", t) or re.search(r"(今日|本月|本周)?剩余[:：]\s*0$", t) \
                    or "已购完" in t or "已领取" in t:
                cls._tap(context, DP_POPUP_CANCEL, 1.0, "已购完/限购为0 → 取消")
                return False
        return True

    @classmethod
    def _popup_title(cls, context):
        """读购买弹窗左上角的商品名（小字，必须放大）。读不到返回空串。"""
        try:
            rows = _ocr_up(context, DP_POPUP_TITLE_ROI, zoom_h=400)
        except Exception:
            return ""
        return "".join((t or "").strip() for t, _ in rows).strip()

    @classmethod
    def _popup_says_gold(cls, context):
        """购买弹窗**内部**是否写了「黄金」。

        2026-12-06 修：旧代码是 `any("黄金" in t for t, _ in _all_ocr(context))`，
        扫的是**整屏**。商店左栏常驻「礼包/黄金/碎银/铜钱/金兰」页签，弹窗盖不住左栏，
        于是任何商品的弹窗都会读到「黄金」→ 全部误判成黄金结算 → 铜钱页的灵犀宝盒也不点最大。
        （用户 10:28 日志：「铜钱页「灵犀宝盒」×2」后紧跟「弹窗是黄金结算」。）
        现在只在弹窗范围内找，背景页签读不到。
        """
        try:
            rows = _ocr_up(context, DP_POPUP_BODY_ROI, zoom_h=520)
        except Exception:
            return False
        txt = " ".join((t or "") for t, _ in rows)
        # OCR 常把「黄金」读成「黃金」（实测商店页签就出过），两种都算
        return "黄金" in txt or "黃金" in txt

    @classmethod
    def _popup_is_free(cls, context):
        """弹窗里的购买按钮是不是 **0 黄金 / 免费**（2026-12-16 黄金页「100兵力」）。

        实机弹窗按钮 OCR 读作「0购买」（画布 521,496），弹窗内还写「限购：1 / 拥有：624496」。
        只认「0购买」「免费」；任何非 0 价格（20/640/320…）都不算免费 → 宁可不买。
        """
        try:
            rows = _ocr_up(context, DP_POPUP_BODY_ROI, zoom_h=520)
        except Exception:
            rows = []
        # 逐行判，不要拼成一整串：拼起来会变成「限购:10购买」，'0' 前面的 '1' 把 0 价吞掉
        # （2026-12-16 实测就踩了这个：弹窗明明读到了「0购买」行，却被误判不是免费）。
        texts = [(t or "").replace(" ", "") for t, _ in rows]
        if any("免费" in t for t in texts):
            return True
        for t in texts:
            if re.search(r"(?:^|[^\d])0(?:黄金|黃金)?购买", t):
                return True
        # 「0」和「购买」被拆成两个框的兜底
        if any(re.fullmatch(r"0(?:黄金|黃金)?", t) for t in texts) \
                and any("购买" in t for t in texts):
            return True
        return False

    @classmethod
    def _buy_via_popup(cls, context, item, use_max=True, tag="", free_only=False):
        """当前已点开商品弹窗：最大→N购买→关获得弹窗。返回是否真的买到。

        2026-11-01 实机改：原来点完购买直接 return True，等于「点了就算买到了」，
        日志里那些 `「军令状」×1` 有一半是假的（点空/钱不够也照样报成功）。
        现在必须看到「恭喜获得 / 点击空白处关闭」才算成交。
        2026-11-04 再加一道：**先读弹窗商品名**，跟要买的不是同一个就点取消，
        并把真名打进日志（用户反馈「军令状也没买」时能一眼看出到底买到的是谁）。
        2026-12-01：记下这次是不是按「最大」买的。按最大买 = 当日限购一次买到顶，
        再找第二遍必然「没等到购买弹窗」，白白多等 6 秒（每件商品都这样，一天浪费一分多钟）。
        """
        cls._last_used_max = False
        for _attempt in range(3):
            texts = " ".join(t for t, _ in _all_ocr(context))
            if "购买" in texts and "取消" in texts:
                title = cls._popup_title(context)
                if title:
                    print(f"[Daily] 购买弹窗：{title}")
                    if item and not _same_item(item, title):
                        cls._tap(context, DP_POPUP_CANCEL, 1.0,
                                 f"弹窗是「{title}」不是「{item}」→ 取消，不乱买")
                        return False
                if not cls._popup_guard(context):
                    return False
                # 2026-12-16 用户口径：黄金页的「100兵力」是免费（0 购买），要买；
                # 但只认弹窗里明明白白写「0购买/免费」的，价格不是 0 立刻取消（绝不烧黄金）。
                if free_only and not cls._popup_is_free(context):
                    _body = " | ".join(t for t, _ in _ocr_up(context, DP_POPUP_BODY_ROI, zoom_h=520))[:90]
                    print(f"[Daily] 免费复核未过（弹窗：{_body}）→ 不买「{item}」，点取消")
                    cls._tap(context, DP_POPUP_CANCEL, 1.0, f"「{item}」不是 0 价 → 取消")
                    return False
                # 2026-12-01 事故保险：这单如果拿黄金结算，绝不点「最大」（上次点了最大，792 黄金换成兵力）。
                # 2026-12-06 修口径：**以「哪个页签的商品」为主判据**——黄金页的商品本来就是黄金结算；
                # 其它页（铜钱/碎银/金兰）的商品按页签货币卖，正常点最大。
                # 弹窗内 OCR 只当兜底（万一某件商品在铜钱页却用黄金结算，弹窗里会写「黄金」）。
                if use_max and "黄金" in (tag or ""):
                    print(f"[Daily] {tag}是黄金页 → 不点最大，只买 1 份")
                    use_max = False
                elif use_max and cls._popup_says_gold(context):
                    print("[Daily] 弹窗里写明黄金结算 → 不点最大，只买 1 份")
                    use_max = False
                if use_max and cls._find(context, "最大"):
                    cls._tap(context, DP_POPUP_MAX, 0.8, "点最大")
                    cls._last_used_max = True
                ok = False
                for _w in range(2):
                    _tag = f"购买「{item}」" if _w == 0 else f"购买「{item}」（补点一次）"
                    cls._tap(context, DP_POPUP_BUY, 1.6, _tag)
                    time.sleep(_jitter(0.7))
                    if cls._find(context, "点击空白") or cls._find(context, "恭喜获得"):
                        cls._close_acquire(context)
                        ok = True
                        break
                    # 2026-11-29 实机：第一次点购买偶尔被弹窗动画吞掉（日志「点了购买但没出获得提示」，
                    # 补跑同一商品立刻成功，白漏一个「兵力」）。所以弹窗还在就再点一次。
                    # 安全前提：必须先确认「购买」「取消」两个键还在——否则第二下会落到商店卡片上，
                    # 等于随便开了另一个商品的购买窗。
                    if not (cls._find(context, "购买") and cls._find(context, "取消")):
                        break
                if ok:
                    return True
                print(f"[Daily] 「{item}」点了购买但没出获得提示，按没买到处理")
                # 弹窗还开着（多半是战令币/碎银不够或本月剩余已 0）→ 必须点取消关掉。
                # 不关的话后面「回主城」会一直点商店 X（被弹窗盖住）死循环 10 次。
                cls._tap(context, DP_POPUP_CANCEL, 1.2, "关购买弹窗")
                return False
            time.sleep(_jitter(1.0))
        # 弹窗始终没出来：多半是点空了，或该商品「今日剩余 0」时卡片已灰不可点
        txt = " ".join(t for t, _ in _all_ocr(context))[:80]
        print(f"[Daily] 「{item}」没等到购买弹窗（当前屏：{txt}）")
        return False

    @classmethod
    def _find_retry(cls, context, word, tries=3, gap=1.2):
        """连扫几次再放弃（商店入场动画/弹窗淡出会让 OCR 瞎一瞬）。"""
        for i in range(tries):
            pt = cls._find(context, word)
            if pt:
                return pt
            if i < tries - 1:
                time.sleep(_jitter(gap))
        return None

    @classmethod
    def _shelf_dead(cls):
        """当前货架屏已经全空：一堆「已售罄」且看不到任何目标商品。

        2026-11-30 用户反馈「买完了还在那巴拉」。售罄卡片整张发灰，
        名字根本 OCR 不出来，所以按名字找不到 ≠ 没货 → 会白滚 3 屏、每件 6 秒。
        """
        rows = getattr(cls, "_shelf_rows", None) or []
        if not rows:
            return False
        # 售罄卡片上「已售罄」有时认不出，「今日剩余：0」几乎都能认到 → 两个都算
        dead = 0
        alive = 0
        for t, _ in rows:
            if "已售罄" in t or re.search(r"[剩余][:：]?\s*0$", t):
                dead += 1
            elif re.search(r"[剩余][:：]?\s*[1-9]\d*$", t):
                alive += 1
        # 至少 3 张明显售罄、且整屏看不到一件还有剩余的商品
        return dead >= 3 and alive == 0

    @classmethod
    def _find_item_up(cls, context, item, tag=""):
        """货架兜底：把商店区域放大 2 倍再 OCR 一遍（不重试，只做一次）。

        2026-11-10 用户反馈「今天公会商店怎么没买灵犀宝盒」。货架上它写的是
        「10灵犀宝盒」，名字和「今日剩余:20」挤在一张 11px 小卡片上，
        整屏 OCR 经常只认出「今日剩余」那行、拼不出商品名 → `_find` 返回 None →
        这一步被当成「没这个商品」直接跳过。所以认不到时放大一次兜底，
        并把货架上认到的名字打进日志，下次一眼就能对账。
        """
        names = []
        rows = _ocr_up(context, (60, 100, 1200, 560), 1080)
        cls._shelf_rows = rows
        for t, b in rows:
            names.append(t)
            if item in t:
                print(f"[Daily] {tag}「{item}」整屏没认到，放大后认到「{t}」")
                return (b[0] + b[2] // 2, b[1] + b[3] // 2)
        if names:
            print(f"[Daily] {tag}「{item}」不在货架；放大识别到：{' | '.join(names)[:200]}")
        return None

    @classmethod
    def _shop_panel_open(cls, context, marks=None):
        """商店面板真开了没：面板区域里必须能认到商品名/剩余量。

        2026-11-23 踩坑：`_open(..., "青梅商店")` 用店名验证，可「青梅商店」四个字在
        煮酒页左上角**常驻**，点空也能通过 → 后面整段商品在煮酒页上找，全「不在货架」。
        """
        if not marks:
            marks = ("今日剩余", "剩余", "灵犀宝盒", "名将册", "护运锁", "问鼎令", "兵力")
        try:
            rows = _ocr_up(context, (250, 120, 760, 430), zoom_h=900)
        except Exception:
            return False
        txt = "".join(t for t, _ in rows)
        return any(m in txt for m in marks)

    @classmethod
    def _scroll_shop_top(cls, context, times=4):
        """把货架滚回顶部（避免滚过头错过第一屏的东西）。

        2026-11-23 两个坑：
        ① 原先靠图像差分判断「滑到顶没有」，Maa 截图偶发返回同一帧 → 提前 break → 停在第 3 屏；
        ② 起点写成 y=170（面板标题栏），手指从标题上拖**不被 ScrollRect 接管**，滑 6 次原地不动。
        所以：起点必须落在商品区（y=430），固定滑够次数，不做判定。

        2026-11-29 提速：滑 6 次×1.35 秒=8.1 秒，而商品区一屏约 430px、每次滑 360px，
        4 次足够回顶；再把每次的等待从 0.9 收到 0.6，单次回顶降到 ~4.2 秒。
        另外调用方用 `_shop_top` 标记复用：上一件商品没滚过屏就直接跳过回顶。
        """
        for _ in range(times):
            context.tasker.controller.post_swipe(640, 200, 640, 560, 450).wait()
            time.sleep(_jitter(0.6))

    @classmethod
    def _shop_sig(cls, context):
        """商店货架指纹：把面板区域缩成 80x40 灰度，用来判断「滑动到底有没有滚」。

        2026-11-23：战役商店的商品分 3 屏，名将册在第 2 屏、10灵犀宝盒在第 3 屏，
        不滚永远买不到；而滚动是否生效不能靠 OCR（会抖），用图像差分最稳。
        """
        try:
            context.tasker.controller.post_screencap().wait()
            img = _canvas(context.tasker.controller.cached_image)
        except RuntimeError:
            return None
        if img is None:
            return None
        x, y, w, h = DP_SHOP_GRID
        crop = img[y:y + h, x:x + w]
        if crop.size == 0:
            return None
        g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        return cv2.resize(g, (80, 40), interpolation=cv2.INTER_AREA).astype(np.int16)

    @classmethod
    def _scroll_shop(cls, context):
        """在商店面板里往上滚一屏（手指向上滑 = 看后面的商品），返回滚动后的货架指纹。

        起点 (640,430) 落在第二行商品卡片上：Unity 的 ScrollRect 从按钮上拖也能滚，
        但起点贴面板底边（y≈470 以外）就滚不动——2026-11-23 实测 470 三滚全废。
        指纹只用来判断「连着滚两下都没变化 = 到底了」，不做单次判定（截图会偶发同一帧）。
        """
        context.tasker.controller.post_swipe(640, 520, 640, 260, 900).wait()
        time.sleep(_jitter(0.9))
        return cls._shop_sig(context)

    @classmethod
    def _item_sold_out(cls, context, item):
        """货架上这件商品已经「今日剩余 0」→ 别点也别滚。

        2026-11-30 用户反馈：买完之后还在货架上来回巴拉，白耗半分钟。
        根因：剩余 0 的卡片照样能被 OCR 认出名字，于是每件都点一下、
        再干等 5~6 秒购买弹窗（弹窗根本不会弹）。
        """
        try:
            rows = _ocr_up(context, (60, 100, 1200, 560), 1080)
        except Exception:
            return False
        name_box = None
        for t, b in rows:
            if item in t:
                name_box = b
                break
        if not name_box:
            return False
        for t, b in rows:
            if not ("已售罄" in t or re.search(r"[剩余][:：]?\s*0$", t)):
                continue
            # 同一张卡：剩余/售罄落在名字下方的价格位，横向偏移不大
            if -20 <= b[1] - name_box[1] <= 150 and -140 <= b[0] - name_box[0] <= 240:
                return True
        return False

    def _buy_item(self, context, item, max_times, tag="", max_pages=4, use_max=True, free_only=False):
        """在当前商店页反复买「item」：OCR 找名字点卡片，找不到就往下滚屏再找。

        2026-11-23 用户反馈：「青梅商店名将册/10灵犀宝盒都没买、公会商店10灵犀宝盒没买、
        战役商店名将册/10灵犀宝盒都没买」。实机核对：
        · 战役商店商品分 3 屏（皮肤→符→消耗品），名将册在第 2 屏、10灵犀宝盒在第 3 屏；
        · 原来只在当前屏找，找不到就当「没这个商品」，所以永远买不到。
        现在找不到就滚一屏再找，滚不动（到底）才放弃。
        2026-11-05 用户口径：**只买白名单里的东西**，不在 self.allow 的连卡片都不点。
        """
        if item not in self.allow:
            print(f"[Daily] {tag}「{item}」不在白名单（{','.join(sorted(self.allow))}）→ 跳过")
            return 0
        # 2026-12-01 事故闸门：黄金页（黄金结算）只允许「每日招募」和**免费**的「兵力」，
        # 而且一次只买 1 份、永不点「最大」。别的商品出现在黄金页说明是用黄金卖的，一律不碰。
        # 2026-12-16 用户纠正：只禁花黄金的（20 黄金每日招募/名将册），黄金页「100兵力」标价
        # 「免费」「0 购买」的必须买（每天 1 份）。free_only=True 时 _buy_via_popup 还会复核
        # 弹窗按钮真是 0 价，不是 0 就取消。
        if "黄金" in tag and item != "每日招募" and not (item == "兵力" and free_only):
            print(f"[Daily] {tag}「{item}」是黄金结算的商品 → 绝不自动买（防烧黄金）")
            return 0
        # 2026-11-29 提速：本轮已经滚到底确认过没货的商品，别被下一个步骤再空滚一遍
        if (tag, item) in getattr(self, "_soldout", ()):
            print(f"[Daily] {tag}「{item}」本轮已确认无货 → 跳过（不再空滚货架）")
            return 0
        # 2026-11-30：同一家店连续几件都点不出购买窗 = 整店已买空，别一件件再试
        if getattr(self, "_shop_dead", {}).get(tag):
            print(f"[Daily] {tag}本轮已判定售罄 → 「{item}」直接跳过")
            return 0
        bought = 0
        pages = 0
        stuck = 0
        checked_left = False
        last_sig = None
        # 只有上一件商品真的把货架滚下去了才需要回顶；没滚过就还在原位，回顶是纯浪费
        if not getattr(self, "_shop_top", False):
            self._scroll_shop_top(context)
            self._shop_top = True
        while bought < max_times:
            pt = self._find_retry(context, item, tries=2, gap=0.7)
            if not pt:
                # 整屏认不到才放大兜底（比如货架写「10灵犀宝盒」）
                pt = self._find_item_up(context, item, tag)
            if not pt:
                if self._shelf_dead():
                    print(f"[Daily] {tag}这屏全「已售罄」→「{item}」不再空滚")
                    self._shop_fail = getattr(self, "_shop_fail", {})
                    self._shop_fail[tag] = self._shop_fail.get(tag, 0) + 1
                    if self._shop_fail[tag] >= 2:
                        self._shop_dead = getattr(self, "_shop_dead", {})
                        self._shop_dead[tag] = True
                        print(f"[Daily] {tag}连续 {self._shop_fail[tag]} 次全售罄 → 本店收工")
                    break
                if pages >= max_pages:
                    break
                sig = self._scroll_shop(context)
                self._shop_top = False
                pages += 1
                # 「连着滚两下画面都没变」才认定到底；单次不变不作为依据（截图会偶发同一帧）
                if last_sig is not None and sig is not None \
                        and float(np.abs(sig - last_sig).mean()) <= 2.0:
                    stuck += 1
                    if stuck >= 3:
                        print(f"[Daily] {tag}货架到底了（滚 {pages} 屏）")
                        break
                else:
                    stuck = 0
                last_sig = sig
                print(f"[Daily] {tag}「{item}」当前屏没有，往下滚第 {pages} 屏再找")
                continue
            if not checked_left:
                checked_left = True
                if self._item_sold_out(context, item):
                    print(f"[Daily] {tag}「{item}」今日剩余 0 → 跳过（不点、不滚）")
                    break
            self._tap(context, pt, 1.2, f"点「{item}」")
            if self._buy_via_popup(context, item, use_max, tag, free_only=free_only):
                bought += 1
                print(f"[Daily] {tag}「{item}」×{bought}")
                self._shop_fail = getattr(self, "_shop_fail", {})
                self._shop_fail[tag] = 0
                # 2026-12-01：按「最大」买 = 当日限购已经买满，再找一遍只会「没等到购买弹窗」
                # （实测每件商品白等 6 秒、还要再滚一屏）。这里直接收工。
                if getattr(self, "_last_used_max", False):
                    print(f"[Daily] {tag}「{item}」已按最大买满，本轮不再找它")
                    break
                time.sleep(_jitter(1.0))   # 买完货架会重排，缓一下再找
                # 2026-11-29 提速：买成功后最多再给「一屏」的余量。货架重排/换位置都能覆盖，
                # 但不会为了第 2 个再白滚到底（实测每次白滚 20~25 秒）。
                if bought < max_times:
                    max_pages = min(max_pages, pages + 1)
            else:
                self._close_acquire(context)
                # 2026-11-30：点不出弹窗大多是「今日剩余 0」。同一家店连挂 2 件就整店收工，
                # 别让后面的商品再一件件空点、一件件干等。
                self._shop_fail = getattr(self, "_shop_fail", {})
                self._shop_fail[tag] = self._shop_fail.get(tag, 0) + 1
                if self._shop_fail[tag] >= 2:
                    self._shop_dead = getattr(self, "_shop_dead", {})
                    self._shop_dead[tag] = True
                    print(f"[Daily] {tag}连续 {self._shop_fail[tag]} 件买不动 → 判定售罄，本店收工")
                break
        if not bought:
            print(f"[Daily] {tag}「{item}」无可买（滚了 {pages} 屏也没找到或已购完）")
            self._soldout = getattr(self, "_soldout", set())
            self._soldout.add((tag, item))
        return bought

    # ---------- 各步骤 ----------
    @classmethod
    def _claim_here(cls, context, rounds=4):
        """当前页面上能领的都领掉：找「一键领取/全部领取/领取/签到/免费」，绝不碰付费键。

        点完顺手关「恭喜获得」弹窗，否则弹窗挡住下一轮识别，只能领一次。
        过滤掉说明文字（DP_CLAIM_SKIP）和长句：2026-11-07 实机在公会页把
        「公会任务完成后请及时领取赤玉」当按钮连点 3 次，白等 12 秒。
        """
        got = 0
        for _ in range(rounds):
            pt, what = None, ""
            for w in DP_CLAIM_WORDS:
                for t, b in _all_ocr(context):
                    t = (t or "").strip()
                    if w not in t or len(t) > 10:
                        continue
                    if "已领取" in t or "已领" in t:
                        continue
                    if any(p in t for p in DP_CLAIM_PAY + DP_CLAIM_SKIP):
                        continue
                    pt = (b[0] + b[2] // 2, b[1] + b[3] // 2)
                    what = t
                    break
                if pt:
                    break
            if not pt:
                break
            cls._tap(context, pt, 1.6, f"领：{what[:14]}")
            got += 1
            if cls._find(context, "点击空白") or cls._find(context, "恭喜获得"):
                cls._close_acquire(context, tries=1)
            # 2026-11-29 用户口径：邮件页「一键领取」点一次就够，别一轮轮点。
            # （实测红点段在邮件页白点 4 次「键领取」，多花 8 秒。OCR 常把「一」吃掉，
            #  所以「键领取」也要认）
            if "一键" in what or "全部" in what or "键领取" in what:
                break
        return got

    @classmethod
    def _dive_reddot(cls, context, tries=2):
        """一级页面没领到东西时，看这一页**自己的**红点，点进去再领一次（只深一层）。

        2026-11-07 实机标定：活动大厅的红点在左栏活动名右上角 (171,144)/(171,224)
        和卡片上 (487,470)，任务面板「成就」标签的红点在 (1097,118)——都比主城的大一号
        （17~18px）。用更严的尺寸门槛全屏扫，这两张图零误报。偏移沿用主城那套 (-18,+14)。
        """
        got = 0
        seen = set()
        for _ in range(tries):
            if _dp_on_main_city(context):
                return got          # 已经回主城了，别拿主城的红点当二级红点
            dots = [d for d in _reddot_points(_canvas(_grab(context)),
                                              zones=((0, 0, 1280, 720),),
                                              min_area=60, max_area=500, min_wh=9,
                                              ar=(0.7, 1.45), fill=0.6) if d not in seen]
            if not dots:
                return got
            x, y = dots[0]
            seen.add((x, y))
            cls._tap(context, (x + DP_RED_TAP_OFF[0], y + DP_RED_TAP_OFF[1]), 2.2,
                     f"二级红点 ({x},{y})")
            got += cls._claim_here(context)
        return got

    @classmethod
    def _step_mail(cls, context):
        """邮件：进「我的信件」点「一键领取」，并确认真的领到了奖励。

        2026-11-30 用户口径：只点「一键领取」，别逐封点「领取」。
        2026-12-23 修：以前在固定左半屏里找最左的「一键领取」字样就点，点完不管有没有
        真弹出「恭喜获得」都打印完成——如果点到的是信件正文/公告里的字，看起来点了其实没领。
        现在改成：全屏找候选 → 逐个点 → 必须出现「恭喜获得/点击空白」或确认框才算成功，
        没反应就换下一个候选；同时存 mail_before/after 截图便于排查。
        """
        print("[Daily] ◆ 邮件：一键领取")
        if not cls._open(context, DP_MAIL_BTN, "信件", "点邮件"):
            return
        _shot_probe(context, "mail_before")
        claimed = False
        tried_pts = []

        def _collect(rows, out):
            for t, b in rows:
                tt = (t or "").replace(" ", "")
                if not tt or len(tt) > 10:
                    continue
                if not any(w in tt for w in DP_MAIL_CLAIM_WORDS):
                    continue
                if "已领取" in tt or "已领" in tt:
                    continue
                cx, cy = b[0] + b[2] // 2, b[1] + b[3] // 2
                if any(abs(cx - px) < 45 and abs(cy - py) < 28 for px, py in tried_pts):
                    continue
                out.append((cx, cy, tt))
            return out

        for attempt in range(4):
            items = _all_ocr(context)
            cands = _collect(items, [])
            if not cands and attempt == 0:
                # 按钮字小，全屏 OCR 漏了 → 放大全屏再找一次
                try:
                    cands = _collect(_ocr_up(context, (0, 50, 1280, 670), 720), [])
                except Exception:
                    cands = []
            # 最左先（邮件页「一键领取」在左侧；右侧可能是单封「领取」）
            cands.sort(key=lambda z: (z[0], z[1]))
            if not cands:
                if attempt == 0:
                    print("[Daily] 邮件页没认到「一键领取」")
                break
            cx, cy, tt = cands[0]
            tried_pts.append((cx, cy))
            before_cnt = sum(1 for t, _ in items if "领取" in (t or ""))
            cls._tap(context, (cx, cy), 1.8, f"点「{tt}」({cx},{cy})")
            for _ in range(3):
                pt_blank = cls._find(context, "点击空白") or cls._find(context, "恭喜获得")
                pt_ok = cls._find(context, "确定")
                if pt_blank:
                    cls._close_acquire(context, tries=1)
                    claimed = True
                elif pt_ok and (cls._find(context, "是否") or cls._find(context, "确认")):
                    cls._tap(context, pt_ok, 1.4, "邮件领取确认")
                    claimed = True
                else:
                    break
            if not claimed:
                # 没弹奖励窗：看页面上「领取」字样是否变少（静默领取的新版行为）
                items_after = _all_ocr(context)
                after_cnt = sum(1 for t, _ in items_after if "领取" in (t or ""))
                if after_cnt < before_cnt:
                    claimed = True
            if claimed:
                break
            print(f"[Daily] 点了「{tt}」({cx},{cy}) 没触发领取，换下一个候选")
        if claimed:
            print("[Daily] 邮件一键领取完成")
        else:
            print("[Daily] 邮件一键领取没确认成功（可能没信件可领，或按钮没点中）")
            _shot_probe(context, "mail_fail")
        if cls._find(context, "信件"):
            cls._tap(context, DP_MAIL_X, 1.4, "关邮件X")
        cls._recover_to_city(context, tries=4)

    def _step_flowers(self, context, flower, friend_name):
        """好友送花：给好友列表里的小号每天送 100 朵「油菜花」（用户说的鲜花）。

        2026-12-16 用户新增。实机流程（画布 1280x720）：
          主城底栏「好友」(714,622) → 好友面板左栏「送礼」(136,501)
          → 右下「我的道具」里**先点油菜花卡片**（出金框；点名字下方 ≈52px 的图标）
          → **点「赠送×100」**（那排数量按钮最右）
          → **把油菜花图标拖到好友头像上**：起点就是图标、落点必须压在头像 (229,235)；
            Maa 只能点不能拖，用 adb motionevent；拖到名字区/普通点击都送不出去
          → 弹「点击空白处关闭」→ 再弹「恭喜获得 · 金兰×100」= 成功。
        好友名用于核对防送错（在界面「送花好友」里自行填写；留空则不核对）；列表只有 1/200 时才放行名字对不上。
        """
        if not flower:
            print("[Daily] 好友送花：开关关闭，不送")
            return
        name = (friend_name or "").strip() or FLOWER_FRIEND_DEFAULT
        print(f"[Daily] ◆ 好友送花：给「{name}」送 {FLOWER_ITEM}×100")
        # 1) 进好友面板
        opened = False
        txt = ""
        for i in range(2):
            self._tap(context, FLOWER_FRIEND_BTN, 2.0, f"点好友（第{i + 1}次）")
            txt = " ".join(t for t, _ in _all_ocr(context))
            if "我的好友" in txt or "添加好友" in txt or "UID" in txt or "黑名单" in txt:
                opened = True
                break
        if not opened:
            print(f"[Daily] 好友送花：没进到好友面板（当前：{txt[:60]}）→ 跳过")
            self._recover_to_city(context)
            return
        # 2) 核对好友名（防改错名字送错人）
        flat = txt.replace(" ", "")
        if name not in flat:
            if "1/200" in flat:
                print(f"[Daily] 好友送花：没读到「{name}」，但列表只有 1 位好友（1/200）→ 按唯一好友送")
            else:
                print(f"[Daily] 好友送花：好友列表里找不到「{name}」→ 为防送错人跳过（当前：{txt[:80]}）")
                self._recover_to_city(context)
                return
        # 3) 进「送礼」模式（右下出现「我的道具」）
        self._tap(context, FLOWER_GIFT_BTN, 2.0, "点送礼")
        item = None
        try:
            rows = _ocr_up(context, (600, 300, 680, 420), zoom_h=966)
        except Exception:
            rows = []
        for t, b in rows:
            if FLOWER_ITEM in (t or ""):
                item = b
                break
        if not item:
            print("[Daily] 好友送花：送礼面板没认到「油菜花」→ 跳过")
            self._recover_to_city(context)
            return
        cx, cy = item[0] + item[2] // 2, item[1] + item[3] // 2
        icon = (cx, cy + 52)
        # 4) 先点油菜花（选中出金框）
        self._tap(context, icon, 1.0, "选油菜花")
        # 5) 再点「赠送×100」（按钮行最右；OCR 找带 100 的按钮，找不到用固定点）
        btn = None
        try:
            for t, b in _ocr_up(context, (600, 560, 680, 160), zoom_h=640):
                tt = (t or "").replace(" ", "")
                if "100" in tt and ("赠送" in tt or "送" in tt):
                    btn = (b[0] + b[2] // 2, b[1] + b[3] // 2)
                    break
        except Exception:
            btn = None
        btn = btn or FLOWER_GIFT100_BTN
        self._tap(context, btn, 1.0, "点赠送×100")
        # 6) 把油菜花拖到好友头像上（必须 adb 的 motionevent）
        adb, serial = _adb_cached()
        if not adb:
            print("[Daily] 好友送花：找不到 adb，拖拽发不出去 → 跳过")
            self._recover_to_city(context)
            return
        _stash_drag(adb, serial, icon[0], icon[1], FLOWER_AVATAR[0], FLOWER_AVATAR[1],
                    hold_ms=400, steps=9, step_ms=120)
        time.sleep(1.6)
        # 7) 收弹窗并确认（点空白 → 恭喜获得 金兰×100）
        got = False
        for _ in range(5):
            rows2 = _all_ocr(context)
            txt2 = " ".join(t for t, _ in rows2)
            if "恭喜获得" in txt2 or "金兰" in txt2:
                got = True
            hit = None
            for t, b in rows2:
                tt = (t or "").replace(" ", "")
                if "点击空白" in tt or "恭喜获得" in tt:
                    hit = (b[0] + b[2] // 2, b[1] + b[3] // 2)
                    break
            if hit:
                self._tap(context, hit, 1.2, "关获得弹窗")
                continue
            if got:
                break
            time.sleep(0.8)
        if got:
            print(f"[Daily] 好友送花：「{name}」{FLOWER_ITEM}×100 已送出（弹了金兰奖励）")
        else:
            print("[Daily] 好友送花：拖完没看到「恭喜获得」（可能今天已送过，或拖拽没命中）")
        self._recover_to_city(context)

    @classmethod
    def _step_reddots(cls, context, max_taps=6):
        """主城红点：亮着的都点进去看一眼，能领的领掉，然后回主城。

        用户 2026-11-07 口径：「主界面上有什么红点也可以点一点，发挥下主观能动性」。
        实现要点：
          · 每轮都**重新截屏找红点**（点过一个，它就灭了，坐标不能缓存复用）；
          · 点过的坐标记下来，避免同一个入口在一次任务里反复点；
          · 只扫 DP_RED_ZONES 三个安全区，中庭四卡和聊天区不碰（见常量注释）；
          · 一层没东西可领就往下走一层（`_dive_reddot`），比如活动大厅 → 具体活动。
        """
        print("[Daily] ◆ 红点：主城上亮着的都点一遍")
        tried, tapped = set(), 0
        for k in range(max_taps):
            if not cls._recover_to_city(context, tries=6):
                print("[Daily] 红点：回不到主城，收手")
                break
            dots = [d for d in _reddot_points(_canvas(_grab(context))) if d not in tried]
            if not dots:
                if k:
                    print(f"[Daily] 红点：这轮点过 {tapped} 个入口，"
                          f"页面上剩下的红点是「有新内容」提示，没有可领的东西")
                else:
                    print("[Daily] 红点：主城没有亮着的红点")
                break
            if not k:
                cls._shot(context, "reddots")
                print(f"[Daily] 红点：发现 {len(dots)} 个 → "
                      + "、".join(f"({x},{y})" for x, y in dots))
            x, y = dots[0]
            tried.add((x, y))
            cls._tap(context, (x + DP_RED_TAP_OFF[0], y + DP_RED_TAP_OFF[1]), 2.0,
                     f"点红点 ({x},{y}) {tapped + 1}/{max_taps}")
            tapped += 1
            n = cls._claim_here(context)
            if n:
                print(f"[Daily] 红点：这个入口领了 {n} 次")
            else:
                n = cls._dive_reddot(context)
                if n:
                    print(f"[Daily] 红点：深入一层后又领了 {n} 次")
        if tapped:
            print(f"[Daily] 红点：共处理 {tapped} 个入口")
        cls._recover_to_city(context, tries=6)

    def _step_guild(self, context, tianming=True, tianfa=True, box=True):
        _tf = "天命令/天罚令" if (tianming and tianfa) else (
            "天命令" if tianming else ("天罚令" if tianfa else ""))
        _bx = "/灵犀宝盒" if box else ""
        print("[Daily] ◆ 公会：商店买名将册/军令状" + _bx + (f"/{_tf}" if _tf else "")
              + ("" if (box or _tf) else "（宝盒和天命令/天罚令都已关）"))
        if not self._open(context, DP_GUILD_BTN, "我的公会", "点公会"):
            return
        if not self._open_shop(context, DP_GUILD_SHOP, "公会商店"):
            self._recover_to_city(context)
            return
        items = [(n, k) for n, k in GUILD_BUY_ITEMS if box or n != "灵犀宝盒"]
        if not box:
            print("[Daily] 公会灵犀宝盒：开关关闭，不买")
        # 2026-11-29 用户口径：天命令、天罚令各自一个开关（和青梅商店一样），不再共用一个
        if tianming:
            # 天命令/天罚令便宜、今日剩余 5，先买掉，免得后面宝盒买 20 次超时把它挤掉
            items.insert(0, GUILD_BUY_TIANMING)
        if tianfa:
            items.insert(0, GUILD_BUY_TIANFA)
        for item, times in items:
            self._buy_item(context, item, times, "公会商店")
        self._tap(context, DP_POPUP_X, 1.5, "关公会商店")
        self._recover_to_city(context)

    @classmethod
    def _act_scroll(cls, context, up=False, times=1):
        """划活动左栏列表。up=True 是往回划（找上方条目）。

        2026-12-01（用户第三次问「军需月令怎么又没领」）实测：Maa 的 post_swipe 500ms
        在这台 1080p 的 MuMu 上会「甩」，一下跳两三屏、惯性还在跑就去 OCR，
        夹在中间的「军需月令」整天被跳过（日志天天「活动列表里没有军需月令」，
        手动慢慢滑一下它就在 福缘周常 下面）。改成 adb 慢拖 900ms，位移可控、不甩。
        """
        p1, p2 = (ACT_SCROLL_TO, ACT_SCROLL_FROM) if up else (ACT_SCROLL_FROM, ACT_SCROLL_TO)
        for _ in range(times):
            adb, serial = _adb_cached()
            ok = False
            if adb and serial:
                ok = _adb_swipe(adb, serial, p1[0], p1[1], p2[0], p2[1], 900)
            if not ok:
                context.tasker.controller.post_swipe(p1[0], p1[1], p2[0], p2[1], 900).wait()
            time.sleep(_jitter(1.0))

    @classmethod
    def _act_entry(cls, context, name, scrolls=10):
        """在活动页左栏点开某个活动（先慢划回顶部，再一屏一屏往下找）。

        2026-11-04 实机修复：列表项顺序每天不一样，且**目标可能排在当前滚动位置的上方**，
        旧代码只往下滑 → 每日卦象做完后「军需月令」永远在头顶上，5 次下划全白划。
        2026-12-01 再修：慢划回顶 → 逐屏 OCR 并记录见过的条目 → 连划两屏文字都没变
        就认定到底（不再死磕 8 屏，也不会甩过头把中间条目漏掉）。
        """
        cls._act_scroll(context, up=True, times=5)      # 先回顶部（到顶会自然停）
        seen = set()
        for i in range(scrolls + 1):
            pt = cls._find(context, name, x_range=ACT_LIST_X)
            if pt:
                cls._tap(context, pt, 2.4, f"进活动「{name}」")
                return True
            if i >= scrolls:
                break
            now = set()
            for t, b in _all_ocr(context):
                cx = b[0] + b[2] // 2
                if ACT_LIST_X[0] <= cx <= ACT_LIST_X[1] and (t or "").strip():
                    now.add(t.strip())
            if i and now == seen:
                print(f"[Daily] 活动列表到底了（划了 {i} 屏）")
                break
            seen = now
            cls._act_scroll(context, up=False)
        # 2026-11-14：找不到时把左栏实际文字打出来。上次「今日卦象」整段没做却查不出原因，
        # 就是因为只知道"没找到"，不知道当时列表里到底有什么。
        have = []
        for t, b in _all_ocr(context):
            cx = b[0] + b[2] // 2
            if ACT_LIST_X[0] <= cx <= ACT_LIST_X[1] and (t or "").strip():
                have.append(t.strip())
        print(f"[Daily] 活动列表里没有「{name}」，跳过。左栏看到：{have[:14]}")
        return False

    def _step_activity(self, context, wheel, quiz=False, premium=False, qinzhao=True):
        """活动：进一次活动页，按左栏从上到下做 今日卦象 → 每日问对 → 秦诏罚令 → 军需月令 → 黄金转盘。

        2026-11-05 用户口径：这几项都在活动页左栏列表里，做完一个**不用退出去再进**，
        直接往下滑点下一项就行。
        2026-11-29 用户口径：活动页第一屏就是「今日卦象」，先点它，别一进来先往下划拉。
        顺序仍保持「从上往下」，只往下滑，不会出现做底下的再回头找上面的（旧代码漏军需月令的原因）。
        **每日问对 / 秦诏罚令 都是每周四轮换活动**：列表里这周没有就跳过，不算失败；
        其余轮换活动位不要碰。
        """
        print("[Daily] ◆ 活动：今日卦象" + ("、每日问对" if quiz else "")
              + ("、秦诏罚令" if qinzhao else "") + "、军需月令"
              + ("（含高级军需）" if premium else "")
              + ("、黄金转盘" if wheel else ""))
        self._recover_to_city(context)
        if not self._open(context, DP_ACT_BTN, "今日卦象", "点活动", x_range=(0, 250)):
            self._recover_to_city(context)
            return
        time.sleep(_jitter(0.8))
        jobs = []
        # 2026-11-29 用户口径：打开活动页，第一屏（最上面）就是「今日卦象」，
        # 先把卦象点了，别一进来就先往下划拉找别的。其余仍按左栏上下顺序走。
        jobs.append(("今日卦象", self._do_guaxiang))
        # 2026-11-12 用户要求：每日问对回到活动列表了 → 每天开券答题。
        if quiz:
            jobs.append(("每日问对", self._do_wendui))
        else:
            print("[Daily] 每日问对：开关关闭，不答题")
        if qinzhao:
            # 活动左栏 OCR 常把「秦诏罚令」认成「秦诏伐令/秦诏代令」，按前缀「秦诏」找
            jobs.append(("秦诏", self._do_qinzhao))
        else:
            print("[Daily] 秦诏罚令：开关关闭，不接伐令")
        jobs.append(("军需月令", lambda ctx: self._do_junxu(ctx, premium)))
        if wheel:
            jobs.append(("黄金转盘", self._do_wheel))
        else:
            print("[Daily] 黄金转盘：开关关闭，不转")
        # 按左栏从上到下的顺序走，只往下滑就够了（_act_entry 内部还会兜底翻回顶部）
        for name, fn in jobs:
            if not self._act_entry(context, name):
                continue
            try:
                fn(context)
            except Exception as e:
                print(f"[Daily] 「{name}」异常（跳到下一项）: {e}")
        self._recover_to_city(context)

    # ========== 秦诏罚令（每周四轮换活动，2026-12-24 实装） ==========
    # 活动页左栏 → 秦诏罚令（OCR 常把第二个字认成 伐/代，一律按前缀「秦诏」找）：
    #   · 主页面：中间 5 张已接伐令卡（前往 / 已完成 0/N），底部 0/600 进度条，
    #     右下大圆钮「接取伐令」。
    #   · 点「接取伐令」→ 「伐令榜」弹窗：左侧 简单 / 进阶 / 困难 页签，右侧 4 列
    #     任务卡（可上下滑），每张卡底下「选择」（选中后变「取消」），底部 5 个已选槽
    #     和「确定接取」，右上角 X 关闭。
    # 用户 2026-12-24 口径：
    #   1) 接任务时必须切到「困难」难度；
    #   2) 不接「秣马厉兵 · 完成5次武将招募」这类招募任务；
    #   3) 接另外四个累计类任务（累计击败敌人 / 造成伤害 / 打出战法牌 / 发动武将技能）
    #      + 「参与3局千里单骑」；
    #   4) 秦诏罚令和答题（每日问对）都是**每周四轮换活动**，这周活动列表里没出现就跳过。
    QZ_ACCEPT_BTN = (1146, 585)        # 主页面右下「接取伐令」圆钮中心
    QZ_CLOSE_BTN = (1050, 135)         # 伐令榜右上角 X
    QZ_GRID_ROI = (300, 175, 740, 320)  # 伐令榜任务卡+按钮区域 (x, y, w, h)
    # (标签, 主关键词, 需要同列/同行出现的副关键词)
    QZ_TARGET_WORDS = (
        ("累计击败", "累计击败", ""),
        ("累计造成", "累计造成", ""),
        ("累计打出", "累计打出", ""),
        ("累计发动武将技能", "累计发动", "武将"),
        ("参与千里单骑", "千里单骑", ""),
    )

    @classmethod
    def _qz_grid_ocr(cls, context):
        x0, y0, w, h = cls.QZ_GRID_ROI
        x1, y1 = x0 + w, y0 + h
        rows = []
        for t, b in _all_ocr(context):
            cx, cy = b[0] + b[2] // 2, b[1] + b[3] // 2
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                rows.append(((t or "").strip(), b, cx, cy))
        return rows

    @classmethod
    def _qz_scroll_grid(cls, context, up=False):
        """在伐令榜任务网格里滑动一屏（画布坐标）。up=True 往回翻（找上面的条目）。"""
        if up:
            p1, p2 = (640, 330), (640, 480)
        else:
            p1, p2 = (640, 460), (640, 310)
        adb, serial = _adb_cached()
        ok = False
        if adb and serial:
            try:
                ok = _adb_swipe(adb, serial, p1[0], p1[1], p2[0], p2[1], 800)
            except Exception:
                ok = False
        if not ok:
            try:
                context.tasker.controller.post_swipe(p1[0], p1[1], p2[0], p2[1], 800).wait()
            except Exception:
                pass
        time.sleep(_jitter(0.9))

    @classmethod
    def _qz_visible_targets(cls, context):
        """扫描伐令榜当前屏：返回 [(label, 原文, 按钮文字或 None, 按钮中心或 None)]。"""
        rows = cls._qz_grid_ocr(context)
        out = []
        for label, primary, secondary in cls.QZ_TARGET_WORDS:
            hit = None
            for t, b, cx, cy in rows:
                if primary not in t:
                    continue
                if "招募" in t:
                    continue
                if secondary:
                    if "伙伴" in t:
                        continue
                    if secondary not in t and not any(
                            secondary in t2 and abs(c2 - cx) <= 70 and abs(y2 - cy) <= 36
                            for t2, _b2, c2, y2 in rows):
                        continue
                hit = (cx, cy, t)
                break
            if not hit:
                continue
            tcx, tcy, ttext = hit
            btn = None
            for t, b, cx, cy in rows:
                tt = (t or "").strip()
                if tt not in ("选择", "取消"):
                    continue
                if abs(cx - tcx) <= 65 and 12 <= cy - tcy <= 150:
                    d = cy - tcy
                    if btn is None or d < btn[0]:
                        btn = (d, tt, (cx, cy))
            out.append((label, ttext, btn[1] if btn else None, btn[2] if btn else None))
        return out, rows

    def _qz_select_five(self, context):
        """在伐令榜里把 5 个目标困难任务全部点「选择」并点「确定接取」，成功返回 True。"""
        targets = [x[0] for x in self.QZ_TARGET_WORDS]
        selected = set()
        for _ in range(8):
            self._qz_scroll_grid(context, up=True)
        last_sig, same_count = None, 0
        for step in range(20):
            vis, rows = self._qz_visible_targets(context)
            acted = False
            for label, ttext, btn_label, btn_pt in vis:
                if label in selected:
                    continue
                if btn_label == "取消":
                    selected.add(label)
                    print(f"[Qzhao] 已选：{ttext}（{len(selected)}/5）")
                    acted = True
                    break
                if btn_label != "选择" or not btn_pt:
                    continue
                self._tap(context, btn_pt, 0.9, f"选「{ttext}」")
                rows2 = self._qz_grid_ocr(context)
                now_cancel = any((t or "").strip() == "取消"
                                 and abs(cx - btn_pt[0]) <= 45 and abs(cy - btn_pt[1]) <= 35
                                 for t, _b, cx, cy in rows2)
                if now_cancel:
                    selected.add(label)
                    print(f"[Qzhao] 已选：{ttext}（{len(selected)}/5）")
                else:
                    print(f"[Qzhao] 点了「{ttext}」但按钮没变「取消」，下一轮复核")
                acted = True
                break
            if len(selected) >= 5:
                break
            if acted:
                continue
            sig = "|".join(sorted(t for t, _b, _cx, _cy in rows))
            if sig == last_sig:
                same_count += 1
            else:
                same_count = 0
            last_sig = sig
            if same_count >= 2:
                print("[Qzhao] 伐令榜滚到底了，找不到更多目标")
                break
            self._qz_scroll_grid(context, up=False)
        print(f"[Qzhao] 伐令榜选完 {len(selected)}/5：{sorted(selected)}")
        if len(selected) < 5:
            # 没选满就关掉弹窗，不点确定接取；下次再补（已选的会留在槽里）
            self._tap(context, self.QZ_CLOSE_BTN, 1.5, "关伐令榜（没选满）")
            return False
        pt = self._find(context, "确定接取") or (984, 546)
        self._tap(context, (pt[0], pt[1] + 2), 2.2, "点「确定接取」")
        for i in range(4):
            if not self._find(context, "伐令榜"):
                break
            self._tap(context, self.QZ_CLOSE_BTN, 1.5, f"关伐令榜（{i + 1}）")
        return True

    def _qz_claim(self, context):
        """秦诏罚令主页：只点底部确实写着「领取」的按钮（进度奖励），没有就什么都不做。"""
        try:
            claimed = 0
            for _ in range(5):
                hit = None
                for t, b in _all_ocr(context):
                    tt = (t or "").replace(" ", "")
                    cx, cy = b[0] + b[2] // 2, b[1] + b[3] // 2
                    if "领取" not in tt or "已领取" in tt or len(tt) > 8:
                        continue
                    if cy < 520 or cx < 120:
                        continue
                    hit = (cx, cy, tt)
                    break
                if not hit:
                    break
                self._tap(context, (hit[0], hit[1]), 1.5, f"秦诏罚令领奖「{hit[2]}」")
                self._close_acquire(context, tries=2)
                claimed += 1
            if claimed:
                print(f"[Qzhao] 秦诏罚令：领奖 {claimed} 次")
        except Exception as e:
            print(f"[Qzhao] 领奖检查异常（忽略）: {e}")

    def _do_qinzhao(self, context):
        try:
            print("[Qzhao] ◆ 秦诏罚令")
            texts = [t for t, _ in _all_ocr(context)]
            page = " ".join(texts)
            if "伐令榜" in page:
                self._tap(context, self.QZ_CLOSE_BTN, 1.5, "关残留伐令榜")
                texts = [t for t, _ in _all_ocr(context)]
                page = " ".join(texts)
            if "接取" not in page and "伐令" not in page:
                print("[Qzhao] 不在秦诏罚令页面，跳过")
                return
            has_task = False
            for t, b in _all_ocr(context):
                cx, cy = b[0] + b[2] // 2, b[1] + b[3] // 2
                if 240 <= cx <= 1120 and 300 <= cy <= 520 and ("前往" in t or "已完成" in t):
                    has_task = True
                    break
            if has_task:
                print("[Qzhao] 本周已经接过伐令（页面有前往/已完成卡片），不再重复接取")
                self._qz_claim(context)
                return
            self._shot(context, "qinzhao_before")
            for attempt in range(2):
                pt = self._find(context, "接取")
                target = (pt[0], pt[1] + 14) if pt else self.QZ_ACCEPT_BTN
                self._tap(context, target, 2.2, f"点「接取伐令」（第{attempt + 1}次）")
                if self._find(context, "伐令榜") or (self._find(context, "简单") and self._find(context, "困难")):
                    break
                print("[Qzhao] 没弹出伐令榜，重试")
            else:
                print("[Qzhao] 打不开伐令榜，跳过")
                return
            hard_ok = False
            for attempt in range(3):
                pt = self._find(context, "困难", x_range=(0, 340))
                self._tap(context, pt or (274, 294), 1.2, f"切难度「困难」（第{attempt + 1}次）")
                time.sleep(_jitter(0.6))
                for _ in range(3):
                    self._qz_scroll_grid(context, up=True)
                grid_texts = [t for t, _b, _cx, _cy in self._qz_grid_ocr(context)]
                if any("完成5局" in t or "累计击败" in t for t in grid_texts):
                    hard_ok = True
                    break
            if not hard_ok:
                print("[Qzhao] 点了 3 次「困难」都没读到困难任务特征（完成5局…），放弃本次接取")
                self._tap(context, self.QZ_CLOSE_BTN, 1.5, "关伐令榜（难度未确认）")
                return
            print("[Qzhao] 难度=困难（已确认）")
            if self._qz_select_five(context):
                self._shot(context, "qinzhao_done")
                texts2 = [t for t, _ in _all_ocr(context)]
                if any("前往" in t or "已完成" in t for t in texts2):
                    print("[Qzhao] 秦诏罚令：5 个困难伐令接取成功")
                else:
                    print("[Qzhao] 已点确定接取，但主页面没读到前往/已完成，请查截图")
                self._qz_claim(context)
            else:
                print("[Qzhao] 秦诏罚令接取未完成")
        except Exception as e:
            print(f"[Qzhao] 异常（跳过）: {type(e).__name__} {e}")

    # ========== 每日问对（答题活动，2026-11-12 实装）==========
    # 界面实测（1280x720）：
    #   活动页左栏点「每日问对」→ 右侧卷轴页，中间菱形「开启」按钮 (978,309)（消耗 1 张券）
    #   进入答题后：标题「第 N/3 题」在 (930,187)；题干 1~2 行在 (700,232) 起；
    #   选项恒为 4 个横排按钮，中心 x = 773/911/1050/1188，y = 387。
    #   点完弹「恭喜获得」：答对小白菜 5、答错 3，同时左上角有一句提示：
    #     答对「将军真是聪慧过人，已经连对N道题了」/ 答错「将军不要灰心，以后还有机会。」
    #     → 这句话就是判断对错的锚点（比数累计答对次数稳，那行会被弹窗压掉一半）。
    #   答错时**正确选项按钮的右边缘会画一个绿色对勾**（实测验到 x≈1099 对应选项 3），
    #     → 用它能反推出正确答案，自动补题库。这是整套自动化能越跑越准的关键。
    QUIZ_OPT_X = (773, 911, 1050, 1188)
    QUIZ_OPT_Y = 387
    QUIZ_BANK = os.path.normpath(os.path.join(IMAGE_DIR, "..", "quiz_bank.json"))

    # 离线兜底：名将杀的问对里文化常识题占比很高（已收录的 13 题里 5 题是这类），
    # 网上没有公开题库（搜到的全是另一款《三国杀名将传》），但这类题的答案可以离线判定。
    # 规则刻意做得很保守：
    #   ① 题干必须出现 key 这个短语；② 题干必须是在问「谁/哪位」（问战役、问朝代、
    #      问地点一律不碰）；③ 题干不能是否定问法（不是/不属于/错误…）；④ 答案
    #      必须真的出现在选项里。四条全满足才用，宁可漏也不猜错。
    # 只收「一问一答没有第二种说法」的典故；像「悬梁刺股」（孙敬+苏秦）、
    # 「囊萤映雪」（车胤+孙康）、「高山流水」（伯牙+子期）、「刮骨疗毒」（关羽/华佗）、
    # 「煮酒论英雄」（问曹操也问刘备）这类一问就有歧义的，一律不收 —— 收了反而带偏。
    QUIZ_KB = (
        ("寒食", "介子推"), ("游刃有余", "庖丁"), ("纸上谈兵", "赵括"),
        ("白马非马", "公孙龙"), ("图穷匕见", "荆轲"), ("图穷匕现", "荆轲"),
        ("卧薪尝胆", "勾践"), ("破釜沉舟", "项羽"), ("背水一战", "韩信"),
        ("指鹿为马", "赵高"), ("负荆请罪", "廉颇"), ("完璧归赵", "蔺相如"),
        ("一字千金", "吕不韦"), ("奇货可居", "吕不韦"), ("焚书坑儒", "秦始皇"),
        ("七步成诗", "曹植"), ("乐不思蜀", "刘禅"), ("望梅止渴", "曹操"),
        ("割须弃袍", "马超"), ("草木皆兵", "苻坚"), ("闻鸡起舞", "祖逖"),
        ("枕戈待旦", "刘琨"), ("投笔从戎", "班超"), ("凿壁偷光", "匡衡"),
        ("围魏救赵", "孙膑"), ("退避三舍", "晋文公"), ("一鸣惊人", "楚庄王"),
        ("毛遂自荐", "毛遂"), ("鸡鸣狗盗", "孟尝君"), ("杯酒释兵权", "赵匡胤"),
        ("入木三分", "王羲之"), ("约法三章", "刘邦"), ("暗度陈仓", "韩信"),
        ("四面楚歌", "项羽"), ("霸王别姬", "项羽"), ("乌江自刎", "项羽"),
        ("成也萧何", "韩信"), ("三顾茅庐", "刘备"), ("单刀赴会", "关羽"),
        ("割发代首", "曹操"), ("击鼓骂曹", "祢衡"), ("铁杵磨针", "李白"),
    )

    @staticmethod
    def _quiz_norm(s):
        """题目/选项规范化：去掉空格和所有标点，只留中英文数字（OCR 常把引号认错）。"""
        return re.sub(r"[^\w\u4e00-\u9fff]", "", s or "")

    @classmethod
    def _quiz_bank_load(cls):
        try:
            with open(cls.QUIZ_BANK, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    @classmethod
    def _quiz_bank_save(cls, bank):
        try:
            os.makedirs(os.path.dirname(cls.QUIZ_BANK), exist_ok=True)
            with open(cls.QUIZ_BANK, "w", encoding="utf-8") as f:
                json.dump(bank, f, ensure_ascii=False, indent=2, sort_keys=True)
        except Exception as e:  # noqa: BLE001
            print(f"[Quiz] 题库写入失败：{e}")

    @classmethod
    def _quiz_learn(cls, bank, q, ans):
        """把「题目 → 正确选项文字」记进题库（同题重复出现只覆盖，不重复计数）。"""
        key = cls._quiz_norm(q)
        if not key or not ans or ans.strip() in ("", "?"):
            return False
        old = bank.get(key)
        bank[key] = ans.strip()
        cls._quiz_bank_save(bank)
        if old and old != ans.strip():
            print(f"[Quiz] 题库修正：「{key[:18]}…」{old} → {ans.strip()}")
        else:
            print(f"[Quiz] 题库收录：「{key[:18]}…」→ {ans.strip()}（共 {len(bank)} 题）")
        return True

    @classmethod
    def _quiz_read(cls, context):
        """读题干 + 4 个选项。返回 (题干, [选项文本或 None]*4)。"""
        q_parts, opts = [], [None] * 4
        for t, b in _all_ocr(context):
            s = (t or "").strip()
            if not s:
                continue
            x, y, w, h = b
            cx = x + w // 2
            if 700 <= x <= 1250 and 225 <= y <= 320:
                q_parts.append((y, x, s))
            elif 690 <= x <= 1250 and 355 <= y <= 415:
                best, bd = None, 999
                for i, ox in enumerate(cls.QUIZ_OPT_X):
                    d = abs(cx - ox)
                    if d < bd:
                        best, bd = i, d
                if best is not None and bd <= 62 and opts[best] is None:
                    opts[best] = s
        q_parts.sort()
        return "".join(s for _y, _x, s in q_parts), opts

    @classmethod
    def _quiz_result(cls, context):
        """对错判断：True 对 / False 错 / None 没读到。"""
        txt = "".join(t for t, _b in _all_ocr(context, (420, 156, 240, 60)))
        if "聪慧" in txt or "连对" in txt or "答对" in txt:
            return True
        if "灰心" in txt or "还有机会" in txt:
            return False
        return None

    @classmethod
    def _quiz_green_index(cls, context):
        """答错后找绿色对勾 → 反推正确选项下标（勾画在按钮右边缘，实测偏移约 +50）。

        2026-11-12 首跑实测：12 题里 1 题（寒食节）绿勾没认出来 —— 那一帧弹窗遮罩更暗，
        固定阈值 S>45/V>55 直接漏掉。现在改成**三档阈值**（严 → 松逐级降），
        并且取「像素最多」的簇（以前取第一个簇，容易被弹窗上的装饰绿块带偏）。
        """
        img = _me_snap(context)
        if img is None:
            return None
        try:
            hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
            H = hsv[:, :, 0].astype(int)
            S = hsv[:, :, 1].astype(int)
            V = hsv[:, :, 2].astype(int)
            band = np.zeros(H.shape, bool)
            band[335:425, 690:1245] = True
            picked = None
            for hmin, smin, vmin, minpx in ((33, 45, 55, 60), (25, 30, 38, 40), (18, 22, 28, 28)):
                mask = band & (H >= hmin) & (H <= 98) & (S > smin) & (V > vmin)
                ys, xs = np.where(mask)
                if len(xs) < minpx:
                    continue
                ux = np.unique(xs)
                groups, cur = [], [ux[0]]
                for a in ux[1:]:
                    if a - cur[-1] <= 25:
                        cur.append(a)
                    else:
                        groups.append((cur[0], cur[-1]))
                        cur = [a]
                groups.append((cur[0], cur[-1]))
                best = None
                for a, b in groups:
                    if b - a < 15:
                        continue
                    sel = (xs >= a) & (xs <= b)
                    size = int(sel.sum())
                    if best is None or size > best[0]:
                        best = (size, int(xs[sel].mean()), a, b)
                if best:
                    picked = best
                    break
            if not picked:
                return None
            size, center, a, b = picked
            target = center - 50
            idx, dist = None, 999
            for i, ox in enumerate(cls.QUIZ_OPT_X):
                d = abs(target - ox)
                if d < dist:
                    idx, dist = i, d
            if dist > 75:
                print(f"[Quiz]   绿勾 x={a}~{b}（中心 {center}）离哪个选项都不近 → 放弃")
                return None
            print(f"[Quiz]   绿勾 x={a}~{b} 中心 {center} 像素 {size} → 选项 {idx + 1}")
            return idx
        except Exception:
            return None

    @classmethod
    def _quiz_lookup(cls, q, bank):
        """题库查询，三级递进：精确 → 整句相似 → 字覆盖。

        2026-11-12 复盘：以前只用 `bank[norm(q)]` 精确匹配，而 OCR 对 11px 题干
        几乎每帧都会错一两个字（「庖丁解牛」认成「疱丁解牛」就整题作废），
        导致明明收录过的复现题照样靠蒙。
        第三级是因为题库里有一批题是玩家手写简写（「破釜沉舟」「弱冠」「寒食节」），
        真题干是完整长句，整句相似度永远够不上，只能按「这些字在不在题干里」判。
        """
        key = cls._quiz_norm(q)
        if not key:
            return None, ""
        if key in bank:
            return bank[key], "精确"
        if len(key) < 5:
            return None, ""
        # 二级：整句相似度（OCR 错一两个字）
        cand = []
        lim = max(3, len(key) // 3)
        for k, v in bank.items():
            if not k or not v or abs(len(k) - len(key)) > lim:
                continue
            cand.append((difflib.SequenceMatcher(None, key, k).ratio(), len(k), v))
        if cand:
            cand.sort(reverse=True)
            if cand[0][0] >= 0.86:
                return cand[0][2], f"模糊{cand[0][0]:.2f}"
        # 三级：字覆盖（题干里几乎包含了题库这条题的每一个字）
        #   「弱冠」「靖康之变」这类短词条，只要它在题干里连续出现就是硬证据，
        #   优先级高于逐字重合（逐字重合会把「破釜沉舟无关」这种否定题也算进来）。
        sk = set(key)
        hit = []
        for k, v in bank.items():
            if not k or not v or len(k) < 2:
                continue
            if k in key:
                hit.append((2.0, len(k), v))
                continue
            ks = set(k)
            cov = len(ks & sk) / len(ks)
            if cov < 0.95:
                continue
            # 词条本身很短又没连续出现时，长句里"擦肩而过"太容易，要求题干别比它长太多
            if len(ks) < 6 and len(k) * 3 < len(key):
                continue
            hit.append((cov, len(k), v))
        if hit:
            hit.sort(reverse=True)
            return hit[0][2], f"覆盖{hit[0][0]:.2f}"
        return None, ""

    @classmethod
    def _quiz_kb(cls, q, opts):
        """离线常识兜底：题库没收录时，靠 QUIZ_KB 判「问某典故对应谁」。"""
        qn = cls._quiz_norm(q)
        if not qn:
            return None, ""
        if any(w in qn for w in ("不是", "不属于", "除外", "错误", "不正确", "有误",
                                 "无关", "并非", "不包括", "不包含", "没有")):
            return None, ""
        if not any(w in qn for w in ("谁", "哪位", "何人", "哪一位")):
            return None, ""
        best = None          # (key长度, 选项下标, key, 答案)
        for k, a in cls.QUIZ_KB:
            if k not in qn:
                continue
            for i, o in enumerate(opts):
                if o and a in o:
                    cand = (len(k), i, k, a)
                    if best is None or cand[0] > best[0]:
                        best = cand
                    break
        if best:
            return best[1], f"常识兜底「{best[2]}」→「{best[3]}」"
        return None, ""

    @classmethod
    def _quiz_pick(cls, q, opts, bank):
        """决定点哪个选项，返回 (下标, 理由)。"""
        ans, how = cls._quiz_lookup(q, bank)
        if ans:
            # 题库里个别答案是「错别字|正字」双候选（表格手抄的锅），逐个试
            alts = [a for a in re.split(r"[|｜]", str(ans)) if cls._quiz_norm(a)]
            for alt in alts:
                na = cls._quiz_norm(alt)
                for i, o in enumerate(opts):
                    no = cls._quiz_norm(o)
                    if no and (na in no or no in na):
                        return i, f"题库命中({how})「{alt}」"
            # 选项本身也被 OCR 读错时，用相似度再救一次
            bi, bs = None, 0.0
            for alt in alts:
                na = cls._quiz_norm(alt)
                for i, o in enumerate(opts):
                    no = cls._quiz_norm(o)
                    if not no:
                        continue
                    r = difflib.SequenceMatcher(None, na, no).ratio()
                    if r > bs:
                        bi, bs = i, r
            if bi is not None and bs >= 0.6:
                return bi, f"题库近似({how})「{ans}」≈「{opts[bi]}」"
            print(f"[Quiz] 题库里有这题（{ans}），但选项里没对上，先试第一个")
        ki, kw = cls._quiz_kb(q, opts)
        if ki is not None:
            return ki, kw
        for i, o in enumerate(opts):
            if o:
                return i, "题库未收录 → 先试第一个（答完用绿勾记答案）"
        return 0, "选项没读出来 → 盲点第 1 个"

    def _quiz_round(self, context, bank):
        """答完一轮（3 题）。返回 False = 页面不对，该收手了。"""
        for n in range(3):
            q, opts = "", [None] * 4
            for _ in range(6):
                q, opts = self._quiz_read(context)
                if q and any(opts):
                    break
                time.sleep(_jitter(0.8))
            if not q or not any(opts):
                print(f"[Quiz] 第 {n + 1} 题读不到题干/选项 → 结束本轮")
                return False
            idx, why = self._quiz_pick(q, opts, bank)
            shown = opts[idx] or "?"
            print(f"[Quiz] 第 {n + 1}/3 题：{q[:40]}")
            print(f"[Quiz]   选项：{' / '.join(o or '?' for o in opts)}")
            print(f"[Quiz]   {why} → 选第 {idx + 1} 个「{shown}」")
            self._tap(context, (self.QUIZ_OPT_X[idx], self.QUIZ_OPT_Y), 2.6)
            res = None
            for _ in range(8):
                time.sleep(_jitter(0.5))
                res = self._quiz_result(context)
                if res is not None:
                    break
            if res is True:
                print("[Quiz]   ✔ 答对")
                self._quiz_learn(bank, q, shown)
            elif res is False:
                gi = self._quiz_green_index(context)
                if gi is not None and opts[gi]:
                    print(f"[Quiz]   ✘ 答错，正确答案是「{opts[gi]}」→ 记进题库")
                    self._quiz_learn(bank, q, opts[gi])
                else:
                    print("[Quiz]   ✘ 答错（绿勾没认出来，这题答案没记上）")
            else:
                print("[Quiz]   没读到对错提示（弹窗可能没出来）")
            self._close_acquire(context)
            time.sleep(_jitter(1.0))
        return True

    def _do_wendui(self, context, max_rounds=8):
        """每日问对：点「开启」消耗 1 张券 → 答 3 题 → 回主页再来，直到券用完。

        2026-11-12 实机：券每天 5 张，每轮 3 题；答对给小白菜 5、答错 3；
        「累计答对 N 次」到 10/15/25/35/45 各有一档奖励。所以哪怕答错也别跳过，
        既要拿小白菜的参与奖，也要靠绿勾把题库补起来。
        """
        print("[Quiz] ◆ 每日问对")
        bank = self._quiz_bank_load()
        print(f"[Quiz] 题库现有 {len(bank)} 题")
        rounds = 0
        for _ in range(max_rounds):
            pt = self._find(context, "开启", y_range=(255, 365))
            if not pt:
                print("[Quiz] 看不到「开启」按钮 → 券用完或不在问对页，结束")
                break
            if self._find(context, "消耗") is None and self._find(context, "获取问对券") is None:
                print("[Quiz] 页面上没有「消耗 N 券」，可能不是问对页，结束")
                break
            self._tap(context, pt, 2.4, f"点「开启」（第 {rounds + 1} 轮，消耗 1 券）")
            ready = False
            for _ in range(6):
                time.sleep(_jitter(0.6))
                for t, _b in _all_ocr(context, (900, 175, 220, 50)):
                    if "题" in (t or ""):
                        ready = True
                        break
                if ready:
                    break
            if not ready:
                print("[Quiz] 点开启后没进答题界面（可能券不足）→ 结束")
                # 2026-11-18：券用光时点「开启」会弹「问对券不足/前往获取」，
                # 不关掉就会盖住活动页，_recover_to_city 也点不出去 → 顺手关一下。
                for t, b in _all_ocr(context):
                    if "不足" in (t or ""):
                        print(f"[Quiz] 弹窗提示「{t}」→ 点取消关掉")
                        self._tap(context, DP_POPUP_CANCEL, 1.0, "关券不足弹窗")
                        break
                break
            if not self._quiz_round(context, bank):
                break
            rounds += 1
            time.sleep(_jitter(1.0))
        print(f"[Quiz] 完成 {rounds} 轮问答，题库共 {len(bank)} 题")

    def _do_guaxiang(self, context):
        """今日卦象：点两张熊猫卡背（=用户说的“抽卡”）。已抽过就跳过。

        2026-11-14 修：上一次日常整段没做（用户反馈「没点今日卦象」）。查不出原因——
        agent 的 print 不进 maafw.log，GUI 日志过一夜就没了。这次加三重保险：
          ① 识别词从单一「请点击抽取」扩到 抽取/点击抽取/请点击抽取，页面标题
             「今日卦象」也算（万一按钮文字改了）；
          ② 认不到就把整屏 OCR 连同坐标打进日志，下次直接能看到当时屏幕是什么；
          ③ 抽完复查：那行字还在就说明点空了（老坐标曾落在卡缝里），换一组卡位再试一轮。
        """
        try:
            hit = self._find_any(context, ("请点击抽取", "点击抽取", "抽取"))
            if not hit and not self._find_any(context, ("今日卦象", "卦象")):
                print("[Daily] 今日卦象：不在卦象页（或今天已抽过），跳过")
                return
            # 2026-11-01 实机标定：卡背一排 8 张，设备坐标 x 218~282 起、间距 82，y≈215。
            # 老坐标 (263,250)/(491,250) 换算后落在卡与卡之间的空隙上，两张全点空。
            # 画布坐标：第 1 张 333、间距 82/0.75≈109，第 4 张 667。
            plans = (((333, 287), (667, 287)), ((442, 287), (776, 287)))
            for rnd, (first, second) in enumerate(plans, 1):
                self._tap(context, first, 1.8, f"卦象抽第 1 张（{rnd}）")
                self._close_acquire(context)
                self._tap(context, second, 2.0, f"卦象抽第 2 张（{rnd}）")
                self._close_acquire(context)
                if not self._find_any(context, ("请点击抽取", "点击抽取")):
                    print("[Daily] 今日卦象完成")
                    return
                print(f"[Daily] 今日卦象：第 {rnd} 轮抽完「请点击抽取」还在，换卡位再试")
            print("[Daily] 今日卦象：两轮都没抽掉，可能卡已抽完或页面改版 → 打印屏幕文字")
            for t, b in _all_ocr(context)[:20]:
                print(f"[Daily]   ({b[0]:4d},{b[1]:4d}) {t}")
        except Exception as e:
            print(f"[Daily] 卦象异常（跳过）: {e}")

    def _find_any(self, context, words):
        """多个候选词任一命中就返回中心点（今日卦象这类文案可能改的页面用）。"""
        for w in words:
            pt = self._find(context, w)
            if pt:
                return pt
        return None

    def _do_wheel(self, context):
        """黄金转盘：只在「20 转动转盘」（首次 2 折）时转一次，转完复核价格是否变高。

        2026-11-01 实机标定：活动页左栏滚到「黄金转盘」进去；转盘页右下金色按钮
        「20 转动转盘」在画布 (1113,607)（OCR 框中心 (1169,621) 也在按钮内）。
        转成功后按钮变「100 转动转盘」，并弹「恭喜获得·碎银388 / 点击空白处关闭」。
        原来这里只在当前屏找「转动转盘」，入口没点进来，所以整步从来没执行过。
        """
        try:
            if not self._find(context, "转动转盘") and not self._find(context, "本次转盘"):
                print("[Daily] 黄金转盘：不在转盘页，跳过")
                return
            pt, price = None, None
            for t, b in _all_ocr(context):
                if "转动转盘" in t:
                    pt = (b[0] + b[2] // 2, b[1] + b[3] // 2)
                    m = re.search(r"(\d+)\s*转动转盘", t)
                    price = int(m.group(1)) if m else None
                    break
            if not pt:
                print("[Daily] 黄金转盘：没看到转动按钮，跳过")
                return
            if price is None:
                print("[Daily] 黄金转盘：读不出按钮价格，保守不转")
                return
            if price > 20:
                print(f"[Daily] 黄金转盘：2 折已用（现在要 {price} 黄金），不转")
                return
            for attempt in range(2):
                self._tap(context, pt, 5.0, f"转动转盘（第{attempt + 1}次，{price}黄金）")
                # 2026-12-11 实机：皮肤奖励收满了会弹「提示：…替换成丹青券×6，是否继续？」，
                # 不认这个框就会一直卡着（转盘没转、回主城也退不出去，整轮日常停摆）。
                if self._find(context, "是否继续"):
                    print("[Daily] 黄金转盘：皮肤已满提示（再抽会换成丹青券×6）→ 本次不继续，点取消")
                    self._tap(context, DP_PROMPT_CANCEL, 1.2, "关提示(取消)")
                    return
                self._close_acquire(context)
                time.sleep(_jitter(1.2))
                now = None
                for t, b in _all_ocr(context):
                    if "转动转盘" in t:
                        m = re.search(r"(\d+)\s*转动转盘", t)
                        if m:
                            now = int(m.group(1))
                            pt = (b[0] + b[2] // 2, b[1] + b[3] // 2)
                        break
                if now and now > price:
                    print(f"[Daily] 黄金转盘转完一次（下次要 {now} 黄金）")
                    return
                print(f"[Daily] 黄金转盘：按钮价格还是 {now}，再点一次")
            print("[Daily] 黄金转盘：点了两次价格都没变，可能没转成")
        except Exception as e:
            print(f"[Daily] 转盘异常（跳过）: {e}")

    # 军需月令页（2026-12-01 1080p 实机重标，画布 1280x720）：
    #   左卡「军需月令」         今日可领 50      → 立即领取 (533,538)
    #   右卡「高级军需月令」已激活 今日可领取 1    → 立即领取 (944,539)
    # 两卡按钮文字一模一样，只能靠 x 分左右（左 <700 <右）。右卡没买的时候那里是
    # 30 元购买键，所以点右卡前必须先认到「已激活」，认不到一律不碰（防误充值）。
    JX_LEFT_X = 700

    def _junxu_buttons(self, context):
        """返回 (左卡按钮点, 右卡按钮点, 右卡是否已激活, 右卡是否已领)。"""
        left = right = None
        active = claimed = False
        for t, b in _all_ocr(context):
            s = (t or "").strip()
            if not s:
                continue
            cx, cy = b[0] + b[2] // 2, b[1] + b[3] // 2
            if "已激活" in s:
                active = True
            if "已领取" in s and cx > self.JX_LEFT_X:
                claimed = True
            # 「今日可领」「今日可领取」「累计已获得」都是说明文字，不是按钮
            if "立即领取" not in s:
                continue
            if cx < self.JX_LEFT_X:
                left = (cx, cy)
            else:
                right = (cx, cy)
        return left, right, active, claimed

    def _do_junxu(self, context, premium=False):
        """军需月令：左卡免费「立即领取」（今日 50 碎银）；高级军需月令（30 元买了才有）。

        2026-11-04 实机：左右两张卡；右卡是付费购买，附带「今日可领取」说明文字。
        2026-12-01 用户买了高级军需月令 → 右卡变「已激活」，每天能另领 1 份，
        因此加开关 premium：开关关着完全不碰右卡，开着也要先认到「已激活」才点。
        """
        try:
            left, right, active, claimed = self._junxu_buttons(context)
            if not left:
                if self._find(context, "明日可领", x_range=(0, self.JX_LEFT_X)):
                    print("[Daily] 军需月令：今天已领过（按钮是「明日可领」）")
                else:
                    print("[Daily] 军需月令：页面里没有可领的按钮，跳过")
            else:
                self._tap(context, left, 2.2, "领取军需月令")
                if self._find(context, "点击空白") or self._find(context, "恭喜获得"):
                    self._close_acquire(context)
                print("[Daily] 军需月令：已领取（碎银×50）")

            # ---- 高级军需月令（右卡）----
            if not premium:
                print("[Daily] 高级军需：开关关闭，不领右卡")
                return
            if not active:
                print("[Daily] 高级军需：右卡没认到「已激活」（可能没买/界面没刷新），"
                      "为防点成 30 元购买键，跳过")
                return
            # 刚领完左卡会弹「恭喜获得」，关掉后右卡按钮才点得着
            self._close_acquire(context)
            if claimed and not right:
                print("[Daily] 高级军需：今天已领过（按钮显示「已领取」）")
                return
            if not right:
                print("[Daily] 高级军需：右卡没有可点的「立即领取」，跳过")
                return
            for i in range(2):
                self._tap(context, right, 2.2, f"领取高级军需（第{i + 1}次）")
                got = bool(self._find(context, "点击空白") or self._find(context, "恭喜获得"))
                if got:
                    self._close_acquire(context)
                    print("[Daily] 高级军需：已领取（今日 1 份）")
                    return
                _, right2, _, claimed2 = self._junxu_buttons(context)
                if claimed2:
                    print("[Daily] 高级军需：按钮已变「已领取」")
                    return
                right = right2 or right
            print("[Daily] 高级军需：点了两次都没反应，可能今天已经领过")
        except Exception as e:
            print(f"[Daily] 军需月令异常（跳过）: {e}")

    def _step_shop(self, context, recruit, box=True):
        print("[Daily] ◆ 商店：黄金页/铜钱页/金兰页")
        if not self._open(context, DP_SHOP_BTN, "商店", "点商店", x_range=(0, 250)):
            self._recover_to_city(context)
            return
        self._tap(context, DP_SHOP_TAB_GOLD, 1.5, "切黄金页签")
        self._shop_top = True          # 切页签后货架回到顶部，省一次 4 秒回顶
        # 2026-12-01 事故：这里原来有 `_buy_item(context, "兵力", 1, "黄金页")`。
        # 黄金页的「兵力」是拿**黄金**结算的，配上「点最大」直接烧掉 792 黄金。
        # 黄金页只留「每日招募」这一件（20 黄金/天，用户自己开的开关），且**不点最大**。
        if recruit:
            self._buy_item(context, "每日招募", 1, "黄金页", use_max=False)
        else:
            print("[Daily] 每日招募：开关关闭，不买")
        # 2026-12-16 用户口径：黄金页「100兵力」是**免费**（0 购买，限购 1），每天要领；
        # 只有要花黄金的（每日招募 20 黄金等）才禁。free_only=True 会复核弹窗价必须为 0。
        self._buy_item(context, "兵力", 1, "黄金页", use_max=False, free_only=True)
        # 2026-12-04 用户纠正：黄金页没有单独的「名将册」条目，
        # 「每日招募」本身就是 20 黄金 2 折内含名将册×1 —— 是同一件事，别再买第二遍。
        self._tap(context, DP_SHOP_TAB_COPPER, 1.5, "切铜钱页签")
        self._shop_top = True
        self._buy_item(context, "军令状", 4, "铜钱页")
        if box:
            self._buy_item(context, "灵犀宝盒", 11, "铜钱页")
        else:
            print("[Daily] 主城商店灵犀宝盒：开关关闭，不买")
        self._tap(context, DP_SHOP_TAB_JINLAN, 1.5, "切金兰页签")
        self._shop_top = True
        self._buy_item(context, "名将册", 1, "金兰页")
        self._recover_to_city(context)

    def _step_painting(self, context, danqing=False):
        print("[Daily] ◆ 丹青阁：左下角「每日礼包」（10 碎银）"
              + ("；丹青月令：开关开，领丹青券" if danqing else "；丹青月令：开关关，不点"))
        if not self._open(context, DP_PAINT_BTN, "丹青阁", "点丹青阁", x_range=(0, 250)):
            self._recover_to_city(context)
            return
        time.sleep(_jitter(1.0))
        # 2026-11-06：丹青阁现在默认盖着一层「丹青月令」（68元续费/累计可得/连续30日）。
        # 不先关掉的话，点「每日礼包」全落在弹层上，领不到；而且这层会把后面的 G 退出也吃掉，
        # 导致战役/煮酒/战令全部被跳过。开关关着也要关弹层——只是不点里面的「领取」。
        # 2026-12-01：月令买了以后，弹层里的「立即领取」就是每日丹青券，先领再关。
        try:
            self._dp_month_layer(context, danqing)
        except Exception as e:
            print(f"[Daily] 丹青月令异常（跳过）: {e}")
        for _ in range(2):
            if not (self._find(context, "续费") or self._find(context, "累计可得")):
                break
            self._tap(context, DP_MONTH_X, 1.7, "关丹青月令弹层")
        # 2026-11-01 实机：丹青阁左下角是「每日礼包」（有红点=今天可领），OCR 认不全这四个字，
        # 所以按固定位置点两次；领到会弹「恭喜获得·碎银×10 / 点击空白处关闭」。
        # 之前找的「每日领取」是丹青月签（月令）页的按钮，月签过期就永远点不到东西。
        got = False
        for i in range(2):
            self._tap(context, DP_DAILY_GIFT, 2.2, f"点每日礼包（第{i + 1}次）")
            if self._find(context, "点击空白") or self._find(context, "恭喜获得"):
                self._close_acquire(context)
                print("[Daily] 丹青阁：每日礼包已领（碎银×10）")
                got = True
                break
        if not got:
            print("[Daily] 丹青阁：没弹奖励（今天已领完或没有红点），跳过")
        self._recover_to_city(context)

    def _dp_month_layer(self, context, danqing):
        """丹青月令弹层：需要时打开它，开关开着就把里面的丹青券领了。

        弹层特征文字：累计可得 / 剩余N天 / 超值 / 续费（未购买时）。
        """
        opened = bool(self._find(context, "累计可得") or self._find(context, "续费"))
        if not opened and danqing:
            # 主界面上没有弹层 → 点左栏「丹青月令」页签把它调出来
            self._tap(context, DP_MONTH_TAB, 1.8, "开丹青月令弹层")
            opened = bool(self._find(context, "累计可得") or self._find(context, "续费"))
        if not opened:
            if danqing:
                print("[Daily] 丹青月令：没打开弹层（月令可能过期），跳过")
            return
        if not danqing:
            return                      # 开关关：只要求后面把弹层关掉，绝不点里面任何东西
        self._do_danqing_month(context)

    def _do_danqing_month(self, context):
        """丹青月令：弹层底部金色按钮「立即领取」→ 每日 2 张丹青券。

        2026-12-01 1080p 实机（画布 1280x720）：
          右侧卷轴：累计可得 60 / 剩余29天 / 超值375% /
                    「每日领取 2 连续30日」（说明文字，**不可点**）/「立即领取」(888,595)
          领完按钮文字变「已领取」，同时弹「恭喜获得 丹青券」，券数 +2。
        旧代码找含「领取」的第一段文字 → 命中说明文字「每日领取」(811,534)，
        它又贴着实名付费键的位置 → 永远「为安全不点」，开关开了也一次没领到。
        """
        btn = self._find(context, "立即领取", x_range=(600, 1280), y_range=(550, 700))
        if not btn:
            if self._find(context, "已领取", x_range=(600, 1280), y_range=(550, 700)):
                print("[Daily] 丹青月令：今天已领过（按钮是「已领取」）")
            else:
                print("[Daily] 丹青月令：没找到「立即领取」（月令没买或界面异常），跳过")
            return
        # 未购买时这一带是 68 元续费键，出现「续费」就不动手
        if self._find(context, "续费"):
            print("[Daily] 丹青月令：弹层里出现「续费」说明没买月令，为安全不点")
            return
        self._tap(context, btn, 2.2, "领取丹青月令")
        if self._find(context, "点击空白") or self._find(context, "恭喜获得"):
            self._close_acquire(context)
            print("[Daily] 丹青月令：已领取（丹青券×2）")
        elif self._find(context, "已领取", x_range=(600, 1280), y_range=(550, 700)):
            print("[Daily] 丹青月令：按钮已变「已领取」")
        else:
            print("[Daily] 丹青月令：点了但没看到奖励/已领取，可能今天已领")

    def _open_shop(self, context, entry, tag, marks=None):
        """点商店入口并确认**面板真的开了**（认商品名，不认店名）。返回是否成功。"""
        for i in range(3):
            self._tap(context, entry, 2.2, f"{tag}（第{i + 1}次）")
            if self._shop_panel_open(context, marks or ()):
                # 面板刚弹出来，货架一定在顶部 → 后面买第一件时不用再空滑 4 次
                self._shop_top = True
                return True
            if i < 2:
                self._recover_to_city(context, tries=3)
        print(f"[Daily] {tag}没打开（面板里认不到商品名），跳过这一步")
        return False

    def _step_campaign(self, context, box=True):
        print("[Daily] ◆ 战役：战役商店买名将册" + ("+灵犀宝盒" if box else "（灵犀宝盒已关）"))
        if not self._open(context, DP_CAMPAIGN_BTN, "战役", "点战役", x_range=(0, 250)):
            self._recover_to_city(context)
            return
        if not self._open_shop(context, DP_CAMPAIGN_SHOP, "战役商店"):
            self._recover_to_city(context)
            return
        # 战役商店商品分 3 屏：皮肤 → 符 → 消耗品（名将册在第 2 屏、10灵犀宝盒在第 3 屏），
        # 滚动查找交给 _buy_item（2026-11-23 用户：这两样一直没买到）
        self._buy_item(context, "名将册", 3, "战役商店")
        if box:
            self._buy_item(context, "灵犀宝盒", 11, "战役商店")
        else:
            print("[Daily] 战役商店灵犀宝盒：开关关闭，不买")
        self._tap(context, DP_POPUP_X, 1.5, "关战役商店")
        self._recover_to_city(context)

    def _step_cook(self, context, box=True):
        extra = []
        if self.cook_tianming:
            extra.append("天命令")
        if self.cook_tianfa:
            extra.append("天罚令")
        print("[Daily] ◆ 煮酒：青梅商店买名将册" + ("+灵犀宝盒" if box else "")
              + (("+" + "+".join(extra)) if extra else ""))
        # 「青梅商店」四个字只在煮酒页左上角出现 → 用它判断「人在煮酒页」；
        # 已经在煮酒页就别再点「煮酒」卡片（那张卡现在的位置是「斗地主」，会点进去）
        if self._find(context, "青梅商店", x_range=(0, 250)) is None:
            if not self._open(context, DP_COOK_BTN, "青梅商店", "点煮酒",
                              x_range=(0, 250), tries=2):
                self._recover_to_city(context)
                return
        if not self._open_shop(context, DP_COOK_SHOP, "青梅商店"):
            self._recover_to_city(context)
            return
        self._buy_item(context, "名将册", 3, "青梅商店")
        if box:
            self._buy_item(context, "灵犀宝盒", 11, "青梅商店")
        else:
            print("[Daily] 青梅商店灵犀宝盒：开关关闭，不买")
        # 2026-11-23 用户要求：青梅商店也买天命令/天罚令，各自一个开关
        if self.cook_tianming:
            self._buy_item(context, "天命令", 1, "青梅商店")
        if self.cook_tianfa:
            self._buy_item(context, "天罚令", 1, "青梅商店")
        self._tap(context, DP_POPUP_X, 1.5, "关青梅商店")
        self._recover_to_city(context)

    def _step_pass(self, context):
        print(f"[Daily] ◆ 战令：战令商店只买 {'/'.join(x.strip() for x in PASS_SHOP_ALLOW.split(',') if x.strip())}"
              f"（不买灵犀宝盒，一个战令币都不多花）")
        if not self._open(context, DP_PASS_BTN, "战令", "点战令（右下角龙标）", x_range=(0, 250), tries=2):
            self._recover_to_city(context)
            return
        # 验证词必须限定在「商店面板标题」那一带（x 280~1000）：左边常驻的「战令商店」
        # 入口文字一直存在，用整屏找会**假通过**——其实商店没开，后面在战令主页的
        # 奖励轨道上瞎点（轨道里也有「军令状」奖励格），买了也白买。
        if not self._open(context, DP_PASS_SHOP, "战令商店", "点战令商店", x_range=(280, 1000)):
            self._recover_to_city(context)
            return
        time.sleep(_jitter(0.8))
        self._shot(context, "pass_before")
        # 把货架读一遍写进日志：一眼能看出「军令状」这一格在不在、旁边还剩多少。
        # （用户问「军令状怎么没买」时，没有这行就只能靠猜）
        try:
            shelf = [t.strip() for t, _ in _ocr_up(context, (200, 150, 900, 450), zoom_h=900)
                     if 1 < len(t.strip()) <= 8]
            if shelf:
                print("[Daily] 战令商店货架：" + " / ".join(dict.fromkeys(shelf)))
        except Exception:
            pass
        # 进战令商店时临时收紧白名单：这里最贵，只放行 PASS_SHOP_ALLOW 里的东西。
        # （2026-11-01 曾在这里连买 3 个「10灵犀宝盒」×50 战令币，把币清空 → 用户要求彻底禁掉）
        keep_allow = self.allow
        self.allow = set(x.strip() for x in PASS_SHOP_ALLOW.split(",") if x.strip())
        try:
            self._buy_item(context, "军令状", 12, "战令商店")
        finally:
            self.allow = keep_allow
        self._shot(context, "pass_after")
        self._tap(context, DP_POPUP_X, 1.5, "关战令商店")
        self._recover_to_city(context)

    def _run(self, context, argv):
        params = _param_dict(argv)
        wheel = _dp_flag(params, "wheel", True)
        # 2026-11-04 用户口径：20 黄金的每日招募每天都要买（内含名将册×1），默认开。
        recruit = _dp_flag(params, "recruit", True)
        # 丹青月令：只有买了月令才有丹青令可领，默认关（用户 2026-11-05 口径）
        danqing = _dp_flag(params, "danqing", False)
        # 高级军需月令（30 元）：买了才有每日 1 份额外领取，默认关（用户 2026-12-01 口径）
        premium = _dp_flag(params, "premium", False)
        # 2026-11-10 用户要求：公会商店顺便买天命令（默认买，菜单里可关）
        tianming = _dp_flag(params, "tianming", True)
        # 2026-11-29 用户要求：公会天罚令单独一个开关（原来和天命令共用）
        tianfa = _dp_flag(params, "tianfa", True)
        # 2026-11-23 用户要求：青梅商店也买天命令、天罚令，各一个开关（默认都开）
        self.cook_tianming = _dp_flag(params, "cook_tianming", True)
        self.cook_tianfa = _dp_flag(params, "cook_tianfa", True)
        # 2026-12-04 用户要求：四个商店的「10灵犀宝盒」各给一个开关（默认全开 = 原行为）。
        # 宝盒是最费铜钱/货币的一项，哪家不想买就关那一家，互不影响。
        box_guild = _dp_flag(params, "guild_box", True)
        box_shop = _dp_flag(params, "shop_box", True)
        box_camp = _dp_flag(params, "camp_box", True)
        box_cook = _dp_flag(params, "cook_box", True)
        # 2026-11-30 用户口径：每日问对是「每周轮换活动」，挂在「每日日常」任务下面当开关，
        # 关掉就显式传 quiz=false → 日常不答题
        quiz = _dp_flag(params, "quiz", False)
        # 2026-12-24 用户口径：秦诏罚令也是「每周轮换活动」，挂在每日日常下面当开关；
        # 默认开，活动列表里这周没有就自动跳过。
        qinzhao = _dp_flag(params, "qinzhao", True)
        # 2026-12-16 用户要求：每天给好友列表里的小号送 100 朵鲜花（油菜花），默认开；
        # 好友名从界面「送花好友」来（自行填写，留空则不核对），用来核对防送错人。
        flower = _dp_flag(params, "flower", True)
        flower_friend = str(params.get("flower_friend") or "").strip()
        if not flower_friend or "{" in flower_friend:
            flower_friend = FLOWER_FRIEND_DEFAULT
        # only=只跑某一步（调试/补跑用）；占位符裸跑时是字面量 {only}，按全跑处理
        only = str(params.get("only") or "").strip()
        if "{" in only:
            only = ""
        # 2026-11-06 踩坑：interface 三个开关的 pipeline_override 会把
        # custom_action_param **整块替换**（只剩 wheel/recruit/danqing），pipeline json 里写的
        # only 传不进来。补跑改成读文件：agent/only_step.txt 写步骤名（逗号分隔），用完删掉。
        try:
            _only_f = os.path.join(os.path.dirname(os.path.abspath(__file__)), "only_step.txt")
            if os.path.exists(_only_f):
                with open(_only_f, encoding="utf-8") as _fp:
                    _t = _fp.read().strip()
                if _t:
                    only = _t
                    print(f"[Daily] 读到 only_step.txt → 只跑「{only}」")
        except Exception as _e:  # noqa: BLE001
            print(f"[Daily] 读 only_step.txt 失败: {_e}")
        # 购买白名单：只买这里列出的商品。传了 buy（逗号分隔）就覆盖，
        # 裸跑/空值时回落到 DAILY_BUY_ALLOW（军令状,名将册,灵犀宝盒…；兵力已从白名单删除）。
        buy = str(params.get("buy") or "").strip().replace("，", ",")
        if not buy or "{" in buy:
            buy = DAILY_BUY_ALLOW
        self.allow = {x.strip() for x in buy.split(",") if x.strip()}
        # 2026-11-29：跨商品复用的小状态，避免重复回顶 / 重复空滚已无货的商品
        self._soldout = set()      # {(商店tag, 商品名)} 本轮已确认无货
        self._shop_fail = {}       # {商店tag: 连续买不动次数}
        self._shop_dead = {}       # {商店tag: True} 整店判定售罄
        self._shop_top = False     # 货架当前是否在顶部
        current_time = datetime.now().strftime("%H:%M:%S")
        print(f"[{current_time}] [Daily] 每日日常开始（黄金转盘={'开' if wheel else '关'}，"
              f"，每日招募={'开' if recruit else '关'}，丹青月令={'开' if danqing else '关'}"
              f"，高级军需={'开' if premium else '关'}"
              f"，每日问对={'答' if quiz else '不答'}"
              f"，秦诏罚令={'接' if qinzhao else '不接'}"
              f"，好友送花={'送' if flower else '不送'}（{flower_friend}）"
              f"，公会天命令={'买' if tianming else '不买'}"
              f"，公会天罚令={'买' if tianfa else '不买'}"
              f"，青梅天命令={'买' if self.cook_tianming else '不买'}"
              f"，青梅天罚令={'买' if self.cook_tianfa else '不买'}"
              f"，灵犀宝盒（公会/主城/战役/青梅）="
              f"{'/'.join('买' if x else '不买' for x in (box_guild, box_shop, box_camp, box_cook))}"
              f"{'，只跑 ' + only if only else ''}）")
        print(f"[Daily] 购买白名单：{'/'.join(sorted(self.allow))}；战令商店只买 "
              f"{'/'.join(x.strip() for x in PASS_SHOP_ALLOW.split(',') if x.strip())}")

        # 恢复到主城（自动剥弹窗 + G 退出 + 返回键兜底）
        if not self._recover_to_city(context, tries=10):
            print("[Daily] 不在主城且退不回去，任务结束（明天再试或手动回主城后重跑）")
            return True

        steps = (
            ("公会", lambda: self._step_guild(context, tianming, tianfa, box_guild)),
            ("活动", lambda: self._step_activity(context, wheel, quiz, premium, qinzhao)),
            ("商店", lambda: self._step_shop(context, recruit, box_shop)),
            ("丹青阁", lambda: self._step_painting(context, danqing)),
            ("战役", lambda: self._step_campaign(context, box_camp)),
            ("煮酒", lambda: self._step_cook(context, box_cook)),
            ("战令", lambda: self._step_pass(context)),
            # 2026-11-30 用户口径：红点挨个点一遍取消（点进去也不知道是啥），只留邮件一键领取
            ("邮件", lambda: self._step_mail(context)),
            # 2026-12-16 用户新增：每天给好友（小号）送 100 朵油菜花（鲜花）
            ("送花", lambda: self._step_flowers(context, flower, flower_friend)),
        )
        done = []
        if only:
            # only 支持逗号分隔多步（"战役,煮酒,战令"），补跑时一趟就能把漏的几步走完
            keys = [k.strip() for k in only.replace("，", ",").split(",") if k.strip()]
            picked = tuple(s for s in steps if any(k in s[0] for k in keys))
            if picked:
                print(f"[Daily] 只跑指定步骤：「{only}」→ {'、'.join(n for n, _ in picked)}")
                steps = picked
            else:
                print(f"[Daily] 没有叫「{only}」的步骤，按全跑处理")
        for name, fn in steps:
            try:
                # 2026-11-01：每一步都从主城出发。上一步退出时若停在煮酒/战役这类子页面，
                # 下一步的入口坐标会落在别的东西上（战令就是这么丢的），先确认一次最便宜。
                if not self._recover_to_city(context, tries=6):
                    print(f"[Daily] 「{name}」开始前回不到主城，跳过")
                    done.append(f"{name}(跳过)")
                    continue
                fn()
                done.append(name)
            except Exception as e:
                print(f"[Daily] 「{name}」步骤异常（跳到下一步）: {e}")
                self._exit_to_city(context)
        print(f"[Daily] 每日日常完成：{'>'.join(done)}")
        return True
