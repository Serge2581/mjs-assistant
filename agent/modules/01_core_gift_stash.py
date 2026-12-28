"""agent 模块 01_core_gift_stash（由 main.py 顺序加载；同命名空间，直接使用 main 的全局量）。
源码来源：原 agent/main.py 行 42-1440。新增功能请新建文件，勿改已有文件名/序号。
"""


# ---------------------------------------------------------------- 停止信号
# 2026-12-01：用户点「停止」后 Maa 的 job 确实停了，但 agent 里正在执行的
# custom action（比如「每日日常」）是一段普通 Python 函数，它会继续点屏幕几十秒
# 甚至几分钟 —— 用户看到的就是「点了停止还在自己动」，而且还在继续花钱。
# 现在 studio 停止时写一个标志文件，agent 每次排队等间隔（_jitter）都查一次，
# 一发现就抛 _StopSignal 把整段流程掀掉。
_STOP_FLAG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_stop.flag")


class _StopSignal(Exception):
    """用户手动停止。故意不继承 Exception 之外的任何东西，便于各处 re-raise。"""


def _stopping() -> bool:
    try:
        return os.path.exists(_STOP_FLAG)
    except Exception:
        return False


def _jitter(base: float, ratio: float = 0.32, extra: float = 0.18) -> float:
    """给等待时间加随机抖动。

    脚本最容易被看出来的地方就是「每隔固定毫秒点一下」，这里把所有 sleep
    都揉散：以 base 为中心上下浮动三成，再叠一点零头，每次都不一样。
    """
    if _stopping():
        raise _StopSignal()
    try:
        base = float(base)
    except (TypeError, ValueError):
        base = 0.3
    return max(0.04, base * random.uniform(1.0 - ratio, 1.0 + ratio) + random.uniform(0.0, extra))


def _jitter_pt(pt, radius: int = 2):
    """点击坐标轻微偏移，避免每次都点在同一个像素上"""
    x, y = int(pt[0]), int(pt[1])
    return (x + random.randint(-radius, radius), y + random.randint(-radius, radius))

# 默认武将列表（当所有来源都为空时回退）
CAT1_DEFAULT = [
    "司马懿",
    "甘宁",
    "刘表",
    "张角",
    "甄宓",
    "马超",
    "吕布",
    "关羽",
    "黄忠",
    "孙策",
    "龙且",
    "章邯",
]
CAT2_DEFAULT = ["刘禅", "孙权", "萧何", "马超", "曹丕", "周勃", "张宝"]

# 本地配置文件的路径（与当前 py 同目录）
CONFIG_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(CONFIG_DIR, "gift_config.json")

# ==================== 全局状态 ====================

_claimed_cat1: set[str] = set()
_claimed_cat2: set[str] = set()
_claimed_cat1_lock = threading.Lock()
_claimed_cat2_lock = threading.Lock()

# 本局已经拿到驰援的先后顺序（战斗开始时按这个顺序结算，视频里就是在讲它）
_chiyuan_seq: list[str] = []
_chiyuan_seq_lock = threading.Lock()


# ==================== 驰援档位（参考 B站 BV1yp8C63ENZ）====================
# 视频《名将杀千里单骑无尽模式-战斗开始时驰援汇总以及部分搭配》把 19 个
# 「战斗开始时生效」的驰援按颜色分了档：
#   绿   强度高，但拿取顺序不同呈现效果不同
#   淡蓝 任选，可以全拿，不受顺序影响
#   黄   强度为劣，特别需要注意
#   红   需要注意但不多
#   深蓝 大多数情况都是负面效果
#   黑   完全凑数，没有意义
# 用法：同一屏出现多个可选驰援武将时，按档位决定先挑谁（数字小的先拿），
#       同档位保持用户名单里的先后。
# 2026-12-26 用户口径纠正：
#   典韦的驰援默认**黑名单不拿**（赠礼黑名单 block_chiyuan 默认填「典韦」），
#   档位 9 只用于"黑名单被清空时也排到最后"的兜底，不是"绿档必须最后拿"。
#   曹操的驰援是**后期拿比较好**，不是黑档"没意义"：单独 4.5 档（周勃之后、黑档之前），
#   分数上仍压到资助之后（41），前期先拿资助/信物，后期再拿曹操。
# 只影响挑选武将的先后，不改用户名单内容，也不动赠礼奖励的既定优先级。
CHIYUAN_TIER: dict[str, tuple[float, str]] = {
    "马超": (0, "绿·强度高，位置随意但别放最后"),
    "鲁肃": (1, "淡蓝·任选，可全拿，不受顺序影响"),
    "刘邦": (1, "淡蓝·任选，可全拿，不受顺序影响"),
    "范增": (1, "淡蓝·任选，扫荡流先手"),
    "龙且": (2, "黄·强度为劣，要配范增一起拿"),
    "甘宁": (3, "红·需要注意但不多"),
    "司马懿": (3, "红·需要注意但不多"),
    "张郃": (3, "红·需要注意但不多"),
    "周勃": (4, "深蓝·多数情况负面，只在弃牌流第2位拿"),
    "曹操": (4.5, "后期·前期不拿，后期拿比较好"),
    "郭嘉": (5, "黑·完全凑数，没有意义"),
    "荀彧": (5, "黑·完全凑数，没有意义"),
    "张春华": (5, "黑·完全凑数，没有意义"),
    "王异": (5, "黑·完全凑数，没有意义"),
    "关羽": (5, "黑·完全凑数，没有意义"),
    "吴国太": (5, "黑·完全凑数，没有意义"),
    "左慈": (5, "黑·完全凑数，没有意义"),
    "钟离眛": (5, "黑·完全凑数，没有意义"),
    "典韦": (9, "黑名单·默认不拿（赠礼黑名单已拦，此处仅兜底排最后）"),
}

CHIYUAN_UNKNOWN = 3.5      # 视频没收录的（新武将）：排在红档同区，同档按名单顺序

# 前期不划算、宁可先拿资助的档：周勃(4) / 曹操(4.5 后期档) / 黑色那批(5) / 典韦(9 黑名单)。
# 这些人的驰援不抢资助（压到 41 分，排在资助 40 之后、信物 50 之前）；
# 典韦实际靠赠礼黑名单直接返回 90，不靠这里拦。
CHIYUAN_BAD_TIERS = (4, 4.5, 5, 9)


def _chiyuan_tier(name: str) -> float:
    """查这个武将的驰援档位，没收录返回 CHIYUAN_UNKNOWN。"""
    # 先转本名：赠礼标题是「子敬赠礼」这种字，不转会一律当未收录(3.5)
    clean = _hero_alias(name)
    if not clean:
        return CHIYUAN_UNKNOWN
    for hero, (tier, _note) in CHIYUAN_TIER.items():
        if clean == hero or hero in clean or clean in hero:
            return tier
    return CHIYUAN_UNKNOWN


# 2026-11-10 用户口径（原话「驰援档改驰援优先」）：驰援 0~2 档的武将（马超 / 鲁肃 / 刘邦 /
# 范增 / 龙且）在**单人物赠礼页**上也先拿「驰援」，再考虑信物。档位 ≥3 的仍按默认信物优先。
CHIYUAN_FIRST_MAX_TIER = 2


def _chiyuan_first(name: str) -> bool:
    """这个武将是不是「驰援优先」那批（0~2 档）？"""
    return _chiyuan_tier(name) <= CHIYUAN_FIRST_MAX_TIER


def _chiyuan_note(name: str) -> str:
    """档位说明，用于日志；没收录返回空串。"""
    clean = _hero_alias(name)
    if not clean:
        return ""
    for hero, (_tier, note) in CHIYUAN_TIER.items():
        if clean == hero or hero in clean or clean in hero:
            return f"{hero}·{note}"
    return ""


def _chiyuan_remember(name: str) -> None:
    """记下本局拿驰援的先后，日志里能直接对照视频的推荐顺序。"""
    clean = _hero_alias(name)
    if not clean:
        return
    with _chiyuan_seq_lock:
        if clean not in _chiyuan_seq:
            _chiyuan_seq.append(clean)
        seq = " → ".join(_chiyuan_seq)
        # 典韦的驰援默认在黑名单（不拿）；真拿到了说明赠礼黑名单的「驰援」栏没配典韦
        late_dianwei = "典韦" in _chiyuan_seq
    print(f"[GiftAgent] 本局驰援次序：{seq}")
    if late_dianwei:
        print("[GiftAgent] 注意：典韦的驰援默认黑名单不拿，本次拿到了——检查赠礼黑名单「驰援」栏是否漏配典韦")


# ==================== 辅助函数 ====================


# 读取自定义赠礼默认配置
def _read_config() -> dict | None:
    """读取 gift_config.json，失败或不存在时返回 None"""
    if not os.path.exists(CONFIG_PATH):
        return None
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


# 识别自定义赠礼
# 同一个武将在游戏里和攻略/旧配置里常有一字之差，最典型的是「甄宓」（游戏内名）
# 被写成「甄姬」（攻略写法）。名单、信物归属表、赠礼 OCR 三边必须用同一个标准名，
# 否则就会出现「名单里明明写了却没被选中」——2026-11-21 用户把甄宓加进 cat1_list，
# 脚本反而去拿了孙尚香的驰援：因为 XINWU_OWNER 里洛神泪写的是「甄姬」，对不上号。
HERO_ALIAS = {
    "甄姬": "甄宓",
    # 2026-12-24 19:09：「钟离眜」(U+771C) 在游戏/OCR 里常读成「钟离昧」(U+6627)
    # 或「钟离眛」(U+771B)，偶发「钟商昧」；名单写的是「钟离眜」，导致
    # _general_hits 严格子串匹配全部落空，赠礼走 fallback 选了刘邦而没拿到信物。
    "钟离昧": "钟离眜",
    "钟离眛": "钟离眜",
    "钟商昧": "钟离眜",
    "钟离沫": "钟离眜",
}


def _norm_hero(name):
    """把别名统一成游戏里的标准武将名。"""
    n = (name or "").replace(" ", "").strip()
    return HERO_ALIAS.get(n, n)


def _parse_list(raw: str, default: list[str]) -> list[str]:
    """
    把 "马超,吕布,关羽" 格式的逗号分隔字符串解析为列表
    raw 为空或非字符串时返回 default 的副本

    2026-10-31 踩坑：pipeline 里写的是 "{cat1_list}" 这种 Maa 变量，只有在
    interface 层真正传了 option 时才会被替换；用引擎脚本裸跑时它就是字面量
    "{cat1_list}"，解析出来是个假武将名，导致「名单里的张角/马超」被判成
    「不在名单」而被挪进仓库。含花括号的项一律丢掉。
    """
    # 2026-12-24 修复：支持中英文逗号、顿号、分号、换行分隔（以前只 split(",")，
    # 「章邯，钟离昧，司马懿」会粘成一个假人名，选人匹配不到、页内也拿不到自定义 10/20 分）。
    if not raw or not isinstance(raw, str):
        raw = ",".join(str(x) for x in (default or []))
    parts = re.split(r"[,，、;；\n\r]+", raw)
    items = [_norm_hero(x) for x in parts if x.strip() and "{" not in x]
    return items if items else [_norm_hero(x) for x in default]


# 获取动态赠礼列表
def _get_active_list(category: str, list_str: str = "") -> list[str]:
    """
    获取「最高优先(cat1 信物)」/「次优先(cat2 驰援)」的活跃名单。
    优先级：list_str（来自 UI） > gift_config.json > 代码默认列表
    2026-12-25 用户口径：已选过的武将信物/驰援不会再出现，
    所以已拿到信物的武将不再进 cat1 活跃名单、已拿到驰援的武将不再进 cat2 活跃名单，
    不再按最高优先/次优先去选他们。
    """
    if list_str:
        # 优先级 1：用户通过 UI 输入的列表（最优先）
        full = _parse_list(
            list_str, CAT1_DEFAULT if category == "cat1" else CAT2_DEFAULT
        )
    else:
        # 优先级 2：从本地配置文件中读取
        config = _read_config()
        if config:
            key = "cat1_list" if category == "cat1" else "cat2_list"
            full = _parse_list(
                config.get(key, ""),
                CAT1_DEFAULT if category == "cat1" else CAT2_DEFAULT,
            )
        else:
            # 优先级 3：代码内置默认列表
            full = CAT1_DEFAULT if category == "cat1" else CAT2_DEFAULT

    # 2026-12-25 用户口径：已选过的武将信物/驰援不会再出现，
    # 已拿到信物 → 从「最高优先(cat1)」剔除；已拿到驰援 → 从「次优先(cat2)」剔除。
    # 2026-11-01 口径仍保留：四类全拿齐的武将不再选他。
    reward = "信物" if category == "cat1" else "驰援"
    return [n for n in full
            if not _gift_done(n) and reward not in _taken_of(n)]


# 识别选择赠礼
GIFT_SLOT_ROI = (179, 509, 929, 49)   # 赠礼界面底部那排武将头像


def _general_hits(context, category: str, list_str: str = "", rank_by_tier: bool = False):
    """底部武将栏里属于本列表的武将，**按用户配置的顺序**返回 [(名字, box), ...]。

    以前用 Maa 的 OCR + order_by=Expected，以为会按 expected 列表排序，
    实测不生效（第一轮列出「司马懿,甘宁…」，界面两人都在，偏偏先点了甘宁），
    用户排在前面的优先级等于被忽略。这里自己 OCR 全栏再按列表下标排序。

    rank_by_tier=True（只给驰援用）：同屏有多人可选时按驰援档位挑，
    档位相同才回到用户名单顺序。视频那套「谁先拿」的结论就落在这里。
    """
    active = _get_active_list(category, list_str)
    if not active:
        return []
    items = _all_ocr(context, GIFT_SLOT_ROI)
    hits = []
    for text, box in items:
        clean = _clean_hero(text)
        if len(clean) < 2:
            continue
        best = None
        for idx, name in enumerate(active):
            if not name or len(name) < 2:
                continue
            # 互相包含都算命中：「甘宁赠礼」↔「甘宁」；取最长的那个名字当规范名
            if name in clean or clean in name:
                if best is None or len(name) > len(best[1]):
                    best = (idx, name)
        if best is not None:
            hits.append((best[1], box, best[0]))
    # 孙权/孙策：驰援到手之后排到最后（2026-11-06 18:34 用户口径）
    if rank_by_tier:
        hits.sort(key=lambda x: (_gift_rank(x[0]), _chiyuan_tier(x[0]), x[2]))
    else:
        hits.sort(key=lambda x: (_gift_rank(x[0]), x[2]))
    return [(n, b) for n, b, _i in hits]


def _any_general(context, rank_by_tier=False):
    """底部武将栏里任意一个可选武将（完全不看名单）。

    名单里的武将一个都不在场时，界面照样摆着三张卡（张郃赠礼/子婴赠礼/张良赠礼）。
    这类界面以前被当成「固定武将赠礼」直接去点三选一，日志只打「名字没认出来」，
    奖励顺序也没按人算。这里把在场的人捞出来，随便选最左边那个。

    rank_by_tier=True：在场的都没在名单里时，按驰援档位挑（刘邦/鲁肃这种淡蓝任选
    比钟离昧这种黑字凑数值得拿得多），同档位才回到最左。
    """
    items = _all_ocr(context, GIFT_SLOT_ROI)
    cands = []
    for text, box in items:
        raw = (text or "").strip()
        clean = _clean_hero(raw)
        if not re.fullmatch(r"[\u4e00-\u9fa5]{2,6}", clean):
            continue
        # 卡片上写的是「XX赠礼」，没有这个后缀的多半是「赠礼」按钮本身
        if "赠礼" not in raw:
            continue
        # 四类已经拿齐的武将不再选（2026-11-01 用户口径）
        if _gift_done(clean):
            continue
        cands.append((clean, box))
    if not cands:
        return None
    # 孙权/孙策：驰援到手之后排到最后（2026-11-06 18:34 用户口径）
    if rank_by_tier:
        cands.sort(key=lambda x: (_gift_rank(x[0]), _chiyuan_tier(x[0]), x[1][0]))
    else:
        cands.sort(key=lambda x: (_gift_rank(x[0]), x[1][0]))
    return cands[0]


# 验证消失
def _click_general_until_gone(context, category, list_str, rank_by_tier=False):
    """按列表顺序点第一个命中的武将，点完确认他真的消失了再退出。
    返回最后点中的武将名（已规范成「甘宁」这种），点不到返回 None。"""
    last_name = None
    stuck = 0
    for _ in range(10):
        hits = _general_hits(context, category, list_str, rank_by_tier=rank_by_tier)
        if not hits:
            return last_name          # 栏里没有目标了 → 点中的那个已经生效
        name, box = hits[0]
        if name == last_name:
            stuck += 1
            if stuck >= 2:
                print(f"[GiftAgent] 「{name}」点了 3 次界面都没反应，先按他继续")
                return name
        else:
            stuck = 0
        _click_and_wait(context, box)
        last_name = name
        time.sleep(_jitter(0.5))
    return last_name


# 点击赠礼
def _click_and_wait(context, box):
    cx = box[0] + box[2] // 2
    cy = box[1] + box[3] // 2
    context.tasker.controller.post_click(*_jitter_pt((cx, cy))).wait()


# 循环点击验证
def _click_until_gone(context, roi, expected, click_delay=0.5, max_tries=15,
                      top_grace=1.0, hero_name=None):
    """按 expected 的先后顺序点奖励，点完继续确认界面是否已经离开。

    Maa 的 order_by="Expected" 实测不生效（武将栏上已经踩过一次：配置写着
    「信物 > 驰援」，界面两项都在却先点了驰援）。所以这里自己 OCR 全栏、
    按 expected 的下标排序再点，保证「先拿信物」这种规则真的生效。

    2026-12-26 实机修复（BUG-5，*马超已排驰援8第一却点成信物）：旧版是「第一遍 OCR
    认到哪个就点哪个」，弹窗淡入/两字标签「驰援」漏读时，次选的「信物」立刻被点掉并关页，
    首选驰援连补认机会都没有。补认窗口（top_grace，默认 1.0 秒）内若只见到次选词而首选
    wanted[0] 尚未出现，先短轮询补认首选；超时仍认不到才点当前可见的最高优先词。
    仅「该武将的驰援在驰援名单里、且还没拿过驰援（本页首选也是驰援）」时才开补认窗口；
    驰援已拿过或不在名单里一律不等补认，直接点当前可见的最高优先项。
    """
    wanted = [w for w in (expected or []) if w]
    if not wanted:
        return None
    first_text = None
    found_once = False
    grace = 0.0
    if top_grace and roi == GIFT_REWARD_ROI and wanted[0] == "驰援":
        clean_h = _hero_alias(hero_name) if hero_name else ""
        if clean_h:
            try:
                cat2_raw = _gift_ctx_get().get("cat2", "")
                if "驰援" not in _taken_of(clean_h) and _in_named_list(clean_h, cat2_raw, CAT2_DEFAULT):
                    grace = max(0.0, float(top_grace))
            except Exception:  # noqa: BLE001
                pass
    grace_deadline = time.time() + grace
    for _attempt in range(max_tries):
        items = _all_ocr(context, roi)
        hit = None
        for text, box in items:
            for idx, word in enumerate(wanted):
                if word in text:
                    if hit is None or idx < hit[0]:
                        hit = (idx, text, box)
                    break
        # 首次点击前：最优先词还没 OCR 到、只认到次优先词时，给右栏加载时间
        # （2026-12-24 萧何实例 + BUG-5 驰援精准补认窗口）
        if hit is not None and not found_once and hit[0] > 0:
            if time.time() < grace_deadline or _attempt < 4:
                time.sleep(_jitter(0.25))
                continue
            if grace:
                seen_txt = " | ".join(t for t, _b in items if t)[:220]
                print(f"[GiftAgent] 补认窗口内未 OCR 到首选「{wanted[0]}」，改点可见项「{hit[1]}」"
                      f"（栏内识别：{seen_txt or '空'}）")
        if hit is None:
            if found_once:
                break
            time.sleep(_jitter(0.2))
            continue
        _click_and_wait(context, hit[2])
        if first_text is None:
            # 返回**第一次**（也就是优先级最高）点中的那行：调用方要拿它判
            # 「这个武将拿到的是信物还是驰援」。以前返回最后一次，先点信物、
            # 界面没关又点了「并肩作战」时会被记成并肩作战，四类记账就永远凑不齐。
            first_text = hit[1]
        found_once = True
        time.sleep(_jitter(click_delay))
    return first_text


# 截图识别
def _poll_ocr(context, roi, expected, timeout=6.0, interval=0.2):
    deadline = time.time() + timeout
    while time.time() < deadline:
        context.tasker.controller.post_screencap().wait()
        try:
            image = context.tasker.controller.cached_image
        except RuntimeError:
            time.sleep(_jitter(interval))
            continue
        reco = context.run_recognition(
            "_poll",
            image,
            {
                "_poll": {
                    "recognition": "OCR",
                    "roi": roi,
                    "expected": expected,
                    "order_by": "Expected",
                }
            },
        )
        if reco and reco.hit and reco.best_result:
            return reco.best_result
        time.sleep(_jitter(interval))
    return None


# 保存截图
@AgentServer.custom_action("save_reward_screenshot")
class SaveRewardScreenshot(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        # 定义 ROI 范围
        roi = [544, 596, 192, 62]
        try:
            # 获取当前截图
            image = context.tasker.controller.cached_image
        except RuntimeError:
            print("[RewardScreenshot] 获取截图失败")
            return False
        # 使用 OCR 识别"领取奖励"
        reco = context.run_recognition(
            "check_reward",
            image,
            {
                "check_reward": {
                    "recognition": "OCR",
                    "roi": roi,
                    "expected": ["领取奖励"],
                }
            },
        )
        # 如果识别到"领取奖励"，保存截图
        if reco and reco.hit:
            # 创建目录
            reward_dir = os.path.join(CONFIG_DIR, "logs", "奖励")
            os.makedirs(reward_dir, exist_ok=True)

            # 生成文件名
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = f"{timestamp}_领取奖励.png"
            filepath = os.path.join(reward_dir, filename)

            # 保存图片（Windows 下 cv2.imwrite 写中文路径会静默失败，改用 imencode + tofile）
            try:
                ok_enc, buf = cv2.imencode(".png", image)
                if ok_enc:
                    buf.tofile(filepath)
            except Exception as e:
                print(f"[RewardScreenshot] 保存截图失败: {e}")
            print(f"[RewardScreenshot] 截图已保存: {filepath}")
            return True

        return False


# ==================== 赠礼黑名单 ====================
# 三类奖励各自一份武将黑名单，编辑武将名即可，不用写「孙权的资助」这种长串
GIFT_REWARD_WORDS = ("并肩作战", "武将牌", "信物", "驰援", "资助")

# ==================== 唯一的优先级标准（2026-11-10 19:5x 用户口径）====================
# 八级链，数字小的先拿：
#   自定义信物 > 自定义驰援 > 驰援 > 资助 > 信物 > 武将牌 > 并肩作战 > 黑名单
#
# 「自定义信物」= 信物名单(cat1_list)里的武将 + 他的信物
# 「自定义驰援」= 驰援名单(cat2_list)里的武将 + 他的驰援
#
# **动态降级**（用户明确要求）：某个武将的自定义信物已经拿到手 → 他不再是
#   「自定义信物」档，他的信物回落到普通「信物」档（50），于是
#     · 他页内不再优先点信物；
#     · 选人顺位也自动往后掉（选人顺位 = 他身上「还能拿的最好一档」）。
#   两个名单都在、但两边都拿过的，就只剩 资助/武将牌/并肩作战 可拿，自然排在最后。
#
# 历史坑（别再回退）：以前按「在 cat1 还是 cat2」分三套顺序 + 范增特例 +
#   单人物页另一套，一共 6 套互相打架，才会出现「鲁肃该拿驰援却去点信物」。
#   现在**只有这一个函数**：`_reward_prio()` 算出每一档的分，别处一律排序，不许再写死顺序。
PRIO_CAT1_XINWU = 10     # 自定义信物
PRIO_CAT2_CHIYUAN = 20   # 自定义驰援
PRIO_CHIYUAN = 30        # 驰援（名单外）
PRIO_ZIZHU = 40          # 资助
PRIO_XINWU = 50          # 信物（名单外 / 自定义信物已到手）
PRIO_HERO_CARD = 60      # 武将牌
PRIO_BINGJIAN = 70       # 并肩作战
PRIO_TAKEN = 80          # 这一类他身上已经拿过了
PRIO_BLOCKED = 90        # 黑名单：别的都没得点才拿它（避免页面卡死）
PRIO_LOW = 95            # 孙权/孙策：驰援到手后整人垫底

# 五类奖励的基础分（顺序即用户口径：驰援 > 资助 > 信物 > 武将牌 > 并肩作战）
REWARD_PRIO = {
    "驰援": PRIO_CHIYUAN,
    "资助": PRIO_ZIZHU,
    "信物": PRIO_XINWU,
    "武将牌": PRIO_HERO_CARD,
    "并肩作战": PRIO_BINGJIAN,
}
REWARD_ORDER = ["驰援", "资助", "信物", "武将牌", "并肩作战"]

# 兼容旧名字（老调用点/兜底分支还在用，内容就是上面这一条）
GIFT_ORDER_MAIN = list(REWARD_ORDER)
GIFT_ORDER_XINWU = list(REWARD_ORDER)
GIFT_ORDER_CHIYUAN = list(REWARD_ORDER)
GIFT_ORDER_DEFAULT = list(REWARD_ORDER)

# 四类奖励都拿到过，就不再选这个武将了（2026-11-01 用户口径）。
# 「并肩作战」不属于这四类，是所有人共用的兜底，不计入。
GIFT_FULL_SET = frozenset(("信物", "驰援", "资助", "武将牌"))

# 2026-11-06 18:32 实机：孙权的「仲谋赠礼」是**单人物页**，整页只有「资助」一行，
# 拿到它就等于「失去全部太平百钱」。多人页里点名点他 = 上一层自找麻烦。
# 2026-11-06 18:34 用户补充口径：**孙权就「驰援」有用**，孙权的驰援拿完之后优先级才调低。
#   → 所以不是无条件拉黑：没拿到他的驰援之前照常参与挑选；拿到驰援（或只剩资助）之后排到最后。
GIFT_LOW_PRIORITY = ("孙权", "孙策")
# 标题是「仲谋赠礼」这种**字**，记账/判断得换成名。
# 2026-11-10 07:40 实机：鲁肃的赠礼标题是「子敬赠礼」，映射表里只有孙家兄弟，
# 于是记账记成「子敬」、名单里是「鲁肃」→ 驰援第 3 档优先级永远不生效，
# 只能盲选「信物」，而且点完页面没推进 → 18 秒里刷了 6 遍「子敬 · 信物」。
# 所以凡是称号用**字**的三国武将都得列进来，宁多勿漏（对不上只会退化成按名字走）。
GIFT_STYLE_NAME = {
    # 已有
    "仲谋": "孙权", "伯符": "孙策",
    # 魏
    "孟德": "曹操", "文若": "荀彧", "奉孝": "郭嘉", "仲达": "司马懿",
    "文远": "张辽", "公明": "徐晃", "元让": "夏侯惇", "妙才": "夏侯渊",
    "子孝": "曹仁", "子桓": "曹丕", "子建": "曹植", "文和": "贾诩",
    "公达": "荀攸", "令明": "庞德", "文则": "于禁", "儁乂": "张郃",
    "隽乂": "张郃", "德祖": "杨修",
    # 蜀
    "玄德": "刘备", "云长": "关羽", "翼德": "张飞", "孔明": "诸葛亮",
    "子龙": "赵云", "汉升": "黄忠", "孟起": "马超", "士元": "庞统",
    "伯约": "姜维", "孝直": "法正", "文长": "魏延", "元直": "徐庶",
    # 吴
    "公瑾": "周瑜", "子敬": "鲁肃", "子明": "吕蒙", "伯言": "陆逊",
    "兴霸": "甘宁", "子义": "太史慈", "幼平": "周泰", "子布": "张昭",
    "文台": "孙坚",
    # 群雄
    "奉先": "吕布", "公台": "陈宫", "娥姁": "吕雉", "通古": "李斯",
    "景升": "刘表", "季玉": "刘璋", "伯和": "刘协", "亚父": "范增",
    "元放": "左慈",
}

# 2026-11-06 19:20 用户口径（**修正，以此为准**）：**李斯的资助要第一个拿**。
#   · 本局还一个「资助」都没拿过 → 来了就拿（早拿不亏）；
#   · 已经拿过任何人的「资助」之后 → 就不要再拿李斯的资助了。
# 背景：李斯那页点进去**返回键关不掉**（同孙权），所以控制点在「什么时候点李斯」和他页内的顺序。
# 现在不用再写两套顺序：`_reward_prio` 里他的资助给 5 分（全盘最先），
# 拿过别人的资助之后直接给 80 分（已拿过同类）→ 自动压到最底。
GIFT_ZIZHU_FIRST = ("李斯",)

# 单人物赠礼页可能出现的行。顺序与全局一致：驰援 > 资助 > 信物 > 武将牌 > 并肩作战。
# （旧值是 信物 > 武将牌 > 并肩作战 > 驰援 > 资助，跟全局完全反着，
#  2026-11-10 07:40 鲁肃那页就是这个错位导致的反复点信物。）
SINGLE_GIFT_WORDS = ("驰援", "资助", "信物", "武将牌", "并肩作战")


def _hero_alias(name) -> str:
    """把标题里的「字」换成武将本名（仲谋 → 孙权）。"""
    clean = _clean_hero(name).replace(" ", "")
    return GIFT_STYLE_NAME.get(clean, clean)


def _gift_low_priority(name) -> bool:
    """孙权/孙策：**驰援拿到手之后**才降级（用户 2026-11-06 18:34 口径）。"""
    clean = _hero_alias(name)
    if clean not in GIFT_LOW_PRIORITY:
        return False
    with _gift_taken_lock:
        got = set(_gift_taken.get(clean, ()))
    return "驰援" in got


def _gift_rank(name) -> int:
    """选人顺位（兼容旧名字）＝ 这个武将身上「还能拿的最好一档」的分。"""
    return _hero_prio(name)
_gift_taken: dict[str, set] = {}
_gift_taken_lock = threading.Lock()

# 本轮的名单/黑名单/整理开关，给「算优先级」的函数直接取用。
# 以前每个函数都要把 cat1_list/cat2_list/blocked 一层层传下去，传漏一处就退化成
# 「按默认顺序」，于是同一局面出现两种顺序（用户看到的「胡搞」）。统一放这里。
_gift_ctx = {"cat1": "", "cat2": "", "blocked": {}, "tidy": True}
_gift_ctx_lock = threading.Lock()


def _set_gift_ctx(cat1_list="", cat2_list="", blocked=None, tidy_on=True):
    with _gift_ctx_lock:
        _gift_ctx["cat1"] = cat1_list or ""
        _gift_ctx["cat2"] = cat2_list or ""
        _gift_ctx["blocked"] = blocked or {}
        _gift_ctx["tidy"] = bool(tidy_on)


def _gift_ctx_get():
    with _gift_ctx_lock:
        return dict(_gift_ctx)


def _in_named_list(name, raw, default=None) -> bool:
    """name 是否在这份名单里（互相包含都算，「甘宁」↔「甘宁赠礼」）。"""
    clean = _norm_hero(_hero_alias(name))
    if not clean:
        return False
    pool = _parse_list(raw, default or [])
    return any(clean == n or clean in n or n in clean for n in pool if n)



def _zizhu_taken() -> bool:
    """本局是否已经拿到过任何人的「资助」（李斯的资助只在这之前拿，之后就不碰）。"""
    with _gift_taken_lock:
        return any("资助" in got for got in _gift_taken.values())


def _gift_mark(name, reward) -> None:
    """记下「这个武将的这类奖励已经拿到了」。"""
    # 去掉空格：OCR 名字常带空格（「甘 宁」），名单里是紧凑的「甘宁」，
    # 不统一就永远匹配不上，四类记账等于没记（会一直重复选同一个人）。
    # 再走一遍 alias：标题是「子敬赠礼」这种字时，必须记成本名「鲁肃」，
    # 否则拿过的类目查不到 → 同一页反复点同一行（2026-11-10 实测）。
    clean = _hero_alias(name).replace(" ", "")
    label = _reward_label(reward)
    if not clean or label not in GIFT_FULL_SET:
        return
    with _gift_taken_lock:
        _gift_taken.setdefault(clean, set()).add(label)


def _gift_done(name) -> bool:
    """这个武将的四类奖励是否已经拿齐（拿齐就不再选他）。"""
    clean = _hero_alias(name).replace(" ", "")
    if not clean:
        return False
    with _gift_taken_lock:
        got = set(_gift_taken.get(clean, ()))
    return GIFT_FULL_SET <= got


def _taken_of(name) -> set:
    clean = _hero_alias(name)
    if not clean:
        return set()
    with _gift_taken_lock:
        return set(_gift_taken.get(clean, ()))


def _reward_prio(name, reward, cat1_list=None, cat2_list=None, blocked=None, tidy_on=None) -> int:
    """**唯一的打分函数**：某个武将的某一类奖励，现在该排第几（数字小的先拿）。

    主链：李斯首资 5 > 范增驰援 8 > 龙且驰援 8（范增到手后；未到手按 41）
          > 高优先信物 10 > 高优先驰援 20
          > 未录入归属信物 25 > 驰援 30 > 资助 40 > 信物 50
          > 武将牌 60 > 并肩作战 70 > 已拿过 80 > 黑名单 90。
    """
    ctx = _gift_ctx_get()
    cat1 = ctx["cat1"] if cat1_list is None else cat1_list
    cat2 = ctx["cat2"] if cat2_list is None else cat2_list
    blk = ctx["blocked"] if blocked is None else blocked
    tidy = ctx["tidy"] if tidy_on is None else tidy_on

    clean = _hero_alias(name)
    if not clean or reward not in REWARD_PRIO:
        return PRIO_TAKEN

    got = _taken_of(clean)
    if reward in got:
        return PRIO_TAKEN          # 他身上这一类已经拿过 → 一律垫在能拿的后面

    # 李斯特例（2026-11-06 19:20 用户口径）：本局还没拿过任何「资助」时，
    # 他的资助是**全盘第一个**（比高优先信物还靠前）；已经拿过别人的资助就不再碰。
    if reward == "资助" and clean in GIFT_ZIZHU_FIRST:
        return 5 if not _zizhu_taken() else PRIO_TAKEN

    if _gift_blocked(clean, reward, blk):
        return PRIO_BLOCKED

    if reward == "信物":
        # 高优先信物：信物名单里的武将 + 他的信物。
        # **动态降级**就发生在这里：信物已经到手 → 前面 `reward in got` 返回 80 之外的
        # 情况只有「信物没拿过」，所以这里判到的就是「还没拿他的信物」→ 保持 10。
        if _in_named_list(clean, cat1, CAT1_DEFAULT):
            return PRIO_CAT1_XINWU
        # 未录入归属信物：该归属武将名下还没有任何模板图标入库 → 25（普通驰援30之前）。
        if _xinwu_owner_unrecorded(clean):
            return PRIO_XINWU_UNRECORDED
        return PRIO_XINWU

    if reward == "驰援":
        if clean in CHIYUAN_TOP_XINWU:
            # 范增必须先于龙且拿：范增的驰援还没到手时，龙且的驰援不占 8 分顶档
            # （按 41 排：资助 40 之后、信物 50 之前；等范增到手后龙且恢复 8 分）
            _need = CHIYUAN_NEED_FIRST.get(clean)
            if _need and "驰援" not in _taken_of(_need):
                return PRIO_ZIZHU + 1
            return PRIO_TOP_CHIYUAN
        if _in_named_list(clean, cat2, CAT2_DEFAULT):
            return PRIO_CAT2_CHIYUAN
        # 视频判「前期不划算」的档（周勃 / 曹操后期档 / 黑字那批 / 典韦）：为它放弃资助不划算
        # → 压到资助后面。典韦正常还会被赠礼黑名单直接拦到 90（PRIO_BLOCKED），这里是兜底。
        if _chiyuan_tier(clean) in CHIYUAN_BAD_TIERS:
            return PRIO_ZIZHU + 1
        return PRIO_CHIYUAN

    return REWARD_PRIO[reward]


def _hero_prio(name) -> int:
    """选谁：这个武将**现在**最值得拿的那一档的分（越小越先点）。

    这样「高优先信物已到手」的武将自动掉档（他的信物变 50，最好的可能只剩驰援 30），
    不用另外写一条「降级」规则——用户要的动态调低就是它的自然结果。
    """
    clean = _hero_alias(name)
    if not clean:
        return PRIO_TAKEN
    if _gift_done(clean):
        return PRIO_TAKEN
    if _gift_low_priority(clean):
        return PRIO_LOW            # 孙权/孙策：驰援到手后整人垫底
    return min(_reward_prio(clean, r) for r in REWARD_ORDER)


def _reward_order(name, cat1_list=None, cat2_list=None, blocked=None, tidy_on=None):
    """这个武将页内的点选顺序：按 `_reward_prio` 从小到大，同分保持 驰援>资助>信物>…
    返回五类里「还能点」的全部词（黑名单/已拿过的排在后面，页面卡住时仍可兜底点掉）。
    """
    ctx = _gift_ctx_get()
    tidy = ctx["tidy"] if tidy_on is None else tidy_on
    cat1 = ctx["cat1"] if cat1_list is None else cat1_list
    clean = _hero_alias(name)
    order = sorted(
        REWARD_ORDER,
        key=lambda r: (_reward_prio(clean, r, cat1_list, cat2_list, blocked, tidy_on),
                       REWARD_ORDER.index(r)),
    )
    # 「自动整理背包」关闭时只拿名单内的信物（十常侍的西园账簿例外）：
    # 名单外武将的信物直接不点，省得占了背包还要靠整理腾地方。
    if not tidy and clean != "十常侍" and "信物" in order:
        if not _in_named_list(clean, cat1, CAT1_DEFAULT):
            order.remove("信物")
            print(f"[GiftAgent] 整理背包已关：「{clean}」不在信物名单 → 不拿他的信物")
    return order


def _prio_note(name) -> str:
    """日志用：这个武将现在每一档的分，一眼看出为什么先/后点他。"""
    ctx = _gift_ctx_get()
    clean = _hero_alias(name)
    rows = [(r, _reward_prio(clean, r)) for r in REWARD_ORDER]
    rows.sort(key=lambda x: x[1])
    return " · ".join(f"{r}{p}" for r, p in rows)


GIFT_REWARD_ROI = [522, 171, 171, 377]

# ==================== 信物：背包 / 仓库 ====================
# 2026-10-31 用户口径（**当前生效**）：
#   · 背包是本局生效的信物，格数有限（实测 21/26，容量不是写死的 19）；仓库 99 格。
#   · 背包**永远留 3 个空行囊**，这样战斗中拿到新信物才放得进去。
#   · 「编辑的」信物 = 信物名单（cat1_list）武将的信物，**优先留在背包**（落仓库的要拖回来）。
#   · 只有背包空位不足 3 个时，才把背包里「名单外」的信物挪进仓库补到 3 个。
#   · 十常侍的西园账簿是最好的信物，任何时候都留背包。
#   · 「自动整理背包」开关 = 否 时不整理，改为**只拿名单内武将的信物**：
#     名单外武将的「信物」奖励直接不选（十常侍的西园账簿例外，照拿）。
STASH_BAG_RESERVE = 3                  # 背包要留的空行囊数
# 2026-11-01 14:44 用户口径：**只有这几个武将的信物到手**才腾出 3 个空行囊。
# 背包一共就 8 格，平时让它尽量装满，别为了"留空位"把名单外的信物一件件搬仓库。
STASH_RESERVE_TRIGGERS = ("吕布",)
_xinwu_stash: list[str] = []
_xinwu_stash_lock = threading.Lock()


def _mark_xinwu_stash(name, cat1_list):
    """信物到手（赠礼选中 / 商店买到）→ 记一笔，回地图页开一次背包检查。

    2026-11-01 用户口径（整理层数=0 时唯一的触发来源）：
      「只有选择或者购买了指定的信物才去背包检查一遍，背包没有直接去看仓库最后一个」。
    所以**名单内**的信物也要排队检查（旧代码正好反了：名单内直接 return False，
    名单外才查，等于用户要的那条路从来没生效过）。检查时背包还有空位就说明信物在背包里，
    背包满了才去仓库末尾看（见 StashXinwu.run 的 pending 分支）。
    """
    clean = _clean_hero(name).replace(" ", "")
    if not clean:
        return False
    with _xinwu_stash_lock:
        if clean not in _xinwu_obtained:
            _xinwu_obtained.append(clean)
    # 2026-12-25 用户口径：持有吕布信物时按背包实际剩余空格保持 3 个空格。
    # 拿到任何信物（含名单外、未录入归属信物档、西园账簿）都会占背包格：
    # 作废地图「背包 N/M」缓存，并解除本层「腾不出 3 格」暂停记账，回地图重新查空位。
    _stash_map_free_cache.update({"ts": 0.0, "free": None})
    if _stash_lvbu_held():
        _stash_lvbu_topup_floor[0] = None
    if clean in ("十常侍",):
        # 西园账簿是十常侍掉的最好信物，拿到就留着用，绝不能挪仓库，也不用查
        print("[Xinwu] 十常侍的信物（西园账簿）最好，留在背包")
        return False
    is_lvbu_xinwu = (_norm_hero(clean) == STASH_LVBU_HERO)
    if is_lvbu_xinwu:
        _stash_lvbu_mark_held(True)
        _stash_lvbu_topup_floor[0] = None
        _stash_lvbu_at_first[0] = False
    if _norm_hero(clean) == STASH_XIAOHE_HERO:
        _stash_xiaohe_mark_held(True)
    pool = _parse_list(cat1_list, CAT1_DEFAULT)
    inside = is_lvbu_xinwu or any(clean == n or clean in n or n in clean for n in pool if n)
    if not inside:
        # 2026-11-01 14:44 用户口径：**只按名单内的信物**触发整理，名单外的一律不管
        # （背包就 8 格，名单外的进来就让它堆着，等吕布的信物到了再一起清）。
        print(f"[Xinwu] 「{clean}」是名单外武将 → 不整理背包（只有名单内的信物才查）")
        return False
    with _xinwu_stash_lock:
        if clean in _xinwu_stash:
            return False
        _xinwu_stash.append(clean)
    print(f"[Xinwu] 名单内「{clean}」的信物到手 → 回地图页检查一次背包")
    return True


# ==================== 背包 / 仓库：信物收纳 ====================
# 地图页左下角「背包 21/26」「仓库 14/99」，点它弹出右侧抽屉「背包与仓库」。
# 2026-10-31 实测确认的关键操作（走过一整天弯路）：
#   **必须先点一下让信物出现金色高亮框，才能拖进仓库**；
#   不点直接拖，游戏当成滑动，什么都不发生（所以以前怎么拖都没反应）。
#   长按 0.9 秒会弹出「信物名 + 品质 + 说明」（位置随选中行左右移动），
#   同时把格子选中出金色高亮框，于是「长按读名 → 直接拖走」可以一步到位。
STASH_OPEN_BTN = (203, 561)            # 地图页左下角「背包 N/19」那块卡片
STASH_TITLE_ROI = (925, 20, 225, 45)   # 面板标题「背包与仓库」
STASH_MAP_ROI = (150, 535, 145, 65)    # 地图页左下角「背包 N/26」「仓库 N/99」
STASH_CLOSE_PT = (480, 500)            # 点面板外的地图区域关闭抽屉
# 面板里「背包 21/26」「仓库 14/99」的数字（面板一开，地图页左下角那两行字就被盖住了，
# 只能读抽屉右上角这两个；11px 小字，_ocr_up 放大 3 倍才认得出）。
STASH_BAG_USAGE_ROI = (876, 82, 78, 38)
STASH_BOX_USAGE_ROI = (1152, 82, 78, 38)
# 面板是一整块网格（列距 = 行距 = 89）：左 2 列是背包、右 3 列是仓库。
# 2026-10-31 用饱和度连通域实测：列 817/906/1001/1090/1180。
# **2026-11-01 14:30 实拍修正：背包只有 4 行（2×4=8 格，UI 写着「背包 7/8」），
# 仓库才是 6 行（3×6=18 格，可翻页到 99）。以前两处共用 6 行，
# 背包多扫的 (817,519)/(906,519)/(817,608)/(906,608) 是面板底部的空白，
# 每轮白长按 4 次、日志刷「长按后读不出名字」——v2.7.4 那次「格子读不出名字卡死」的根源就在这里。
STASH_BAG_COLS = (817, 906)
STASH_BOX_COLS = (1001, 1090, 1180)
STASH_BAG_ROWS = (163, 252, 341, 430)
STASH_BOX_ROWS = (163, 252, 341, 430, 519, 608)
STASH_BAG_CAP = 8                       # 实拍容量，UI 扩容后由 _bag_rows() 按读数自动放宽


def _bag_rows(cap=None):
    """背包实际行数：容量 N 就是 N/2 行（2 列）。

    cap 读得到且比实测的 8 大（扩容过）就跟着放宽；读不到就按实测 4 行，
    宁可少扫几个空格，也不去长按面板底部的空白。
    """
    if cap and cap > STASH_BAG_CAP:
        need = (int(cap) + 1) // 2
        # 2026-11-01 19:12 实机：背包扩容到 17 格 → 算出 9 行，于是去长按 (817,697)/(906,697)/(817,786)。
        # 面板网格只有 **6 行可见**（y 到 608），再往下就是面板外的空白，长按弹不出详情条，
        # OCR 抓回来的是面板标题那行（「背包…8/17…仓库…0/99」），既白等 3 秒/格，
        # 又让「数格子推空位」把面板外的空白当成有东西，把 free 算小、白挪信物。
        # 超出 6 行的部分是滚出来的，这里不猜——宁可少扫，不按面板外。
        need = min(need, len(STASH_BOX_ROWS))
        return tuple(STASH_BAG_ROWS[0] + 89 * i for i in range(need))
    return STASH_BAG_ROWS


def _bag_slots(cap=None):
    """背包真实可用的格位（行优先），不超过界面读到的容量。

    扩容后的尾行是半行：容量 11 时第 6 行只开放左格，右格是底部装饰，
    `_cell_filled` 可能把装饰花纹误当物品。按容量截断后不会再长按/统计
    超出容量的假格子；容量未知时仍用旧的基础 4 行。
    """
    slots = [(x, y) for y in _bag_rows(cap) for x in STASH_BAG_COLS]
    try:
        n = int(cap) if cap is not None else 0
    except (TypeError, ValueError):
        n = 0
    if n > 0:
        slots = slots[:n]
    return slots
# 仓库是**可滚动列表**（容量 99，一页只显示 18 格）。整页看着满了不代表仓库满了，
# 必须往下滑再看（2026-10-31 用户口径：「仓库往下滑是有空位的」）。
# 实测：面板里没选中任何格子时，在仓库列上下滑 = 滚动列表（不会拖动物品）。
# 2026-12-27 移植 v3.2.16 复盘：旧滑动 x=1090 正压第 2 列图标中心，起点 y=178 距行1格心(1090,163)仅 15px，
# 回顶下拉会把刚入仓/选中态的信物一路抓到第 6 行。改走第 1、2 列之间的格边框竖缝 x=1045
# （距两侧图标内缘各 ≥9px，不随纵向滚动 dy 偏移，始终在列表 ScrollRect 视口内）。
STASH_BOX_SCROLL_X = 1045
STASH_BOX_SCROLL_FROM = (STASH_BOX_SCROLL_X, 575)     # 仓库两列之间的边框竖缝偏下
STASH_BOX_SCROLL_TO = (STASH_BOX_SCROLL_X, 195)       # 往上滑 = 看更后面的格子
STASH_BOX_PAGES = 5                     # 最多往下翻几页找空位
STASH_SCROLL_MS = 300                    # 翻页滑动时长（太短会变成快速滑动、列表弹回去）
STASH_BOX_MISS_MAX = 5                   # 仓库连续这么多格读不出名字，就判「这一页读不了」提前收手
STASH_READ_RETRY = 2                     # 同一格「读不出名字」最多重试几轮（以前是永久缓存成空，再也读不到）
STASH_RARITY = ("传说", "史诗", "稀有", "精良", "普通", "非凡")  # 详情条必带的品质词
# 详情条可能出现的横带（名字在左、品质词在右，纵向跟着选中的行上下移动）。
# 11px 小字在原图上认不出，必须裁这块放大 2 倍再 OCR。
STASH_DETAIL_SCAN = (380, 60, 900, 600)
STASH_HOLD_MS = 900
# 详情条在长按过程中就已弹出；_stash_hold 的 adb swipe 本身会阻塞满 900ms。
# 返回后先等 0.3 秒再读一次，认到完整名字就立即继续；没认出来则仍等到原来的
# 1.1 秒再复核一次，保持旧版最终观察时机与最多 tries 轮重试不变。
STASH_DETAIL_FIRST_WAIT = 0.30
STASH_DETAIL_FALLBACK_WAIT = 1.10
STASH_SIZE_CACHE: dict = {}

# Maa 在这台 MuMu 上走 mumu 专属注入，只能点不能拖（post_touch_* 完全无效），
# 背包跨区拖拽只能用 adb 的 motionevent 序列。
_ADB_CANDIDATES = (
    r"D:/Program Files/Netease/MuMu/nx_main/adb.exe",
    r"D:/Program Files/Netease/MuMu/emulator/nemu/vmonitor/bin/adb.exe",
    r"C:/Program Files/Netease/MuMu/nx_main/adb.exe",
    r"H:/Program Files/Netease/MuMu/nx_main/adb.exe",
)
_ADB_RECONNECT_LOG = [0.0]   # 自动重连提示节流，避免值守误判重复刷屏


class _AdbRunResult:
    def __init__(self, returncode, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


_ADB_SOCK_OK_LOG = [False]


def _adb_socket_exec(args, timeout=15):
    """直接连接本机 ADB Server（默认 127.0.0.1:5037）走 ADB 协议，不创建 adb.exe 子进程。

    返回 _AdbRunResult；协议/连接不支持时抛异常由上层回退 subprocess。
    （2026-12-27 移植自 v3.2.16：免子进程，规避 adb.exe 偶发卡死/僵死句柄。）
    """
    import socket
    a = [str(x) for x in args]
    if len(a) < 2:
        raise ValueError("adb args too short")
    port = int(os.environ.get("ANDROID_ADB_SERVER_PORT") or 5037)
    host_addr = os.environ.get("ADB_SERVER_SOCKET") or ""
    srv_host = "127.0.0.1"
    if host_addr.startswith("tcp:"):
        parts = host_addr[4:].rsplit(":", 1)
        if len(parts) == 2 and parts[1].isdigit():
            srv_host, port = parts[0], int(parts[1])
    if len(a) >= 2 and a[1] == "devices":
        mode, payload_cmd = "framed", "host:devices"
    elif len(a) >= 3 and a[1] == "connect":
        mode, payload_cmd = "framed", f"host:connect:{a[2]}"
    elif len(a) >= 5 and a[1] == "-s" and a[3] == "shell":
        mode, payload_cmd = "transport", a[2]
    else:
        raise ValueError(f"unsupported adb args for socket: {a[1:]}")

    def _recvn(sock, n):
        buf = b""
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("adb server closed socket early")
            buf += chunk
        return buf

    def _send_svc(sock, cmd):
        data = cmd.encode("utf-8")
        sock.sendall(f"{len(data):04x}".encode("ascii") + data)
        st = _recvn(sock, 4)
        if st != b"OKAY":
            err_len = int(_recvn(sock, 4), 16)
            msg = _recvn(sock, err_len).decode("utf-8", "replace")
            raise ConnectionError(f"adb service rejected: {msg}")
        return True

    sock = socket.create_connection((srv_host, port), timeout=max(5, min(int(timeout), 45)))
    try:
        if mode == "framed":
            _send_svc(sock, payload_cmd)
            n = int(_recvn(sock, 4), 16)
            body = _recvn(sock, n).decode("utf-8", "replace") if n else ""
            if payload_cmd == "host:devices":
                body = "List of devices attached\n" + body
            return _AdbRunResult(0, body, "")
        # transport + shell
        _send_svc(sock, f"host:transport:{payload_cmd}")
        shell_cmd = " ".join(a[4:])
        _send_svc(sock, f"shell:{shell_cmd}")
        chunks = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
        out = b"".join(chunks).decode("utf-8", "replace")
        return _AdbRunResult(0, out, "")
    finally:
        try:
            sock.close()
        except Exception:  # noqa: BLE001
            pass


def _adb_subprocess_run(args, timeout=15):
    """优先用 socket 直连 ADB Server 执行（免子进程）；不支持/连不上时回退 subprocess。"""
    try:
        res = _adb_socket_exec(args, timeout=timeout)
        if not _ADB_SOCK_OK_LOG[0]:
            _ADB_SOCK_OK_LOG[0] = True
            print("[Stash] adb 已通过 ADB Server 直连协议执行（免子进程）", flush=True)
        return res
    except Exception:  # noqa: BLE001
        pass
    r = subprocess.run(
        list(args), capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return _AdbRunResult(r.returncode, r.stdout or "", r.stderr or "")


def _adb_target():
    """返回 (adb 路径, 设备序列号)，找不到就 (None, None)。"""
    profile = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "studio", "profile.json")
    extra_adbs = []
    try:
        with open(profile, encoding="utf-8-sig") as f:
            device = json.load(f).get("device") or {}
        configured = str(device.get("adb_path") or "").strip()
        serial = str(device.get("serial") or "").strip()
        # 2026-12-27 移植：配置的 adb 路径失效时，再从 MuMu 安装目录 / 配置路径上级目录找 adb.exe
        mumu_cfg = ((device.get("config") or {}).get("extras") or {}).get("mumu") or {}
        mumu_root = str(mumu_cfg.get("path") or "").strip()
        if mumu_root:
            extra_adbs.append(os.path.join(mumu_root, "nx_main", "adb.exe"))
            extra_adbs.append(os.path.join(mumu_root, "emulator", "nemu", "vmonitor", "bin", "adb.exe"))
        if configured:
            extra_adbs.append(os.path.join(os.path.dirname(configured), "..", "nx_main", "adb.exe"))
    except (OSError, ValueError, AttributeError):
        configured = serial = ""
    adb = next((p for p in (configured, *extra_adbs, *_ADB_CANDIDATES) if p and os.path.isfile(p)), None)
    if not adb:
        # 本线 v3.1.3 的候选链还会查 PATH 里的 adb；合并取对方版时漏了，补回
        import shutil
        adb = shutil.which("adb")
    if not adb:
        now = time.time()
        if now - _ADB_RECONNECT_LOG[0] >= 60:
            _ADB_RECONNECT_LOG[0] = now
            print(f"[Stash] adb.exe 文件不存在：configured={configured!r}")
        return None, None
    # 2026-12-26 04:45：adb server 偶尔抽风，单次 `adb devices` 失败就整轮跳过，
    # 反复打日志又被值守判成「重复刷屏」整机重启。这里重试一次，降低误跳概率。
    # 2026-12-26 07:56：adb server 重启后 MuMu 的 127.0.0.1:16384 会从 devices 列表
    # 掉线，只查不连会导致整局「找不到 adb」（PickHero 只认第1页、Xinwu 跳过信物）。
    # 配置 serial 不在线时主动 adb connect 重连，连上再复查一次。
    last_diag = ["", ""]

    def _adb_online():
        try:
            r = _adb_subprocess_run([adb, "devices"], timeout=15)
            out = r.stdout or ""
            last_diag[0] = f"rc={r.returncode} out={(out.strip().replace(chr(10), '|'))[:160]} err={(r.stderr or '').strip()[:120]}"
        except Exception as e:
            last_diag[0] = f"异常 {e}"
            return None
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device" and (not serial or parts[0] == serial):
                return parts[0]
        return None

    for attempt in range(2):
        hit = _adb_online()
        if hit:
            return adb, hit
        if attempt == 0:
            if serial:
                try:
                    r = _adb_subprocess_run([adb, "connect", serial], timeout=10)
                    last_diag[1] = (r.stdout or r.stderr or "").strip()[:120]
                    if "connected" in (r.stdout or "").lower():
                        now = time.time()
                        if now - _ADB_RECONNECT_LOG[0] >= 60:
                            _ADB_RECONNECT_LOG[0] = now
                            print(f"[Stash] adb 设备 {serial} 掉线，已自动重连")
                except Exception as e:
                    last_diag[1] = f"connect 异常 {e}"
                time.sleep(0.8)
            else:
                time.sleep(1.0)
    now = time.time()
    if now - _ADB_RECONNECT_LOG[0] >= 60:
        _ADB_RECONNECT_LOG[0] = now
        print(f"[Stash] adb 在线检查未通过 serial={serial!r} devices[{last_diag[0]}] connect[{last_diag[1]}]")
    return None, None


_ADB_CACHE = {}


def _adb_cached():
    """_adb_target() 的缓存版：滑动这类高频调用别每次都跑一遍 adb devices。"""
    if "v" in _ADB_CACHE:
        return _ADB_CACHE["v"]
    v = _adb_target()
    if v[0]:
        _ADB_CACHE["v"] = v
    return v


def _adb_dev_size(adb, serial):
    """adb input 用的设备坐标尺寸 (宽, 高)。

    2026-10-31 实机踩坑（一天里最贵的那个坑）：MuMu 的 `wm size` 返回的是
    **540x960（竖屏物理尺寸）**，而游戏是横屏跑在 960x540 上的，adb input 的
    坐标也按横屏算。直接拿 540 当宽会让长按/拖拽整体错位到画面左边
    （算出来 dx=344，实际该点 612），症状就是「长按后详情条压根没弹、
    12 个格子名字全读不出来」，而离线用写死 0.75 的脚本跑同一张图却 8/8 全对。
    所以宽高要按大数当宽、小数当高。
    """
    key = (adb, serial)
    if key in STASH_SIZE_CACHE:
        return STASH_SIZE_CACHE[key]
    size = (960, 540)
    try:
        out = _adb_subprocess_run([adb, "-s", serial, "shell", "wm", "size"], timeout=15).stdout
        m = re.search(r"(\d+)\s*x\s*(\d+)", out)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            size = (max(a, b), min(a, b))
    except Exception:
        pass
    STASH_SIZE_CACHE[key] = size
    return size


def _adb_shell(adb, serial, cmd):
    try:
        done = _adb_subprocess_run([adb, "-s", serial, "shell", cmd], timeout=45)
        if done.returncode != 0:
            detail = (done.stderr or done.stdout or "").strip().replace("\n", " ")[:180]
            print(f"[Stash] adb 命令失败（退出码 {done.returncode}）: {detail or cmd[:120]}")
            return False
        return True
    except Exception as e:
        print(f"[Stash] adb 命令失败: {e}")
        return False


def _stash_hold(adb, serial, x, y, duration_ms=None, dx=0, dy=0):
    """原地长按：出详情 + 选中（金色高亮框）。返回 adb 是否成功退出。

    duration_ms / dx / dy 供难读格子做更长的第二次按压和轻微落点偏移；
    不传时与旧版完全一致（900ms、原坐标）。
    """
    w, h = _adb_dev_size(adb, serial)
    px = max(0, min(w - 1, int((x + dx) * w / 1280)))
    py = max(0, min(h - 1, int((y + dy) * h / 720)))
    ms = int(duration_ms or STASH_HOLD_MS)
    return _adb_shell(adb, serial, f"input swipe {px} {py} {px} {py} {ms}")


def _stash_drag_visible(context, before, x1, y1, x2, y2, timeout=1.8):
    """拖完以后看画面：源格已从「有东西」变成空格才算真的挪走。

    只认像素占用变化，不依赖游戏内部状态；before 拿不到时不冒充已验证，
    由调用方走旧的命令返回值逻辑。
    """
    if before is None:
        return None
    deadline = time.monotonic() + timeout
    while True:
        after = _grab(context)
        if after is not None:
            try:
                source_empty = not _cell_filled(after, x1, y1)
                target_filled = _cell_filled(after, x2, y2)
                if source_empty and target_filled:
                    return True
            except Exception:  # noqa: BLE001
                pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.2)


def _stash_dblclick(adb, serial, x, y):
    """双击格子：2026-12-26 10:30 用户实机确认，双击后信物才进入可拖动状态。

    单击/长按只弹详情高亮，未双击时直接 DOWN+MOVE 会被游戏当成滑动，
    拖动概率失败（走名字缓存的格子尤其明显：上次选中的还是别的格子）。
    """
    w, h = _adb_dev_size(adb, serial)
    px = max(0, min(w - 1, int(x * w / 1280)))
    py = max(0, min(h - 1, int(y * h / 720)))
    return _adb_shell(adb, serial, f"input tap {px} {py}; sleep 0.12; input tap {px} {py}")


def _stash_drag(adb, serial, x1, y1, x2, y2, hold_ms=250, steps=10, step_ms=110,
                *, context=None, tag="Stash"):
    """把格子 (x1,y1) 拖到 (x2,y2)，拖动前先双击源格确保进入可拖动状态。

    传 context 时做真实落位复核：双击+旧 motionevent 手势若没让源格变空，
    依次改用「长按选中 + motionevent」和「双击 + 原生 draganddrop」重试，
    每次都看画面确认。不传 context 时保持旧的单命令行为（兼容脚本/旧调用）。
    """
    w, h = _adb_dev_size(adb, serial)
    sx, sy = int(x1 * w / 1280), int(y1 * h / 720)
    ex, ey = int(x2 * w / 1280), int(y2 * h / 720)
    cmd = f"input motionevent DOWN {sx} {sy}; sleep {hold_ms / 1000:.2f}"
    for i in range(1, steps + 1):
        mx = sx + (ex - sx) * i // steps
        my = sy + (ey - sy) * i // steps
        cmd += f"; input motionevent MOVE {mx} {my}; sleep {step_ms / 1000:.2f}"
    cmd += f"; sleep 0.15; input motionevent UP {ex} {ey}"
    # 先双击源格，让信物进入可拖动状态（而不是沿用上一格的高亮）
    if not _stash_dblclick(adb, serial, x1, y1):
        return False
    time.sleep(0.25)
    before = _grab(context) if context is not None else None
    sent = _adb_shell(adb, serial, cmd)
    if context is None:
        return sent
    landed = _stash_drag_visible(context, before, x1, y1, x2, y2) if sent else False
    if landed:
        return True
    if before is None:
        return sent
    if landed is False:
        current = _grab(context)
        if current is not None and not _cell_filled(current, x1, y1):
            return True
    # 第一次没动：补一次长按选中再拖（兼容「长按详情条后拖走」的老手感）
    print(f"[{tag}] 双击后拖动未确认，补长按选中再试 ({x1},{y1})→({x2},{y2})")
    _stash_hold(adb, serial, x1, y1)
    time.sleep(0.15)
    if _adb_shell(adb, serial, cmd) and _stash_drag_visible(context, before, x1, y1, x2, y2):
        print(f"[{tag}] 长按后拖动已确认")
        return True
    # 再不行：换系统原生 draganddrop，重试前重新双击源格
    print(f"[{tag}] 改用原生 draganddrop 重试 ({x1},{y1})→({x2},{y2})")
    _stash_dblclick(adb, serial, x1, y1)
    time.sleep(0.25)
    _adb_shell(adb, serial, f"input draganddrop {sx} {sy} {ex} {ey} 1200")
    landed = _stash_drag_visible(context, before, x1, y1, x2, y2)
    if landed:
        print(f"[{tag}] 原生 draganddrop 拖动已确认")
        return True
    print(f"[{tag}] 拖动发送后源格仍占用，判定本次没挪动 ({x1},{y1})→({x2},{y2})")
    return False


def _grab(context):
    """截一张原始图（numpy），失败返回 None。"""
    try:
        context.tasker.controller.post_screencap().wait()
        return context.tasker.controller.cached_image
    except Exception:
        return None


def _cell_filled(img, x, y, half=24):
    """格子里有没有东西：空格是均匀暗紫底（std≈3、饱和≈33），
    有物品的 std≥18 或饱和≥60。实测 18 格 × 2 列全部核对过。"""
    p = img[max(0, y - half):y + half, max(0, x - half):x + half]
    if p.size == 0:
        return True
    g = cv2.cvtColor(p, cv2.COLOR_BGR2GRAY)
    sat = cv2.cvtColor(p, cv2.COLOR_BGR2HSV)[:, :, 1]
    return float(g.std()) > 20 or float(sat.mean()) > 60


def _in_names(hero, names):
    hero = _norm_hero(hero)
    return bool(hero) and any(
        hero == n or hero in n or n in hero
        for n in (_norm_hero(x) for x in names) if n
    )


def _stash_panel_open(context):
    items = _all_ocr(context, STASH_TITLE_ROI)
    return any("背包" in t for t, _ in items)


def _on_map_page(context):
    """是不是地图页：左下角能看到「背包 N/19」。

    战斗里同一位置是手牌/技能，不会误判。收纳必须只在地图页动手——
    战斗中点 (203,561) 会点到别的东西。
    """
    for t, _b in _all_ocr(context, STASH_MAP_ROI):
        if "背包" in t and "/" in t:
            return True
    return False


def _stash_open(context, tries=3):
    for _ in range(tries):
        if _stash_panel_open(context):
            return True
        context.tasker.controller.post_click(*_jitter_pt(STASH_OPEN_BTN)).wait()
        time.sleep(_jitter(1.5))
    return _stash_panel_open(context)


def _stash_close(context):
    for _ in range(2):
        if not _stash_panel_open(context):
            return True
        context.tasker.controller.post_click(*_jitter_pt(STASH_CLOSE_PT)).wait()
        time.sleep(_jitter(1.1))
    return not _stash_panel_open(context)


def _stash_read_name(context, adb, serial, x, y, tries=2):
    """读格子信物名：先图标模板秒认（不长按），认不出再长按 OCR 并自动补库。

    详情条一定带品质词（传说/史诗/稀有/精良/普通/非凡）。找到品质词后，
    取「和它同一行、位于它左边、最靠近它」的短中文串当名字。
    之所以不能框死一个 ROI：详情条会跟着选中行走——选左边那列弹在右侧
    （名字 x≈870），选右边那列弹在左侧（名字 x≈460）。

    2026-10-31 实机踩坑：原来用整屏 `_all_ocr` 直接认，12 个格子一个名字都认不出来
    —— 详情条是 11px 小字，Maa 的 OCR 在 1280x720 原图上读不动（离线用放大脚本
    跑同一张图 8/8 全对，所以不是坐标错、也不是长按没生效）。改成像别处一样
    裁剪 + 放大 2 倍再识别，实测「鸠杯/谶文/调兵符」都能读出来。
    """
    img0 = _grab(context)
    tname, _tscore = _xinwu_match_slot(img0, x, y)
    if tname:
        _xinwu_maybe_record_off_table(tname, source="模板命中", context=context, img=img0)
        return tname
    for _ in range(tries):
        if not _stash_hold(adb, serial, x, y):
            continue
        time.sleep(1.1)
        items = _ocr_up(context, STASH_DETAIL_SCAN, zoom_h=1200)
        q = next((b for t, b in items if t in STASH_RARITY), None)
        if not q:
            # OCR 偶尔把品质词和相邻字连成一串（"传说·"），退一步用包含判断
            q = next((b for t, b in items
                      if len(t) <= 6 and any(w in t for w in STASH_RARITY)), None)
        if not q:
            if _stash_debug_cnt[0] < 3:
                _stash_debug_cnt[0] += 1
                print(f"[Stash] 长按({x},{y}) 后 OCR 到 {len(items)} 条: "
                      + " | ".join(t for t, _ in items)[:240])
            continue                       # 没弹详情，再长按一次
        qx, qy = q[0], q[1]
        cand = []
        for t, b in items:
            bx, by = b[0], b[1]
            if bx <= 350 or bx >= qx or abs(by - qy) > 25:
                continue                   # 左边 350 以內是左侧武将卡
            if not (2 <= len(t) <= 8):
                continue
            if not re.fullmatch(r"[\u4e00-\u9fa5《》]+", t):
                continue
            cand.append((bx, t))
        if cand:
            cand.sort()
            nm = cand[-1][1]
            _xinwu_save_template(img0, x, y, nm, context=context)
            r_txt = next((t for t, b in items if b == q), "")
            # 传 context 现场抓帧：长按详情条（名字+品质）此时还挂在屏幕上，截到的正是读出名字的当时画面
            _xinwu_maybe_record_off_table(nm, rarity=r_txt, source=f"格子({x},{y})", context=context)
            return nm
    return ""


def _stash_scroll_box(adb, serial, to_top=False):
    """把仓库列表往下翻一页（to_top=True 则滚回顶部）。

    没选中格子时这一步就是纯滚动；仓库一页只有 18 格，容量 99，
    看到「整页满」必须往下翻，不能当成仓库满了。
    """
    w, h = _adb_dev_size(adb, serial)
    x1, y1 = STASH_BOX_SCROLL_FROM
    x2, y2 = STASH_BOX_SCROLL_TO
    if to_top:
        x1, y1, x2, y2 = x2, y2, x1, y1
    sx, sy = int(x1 * w / 1280), int(y1 * h / 720)
    ex, ey = int(x2 * w / 1280), int(y2 * h / 720)
    ok = _adb_shell(adb, serial,
                    f"input swipe {sx} {sy} {ex} {ey} {STASH_SCROLL_MS}")
    # 一滚动，同一组 (x,y) 上就是别的物品了——名字缓存必须作废，
    # 否则会把「上一页那个信物」的名字套到这一页的格子上，甚至拖错东西。
    _stash_box_cache.clear()
    for _k in [k for k in _stash_miss if k[0] >= STASH_BOX_COLS[0]]:
        _stash_miss.pop(_k, None)
    return ok


def _stash_cancel_select(context):
    """清掉格子的金色选中框。

    **返回键不会只清选中，它会把整个面板关掉**（2026-11-01 16:46 实测：按完之后
    下一帧就抓到「仓库这一页是空的」，整轮取回白跑）。所以这里只能关掉面板重开——
    这是唯一可靠的无选中态手段，代价是列表回到顶部。
    """
    _stash_close(context)
    _stash_open(context)


def _stash_img_moved(a, b):
    """两次截图里「仓库网格」这块区域有没有变（判断滑动到底滚没滚）。"""
    try:
        x1, x2 = int(STASH_BOX_COLS[0]) - 26, int(STASH_BOX_COLS[-1]) + 26
        y1, y2 = int(STASH_BOX_ROWS[0]) - 24, int(STASH_BOX_ROWS[-1]) + 24
        d = np.abs(a[y1:y2, x1:x2].astype("int16") - b[y1:y2, x1:x2].astype("int16"))
        return float(d.mean()) > 2.0
    except Exception:
        return True


def _stash_roll_to_end(context, adb, serial, tag="信物收纳"):
    """把仓库列表滚到末尾，并**确认真的滚了**。

    2026-11-01 15:30 龙且的「将印」没被取回：sweep 阶段刚长按过格子，格子带着金色
    选中框，此时 swipe 被游戏当成「拖动物品」，列表一格都没往下走，"滚到末尾"实际上
    还停在第一页 —— 读的全是旧信物，当然找不到新掉落的将印。
    第一次滚动一定会动（面板刚打开时列表在顶部），所以只对第一次做校验：
    滚不动 = 有选中框，先取消再滑；还不行就关掉面板重开（干净状态）。
    """
    before = _grab(context)
    _stash_scroll_box(adb, serial)
    time.sleep(0.8)
    after = _grab(context)
    if before is not None and after is not None and not _stash_img_moved(before, after):
        print(f"[{tag}] 仓库列表没滚动（格子还带着选中框，滑动被当成拖动物品）→ 取消选中")
        _stash_cancel_select(context)
        _stash_scroll_box(adb, serial)
        time.sleep(0.8)
        after = _grab(context)
        if after is not None and before is not None and not _stash_img_moved(before, after):
            print(f"[{tag}] 还是滚不动 → 关面板重开，用干净状态再滑")
            _stash_close(context)
            _stash_open(context)
    for _ in range(STASH_BOX_PAGES - 1):
        _stash_scroll_box(adb, serial)
        time.sleep(0.8)


def _stash_page_empties(context, used=()):
    """当前这一页仓库的空格 [(x, y)]。"""
    img = _grab(context)
    if img is None:
        return []
    return [(x, y) for y in STASH_BOX_ROWS for x in STASH_BOX_COLS
            if (x, y) not in used and not _cell_filled(img, x, y)]


def _stash_free_slot(context, used=(), adb=None, serial=None):
    """仓库里第一个空格，返回 (x, y) 或 None。

    传了 adb 才会往下滑找（最多 STASH_BOX_PAGES 页）。**注意**：一旦有格子被
    长按选中，滑动会被游戏当成「拖动物品」，所以翻页只能在还没选中任何格子时做，
    真正挪东西的阶段一律不传 adb（只看当前页）。
    """
    pages = STASH_BOX_PAGES if (adb and serial) else 1
    for page in range(pages):
        empties = _stash_page_empties(context, used)
        if empties:
            return empties[0]
        if page + 1 >= pages:
            break
        print(f"[Stash] 仓库这一页没有空位 → 往下滑（第 {page + 1} 次）")
        _stash_scroll_box(adb, serial)
        time.sleep(1.0)
    return None


def _stash_ensure_empty_page(context, adb, serial, want):
    """挪东西之前，先把仓库翻到「至少有 want 个空格」的那一页。

    必须在长按选中任何格子之前调用：选中状态下滑动=拖动物品。
    """
    if want <= 0:
        return 0
    for page in range(STASH_BOX_PAGES):
        empties = _stash_page_empties(context)
        if len(empties) >= want:
            if page:
                print(f"[Stash] 仓库翻到第 {page + 1} 页，这一页有 {len(empties)} 个空位")
            return len(empties)
        if page + 1 >= STASH_BOX_PAGES:
            print(f"[Stash] 仓库翻到最后一页也只有 {len(empties)} 个空位（要 {want} 个）")
            return len(empties)
        print(f"[Stash] 这一页只有 {len(empties)} 个空位（要 {want} 个）→ 往下翻")
        _stash_scroll_box(adb, serial)
        time.sleep(1.0)
    return 0


def _stash_pending():
    with _xinwu_stash_lock:
        return list(_xinwu_stash)
