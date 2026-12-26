"""
赠礼选择 Agent — 状态管理
=======================
全局变量：
  _claimed_cat1: set[str]   — 已拿到信物并排除的武将名
  _claimed_cat2: set[str]   — 已拿到"驰援"并排除的武将名
"""

from datetime import datetime
import base64
import difflib
import glob
import hashlib
import json
import math
import os
import random
import re
import subprocess
import sys
import threading
import time

import numpy as np

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.context import Context
from maa.pipeline import JRecognitionType, JOCR
import cv2

from maa.tasker import Tasker

# 2026-12-26：事件选项评分权重改由 studio/weights.json 提供，
# load_weights() 按文件修改时间自动重载，用户在二级页面改完立即生效（无需重启/停任务）。
_STUDIO_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "studio"))
if _STUDIO_DIR not in sys.path:
    sys.path.insert(0, _STUDIO_DIR)
from weights import load_weights as _load_weights  # noqa: E402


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
def _click_until_gone(context, roi, expected, click_delay=0.5, max_tries=15):
    """按 expected 的先后顺序点奖励，点完继续确认界面是否已经离开。

    Maa 的 order_by="Expected" 实测不生效（武将栏上已经踩过一次：配置写着
    「信物 > 驰援」，界面两项都在却先点了驰援）。所以这里自己 OCR 全栏、
    按 expected 的下标排序再点，保证「先拿信物」这种规则真的生效。
    """
    wanted = [w for w in (expected or []) if w]
    if not wanted:
        return None
    first_text = None
    found_once = False
    for _attempt in range(max_tries):
        items = _all_ocr(context, roi)
        hit = None
        for text, box in items:
            for idx, word in enumerate(wanted):
                if word in text:
                    if hit is None or idx < hit[0]:
                        hit = (idx, text, box)
                    break
        # 首次点击前：最优先词还没 OCR 到、只认到次优先词时，先给右栏约 1 秒加载时间（最多前 4 轮），
        # 防「顺序是驰援>资助，但驰援字样晚半拍出现，结果先点走了资助」（2026-12-24 萧何实例）。
        if hit is not None and not found_once and hit[0] > 0 and _attempt < 4:
            time.sleep(_jitter(0.25))
            continue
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
STASH_BOX_SCROLL_FROM = (1090, 592)     # 仓库列偏下
STASH_BOX_SCROLL_TO = (1090, 178)       # 往上滑 = 看更后面的格子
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


def _adb_target():
    """返回 (adb 路径, 设备序列号)，找不到就 (None, None)。"""
    profile = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "studio", "profile.json")
    try:
        with open(profile, encoding="utf-8-sig") as f:
            device = json.load(f).get("device") or {}
        configured = str(device.get("adb_path") or "").strip()
        serial = str(device.get("serial") or "").strip()
    except (OSError, ValueError, AttributeError):
        configured = serial = ""
    adb = next((p for p in (configured, *_ADB_CANDIDATES) if os.path.isfile(p)), None)
    if not adb:
        # 本线 v3.1.3 的候选链还会查 PATH 里的 adb；合并取对方版时漏了，补回
        import shutil
        adb = shutil.which("adb")
    if not adb:
        return None, None
    # 2026-12-26 04:45：adb server 偶尔抽风，单次 `adb devices` 失败就整轮跳过，
    # 反复打日志又被值守判成「重复刷屏」整机重启。这里重试一次，降低误跳概率。
    # 2026-12-26 07:56：adb server 重启后 MuMu 的 127.0.0.1:16384 会从 devices 列表
    # 掉线，只查不连会导致整局「找不到 adb」（PickHero 只认第1页、Xinwu 跳过信物）。
    # 配置 serial 不在线时主动 adb connect 重连，连上再复查一次。
    def _adb_online():
        try:
            out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=15).stdout
        except Exception as e:
            print(f"[Stash] 调 adb 失败: {e}")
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
                    r = subprocess.run([adb, "connect", serial], capture_output=True, text=True, timeout=10)
                    if "connected" in (r.stdout or "").lower():
                        now = time.time()
                        if now - _ADB_RECONNECT_LOG[0] >= 60:
                            _ADB_RECONNECT_LOG[0] = now
                            print(f"[Stash] adb 设备 {serial} 掉线，已自动重连")
                except Exception:
                    pass
                time.sleep(0.8)
            else:
                time.sleep(1.0)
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
        out = subprocess.run([adb, "-s", serial, "shell", "wm", "size"],
                             capture_output=True, text=True, timeout=15).stdout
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
        done = subprocess.run([adb, "-s", serial, "shell", cmd],
                              capture_output=True, text=True, timeout=45)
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


@AgentServer.custom_recognition("probe_hand_change")
class ProbeHandChange(CustomRecognition):
    """换手牌弹窗：「是否需要更换初始手牌？」（2026-11-01 14:09 实测坐标）。

    为什么不用 pipeline 原生 OCR：标题只有 20px、金色描边压在花纹底上，
    原尺寸经常一个字都读不出来。一读不出来就轮到「打开作战面板」——
    那个节点是 DirectHit 恒真，直接把面板点开、弹窗永远挂着不取消。
    这里裁小图放大 4 倍再认，稳得多。
    """

    # 实测：标题 (536,336,209,20)，两个按钮 y≈402~426（更换在 544,414 / 取消在 735,414）
    ROI = (450, 300, 390, 100)

    def analyze(self, context, argv):
        for t, _box in _ocr_up(context, self.ROI, zoom_h=400):
            s = (t or "").replace(" ", "")
            if "初始手牌" in s or "更换初始" in s or ("更换" in s and "手牌" in s):
                print(f"[Battle] 认到换手牌弹窗（{s}）→ 点取消")
                return [1, 1, 1, 1]
        return None


def _cancel_hand_change_after_ten(context, tag="TenReward"):
    """十常侍战斗触发后若弹出「是否需要更换初始手牌？」→ 点「取消」。

    2026-12-24 修正：旧版「未认到也盲点一次 (736,413)」在选完蛊惑直接回地图时会误点地图，
    现在必须先 OCR 认到换手牌弹窗（标题或「取消」按钮）才点，没弹窗只打日志不动屏幕。
    """
    time.sleep(_jitter(0.5))
    clicked = False
    for _ in range(3):
        pt = _ten_hand_change_cancel_pt(context)
        if pt is None:
            if clicked:
                print(f"[{tag}] 换手牌弹窗已关闭 ✓")
            else:
                print(f"[{tag}] 未看到换手牌弹窗，不盲点取消")
            return
        cx, cy, seen = pt
        print(f"[{tag}] 认到换手牌弹窗（{seen[:20]}）→ 点取消 @({cx},{cy})")
        context.tasker.controller.post_click(*_jitter_pt((cx, cy), 5)).wait()
        clicked = True
        time.sleep(_jitter(0.7))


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

    @classmethod
    def active_on(cls, context, image):
        if image is None:
            return False
        if _battle_menu_state(context, image) == "active":
            return True
        # 便宜的原尺寸 OCR（宽 ROI 已覆盖整条提示），认不出再放大兜底，全程复用同一帧
        for t, _ in _ocr_on(context, image, cls.ROI):
            if "离开中" in t or "取消离开" in t:
                return True
        for t, _ in _ocr_on(context, image, (1180, 145, 100, 68)):
            if "取消托管" in t:
                return True
        for t, _ in _ocr_up_on(context, image, cls.ROI, zoom_h=400):
            s = (t or "").replace(" ", "")
            if "离开中" in s or "取消离开" in s:
                return True
        return False

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        frame = _grab(context)
        if _dismiss_not_in_room(context, frame):
            frame = _grab(context)
        if self.active_on(context, frame):
            print("[Battle] 已在托管中，不重复点击")
            return True
        over = _battle_over_hint(context, frame)
        if over:
            print(f"[Battle] 底部出现「{over}」→ 战斗已结束，不再找托管")
            _click_battle_over_prompt(context, frame, over)
            _dismiss_not_in_room(context)
            return False   # 直接交回 pipeline on_error 结算链，不再继续走「托管」
        if _stopping() or _battle_menu_state(context, frame) != "ready":
            return False
        total = len(self.BTN_CANDIDATES)
        for idx, pt in enumerate(self.BTN_CANDIDATES, 1):
            if _stopping():
                return False
            context.tasker.controller.post_click(*pt).wait()
            # 模拟器慢帧时托管提示条可能 3~4s 后才出来，旧窗口 2.5s 太短会误判失败
            for delay in (0.6, 0.9, 1.3, 1.8):
                time.sleep(delay)
                frame = _grab(context)
                if _dismiss_not_in_room(context, frame):
                    frame = _grab(context)
                if self.active_on(context, frame):
                    print(f"[Battle] 托管上沿点击成功（落点 {idx}/{total} {pt}），已确认托管状态")
                    return True
                over = _battle_over_hint(context, frame)
                if over:
                    # 这一场在点托管期间已经打完：别再换落点乱点，直接让结算流程接手
                    print(f"[Battle] 底部出现「{over}」→ 本场已结束，放弃继续找托管")
                    _click_battle_over_prompt(context, frame, over)
                    _dismiss_not_in_room(context)
                    return False   # 交回 pipeline on_error 结算链，跳过后续托管落点
            # frame 是上面刚抓到的同一帧：直接复用，避免为了判断武将详情
            # 再额外截一次屏。像素相同，OCR 结果与重新抓屏时一致。
            items = _ocr_on(context, frame) or []
            if _hero_detail_open(items):
                print(f"[Battle] 托管落点 {idx}/{total} {pt} 点开武将详情 → 关闭并换位置")
                _close_hero_detail(context, items)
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
    return _click_until_gone(context, GIFT_REWARD_ROI, allowed, 0.5, tries) or ""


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
        time.sleep(_jitter(1.8))
        rest = _all_ocr(context)
        close = next(((t, b) for t, b in rest if "点击空白" in t or "恭喜获得" in t), None)
        if close:
            _click_box(context, close[1])
            time.sleep(_jitter(0.9))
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
                got = _click_until_gone(context, GIFT_REWARD_ROI, rewards, 0.5, 12)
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
            got = _click_until_gone(context, GIFT_REWARD_ROI, rewards, 0.5, 8)
            if not got and _click_until_gone(context, [531, 504, 220, 51], ["赠礼"], 0.5, 6):
                print(f"[{current_time}] [GiftAgent] fallback 选中赠礼")
                got = _click_until_gone(context, GIFT_REWARD_ROI, rewards, 0.5, 10)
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


# ---------------------------------------------------------------- 偶遇朏朏：按实际描述选效果
# 2026-12-25 13:31 实机确认：**选项名每次随机，不能按名字判断效果**。
# 同一张未点击截图里三个描述与当时选项名的对应是：
#   商店道具价格降低10%（效果唯一） / 你的伙伴技能触发概率+8% / 需要战斗的概率降低（效果唯一）
# 用户口径：根据实际描述选择。朏朏事件自身三项优先级：
#   伙伴技能触发概率+8% > 需要战斗的概率降低 > 商店道具价格降低10%；
# 选项名只用于定位点击坐标，不再参与排序。
# 地图节点层纳入权重面板「特殊地点池」统一选点：
#   仅用内存布尔标记 _feifei_picked_once 区分本局「初次/之后」（开新局清零，不落盘、不累计效果列表）：
#   初次 -> node_feifei_first「朏朏（初次）」；之后 -> node_feifei「朏朏」。
#   面板内只保留固定效果优先级：伙伴技能触发概率+8% > 需要战斗的概率降低 > 商店价格降低10%（9折）。
_feifei_picked_once = [False]      # 本局是否已完成过第 1 次朏朏面板选择（仅用于初次/之后权重切换）
_feifei_chosen = [""]              # 本次面板点中的选项名（仅日志展示）
_feifei_log_at = [0.0, ""]
_feifei_priority_log_at = [0.0, ""]

_FEIFEI_ROI = (0, 60, 1280, 660)        # 找三个选项名和各自下方描述文字
_FEIFEI_OPTIONS = ("我来帮你", "讨价还价", "快睡午觉")
_FEIFEI_EFFECT_PRIORITY = ("partner_skill", "encounter_down", "shop_discount")
_FEIFEI_EFFECT_NAMES = {
    "partner_skill": "伙伴技能触发概率+8%",
    "shop_discount": "商店道具价格降低10%",
    "encounter_down": "需要战斗的概率降低",
}


# ---------------------------------------------------------------- OCR 纯函数结果缓存
# OCR 的结果只取决于输入像素、ROI 和缩放参数。同一帧常被多个识别器/同一动作的
# 多次判断反复 OCR（尤其是静态地图、等待托管、战斗结算过渡）。缓存以像素摘要为
# 键而不是以对象 id 为键：Maa 每次回调可能给出新的 numpy 对象，但同一画面仍可命中。
# 只在结果正常返回时写入；异常、点击后的新画面都会走正常路径，不拿旧结果替代。
# 上限 384 条，超出按最久未使用淘汰，不持有任何历史截图。
_OCR_CACHE_MAX = 384
_OCR_CACHE = {}
_OCR_CACHE_LOCK = threading.Lock()


def _ocr_digest(image):
    """返回图像像素的 128-bit 摘要；无法哈希时返回 None（调用方直接走原逻辑）。"""
    try:
        arr = np.ascontiguousarray(image)
        return hashlib.blake2b(memoryview(arr).cast("B"), digest_size=16).digest()
    except Exception:  # noqa: BLE001
        return None


def _ocr_cache_get(image, tag, parts):
    digest = _ocr_digest(image)
    if digest is None:
        return None
    key = (digest, tag, parts)
    with _OCR_CACHE_LOCK:
        value = _OCR_CACHE.pop(key, None)
        if value is not None:
            _OCR_CACHE[key] = value       # LRU：命中后移到末尾
        return value


def _ocr_cache_put(image, tag, parts, value):
    digest = _ocr_digest(image)
    if digest is None:
        return
    key = (digest, tag, parts)
    with _OCR_CACHE_LOCK:
        _OCR_CACHE.pop(key, None)
        _OCR_CACHE[key] = tuple(value)
        while len(_OCR_CACHE) > _OCR_CACHE_MAX:
            _OCR_CACHE.pop(next(iter(_OCR_CACHE)), None)


def _ocr_image(context, image, roi, expected=None):
    """对给定帧做区域 OCR，返回 [(文本, box), ...]，不额外截屏。"""
    parts = (tuple(roi), tuple(expected or ()))
    cached = _ocr_cache_get(image, "ocr_image", parts)
    if cached is not None:
        return list(cached)
    try:
        detail = context.run_recognition_direct(
            JRecognitionType.OCR, JOCR(roi=list(roi), expected=list(expected or [])), image
        )
    except Exception as e:
        print(f"[OCR] 识别异常: {e}")
        return []
    out = []
    if detail and detail.hit:
        for r in detail.all_results or []:
            text = (getattr(r, "text", "") or "").strip()
            if text:
                out.append((text.replace(" ", ""), tuple(r.box)))
    _ocr_cache_put(image, "ocr_image", parts, out)
    return out


def _feifei_option_name(text):
    """OCR 文本是选项名时返回规范名（兼容「午觉」截断），否则空串。"""
    s = (text or "").replace(" ", "")
    for key in _FEIFEI_OPTIONS:
        if key in s:
            return key
    if "午觉" in s:
        return "快睡午觉"
    return ""


def _feifei_effect_from_desc(text):
    """仅按画面上的效果描述分类；不参考选项名。返回稳定英文键或空串。"""
    t = re.sub(r"[\s:：,，。．.·（）()【】\[\]]+", "", str(text or ""))
    if not t:
        return ""
    # 伙伴技能概率 +8%（允许 OCR 掉加号/百分号，只要有「伙伴/技能触发概率」核心词）
    if (("伙伴" in t and ("技能" in t or "触发" in t))
            or "技能触发概率" in t or "技能触发" in t and "8" in t):
        return "partner_skill"
    # 商店道具价格降低10%
    if any(k in t for k in ("商店", "道具", "商品", "价格", "物价")) \
            and any(k in t for k in ("降低", "减少", "下降", "折扣", "10%", "10％", "便宜")):
        return "shop_discount"
    # 需要战斗/遭遇的概率降低
    if any(k in t for k in ("战斗", "遇敌", "遭遇")) \
            and any(k in t for k in ("概率", "需要")) \
            and any(k in t for k in ("降低", "减少", "下降")):
        return "encounter_down"
    return ""


def _scan_feifei_layout(context, img):
    """一次 OCR 同时得到 {选项名: 名字框} 和每个名字下方实际描述的解析结果。

    实机布局（1280×720）：每个选项名字在上、描述紧贴其下，三条竖排；
    选项名仅在每次遭遇中随机分配，所以只按「名字框下方、同一左边界区域」
    绑定描述，再按描述效果排序。返回 (found, rows)。
    """
    items = _ocr_image(context, img, _FEIFEI_ROI, None)
    found = {}
    for text, box in items:
        key = _feifei_option_name(text)
        if key and key not in found:
            found[key] = tuple(box)
    labels = sorted(((name, box) for name, box in found.items()), key=lambda r: r[1][1])
    rows = []
    for pos, (name, box) in enumerate(labels):
        bottom = box[1] + box[3]
        # 描述在名字正下方；到下一个选项名之前都属于这一项的说明区域
        limit = labels[pos + 1][1][1] - 5 if pos + 1 < len(labels) else bottom + 105
        parts = []
        for text, ibox in items:
            if _feifei_option_name(text):
                continue
            if not (bottom - 3 <= ibox[1] < limit):
                continue
            if abs(ibox[0] - box[0]) > 110:     # 左边是朏朏立绘/背包图标，不是说明文字
                continue
            s = (text or "").replace(" ", "")
            if len(s) >= 2:
                parts.append((ibox[1], ibox[0], s))
        parts.sort()
        desc = "".join(s for _, _, s in parts)
        rows.append({
            "name": name,
            "box": box,
            "description": desc,
            "effect": _feifei_effect_from_desc(desc),
        })
    return found, rows


def _is_feifei_panel(context, img, text=""):
    """真正的「偶遇朏朏」三选一面板：选项名 + 效果描述双重校验。

    2026-12-26 实机：陈平「重金买计」事件的【讨价还价】与朏朏选项重名，
    仅凭「讨价还价 / 快睡午觉」字样会把陈平事件劫持进朏朏逻辑反复刷屏。
    真朏朏面板三条描述必属 _FEIFEI_EFFECT_PRIORITY（伙伴+8%/减遇敌/商店9折），
    这里要求至少 2 个选项名命中且至少 2 条不同的朏朏效果描述。
    """
    if img is None:
        return False
    if text and not any(k in text for k in _FEIFEI_OPTIONS):
        return False
    try:
        found, rows = _scan_feifei_layout(context, img)
        if len(found) < 2:
            return False
        effects = {r["effect"] for r in rows if r["effect"] in _FEIFEI_EFFECT_PRIORITY}
        return len(effects) >= 2
    except Exception as e:
        print(f"[Feifei] 面板校验异常：{e}")
        return False


def _scan_feifei(context, img):
    """兼容旧调用：只返回 {规范名: box}。"""
    return _scan_feifei_layout(context, img)[0]


def _feifei_pick_choice(found, rows):
    """只按实际描述固定优先级选：伙伴+8% > 战斗概率降低 > 商店降价10%，不看随机选项名。"""
    candidates = [r for r in (rows or [])
                  if r.get("name") in found and r.get("effect") in _FEIFEI_EFFECT_PRIORITY]
    if not candidates:
        return None, None, "未识别到任何效果描述，本帧不猜"
    candidates.sort(key=lambda r: (_FEIFEI_EFFECT_PRIORITY.index(r["effect"]), r["box"][1]))
    best = candidates[0]
    effect = _FEIFEI_EFFECT_NAMES[best["effect"]]
    chosen = best["name"]
    return chosen, found[chosen], f"按固定优先级选「{effect}」｜描述：{best['description']}"


def _feifei_current_weight(w=None):
    """返回 (is_first, weight_score)：本局首次完成朏朏选择前用 node_feifei_first，之后用 node_feifei。"""
    if w is None:
        w = _load_weights()
    is_first = not _feifei_picked_once[0]
    sc = int(w.get("node_feifei_first" if is_first else "node_feifei", 0))
    return is_first, sc


_FEIFEI_NODE_ROI = (150, 100, 1050, 520)
_FEIFEI_NODE_THRESHOLD = 0.75
_TEN_NODE_ROI = (407, 209, 374, 336)      # 与 pipeline「十常侍」map_node_guard 保持一致
_TEN_NODE_THRESHOLD = 0.8


def _feifei_yield_log(message):
    """让位提示只在内容变化或超过20秒时打一次，避免地图轮询刷屏。"""
    now = time.time()
    if message == _feifei_priority_log_at[1] and now - _feifei_priority_log_at[0] < 20:
        return
    _feifei_priority_log_at[:] = [now, message]
    print(message)


@AgentServer.custom_recognition("feifei_node")
class FeifeiNode(CustomRecognition):
    """地图上的朏朏节点：按 node_feifei_first / node_feifei 权重参与特殊地点统一池竞争。"""

    def analyze(self, context, argv):
        img = _canvas(getattr(argv, "image", None))
        if img is None:
            return None
        text = " ".join(t for t, _ in _ocr_image(context, img, (0, 0, 1280, 720), None))
        if any(w in text for w in ("展开手牌", "结束回合", "出牌阶段")):
            return None
        # 弹窗标题「偶遇朏朏」与地图节点标签「朏朏」都含「朏」且落在标签 ROI 内，
        # 弹窗已开着时不能把标题当标签去点上方图标（会乱点弹窗并循环）
        if any(k in text for k in ("偶遇朏朏", "再想一想", "选择事件", "选择武将")):
            return None
        box = None
        source = ""
        # 1) 地图节点文字标签「朏朏」（排除弹窗标题「偶遇朏朏」）
        for t, b in _ocr_image(context, img, (150, 120, 1020, 500), None):
            if "朏" in t and len(t) <= 4 and "偶遇" not in t:
                cx = b[0] + b[2] // 2
                # 文字一般在图标正下方，点它上方约 38px 的图标中心
                ty = max(110, b[1] - 38)
                box = (cx - 30, ty - 20, 60, 40)
                source = f"[Feifei] 地图 OCR 认到「{t}」标签 @{b}，点上方图标 ({cx},{ty})"
                break
        if box is None:
            # 2) 模板兜底（放宽到整个地图区域）
            hit = _match(img, "朏朏.png", _FEIFEI_NODE_ROI, _FEIFEI_NODE_THRESHOLD)
            if hit:
                raw_box, score = hit
                box = tuple(raw_box)
                source = f"[Feifei] 地图模板认到朏朏图标 得分{score:.3f} @{raw_box}"
        if box is None:
            return None

        is_first, fei_sc = _feifei_current_weight()
        dec = _pick_special_location(context, img, _load_weights())
        if dec and dec.get("kind") == "feifei":
            _feifei_yield_log(
                f"{source} → 特殊地点池选中朏朏（{'初次' if is_first else '之后'}，权重 {dec['score']} 分）")
            return box
        _feifei_yield_log(
            f"[Feifei] 朏朏（{'初次' if is_first else '之后'}）权重 {fei_sc} "
            f"本轮未进特殊地点池首选（让位 {dec.get('label') if dec else '无'}）")
        return None


@AgentServer.custom_recognition("feifei_choice")
class FeifeiChoice(CustomRecognition):
    """偶遇朏朏三选一：按每行实际描述选效果，选项名随机不参与排序。"""

    def analyze(self, context, argv):
        img = _canvas(getattr(argv, "image", None))
        if img is None:
            return None
        found, rows = _scan_feifei_layout(context, img)
        # 至少认出 2 个选项 + 2 条朏朏效果描述才算面板，防「讨价还价」等重名选项误判
        if len(found) < 2 or len({r["effect"] for r in rows
                                 if r["effect"] in _FEIFEI_EFFECT_PRIORITY}) < 2:
            return None
        chosen, box, tag = _feifei_pick_choice(found, rows)
        if chosen is None:
            print(f"[Feifei] {tag}；本帧不点击，等待更清晰的一帧")
            return None
        _feifei_chosen[0] = chosen
        sig = f"{tag}:{chosen}:{box}"
        now = time.time()
        if sig != _feifei_log_at[1] or now - _feifei_log_at[0] > 4:
            _feifei_log_at[0], _feifei_log_at[1] = now, sig
            layout = "；".join(f"{r['name']}={_FEIFEI_EFFECT_NAMES.get(r['effect'], r['effect'] or '未识别')}"
                               for r in rows)
            print(f"[Feifei] {tag} → 选「{chosen}」@{box}（{layout}）")
        return list(box)


@AgentServer.custom_action("feifei_pick")
class FeifeiPick(CustomAction):
    """点击选中的选项；确认面板关闭后才记「本轮已选」。动作内最多重试 3 次防点击被动画吞掉。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        for attempt in range(1, 4):
            if _stopping():
                return True
            img = _me_snap(context)
            found, rows = _scan_feifei_layout(context, img) if img is not None else ({}, [])
            is_panel = (len(found) >= 2 and len({r["effect"] for r in rows
                                                if r["effect"] in _FEIFEI_EFFECT_PRIORITY}) >= 2)
            if not is_panel:
                # 面板已关闭：若本轮点中过选项，标记本局「初次」已用完，之后改用 node_feifei 权重
                last = _feifei_chosen[0]
                _feifei_chosen[0] = ""
                if last:
                    if not _feifei_picked_once[0]:
                        _feifei_picked_once[0] = True
                        print(f"[Feifei] 面板已关闭（本次选「{last}」），后续地图朏朏改用「朏朏」权重")
                    else:
                        print(f"[Feifei] 面板已关闭（本次选「{last}」）")
                return True
            chosen, box, tag = _feifei_pick_choice(found, rows)
            if chosen is None:
                print(f"[Feifei] 第 {attempt}/3 次暂不点击：{tag}")
                continue
            cx, cy = int(box[0] + box[2] // 2), int(box[1] + box[3] // 2)
            _feifei_chosen[0] = chosen
            print(f"[Feifei] 第 {attempt}/3 次点「{chosen}」({cx},{cy})（{tag}）")
            # _me_click 已含约 1.0~2.0 秒的拟人等待；返回后立即进入下一轮
            # 实际抓帧判断面板是否关闭，关闭就结束，不再额外固定睡 0.8 秒。
            _me_click(context, cx, cy)
        # 3 次后仍开着则不记「已选」，交给 pipeline 继续重试，避免漏掉正确选项
        print("[Feifei] 连点 3 次面板仍未关，未记已选，交回重试")
        return True


# 重置赠礼标记
def _reset_gift_state(reason=""):
    """清掉「本局」的所有内存态。选将面板一打开就调一次（= 新一局开始了）。

    2026-11-01 排查发现：`reset_gift_state` 这个 custom_action **在 pipeline 里
    从来没有任何节点引用它**（全项目只有定义）。后果是两个跨局残留：
      · `_gift_taken` 不清 → 上一局拿齐四类的武将，下一局一开局就被当成「已齐」跳过；
      · `_claimed_cat1/_claimed_cat2` 不清 → 上一局领过的人本局不再点，赠礼越拿越少。
    所以除了保留 action 入口，还直接在 `PickHero.analyze` 的「面板由关→开」时调这里。
    """
    global _battle_count
    with _claimed_cat1_lock:
        _claimed_cat1.clear()
    with _claimed_cat2_lock:
        _claimed_cat2.clear()
    with _chiyuan_seq_lock:
        _chiyuan_seq.clear()
    with _gift_taken_lock:
        _gift_taken.clear()          # 新一局：四类奖励的领取记录重新统计
    _GIFT_HERO_SHOT_TS.clear()
    with _xinwu_stash_lock:
        _xinwu_stash.clear()
        _xinwu_obtained.clear()
        _stash_lvbu_in_bag[0] = False
        _stash_xiaohe_in_bag[0] = False
    _stash_lvbu_due_flag[0] = False
    _stash_lvbu_topup_floor[0] = None
    _stash_lvbu_at_first[0] = False
    _xiaohe_resample.update({"pending": False, "tries": 0, "last_try": 0.0, "reason": "", "old_speed": None})
    _stash_map_free_cache.update({"ts": 0.0, "free": None})
    with _battle_count_lock:
        _battle_count = 0
    # 2026-12-24 用户口径：战斗计数归零后，主动开武将信息面板 → 点左侧武将名字 → 读全8项 → 关面板回地图。
    # 注意这里常在「开始选将」时触发，绝不能当场点屏幕；只挂起标记，等地图主循环回到地图页再执行。
    _attr_resample_after_reset.update({"pending": True, "tries": 0, "last_try": 0.0})
    _hero_attr_state["floor1_done"] = False
    # 对方 v3.2.3 新增的每局状态：朏朏初次权重、地图事件尝试/跳过、战斗黑名单
    _feifei_picked_once[0] = False
    _feifei_chosen[0] = ""
    with _map_event_lock:
        _map_event_tries.clear()
        _map_event_seen.clear()
        _battle_block_seen.clear()
    _battle_block_force[0], _battle_block_force[1] = False, ""
    _battle_block_last[0], _battle_block_last[1] = 0, 0
    _map_event_fallback_used[0] = False
    _map_event_fb_ts[0] = 0.0
    _caocao_banned_points.clear()
    _recent_battle_point_picks.clear()
    # 开局不再扫仓库（2026-11-01 用户要求），但新一局的格子内容全变了，
    # 名字缓存必须清掉，否则会拿上一局的格名去判断、挪错东西。
    _stash_name_cache.clear()
    _stash_box_cache.clear()
    _stash_miss.clear()
    print(f"[Reset] 重置赠礼状态{('（' + reason + '）') if reason else ''}："
          f"清空已领取武将、四类记账、本局驰援次序；战斗计数归零（已挂起回地图主动重记武将属性）；"
          f"朏朏初次权重/地图事件尝试/战斗黑名单复位")


@AgentServer.custom_action("reset_gift_state")
class ResetGiftState(CustomAction):
    """
    重置赠礼状态 — 每次千里开局选将后执行一次。
    pipeline 中配 DirectHit + Custom，不依赖任何前序识别结果。
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        _reset_gift_state("pipeline 触发")
        return True


# ==================== v1.0.8：战斗内做日常 / 十常侍领奖 / 商店买行囊 ====================

_battle_count = 0
_battle_count_lock = threading.Lock()


def _all_ocr(context, roi=(0, 0, 1280, 720), image=None):
    """整屏（或指定区域）OCR，返回 [(文本, box), ...]，box=(x,y,w,h)。

    image 可选：调用方已有同一帧（如自定义识别的 argv.image）时直接复用，
    不再重复 post_screencap。不传时行为与旧版完全一致。
    """
    if image is None:
        try:
            context.tasker.controller.post_screencap().wait()
            image = context.tasker.controller.cached_image
        except RuntimeError:
            return []
    if image is None:
        return []
    parts = (tuple(roi),)
    cached = _ocr_cache_get(image, "all_ocr", parts)
    if cached is not None:
        return list(cached)
    try:
        detail = context.run_recognition_direct(
            JRecognitionType.OCR, JOCR(roi=list(roi), expected=[]), image
        )
    except Exception as e:
        print(f"[OCR] 识别异常: {e}")
        return []
    out = []
    if detail and detail.hit:
        for r in detail.all_results or []:
            text = (getattr(r, "text", "") or "").strip()
            if text:
                out.append((text.replace(" ", ""), tuple(r.box)))
    _ocr_cache_put(image, "all_ocr", parts, out)
    return out


def _ocr_on(context, image, roi=(0, 0, 1280, 720)):
    """对已有的一帧做 OCR（不重新截屏），返回 [(文本去空格, box_in_canvas)]。

    先把帧归一化到 1280×720 再按 roi 裁剪，和 _ocr_up_on 的坐标口径一致，
    不管传入的是原图还是自定义识别给的 argv.image 都不会错位。
    """
    img = _canvas(image)
    if img is None:
        return []
    x, y, w, h = [int(v) for v in roi]
    parts = ((x, y, w, h),)
    cached = _ocr_cache_get(img, "ocr_on", parts)
    if cached is not None:
        return list(cached)
    x, y = max(0, x), max(0, y)
    crop = img[y:y + h, x:x + w]
    if crop.size == 0:
        return []
    try:
        detail = context.run_recognition_direct(
            JRecognitionType.OCR,
            JOCR(roi=[0, 0, crop.shape[1], crop.shape[0]], expected=[]),
            crop,
        )
    except Exception as e:
        print(f"[OCR] 识别异常: {e}")
        return []
    out = []
    if detail and detail.hit:
        for r in detail.all_results or []:
            text = (getattr(r, "text", "") or "").strip()
            if text:
                bx, by, bw, bh = r.box
                out.append((text.replace(" ", ""),
                            (int(bx) + x, int(by) + y, int(bw), int(bh))))
    _ocr_cache_put(img, "ocr_on", parts, out)
    return out


def _click_box(context, box):
    cx = box[0] + box[2] // 2
    cy = box[1] + box[3] // 2
    context.tasker.controller.post_click(*_jitter_pt((cx, cy))).wait()
    return cx, cy


# ==================== 层数读取 ====================
# 战斗界面左上是「第N轮」+「144/164」（当前层/总层），地图页左上标题是「千里单骑无尽118」。
# 麒麟扫荡、战斗日常、整理背包的「每 N 层做一次」都靠它。
def _read_floor(context, image=None):
    """读当前层数（地图页左侧「当前挑战：N层」），读不到返回 None。

    2026-11-20 重要修正：战斗界面左上那个「第1轮 / 144/162」**不是层数**
    （144/162 是本局内部的进度计数），真实层数是地图页左侧卡片的
    「当前挑战：N层」。以前按 144 算层数，导致「到第 128 层」永远一开局就成立，
    千骑凌雪成就的判定整个是错的。
    """
    try:
        roi = (235, 166, 240, 58)
        items = (_ocr_up_on(context, image, roi, zoom_h=250) if image is not None
                 else _ocr_up(context, roi, zoom_h=250))
        texts = [(t or "").strip() for t, _b in items]
        for t in texts:
            m = re.search(r"(\d{1,3})\s*层", t)
            if m:
                v = int(m.group(1))
                _record_floor(v)
                return v
        # 2026-12-26 用户要求：战斗/结算/选将页没有「当前挑战：N层」是常态，
        # 「没找到「N层」/ 层数没读到」刷屏且对排障无意义，默认不打印。
        # 需要排查层数读取时把 FLOOR_NOISE_LOG 临时改成 True 即可。
        if FLOOR_NOISE_LOG and time.time() - _floor_dbg["t"] > 60:
            _floor_dbg["t"] = time.time()
            print(f"[Floor] 没找到「N层」，读到：{texts[:8]}")
    except Exception as e:
        if time.time() - _floor_dbg["t"] > 60:
            _floor_dbg["t"] = time.time()
            print(f"[Floor] 读取异常：{e}")
    return None


FLOOR_NOISE_LOG = False       # 默认隐藏 [Floor] 没找到 / [Achieve] 层数没读到 两条噪声日志
_floor_dbg = {"t": 0.0}


_floor_cache = {"t": 0.0, "floor": None}


def _read_floor_cached(context, ttl=25.0):
    """带缓存的层数读取：probe 这类高频入口用它，别每轮流水线都 OCR 两回。

    读不到层数（弹窗遮挡/非地图页）时不覆盖上次有效值，缓存为空才返回 None。
    """
    now = time.time()
    if now - _floor_cache["t"] < ttl:
        if _floor_cache["floor"] is not None:
            return _floor_cache["floor"]
        if _map_floor_cache["floor"] is not None:
            return _map_floor_cache["floor"]
        return None
    f = _read_floor(context)
    _floor_cache["t"] = now
    if f is not None:
        _floor_cache["floor"] = f
    elif _floor_cache["floor"] is None and _map_floor_cache["floor"] is not None:
        _floor_cache["floor"] = _map_floor_cache["floor"]
    return _floor_cache["floor"]


def _int_or(raw, default):
    """参数里来的数字（可能是 "{占位符}" 字面量）：转不了就用默认值。"""
    try:
        s = str(raw if raw is not None else "").strip().strip("{}").strip()
        return int(s) if s else default
    except Exception:
        return default


# ==================== 自动整理背包 ====================
# 用户口径（2026-10-31）：整理背包（=信物收纳：留 3 空行囊、名单信物留背包、
# 名单外挪仓库）默认每 2 层做一次（界面可改）；和麒麟扫荡同为「开背包查东西」，
# 同一层轮到一起时合并成一次检查：只开一次面板、只长按读一遍名字。
_tidy_state = {"last_floor": None}    # 上次整理背包的层数
_tidy_due_flag = [False]              # probe 判定「这轮是周期整理」时置位，动作消费后复位


# 战斗中做日常：托管期间打开右上角「任务」面板 → 领奖励 → 刷新 → 关闭
# 永远返回 True（失败分支交给 pipeline 的 战斗日常收尾），避免 MaaFW 报 error handling loop
_daily_state = {"last_floor": None}   # 上次做日常的层数（按层数节流用）


@AgentServer.custom_action("battle_daily")
class BattleDaily(CustomAction):
    TASK_BTN = (1057, 87)   # 战斗界面右上角「任务」按钮（1280x720 画布）
    PANEL_X = (1249, 90)    # 任务面板右上角「卷轴」返回按钮（v1.1.0 修正，(1228,91) 偏左点空）
    BAD_WORDS = ("元宝", "充值", "购买", "人民币", "点券")
    PANEL_MARKS = ("已完成", "成就")   # 只有任务面板上才有，用来判断面板是否还开着

    def _has(self, items, *keys):
        return any(any(k in t for k in keys) for t, _ in items)

    def _panel_open(self, items):
        return self._has(items, *self.PANEL_MARKS)

    def _task_btn_points(self, context):
        """「任务」按钮在战斗顶栏第几个位置是会变的。

        2026-11-15 实测：顶栏有「装扮」时任务在 (1057,87)，
        没有「装扮」时整排左移，任务跑到 (809,76)，固定坐标就点空了
        （日志表现为「任务面板打不开，跳过本场日常」）。
        所以先 OCR 顶栏找「任务」两个字，找不到再退回固定坐标。
        """
        pts = []
        try:
            for t, b in _ocr_up(context, (560, 45, 730, 62), 720):
                tt = t.replace(" ", "")
                if "务" in tt and ("任" in tt or "荏" in tt):
                    pts.append((b[0] + b[2] // 2, b[1] + b[3] // 2))
        except Exception:  # noqa: BLE001
            pass
        for pt in (self.TASK_BTN, (809, 76)):
            if pt not in pts:
                pts.append(pt)
        return pts

    def _close_panel(self, context, items):
        """关任务面板：先点右上角卷轴返回，点不掉再退 3~4 次，最后按返回键兜底"""
        for _ in range(3):
            if not self._panel_open(items):
                return True
            context.tasker.controller.post_click(*_jitter_pt(self.PANEL_X)).wait()
            time.sleep(_jitter(1.0))
            items = _all_ocr(context)
        if not self._panel_open(items):
            return True
        # 兜底：安卓返回键（面板已打开时返回键只会关面板，不会退战斗）
        try:
            context.tasker.controller.post_press_key(4).wait()
            time.sleep(_jitter(1.0))
            items = _all_ocr(context)
        except Exception as e:
            print(f"[BattleDaily] 返回键失败: {e}")
        return not self._panel_open(items)

    def _swap_task(self, context, col, row):
        """点卡片右上角圆形按钮「更换任务」——免费，每张卡每 8 小时 1 次。

        2026-11-05 实测：这个弹窗写的是「未完成的任务每8小时可以手动更换1次」，
        不花军令状。40 银的卡先拿它救一次，比花军令状划算得多。
        2026-11-17 实测（新版本行为变了）：点圆标**不再弹确认框，直接换掉**，
        换完圆标由亮金变灰（圆内平均亮度 V 从 ~220 掉到 ~70）。所以判据改成：
          · 点之前圆标已经灰 → 这一格真的在冷却，跳过
          · 点完圆标变灰 → 成功
          · 点完还是亮的、任务也没换 → 失败，但**不记 8 小时**，下次还能再试
        旧逻辑「没弹框就当 8 小时内已用过」把每一次都锁死 8 小时，
        这就是「40 银任务一直不刷新」的真正原因。
        """
        key = (col, row)
        img = None
        try:
            context.tasker.controller.post_screencap().wait()
            img = _canvas(context.tasker.controller.cached_image)
        except Exception as e:  # noqa: BLE001
            print(f"[BattleDaily] 截屏失败，按老路点: {e}")
        mk = _swap_marks(img)
        pt, ready = None, None
        if key in mk:
            cx, cy, ready = mk[key]
            pt = (cx, cy)
            print(f"[BattleDaily] 第 {row + 1} 行第 {col + 1} 列圆标 {pt}，"
                  f"{'亮＝可换' if ready else '灰＝冷却中'}")
        if pt is None:
            pt = (CARD_CX[col] + DAILY_SWAP_DX, DAILY_SWAP_Y[row])
        if ready is False:
            # 面板刚打开还在淡入时整块偏暗，会被误判成「灰」→ 隔 0.8 秒再看一眼
            time.sleep(0.8)
            try:
                context.tasker.controller.post_screencap().wait()
                mk2 = _swap_marks(_canvas(context.tasker.controller.cached_image))
            except Exception:  # noqa: BLE001
                mk2 = {}
            if key in mk2:
                cx2, cy2, ready2 = mk2[key]
                pt, ready = (cx2, cy2), ready2
                print(f"[BattleDaily] 第 {row + 1} 行第 {col + 1} 列圆标复核 {pt}，"
                      f"{'亮＝可换' if ready else '灰＝冷却中'}")
        if ready is False:
            print(f"[BattleDaily] 第 {row + 1} 行第 {col + 1} 列：圆标已灰（8 小时内换过），跳过")
            return False
        context.tasker.controller.post_click(*_jitter_pt(pt)).wait()
        time.sleep(_jitter(1.5))
        items = _all_ocr(context)
        if self._has(items, "更换"):
            # 老版本会弹「是否确定更换」，还留着兜底
            ok = next(((t, b) for t, b in items if "确定" in t), None)
            if ok:
                _click_box(context, ok[1])
            else:
                context.tasker.controller.post_click(*_jitter_pt(DAILY_SWAP_OK)).wait()
            print(f"[BattleDaily] 免费更换任务（弹框确认）：第 {row + 1} 行第 {col + 1} 列")
            _swap_cd[key] = time.time()
            time.sleep(_jitter(1.4))
            return True
        # 新版不弹框：靠圆标由亮变灰来确认到底换没换
        try:
            context.tasker.controller.post_screencap().wait()
            after = _swap_marks(_canvas(context.tasker.controller.cached_image))
        except Exception:  # noqa: BLE001
            after = {}
        if after.get(key, (0, 0, True))[2] is False:
            print(f"[BattleDaily] 免费更换任务：第 {row + 1} 行第 {col + 1} 列（不花军令状）")
            _swap_cd[key] = time.time()
            time.sleep(_jitter(1.2))
            return True
        print(f"[BattleDaily] 第 {row + 1} 行第 {col + 1} 列：点了圆标没换掉，下次再试")
        return False

    def _refresh_once(self, context, items, hit):
        """点卡片底部的「刷新」按钮并确认，返回 (新截图, 是否成功, 原因)。绝不花元宝。

        hit = (文字, box)。老代码在全屏文字里搜「刷新」——面板上那两个字长在卡片底部、
        字又小，全屏 OCR 根本没认出来过，所以「刷新 0 次」刷了整整一天。
        """
        if not hit:
            return items, False, "卡片上没有「刷新」按钮"
        before = _read_orders(context)
        _click_box(context, hit[1])
        print(f"[BattleDaily] 点刷新按钮「{hit[0]}」")
        time.sleep(_jitter(1.3))
        items = _all_ocr(context)

        # 兜底：真出现花钱的弹窗就取消，绝不花元宝
        if self._has(items, *self.BAD_WORDS):
            cancel = next(((t, b) for t, b in items if "取消" in t), None)
            print("[BattleDaily] 刷新要花钱，取消；面板文字: " + " | ".join(t for t, _ in items)[:200])
            if cancel:
                _click_box(context, cancel[1])
                time.sleep(_jitter(1.0))
            return _all_ocr(context), False, "要花钱"

        if not self._has(items, "军令状", "刷新任务", "新的任务"):
            # 弹窗字小，全屏 OCR 常漏；放大这块再找一次，认到就算弹窗出来了
            up = _ocr_up(context, DAILY_MSG_ROI, 1080)
            if self._has(up, "军令状", "刷新任务", "新的任务", "确定"):
                items = list(items) + list(up)
            else:
                # 2026-11-15 实测：新版点「刷新×1」**不再弹确认框**，直接扣券换任务。
                # 所以这里不能一口咬定「没弹框就是失败」——看军令状有没有减少，
                # 减少了就是刷成功了（截图 daily_before/after 两版的卡片内容确实换了）。
                after = _read_orders(context)
                if before is not None and after is not None and after < before:
                    print(f"[BattleDaily] 没有确认框，但军令状 {before}→{after}，直接刷掉了")
                    return _all_ocr(context), True, "ok"
                # 2026-12-23：弹窗/扣券有时慢半拍，再等 0.9 秒复核一次；
                # 20:07 那轮就是只等 1.3 秒就判失败，直接中止了整轮刷新
                time.sleep(_jitter(0.9))
                items2 = _all_ocr(context)
                up2 = _ocr_up(context, DAILY_MSG_ROI, 1080)
                if self._has(list(items2) + list(up2), "军令状", "刷新任务", "新的任务", "确定"):
                    items = list(items2) + list(up2)
                else:
                    after2 = _read_orders(context)
                    if before is not None and after2 is not None and after2 < before:
                        print(f"[BattleDaily] 没有确认框，但军令状 {before}→{after2}，直接刷掉了")
                        return _all_ocr(context), True, "ok"
                    _shot_probe(context, "daily_no_confirm", items2)
                    print("[BattleDaily] 没弹出刷新确认框；面板文字: " + " | ".join(t for t, _ in items2)[:220])
                    return items2, False, "没弹确认框"

        ok = next(((t, b) for t, b in items if "确定" in t), None)
        if not ok:
            # 弹窗文字小，全屏 OCR 常漏，放大再来一次
            ok = next(((t, b) for t, b in _ocr_up(context, DAILY_MSG_ROI) if "确定" in t), None)
        if not ok:
            cancel = next(((t, b) for t, b in _ocr_up(context, DAILY_MSG_ROI) if "取消" in t), None)
            print("[BattleDaily] 找不到「确定」按钮，退出刷新")
            if cancel:
                _click_box(context, cancel[1])
                time.sleep(_jitter(1.0))
            return _all_ocr(context), False, "找不到确定"

        # 点「确定」前再数一次军令状：这里是唯一会真消耗道具的地方，
        # 读不到或者为 0 一律放弃，宁可少刷一次也不赌元宝。
        left_now = _read_orders(context)
        if not left_now:
            cancel = next(((t, b) for t, b in _ocr_up(context, DAILY_MSG_ROI) if "取消" in t), None)
            print("[BattleDaily] 确定前复核：军令状不足，取消这次刷新")
            if cancel:
                _click_box(context, cancel[1])
                time.sleep(_jitter(1.0))
            return _all_ocr(context), False, "军令状不足"

        _click_box(context, ok[1])
        print("[BattleDaily] 确定刷新")
        time.sleep(_jitter(1.5))
        items = _all_ocr(context)

        # 军令状不够时会弹「军令状不足」，认到就认栽停手
        if self._has(items, "不足", "不够", *self.BAD_WORDS):
            cancel = next(((t, b) for t, b in items if "确定" in t or "取消" in t), None)
            if cancel:
                _click_box(context, cancel[1])
                time.sleep(_jitter(1.0))
            return _all_ocr(context), False, "军令状不足"
        return items, True, "ok"

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            return self._run(context, argv)
        except Exception as e:  # noqa: BLE001
            print(f"[BattleDaily] 异常，跳过: {type(e).__name__} {e}")
            return True

    def _run(self, context, argv):
        # 刷新策略（2026-11-28 用户当面改口径）：
        #   「任务做完了还有军令状就刷新啊」——军令状是消耗品，留着不产生收益；
        #   六张卡全部完成/已领奖之后，继续用军令状把卡换成新任务，才能接着做、接着拿碎银。
        #   ① 40 银的卡优先：先点右上角**免费**的「更换任务」圆标（不花军令状，
        #      换出来还可能直接是 60）；圆标在 8 小时冷却（灰）时才花 1 张军令状；
        #   ② 2026-12-23 用户最终口径：已完成的任务（不管 40 还是 60 银，底部有「刷新」按钮）
        #      一律用军令状刷成新任务（手头 200+ 军令状，就是用来刷的）；未完成的 60 银不动
        #      （不花军令状也不点免费圆标），未完成的 40 银先试免费圆标再考虑刷新；
        #   ③ 每张卡本轮只处理一次（tried 去重），一轮最多刷 12 次，避免异常时狂点。
        # refresh_reserve 可保留若干张军令状（默认 0 = 有就刷）。
        max_refresh = 12
        floor_gap = 5
        reserve = 0        # 保留的军令状张数（0 = 有就刷，用户 2026-11-21 口径）
        param = {}
        try:
            param = argv.custom_action_param
            if isinstance(param, str):
                param = json.loads(param) if param.strip() else {}
        except Exception:
            param = {}
        if isinstance(param, dict):
            if str(param.get("max_refresh", "")).strip():
                try:
                    max_refresh = max(0, int(str(param.get("max_refresh")).strip()))
                except Exception:
                    pass
            if str(param.get("floor_gap", "")).strip():
                try:
                    floor_gap = max(0, int(str(param.get("floor_gap")).strip()))
                except Exception:
                    pass
            if str(param.get("refresh_reserve", "")).strip():
                try:
                    reserve = max(0, int(str(param.get("refresh_reserve")).strip()))
                except Exception:
                    pass

        # 手动启动分配新编号，智能重启沿用原编号和累计用量。
        allow_orders = isinstance(param, dict) and param.get("allow_orders") is True
        used = 0
        if allow_orders:
            run_id = param.get("order_run")
            if not run_id:
                run_id = str(context.get_task_job().job_id)
            limit = param.get("order_limit", 0)
            limit = int(limit) if str(limit).isascii() and str(limit).isdigit() else 0
            if _daily_state.get("order_run") != run_id:
                _daily_state.update(order_run=run_id, orders_used=param.get("orders_used", 0))
            used = _daily_state["orders_used"]
            allow_orders = used < limit
            if not allow_orders and _daily_state.get("reported_run") != run_id:
                _daily_state["reported_run"] = run_id
                print(f"[OrderUsage] {run_id} {used}", flush=True)

        # 按场次节流：每 floor_gap 场战斗做一次（默认 5，界面可改，0 = 每场都做）。
        # 2026-10-31 实机发现：战斗里读到的「层数」其实是战斗轮数（每场从 1 重新
        # 数起，还会中途跳），拿它做差会永远跳过——所以改成数场次，一场≈一层。
        count = _daily_state.get("count", 0) + 1
        _daily_state["count"] = count
        floor = _read_floor(context)      # 只用来打日志，不再参与判断
        if floor_gap > 0 and (count - 1) % floor_gap != 0:
            print(f"[BattleDaily] 第 {count} 场战斗（每 {floor_gap} 场做一次）→ 跳过")
            return True
        print(f"[BattleDaily] 第 {count} 场战斗（读到 {floor}），开始做日常")

        items = _all_ocr(context)
        if not items:
            print("[BattleDaily] 没截到图，跳过")
            return True
        if _has_popup(items):
            # 被「新资源可下载」弹窗挡住的时候看不到「离开中」，会误判成没在托管
            _dismiss_popup(context, items)
            items = _all_ocr(context)

        # 与托管入口共用状态判定，手牌遮挡底部提示时仍可识别“取消托管”。
        for attempt in range(6):
            if self._has(items, "离开中", "取消离开", "取消托管") or EnsureTuoguan.active(context):
                break
            if attempt < 5:
                time.sleep(_jitter(1.5))
                items = _all_ocr(context)
        else:
            # 计数回退：这次不算数，下一场重新判，别让「时机没对上」白白吃掉一次日常
            _daily_state["count"] = count - 1
            print(f"[BattleDaily] 第 {count} 场托管提示还没出来，本场不做，下场补做")
            return True

        print("[BattleDaily] 打开任务面板，看奖励再决定刷不刷")
        items = []
        for attempt in range(2):
            for pt in self._task_btn_points(context):
                context.tasker.controller.post_click(*_jitter_pt(pt)).wait()
                time.sleep(_jitter(1.9))
                items = _all_ocr(context)
                if self._panel_open(items):
                    break
            if self._panel_open(items):
                break
            print(f"[BattleDaily] 第 {attempt + 1} 次没打开任务面板，再点一下")
        if not self._panel_open(items):
            # 面板开着没认出来时再点一次会把它关掉，这里按返回键清场，
            # 免得残留面板挡住后续的「继续战斗」
            context.tasker.controller.post_press_key(4).wait()
            print("[BattleDaily] 任务面板打不开，跳过本场日常")
            return True

        # 1) 领取奖励（有就领，最多点 5 次）
        #    2026-11-05 实机：面板刚弹出来那一下动画没走完，整屏 OCR 常常读不到「领取奖励」，
        #    旧代码只认这一张快照、拿不到就直接 break —— 于是「妙手回春/四海升平」那种
        #    已经能领的卡片天天被跳过，白丢几十碎银。现在改成：找不到就重拍一次，
        #    仍然没有再把两条卡片底部带放大扫一遍（和刷新按钮同一套兜底）。
        items = _daily_claim_buttons(context, items)
        _n_claim = sum(1 for t, _ in items if "领取奖励" in t)
        print(f"[BattleDaily] 可领奖励 {_n_claim} 个")
        for _ in range(5):
            hit = next(((t, b) for t, b in items if "领取奖励" in t), None)
            if not hit:
                break
            _click_box(context, hit[1])
            print(f"[BattleDaily] 领取 {hit[0]}")
            time.sleep(_jitter(1.3))
            items = _daily_claim_buttons(context, None)

        # 2) 读军令状：为 0 就一次都不刷（刷一次要消耗 1 个军令状，0 还刷会弹购买框）
        _shot_probe(context, "daily_panel", items)
        orders = _read_orders(context) if allow_orders else None
        left = 0 if orders is None else max(0, orders)
        if not allow_orders:
            print("[BattleDaily] 已禁用军令状，仅领奖和免费更换任务")
        elif orders is None:
            print("[BattleDaily] 读不到军令状数量，为安全起见不刷新")
        elif orders <= 0:
            print("[BattleDaily] 军令状为 0，不花军令状刷；40 银的卡改用免费「更换任务」")
        else:
            print(f"[BattleDaily] 军令状剩余 {orders}，可用于刷新")

        # 3) 刷/换任务——两套按钮（2026-11-05 21:00 实测确认，之前一直混为一谈）：
        #    · 卡片底部「刷新×1」：消耗军令状 ×1，弹「是否消耗军令状×1 立即获得1个新的任务？」
        #      **军令状为 0 时这颗按钮直接不显示**（所以「军令状 0」时面板上只剩进度文字）
        #    · 卡片右上角圆标「更换任务」：免费，每张卡每 8 小时 1 次，
        #      弹「未完成的任务每8小时可以手动更换1次，是否确定更换？」
        #    2026-11-28 用户口径（最终版）：
        #      ① 任务**已完成**（底部「领取奖励」或 已完成：x/x）→ 用军令状刷成新任务，
        #         做完的任务不再产生收益，军令状就花在这里；
        #      ② 未完成的 **40 银**任务 → 花 1 张军令状刷一次，博「40 变 60」；
        #      ③ 未完成的 **60 银**任务 → 不花军令状，只用免费圆标换一次。
        done = 0
        tried = set()      # 本轮处理过的格子 (col,row)，每张卡最多一次军令状刷新
        while allow_orders and orders is not None and left > reserve and done < max_refresh:
            status = _read_daily_status(context)
            btns = _daily_refresh_buttons(context, items)
            slot = None
            # 先挑「已完成」的卡（军令状换新任务），再挑「未完成的 40 银」
            for pick in ("done", "forty"):
                for (c, r), info in sorted(status.items(), key=lambda kv: (kv[0][1], kv[0][0])):
                    if (c, r) in tried:
                        continue
                    # 2026-12-23 用户口径：只要卡片已完成（有「刷新」按钮，不管是 40 还是 60 银）
                    # 就花军令状换新任务，军令状有 200+ 张不心疼；未完成的 60 银仍然不动。
                    if pick == "done" and info.get("done"):
                        slot = (c, r)
                        break
                    if pick == "forty" and not info.get("done") and info.get("value") == 40:
                        slot = (c, r)
                        break
                if slot is not None:
                    break
            if slot is None:
                print("[BattleDaily] 已完成的卡和未完成的 40 银卡都处理完了，军令状留着")
                break
            col, row = slot
            info = status[slot]
            tried.add(slot)
            tag = "已完成" if info.get("done") else f"{info.get('value')} 银"
            # 未完成的卡先试免费「更换任务」（不花军令状）；已完成的直接花军令状换新任务
            if not info.get("done") and self._swap_task(context, col, row):
                items = _all_ocr(context)
                continue
            hit = next((x for x in btns if _btn_slot(x[1]) == slot), None)
            if hit is None:
                if info.get("done"):
                    print(f"[BattleDaily] 第 {row + 1} 行第 {col + 1} 列（{tag}）没有「刷新」按钮，先放着")
                else:
                    print(f"[BattleDaily] 第 {row + 1} 行第 {col + 1} 列（{tag}，未完成）"
                          f"没有「刷新×1」——游戏只在任务做完后才给这颗按钮，先放着")
                continue
            print(f"[BattleDaily] 刷第 {done + 1} 次：第 {row + 1} 行第 {col + 1} 列"
                  f"（{tag}，原文「{info.get('text', '')}」），军令状剩 {left}")
            _shot_probe(context, "daily_before_refresh", items)
            ok, why = False, "刷新异常"
            try:
                items, ok, why = self._refresh_once(context, items, hit)
                # 2026-12-23：点击偶尔没生效（20:07 一次没弹框就把整轮刷新 break 了，
                # 后面 4 张已完成的卡全没刷）。没反应就重读按钮重点，最多再试 2 次。
                retries = 2
                while not ok and retries > 0 and why in ("没弹确认框", "找不到确定"):
                    retries -= 1
                    time.sleep(_jitter(1.0))
                    items = _all_ocr(context)
                    if not self._panel_open(items):
                        break
                    btns2 = _daily_refresh_buttons(context, items)
                    hit2 = next((x for x in btns2 if _btn_slot(x[1]) == slot), None)
                    if hit2 is None:
                        break
                    print(f"[BattleDaily] 第 {row + 1} 行第 {col + 1} 列刷新没反应（{why}），重试（还剩 {retries + 1} 次机会）")
                    items, ok, why = self._refresh_once(context, items, hit2)
            finally:
                # 新版可能直接扣除。点击后无法确认结果时保守占用一张额度。
                if ok or why in ("没弹确认框", "找不到确定", "刷新异常"):
                    used += 1
                    _daily_state["orders_used"] = used
                    allow_orders = used < limit
                    if not allow_orders:
                        _daily_state["reported_run"] = run_id
                    print(f"[OrderUsage] {run_id} {used}", flush=True)
            if not ok:
                print(f"[BattleDaily] 第 {row + 1} 行第 {col + 1} 列刷新失败（{why}），跳过这张，继续刷其他已完成的卡")
                continue
            done += 1
            left -= 1
            # 有的刷新会顺手把面板关掉/弹提示，关了就得重开再读
            if not self._panel_open(items):
                for _ in range(2):
                    context.tasker.controller.post_click(*_jitter_pt(self.TASK_BTN)).wait()
                    time.sleep(_jitter(1.8))
                    items = _all_ocr(context)
                    if self._panel_open(items):
                        break
            # 刷出来还是 40 银 → 用右上角那颗**免费**「更换任务」再救一次
            if _read_daily_cards(context).get((col, row)) == 40:
                self._swap_task(context, col, row)
                items = _all_ocr(context)

        # 4) 收尾：没花军令状的那些 40 银卡（含军令状为 0 时没进循环的），用免费「更换任务」各试一次。
        #    未完成的 60 银（最高档）的卡不动，免费圆标也不点。
        status = _read_daily_status(context)
        rest = sorted(k for k in status if k not in tried)
        if rest:
            print("[BattleDaily] 剩下的卡用免费「更换任务」各试一次："
                  + "、".join(f"第 {r + 1} 行第 {c + 1} 列({status[(c, r)].get('value')})" for c, r in rest))
        for col, row in rest:
            if not self._panel_open(items):
                break
            self._swap_task(context, col, row)
            items = _all_ocr(context)

        # 5) 关面板（必须确认真的关掉，否则会卡在任务面板上）
        closed = self._close_panel(context, items)

        summary = f"刷新 {done} 次，军令状剩 {left}" if orders is not None else "未使用军令状"
        print(f"[BattleDaily] 完成，{summary}，面板{'已关闭' if closed else '仍未关闭!'}")
        return True


# 十常侍蛊惑：**只拿「太平百钱」**，其他蛊惑一律不选。
# 2026-11-01 21:07 用户口径：西园账簿不用在蛊惑面板抢——它是战斗结束后直接给的，
# 所以这里不再做「西园账簿」第二优先，只认太平百钱。
# 三张卡里没有太平百钱时，点面板左边的十常侍人物把这次蛊惑跳过（点人物=跳过，实测），
# 一直点到面板消失、进战斗为止。
# （游戏里写的是「西园帐薄」，商店/信物对照表那边仍然认，见 XINWU_OWNER）
# 蛊惑面板左边十常侍人物的位置（点一下=跳过一档；连点会把面板点没、进「换手牌」）
TEN_POKE_PTS = ((200, 140), (262, 232), (330, 320), (204, 392), (378, 120))
TEN_SKIP_MAX = 40           # 跳过面板最多点几下（用户要求：一直点到十常侍开打、面板消失为止）


@AgentServer.custom_action("handle_ten_reward")
class HandleTenReward(CustomAction):
    """十常侍领奖：不选蛊惑三选一（选蛊惑会跳过战斗直接回地图，拿不到西园账簿），
    而是按「十常侍的战斗.png」群像不断点击，触发十常侍战斗去赢西园账簿。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            return self._run(context, argv)
        except Exception as e:
            print(f"[TenReward] 异常: {e}")
            return True

    def _run(self, context, argv):
        # 单层判断（2026-12-25 用户口径）：低于 20 层选蛊惑卡，绝不点十常侍群像触发战斗；20 层及以上照旧。
        # 优先取地图主页刚采样的 _map_floor_cache（事件面板盖住左侧层数时 _read_floor 可能读不到）。
        fl = _map_floor_cache.get("floor")
        if fl is None:
            fl = _read_floor_cached(context)
        if fl is not None and fl < TEN_MIN_FLOOR:
            print(f"[TenReward] 当前层数 {fl} < {TEN_MIN_FLOOR}，层数太低属性不够 → 选蛊惑，不点群像触发战斗")
            return _pick_ten_guhuo_lowfloor(context)

        img = _grab(context)
        if img is None:
            print("[TenReward] 截图失败，本次直接返回")
            return True
        # 先看是不是已经在战斗或已弹换手牌：有换手牌直接点取消；已在战斗则不点群像
        if _ten_hand_change_cancel_pt(context, img=img) is not None:
            _cancel_hand_change_after_ten(context)
            _wait_ten_battle_start(context, timeout=8.0)
            return True
        roi_items = _ocr_crop_on_frame(context, img, (80, 90, 1150, 560), zoom_h=560) or []
        texts = [t for t, _b in roi_items]
        print("[TenReward] 屏幕文字: " + " | ".join(texts)[:240])
        _note_xiyuan_if_seen(texts, source="TenReward")

        on_ten_event = any(k in "".join(texts) for k in ("蛊惑", "请选择一项", "十常侍", "阉人", "选择事件"))
        match = _match(img, TEN_PORTRAIT_TPL, TEN_PORTRAIT_ROI, TEN_POKE_TPL_SCORE)
        if not on_ten_event and match is None:
            print("[TenReward] 当前既不是十常侍蛊惑/对话面板也没认到群像，不做任何点击")
            return True

        return _trigger_ten_battle(context)


# 商店：名单里的武将信物/武将牌优先买（比买行囊优先）
# 信物名 → 武将（来自「无尽千里3.0全赠礼全事件.xlsx · 千里信物」表，73 条）
# 商店货架上的信物只写物品名（洛神泪/太平要术），不写武将名，光靠名单匹配永远买不到
XINWU_OWNER: dict[str, str] = {
    "象棋": "韩信", "白蛇皮": "刘邦", "皇后之玺": "吕雉", "《九章律》": "萧何",
    "椎": "张良", "竹席": "陈平", "薄曲": "周勃", "屠刀": "樊哙",
    "西园帐薄": "十常侍", "衣带诏": "刘协", "鸠杯": "左慈", "胡笳": "蔡文姬",
    "金华青盖": "董卓", "雷震鼓": "贾诩", "飞将翎": "吕布", "鸷鸟": "陈宫",
    "飞仙髻": "貂蝉", "青囊书": "华佗", "典籍": "刘表", "幅巾": "袁绍",
    "谶文": "袁术", "白马": "公孙瓒", "太平要术": "张角", "地公将军令": "张宝",
    "人公将军令": "张梁", "孟德新书": "曹操", "典论": "曹丕", "樊城盟书": "曹仁",
    "鹞雀赋": "曹植", "筹策": "郭嘉", "龟甲": "司马懿", "麻衣": "王异",
    "眼罩": "夏侯惇", "大斧": "徐晃", "熏炉": "荀彧", "簪刀": "张春华",
    "街亭战报": "张郃", "白狼之麾": "张辽", "洛神泪": "甄宓", "牙门旗": "典韦",
    "牛尾": "许褚", "纱锦囊": "关羽", "《蒲元传》": "姜维", "草鞋": "刘备",
    "金蝉": "刘禅", "凤毛": "庞统", "锦囊": "诸葛亮", "板面": "张飞",
    "后主襁褓": "赵云", "蜀科": "法正", "木鸟": "黄月英", "出手法": "马超",
    "羽箭": "孙尚香", "甲首": "魏延", "赤血刀": "黄忠", "象牙": "孟获",
    "飞刀": "祝融夫人", "御金校带": "陆逊", "大泉当千": "孙权", "白衣": "吕蒙",
    "调兵符": "孙策", "传国玉玺": "孙坚", "七尺剑": "太史慈", "羽扇": "周瑜",
    "凤簪": "步练师", "铃铛": "甘宁", "军杖": "黄盖", "箭盾": "鲁肃",
    "念珠": "吴国太", "荷花": "大乔", "衣玦": "凌统", "桃花": "小乔",
    "牙旗": "徐盛",
    # 2026-10-31 用户补充：衔枚是章邯的信物（3.0 表里漏了，实机 OCR 到过）
    "衔枚": "章邯",
    # 2026-11-01 从游戏「千里图鉴 · 赠礼」逐格点读出来的全量（图鉴总览写「信物 98」，这里对满 98 件）。
    # 楚汉 / 秦 / 战国 / 西汉这一大批是 3.0 表整段缺失的，以前商店出这些信物一律认不出归属。
    "刺字": "英布", "将印": "龙且", "骨鲠": "钟离昧", "会稽守印": "项梁",
    "金锭": "季布", "毛笔": "蒙恬", "羽檄": "蒙毅", "鱼腹书": "陈胜",
    "五铢钱": "刘彻", "巫蛊人偶": "陈阿娇", "祭天金人": "霍去病", "马鞍": "卫青",
    "天人三策": "董仲舒", "大黄": "李广", "丝绸": "张骞", "冀茸": "卫子夫",
    "魏公子兵法": "信陵君", "白狐裘": "孟尝君", "六国相印": "苏秦", "七十城图": "乐毅",
    "霸王鼎": "项羽", "美人草": "虞姬", "玉玦": "范增", "秦半两": "李斯",
    "传国玺": "子婴", "谏书": "扶苏",
    # 图鉴写法与 3.0 表有出入的：以图鉴为准，旧写法留着当别名（货架/OCR 两种都可能出现）
    "新野板面": "张飞", "衣袂": "凌统", "蒲元传": "姜维", "九章律": "萧何",
    # 图鉴里查不到刘备（搜索显示「暂无搜索结果」），草鞋只能沿用 3.0 表
    # 2026-12-25 实机仓库读名补录（用户确认归属平原君）
    "囊中锥": "平原君",
    # 2026-12-25 自动补库漏收发现，用户在补充 CSV 填写归属后录入（图标均已入库）
    "殉俑": "芈八子", "移花木": "春申君", "折竹册": "张仪",
}

SHOP_CARD_Y = (110, 520)    # 商品卡片标题所在的纵向范围（信物专区 y≈178、武将牌专区 y≈474）


def _shop_names(cat1_list="", cat2_list=""):
    names = []
    for raw, dft in ((cat1_list, CAT1_DEFAULT), (cat2_list, CAT2_DEFAULT)):
        for n in _parse_list(raw, dft):
            if n and n not in names:
                names.append(n)
    return names


def _shop_xinwu_owner(title):
    """卡片标题 → 这件信物属于哪个武将；不是信物返回空串。"""
    t = (title or "").replace(" ", "").strip()
    if not t or len(t) > 6:
        return ""
    # 西园账簿写法太多（OCR 出过 西园账簿/西园帐薄/西园帐簿）：只要带「西园」
    # 就是十常侍的，别让账/帐、簿/薄 的写法差异漏掉它
    if "西园" in t:
        return "十常侍"
    # 先全表精确匹配，再退到「互相包含」。混在一起遍历会串号：
    # 「传国玉玺」(孙坚) 在表里排在「传国玺」(子婴) 前面，OCR 少认一个字就会认成孙坚的。
    for item, hero in XINWU_OWNER.items():
        if t == item:
            return hero
    for item, hero in XINWU_OWNER.items():
        # 互相包含能兜住「洛神泪→洛神」这种尾巴丢字，但兜不住「错一个字」（洛神汨）
        if len(t) >= 2 and (t in item or item in t):
            return hero
    # 最后兜一层「同长度、只错一个字」。必须防平手：地公将军令/人公将军令 只差首字，
    # 认不出时返回空宁可这次不买，也不能把张宝的信物当成张梁的买回去。
    best, best_same, tie = "", 0, False
    for item, hero in XINWU_OWNER.items():
        if len(t) < 3 or len(t) != len(item):
            continue
        same = sum(1 for a, b in zip(t, item) if a == b)
        if same < len(t) - 1:
            continue
        if same > best_same:
            best, best_same, tie = hero, same, False
        elif same == best_same and hero != best:
            tie = True
    return "" if tie else best


def _shop_is_hero_card(title, names):
    """这张卡是不是「武将牌」（卡面就是武将名，买的是武将牌不是信物）。"""
    t = (title or "").replace(" ", "").strip()
    return any(t == n or (len(t) > len(n) and t.startswith(n)) for n in names if n)


def _shop_targets(items, names):
    """货架上「名单武将的信物」[(武将, 信物名, 标题框, 名单下标)]，按名单顺序排。

    商店的信物卡只写物品名（洛神泪/太平要术），不写武将名，所以要靠 XINWU_OWNER 反查。
    武将牌（卡面直接是武将名）一律不买——用户只要信物。
    """
    out = []
    for text, box in items:
        t = (text or "").replace(" ", "").strip()
        if not t or not (SHOP_CARD_Y[0] <= box[1] <= SHOP_CARD_Y[1]):
            continue
        owner = _shop_xinwu_owner(t)
        # 常买件（草鞋）不看名单，看到就拿；排在最前面（idx=-1）
        if any(w and (w in t or t in w) for w in SHOP_ALWAYS_BUY):
            out.append((owner or "常买", t, box, -1))
            continue
        if not owner:
            continue
        for idx, n in enumerate(names):
            if not n:
                continue
            if owner == n or owner in n or n in owner:
                out.append((owner, t, box, idx))
                break
    out.sort(key=lambda x: x[3])
    return out


# 货架上这些文字不是商品卡，别拿去当"疑似信物"点开
SHOP_NON_HERO = ("行囊", "将印", "箭盾", "马鞍", "板面", "专区", "售罄", "购买",
                 "折扣", "元宝", "刷新", "小铺", "商品", "限购", "信物", "武将",
                 "优惠", "特惠", "折")


# 不管名单里有没有这个武将，货架上一律买（用户口径 2026-10-31：草鞋也买）。
# 草鞋是 刘备 的信物，但它是通用件，名单里没刘备也要买。
SHOP_ALWAYS_BUY = ("草鞋",)


def _name_like(a, b):
    """两个字串有多像（字符重合率），用来判断"是不是 OCR 认错了这个信物名"。"""
    a, b = (a or ""), (b or "")
    if not a or not b:
        return 0.0
    same = sum(1 for ch in a if ch in b)
    return same / max(len(a), len(b))


def _shop_lookalikes(items, names, want_items):
    """货架上「像名单信物、但没对上名字」的卡 [(文字, 框)]。

    OCR 对卡片小标题经常认错一个字（洛神泪→洛神汨），这种卡以前会被当成
    "名单里没货"直接放过。这里挑出来逐张点开看详情（详情里的字大得多），
    详情里出现名单信物的名字才算数。

    只挑「和某个名单信物长得像」的：公孙瓒、优惠这种一眼不是信物的不再白点。
    """
    out = []
    for text, box in items:
        s = (text or "").replace(" ", "")
        if not re.fullmatch(r"[\u4e00-\u9fa5《》]{2,5}", s):
            continue
        if not (SHOP_CARD_Y[0] <= box[1] <= SHOP_CARD_Y[1]):
            continue
        if _shop_xinwu_owner(s):
            continue                      # 认得出的信物交给 _shop_targets
        if _shop_is_hero_card(s, names):
            continue                      # 武将牌不买，也别浪费时间点开
        if any(w in s for w in SHOP_NON_HERO):
            continue
        if not any(_name_like(s, w) >= 0.5 for w in want_items if w):
            continue                      # 和名单信物一点都不像，不点
        # 同一张卡上标题和卡面图案里各有一份名字，按位置去重
        if any(abs(box[0] - b[0]) < 40 and abs(box[1] - b[1]) < 40 for _s, b in out):
            continue
        out.append((s, box))
    return out


def _shop_popup_open(items):
    """卡片详情/购买弹窗是否还开着。"""
    if any("限购" in (t or "") for t, _ in items):
        return True
    return any("购买" in (t or "") and any(c.isdigit() for c in (t or "")) for t, _ in items)


def _shop_close_popup(context, items=None):
    """关掉卡片详情/购买弹窗，别让它挡住后面的卡。

    2026-11-04 实机事故（吕不韦小铺子，卡了 1 分半直到「流程未走通」）：
    点开「曹玉」武将牌后的详情弹窗里有「取消」按钮，但 OCR 在卡面图案上也读出一个
    假字母「X」，旧代码**优先点那个假 X**（点空），连点三轮都当没关掉，最后只剩
    返回键——而这个详情弹窗**按返回键关不掉**，于是「关店→弹窗→返回键」死循环 6 轮。
    现在的顺序：① 真按钮「取消」（最可靠）→ ② 只认右上角的 X → ③ 标定坐标
    `SHOP_POPUP_X=(857,215)`（无字图标）→ ④ 返回键；每步都复核，仍关不掉就存图留证。
    """
    for _ in range(4):
        items = _all_ocr(context) if items is None else items
        if _has_popup(items):
            # 资源更新提示不是商品详情弹窗，旧 _shop_popup_open 认不出；先取消它，
            # 否则会把「确定/取消」误当商品操作，退店也会被遮罩挡住。
            _shop_clear_update_popup(context, items)
            items = None
            continue
        if not items or not _shop_popup_open(items):
            return True
        # ①「取消」：详情/购买弹窗底部都是文字按钮，最不容易点空
        hit = next(((t, b) for t, b in items if "取消" in (t or "")), None)
        if hit:
            _click_box(context, hit[1])
        else:
            # ② 右上角区域的 X（x>820 且 y<260，卡面图案里的杂字都在别处）
            hit = next(((t, b) for t, b in items
                        if (t or "").strip() in ("X", "x", "×", "✕")
                        and b[0] > 820 and b[1] < 260), None)
            if hit:
                _click_box(context, hit[1])
            else:
                # ③ 无字图标：实机标定的弹窗关闭位置
                context.tasker.controller.post_click(*_jitter_pt(SHOP_POPUP_X)).wait()
        time.sleep(_jitter(0.7))
        items = None
    rest = _all_ocr(context)
    if rest and _shop_popup_open(rest):
        print("[ShopBuy] 弹窗点不掉，按返回键关")
        context.tasker.controller.post_press_key(4).wait()
        time.sleep(_jitter(0.8))
        rest = _all_ocr(context)
    if rest and _shop_popup_open(rest):
        context.tasker.controller.post_click(*_jitter_pt(SHOP_POPUP_X)).wait()
        time.sleep(_jitter(0.8))
        rest = _all_ocr(context)
    if rest and _shop_popup_open(rest):
        print("[ShopBuy] ⚠ 弹窗还是关不掉（后面会卡住），存图看现场")
        _save_shot(context, "shop_popup_stuck")
    return True


def _shop_detail_name(items):
    """详情弹窗里这件商品叫什么：「限购:1」后面紧跟的那一条文字就是它。

    实测弹窗文本形如「… 限购:1 项羽 项羽 16购买 添加3张阵前对决到你的手牌 …」，
    比"整屏找名字"可靠得多（弹窗挡不住货架，背景里还有别人的名字）。
    """
    seq = [((t or "").replace(" ", "")).strip() for t, _b in items]
    for i, s in enumerate(seq):
        if "限购" not in s:
            continue
        tail = re.sub(r"^.*?限购[:：]?\s*(\d+\s*)?", "", s).strip()
        if re.fullmatch(r"[\u4e00-\u9fa5《》]{1,6}", tail or ""):
            return tail
        for nxt in seq[i + 1:i + 3]:
            if re.fullmatch(r"[\u4e00-\u9fa5《》]{1,6}", nxt or ""):
                return nxt
    return ""


def _shop_detail_text(items, shelf_titles=None):
    """详情弹窗的文字（排除货架上残留的卡片标题）。

    弹窗挡不住整屏，OCR 会连货架上的「雷震鼓」「洛神泪」一起读回来。
    不排掉这些，点开一张无关的卡也会因为背景里有名单信物名而"确认通过"。
    """
    shelf_titles = shelf_titles or set()
    keep = []
    for t, b in items:
        s = (t or "").replace(" ", "").strip()
        if s in shelf_titles and SHOP_CARD_Y[0] <= b[1] <= SHOP_CARD_Y[1]:
            continue
        keep.append(t)
    return " ".join(keep)


def _buy_shop_card(context, box, must_names=None, must_items=None, shelf_titles=None):
    """点开卡片 → 点「N购买」 → 确认。返回是否买到。

    给了 must_names / must_items 就先核对详情：OCR 对 44x20 的卡片小标题很不准
    （实测把「张郃」读成「张部」、「洛神泪」读成「洛神汨」），详情弹窗里的字大得多，
    读准了才掏钱。信物核对的是信物名（商店货架上只写物品名，不写武将名）。
    shelf_titles 传当前货架标题，用来把背景残留的那份名字剔掉。
    """
    cx = box[0] + box[2] // 2
    cy = box[1] + box[3] // 2 + 80   # 标题往下一点正好是卡面中心（行囊/武将牌都验证过）
    context.tasker.controller.post_click(*_jitter_pt((cx, cy))).wait()
    time.sleep(_jitter(1.2))
    items = _all_ocr(context)
    items = _shop_clear_update_popup(context, items)
    buy = next(
        ((t, b) for t, b in items if "购买" in t and any(c.isdigit() for c in t)), None
    ) or next(((t, b) for t, b in items if "购买" in t), None)
    if not buy:
        # 没弹出购买框（可能是已售罄/点了空白）：把弹窗关掉别挡住后面的
        _shop_close_popup(context, items)
        print(f"[ShopBuy] @({cx},{cy}) 没出现购买按钮，跳过")
        return False
    if must_names is not None or must_items is not None:
        # 先看「限购:1」后面那个名字（最准），不行再用整屏文本兜底
        detail_name = _shop_detail_name(items)
        hit = ""
        if detail_name:
            if detail_name in (must_items or []):
                hit = detail_name
            else:
                owner_of = _shop_xinwu_owner(detail_name)
                if owner_of and any(owner_of == n or (n and (owner_of in n or n in owner_of))
                                    for n in (must_names or [])):
                    hit = detail_name
        owner = None
        if not hit:
            text = _shop_detail_text(items, shelf_titles)
            owner = next((n for n in (must_names or []) if n and n in text), None)
            item_hit = next((x for x in (must_items or []) if x and x in text), None)
            hit = item_hit or ""
            if not owner and not hit:
                print(f"[ShopBuy] 「{box}」详情是「{detail_name or '读不出'}」，不是名单信物，不买")
                _shop_close_popup(context, items)
                return False
        print(f"[ShopBuy] 详情确认：{hit or owner}")
    cx2, cy2 = _click_box(context, buy[1])
    print(f"[ShopBuy] 购买 {buy[0]} @({cx2},{cy2})")
    time.sleep(_jitter(1.3))
    for _ in range(2):
        now_items = _all_ocr(context)
        now_items = _shop_clear_update_popup(context, now_items)
        hit = next(((t, b) for t, b in now_items if "确定" in t or "确认" in t), None)
        if not hit:
            break
        _click_box(context, hit[1])
        time.sleep(_jitter(1.0))
    return True


@AgentServer.custom_action("handle_shop_priority")
class HandleShopPriority(CustomAction):
    """商店买信物名单武将的信物（只买信物，不买武将牌）。买完货架会补货，所以循环看。

    2026-12-26 04:42 用户口径：商店只按信物名单 cat1_list 买，驰援名单 cat2_list
    不再顺带买信物（龙且只在 cat2_list 里，却导致商店买了「将印」；买完整理背包
    又只查 cat1_list，口径前后不一致）。注意不能用 _shop_names(..., "")，
    空串会回退到 CAT2_DEFAULT 默认驰援名单，必须只解析 cat1_list。
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        params = _param_dict(argv)
        names = list(dict.fromkeys(n for n in _parse_list(params.get("cat1_list", ""), CAT1_DEFAULT) if n))
        if not names:
            return True
        items = _wait_shop(context)
        if not items:
            print("[ShopBuy] 没截到图，跳过")
            return True
        items = _shop_clear_update_popup(context, items)
        if _has_popup(items):
            return True

        # 名单武将对应的信物名（洛神泪→甄姬、太平要术→张角）
        want = []
        for item, hero in XINWU_OWNER.items():
            if _in_names(hero, names):
                want.append(item)
        # 常买件（草鞋）与名单无关，永远都要
        for item in SHOP_ALWAYS_BUY:
            if item not in want:
                want.append(item)
        print(f"[ShopBuy] 信物名单 {len(names)} 人 → 要买的信物 {len(want)} 种：{'、'.join(want)}"
              f"（含常买 {'、'.join(SHOP_ALWAYS_BUY)}）")
        titles = [
            (t, b)
            for t, b in items
            if re.fullmatch(r"[\u4e00-\u9fa5《》]{2,5}", (t or "").replace(" ", ""))
            and SHOP_CARD_Y[0] <= b[1] <= SHOP_CARD_Y[1]
        ]
        print(f"[ShopBuy] 货架候选: "
              f"{'、'.join(f'{t}@({b[0]},{b[1]})' for t, b in titles) or '无'}")

        bought = []      # 真买到的
        tried = []       # 点开过、但没买成的卡（别反复点）
        skipped_hero = [t for t, _b in titles if _shop_is_hero_card(t, names)]
        if skipped_hero:
            print(f"[ShopBuy] {'、'.join(skipped_hero)} 是武将牌，不买")

        # 买一张 → 货架补货 → 再看一轮。最多 5 轮，防止在补货里空转。
        for rnd in range(5):
            shelf = {(t or "").replace(" ", "").strip() for t, _b in titles}
            targets = _shop_targets(items, names)
            cand = next(((o, it, b) for o, it, b, _i in targets
                         if it not in bought and it not in tried), None)
            if cand:
                owner, item_name, box = cand
                plain = item_name.replace(" ", "").strip()
                is_always = any(w and (w in plain or plain in w) for w in SHOP_ALWAYS_BUY) or owner == "常买"
                if is_always:
                    print(f"[ShopBuy] 「{item_name}」是常买信物，点开买")
                else:
                    print(f"[ShopBuy] 「{item_name}」是 {owner} 的信物，点开买")
                if _buy_shop_card(context, box, must_items=[item_name], shelf_titles=shelf):
                    bought.append(item_name)
                    if is_always:
                        # 买完就排队丢仓库（草鞋便宜，占着背包没意义）
                        _stash_force_add(plain)
                        print(f"[ShopBuy] 「{plain}」已标记：回地图页移入仓库")
                    elif owner and owner != "常买":
                        # 2026-11-01 用户口径：买了指定的信物也要回背包确认一遍
                        _mark_xinwu_stash(owner, params.get("cat1_list", ""))
                else:
                    tried.append(item_name)
                    print(f"[ShopBuy] 「{item_name}」没买成，跳过它继续看别的")
            else:
                # 精确匹配不到，也不代表真没货：小标题常被认错一个字。
                # 点开「像信物」的卡看详情（字大读得准），详情里有名单信物就买。
                rest = [c for c in _shop_lookalikes(items, names, want)
                        if c[0] not in bought and c[0] not in tried]
                if not rest:
                    break
                if len(tried) >= 2:
                    print("[ShopBuy] 已经点开两张都不是，不再瞎点")
                    break
                cand_text, cand_box = rest[0]
                print(f"[ShopBuy] 「{cand_text}」没对上信物名，点开确认一下")
                if _buy_shop_card(context, cand_box, must_items=want, shelf_titles=shelf):
                    bought.append(cand_text)
                    _o = _shop_xinwu_owner(cand_text)
                    if _o and _o != "常买":
                        _mark_xinwu_stash(_o, params.get("cat1_list", ""))
                else:
                    tried.append(cand_text)
                    continue

            items = _all_ocr(context)
            if not items and rnd < 1:
                items = _wait_shop(context)
            items = _shop_clear_update_popup(context, items)
            if items and not any(m in " ".join(t for t, _ in items) for m in SHOP_MARKS):
                print("[ShopBuy] 不在商店了，收手")
                break
            titles = [
                (t, b)
                for t, b in items
                if re.fullmatch(r"[\u4e00-\u9fa5《》]{2,5}", (t or "").replace(" ", ""))
                and SHOP_CARD_Y[0] <= b[1] <= SHOP_CARD_Y[1]
            ]
            print(f"[ShopBuy] 货架补货了，再看一轮（已买 {'、'.join(bought) or '无'}）")

        tail = f"，点开确认过 {'、'.join(tried)}（没买）" if tried else ""
        print(f"[ShopBuy] 结束，买了 {'、'.join(bought) if bought else '无（名单信物没货）'}{tail}")
        _shop_close_popup(context)      # 别把详情弹窗留给后面的买行囊
        return True


# ============ 关店：小铺子 → 地图（v2.5.2 自己点、自己复核，不再交给 pipeline） ============
SHOP_EXIT_BTN = (1227, 91)          # 小铺子右上角的关闭（金色叶形图标）
SHOP_EXIT_CONFIRM = (549, 461)      # 「是否结束购买？」弹窗里的「确认」

# ---- 武将详情面板（v2.9.70）----
# 实机事故 2026-12-05 02:00：巴清小铺子第二遍点行囊卡时货架补货错位，点开了武将牌详情，
# 详情面板整屏盖住地图，顶部那排「战斗·商店·事件·休息·武将·伙伴」全被遮住 →
# 「继续战斗」认不到「休息」，「购买行囊」的 next 全部不命中，41 秒后「流程未走通」。
# 这个面板的标识是右侧标题「武将技能 / 武将信息」；关闭方式是点左侧那张竖立的武将卡
# （就是地图页打开它的同一张卡，toggle 语义，实测点一次即关）。
HERO_DETAIL_MARKS = ("武将技能", "武将信息")
HERO_DETAIL_CARD = (180, 360)       # 地图页/详情页左侧的武将立绘卡（点一下 toggle 详情）


def _hero_detail_open(items):
    """屏幕上是不是「武将详情」面板（盖住地图那种）。"""
    joined = " ".join(t for t, _b in items)
    return any(m in joined for m in HERO_DETAIL_MARKS)


def _close_hero_detail(context, items=None, tries=3):
    """关掉武将详情面板，关掉返回 True。"""
    for i in range(tries):
        items = _all_ocr(context) if items is None else items
        if not _hero_detail_open(items):
            return True
        # 关面板前顺手记录一次属性（刚主动读完 5 秒内则跳过，避免重复点武将名字）
        if time.time() - _hero_attr_state.get("last_ok_ts", 0.0) >= 5.0:
            _record_hero_attrs(items, source="close_fn", context=context)
        context.tasker.controller.post_click(*_jitter_pt(HERO_DETAIL_CARD)).wait()
        time.sleep(_jitter(0.9))
        items = None
    items = _all_ocr(context) or []
    if _hero_detail_open(items):
        context.tasker.controller.post_click(*_jitter_pt((1250, 645))).wait()
        time.sleep(_jitter(0.7))
        items = _all_ocr(context) or []
        print("[HeroDetail] ⚠ 点卡片没关掉，试右侧空白/存图")
        if _hero_detail_open(items):
            _save_shot(context, "hero_detail_stuck")
    return not _hero_detail_open(items or [])


def _shop_exit_to_map(context, rounds=6):
    """买完东西后自己把店铺关掉、把「是否结束购买？」点确认，直到回到地图。

    实机踩坑（2026-10-31 19:26）：小铺子点右上角关闭会弹「是否结束购买？」，
    卡片动画还没落帧的时候点「确认」会被吞掉。这时 pipeline 的「退出提示」节点
    只认一次「确认」，点空之后画面上已经没有「确认」可认，节点再也匹配不上，
    整条链路就卡在「退出提示」，20 秒后报「流程未走通」。
    所以这里自己点、自己复核：读得到「结束购买」就点确认，读得到店名就点关闭，
    两样都没有说明已经回地图，直接返回。
    """
    for _ in range(rounds):
        items = _all_ocr(context) or []
        if _has_popup(items):
            print("[ShopBag] 关店：先关掉挡住商店的资源更新提示")
            _shop_clear_update_popup(context, items)
            continue
        joined = " ".join(t for t, _b in items)
        if "结束购买" in joined:
            context.tasker.controller.post_click(*_jitter_pt(SHOP_EXIT_CONFIRM)).wait()
            print("[ShopBag] 关店：点「确认」")
            time.sleep(_jitter(1.0))
            continue
        if _shop_popup_open(items):
            print("[ShopBag] 关店：先把残留详情弹窗关掉")
            _shop_close_popup(context, items)
            time.sleep(_jitter(0.6))
            continue
        if any(m in joined for m in SHOP_MARKS):
            context.tasker.controller.post_click(*_jitter_pt(SHOP_EXIT_BTN)).wait()
            print("[ShopBag] 关店：点右上角关闭")
            time.sleep(_jitter(1.0))
            continue
        if _hero_detail_open(items):
            print("[ShopBag] 关店：先关武将详情面板")
            _close_hero_detail(context, items)
            time.sleep(_jitter(0.5))
            continue
        print("[ShopBag] 关店：已经回到地图")
        return True
    print("[ShopBag] 关店没走通，按返回键兜底")
    context.tasker.controller.post_press_key(4).wait()
    time.sleep(_jitter(0.8))
    items = _all_ocr(context) or []
    joined = " ".join(t for t, _b in items)
    # 返回键后若还卡着「是否结束购买？」或商店门面，再来一轮确认/关闭，别把死画面留给 pipeline
    if "结束购买" in joined:
        context.tasker.controller.post_click(*_jitter_pt(SHOP_EXIT_CONFIRM)).wait()
        print("[ShopBag] 关店兜底：点「确认」")
        time.sleep(_jitter(1.0))
    elif any(m in joined for m in SHOP_MARKS):
        print("[ShopBag] ⚠ 还在小铺子里，存图看现场")
        _save_shot(context, "shop_exit_stuck")
    return True


# 商店：买行囊（背包格 +1）
@AgentServer.custom_action("handle_shop_bag")
class HandleShopBag(CustomAction):
    """买行囊。买完货架会补一个新的行囊出来（用户实测：买完又刷了一个），所以循环买。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        items = _wait_shop(context)
        if not items:
            print("[ShopBag] 没截到图，跳过")
            return True
        items = _shop_clear_update_popup(context, items)
        if _has_popup(items):
            print("[ShopBag] 更新提示未清掉，先不买行囊，交回流程")
            return True
        print("[ShopBag] 屏幕文字: " + " | ".join(t for t, _ in items)[:300])
        # 上一个动作（买信物）可能留着详情弹窗挡住整屏，先关掉再找行囊
        _shop_close_popup(context)
        items = _all_ocr(context) or items

        global _last_money
        # 买信物会先花钱，进店时留的 _last_money 已过期 → 进店和每次购买后都现读一次，
        # 免得拿着旧余额连点行囊（点不开还以为货架有问题）。
        live = _read_money(context)
        if live is not None:
            _last_money = live
        budget = live if live is not None else _last_money
        if budget is not None and budget < SHOP_MIN_MONEY:
            print(f"[ShopBag] 太平百钱只有 {budget}（< {SHOP_MIN_MONEY}），不买行囊")
            return True

        bought = 0
        for rnd in range(4):
            if budget is not None and budget < SHOP_MIN_MONEY:
                print(f"[ShopBag] 太平百钱剩 {budget}（< {SHOP_MIN_MONEY}），不再买")
                break
            bag = next(((t, b) for t, b in items if (t or "").strip() == "行囊"), None)
            if not bag:
                print("[ShopBag] 没看到行囊，跳过")
                break
            # 行囊卡上贴着「售罄」就别再点了（点开也没购买按钮，白等两秒）
            sold = next(((t, b) for t, b in items if "售罄" in (t or "")), None)
            if sold and abs(sold[1][0] - bag[1][0]) < 160 and abs(sold[1][1] - bag[1][1]) < 160:
                print("[ShopBag] 行囊已售罄，不买了")
                break

            bx = bag[1]
            # 点卡片本体（标题下方 70px），避免只点到标题文字
            cx = bx[0] + bx[2] // 2
            cy = bx[1] + bx[3] // 2 + 70
            context.tasker.controller.post_click(*_jitter_pt((cx, cy))).wait()
            print(f"[ShopBag] 点开行囊 @({cx},{cy})")
            time.sleep(_jitter(1.3))

            items2 = _all_ocr(context)
            # 优先带价格的购买按钮（如「27购买」），避免点到弹窗标题「购买」
            buy = next(
                ((t, b) for t, b in items2 if "购买" in t and any(c.isdigit() for c in t)),
                None,
            ) or next(((t, b) for t, b in items2 if "购买" in t), None)

            if not buy:
                print("[ShopBag] 没出现购买按钮，关掉弹窗")
                # 之前只点 X，实测有的弹窗只有「取消」没 X，结果弹窗留在屏上，
                # 后面退出商店时干扰 OCR，退出确认框的「确认」点不到 → 卡死在退出提示。
                # 改用健壮的 _shop_close_popup（X / 取消 / 返回键三轮兜底）。
                _shop_close_popup(context, items2)
                break

            price = 30
            m_price = re.search(r"(\d+)", buy[0])
            if m_price:
                price = int(m_price.group(1))

            cx2, cy2 = _click_box(context, buy[1])
            print(f"[ShopBag] 购买 {buy[0]} @({cx2},{cy2})")
            time.sleep(_jitter(1.3))

            for _ in range(2):
                now_items = _all_ocr(context)
                now_items = _shop_clear_update_popup(context, now_items)
                hit = next(
                    ((t3, b3) for t3, b3 in now_items if "确定" in t3 or "确认" in t3),
                    None,
                )
                if not hit:
                    break
                _click_box(context, hit[1])
                print(f"[ShopBag] 确认 {hit[0]}")
                time.sleep(_jitter(1.0))

            bought += 1
            if budget is not None:
                budget -= price
            print(f"[ShopBag] 买到第 {bought} 个行囊（花 {price}，剩 {budget}），看货架有没有补货")
            live = _read_money(context)
            if live is not None:
                _last_money, budget = live, live
            items = _all_ocr(context)
            if not items or not any(m in " ".join(t for t, _ in items) for m in SHOP_MARKS):
                print("[ShopBag] 不在商店了，收手")
                break

        print(f"[ShopBag] 结束，共买 {bought} 个行囊")
        _shop_exit_to_map(context)      # 自己关店回地图，别留给 pipeline 的退出提示节点
        return True


# ==================== 「武将信息」面板属性记录 ====================
# 面板依据：右上角标题「武将信息」（OCR 实测逻辑框 [1053,129,104,24]）+ 右栏固定 8 行标签。
# 右栏标签列 x≈1038、数值列 x≈1132~1161，行距约 23.5px；速度会显示成「+8+2↑」（基础加成+额外增益）。
HERO_ATTR_FILE = os.path.normpath(os.path.join(CONFIG_DIR, "..", "resource", "hero_attr_record.json"))
HERO_ATTR_PANEL_MARK = "武将信息"
HERO_ATTR_LABELS = ("速度", "初始手牌", "摸牌", "手牌上限", "体力上限", "杀的伤害", "战法增伤", "出杀次数")
HERO_ATTR_PANEL_ROI = (1020, 115, 200, 255)     # 右栏整块（标题 + 8 行标签与数值）
HERO_ATTR_NAME_ROI = (255, 175, 55, 90)         # 左侧竖立武将卡名条（如 吕布）
HERO_ATTR_MAX_HISTORY = 200                     # 落盘历史最多保留条数（数值有变化才追加）
_hero_attr_state = {"latest": None, "last_sig": None, "last_write": 0.0, "last_try": 0.0,
                    "floor1_done": False}


def _parse_hero_attrs(items):
    """解析「武将信息」面板 8 项属性，返回 {标签: {"value","change","raw"} 或 None}。

    防误判：必须同时含标题「武将信息」且右栏至少认出 5 个固定行标签才认为是该面板。
    每行数值取该行标签中心 y 上下 11px 内、x∈[1120,1215] 的数字文本（兼容「标签+数值」合并框）。
    """
    items = items or []
    joined = " ".join((t or "") for t, _b in items)
    if HERO_ATTR_PANEL_MARK not in joined:
        return None
    label_boxes = {}
    for text, box in items:
        t = (text or "").replace(" ", "").strip()
        if not t or box is None:
            continue
        bx, by, bw, bh = box
        cx, cy = bx + bw / 2.0, by + bh / 2.0
        if not (1015 <= cx <= 1135 and 155 <= cy <= 370):
            continue
        for label in HERO_ATTR_LABELS:
            if t == label or (t.startswith(label) and len(t) <= len(label) + 9):
                label_boxes.setdefault(label, []).append((cy, box))
    if len(label_boxes) < 5:
        return None

    def parse_val_text(raw):
        # 「+8+2↑」含义（用户 2026-12-24 明确）：+8 是加完后的当前总属性（之前是 +6），
        # 后面「+2↑」只是本次涨了多少的提示箭头，不能再叠加到 +8 上！
        nums = re.findall(r"[+-]?\d+", raw or "")
        if not nums:
            return None
        val = int(nums[0])
        change = int(nums[1]) if len(nums) >= 2 else 0
        return {"value": val, "change": change, "raw": raw}

    out = {}
    for label in HERO_ATTR_LABELS:
        cands = label_boxes.get(label)
        if not cands:
            out[label] = None
            continue
        cands.sort(key=lambda p: p[0])
        lbox = cands[0][1]
        lcy = lbox[1] + lbox[3] / 2.0
        # 优先读数值列独立框
        vbest = None
        for text, box in items:
            if box is None:
                continue
            vx, vy, vw, vh = box
            vcy = vy + vh / 2.0
            # 数值变长（如「+37+1↑」）时 OCR 框起点可能左移到 1110 左右，放宽到 1110~1230
            if not (1110 <= vx <= 1230) or abs(vcy - lcy) > 12:
                continue
            parsed = parse_val_text(text)
            if parsed is not None:
                score = abs(vcy - lcy)
                if vbest is None or score < vbest[0]:
                    vbest = (score, parsed)
        if vbest is not None:
            out[label] = vbest[1]
            continue
        # 兜底：标签与数值被 OCR 合并成一个框（如「速度+8+2↑」），不限定同一个 box 对象
        merged_text = None
        for text, box in items:
            t = (text or "").replace(" ", "").strip()
            if not box or not t.startswith(label):
                continue
            bx, by, bw, bh = box
            if abs((by + bh / 2.0) - lcy) > 12 or bx > 1140:
                continue
            tail = t[len(label):]
            if re.search(r"\d", tail):
                merged_text = tail
                break
        out[label] = parse_val_text(merged_text) if merged_text else None

    # 行位置兜底：属性变化动画/↑高亮期间「体力上限」这一行的标签或数值可能偶发漏读；
    # 8 行顺序与行距固定，按已识别标签的 y 线性拟合定位缺失行，再在同行带内找数字框补值。
    known = []
    for label in HERO_ATTR_LABELS:
        cands = label_boxes.get(label)
        if cands:
            lb = sorted(cands, key=lambda p: p[0])[0][1]
            known.append((HERO_ATTR_LABELS.index(label), lb[1] + lb[3] / 2.0))
    if len(known) >= 2:
        (i0, y0), (i1, y1) = known[0], known[-1]
        step = (y1 - y0) / float(i1 - i0) if i1 != i0 else 24.0
        for idx, label in enumerate(HERO_ATTR_LABELS):
            v = out.get(label)
            if isinstance(v, dict) and isinstance(v.get("value"), (int, float)):
                continue
            cands = label_boxes.get(label)
            if cands:
                lb = sorted(cands, key=lambda p: p[0])[0][1]
                lcy = lb[1] + lb[3] / 2.0
            else:
                lcy = y0 + (idx - i0) * step
            best = None
            for text, box in items:
                if box is None:
                    continue
                vx, vy, vw, vh = box
                vcy = vy + vh / 2.0
                if not (1110 <= vx <= 1230) or abs(vcy - lcy) > 13:
                    continue
                parsed = parse_val_text(text)
                if parsed is None:
                    continue
                score = abs(vcy - lcy)
                if best is None or score < best[0]:
                    best = (score, parsed)
            if best:
                out[label] = best[1]
    return out


def _hero_attr_name_from(items):
    """从左卡名条 OCR 片段拼武将名（拼不出返回 None，不影响属性记录）。"""
    parts = []
    for text, box in (items or []):
        if box is None:
            continue
        t = (text or "").replace(" ", "").strip()
        if not t or any(k in t for k in ("东汉", "西汉", "三国", "群", "魏", "蜀", "吴")):
            continue
        x, y, w, h = box
        cx, cy = x + w / 2.0, y + h / 2.0
        if 255 <= cx <= 312 and 175 <= cy <= 265:
            parts.append((cy, y, re.sub(r"[^一-龥]", "", t)))
    parts.sort(key=lambda p: (round(p[0] / 20), p[1]))
    name = "".join(p[2] for p in parts)
    return name if 2 <= len(name) <= 4 else None


def _attr_record_floor(items, context=None):
    """取记录属性时的当前地图层数：优先本帧 OCR（左卡「当前挑战：N层」），其次层数缓存/主动 OCR。"""
    for t, b in (items or []):
        if b is None:
            continue
        bx, by, bw, bh = b
        cx, cy = bx + bw / 2.0, by + bh / 2.0
        if not (95 <= cx <= 365 and 160 <= cy <= 225):
            continue
        m = re.search(r"(\d{1,3})\s*层", t or "")
        if m:
            v = int(m.group(1))
            if 1 <= v <= 999:
                try:
                    _record_floor(v)
                except Exception:
                    pass
                return v
    try:
        f, _age = _cached_map_floor()
        if f is not None:
            return f
    except Exception:
        pass
    if context is not None:
        try:
            return _read_floor(context)
        except Exception:
            pass
    return None


HERO_ATTR_NAME_CLICK_DEFAULT = (282, 221)     # 面板左侧大武将卡红底名字（吕y≈200/布y≈242）中心，点它才显示8项属性
HERO_ATTR_REREAD_TRIES = 4                    # 漏读时点武将名字重读的最大次数
HERO_ATTR_REREAD_GAP = 6.0                    # 非首次第1层时，两轮「点名字重读」之间的最小间隔（秒）


def _hero_name_click_pt(name_items):
    """从名字条 OCR 片段里找武将名字中心坐标，找不到用 HERO_ATTR_NAME_CLICK_DEFAULT。"""
    pts = []
    for t, b in (name_items or []):
        if b is None or not t:
            continue
        clean = re.sub(r"[^一-龥]", "", t)
        if not clean or any(k in clean for k in ("东汉", "西汉", "三国", "群", "魏", "蜀", "吴")):
            continue
        bx, by, bw, bh = b
        cx, cy = bx + bw / 2.0, by + bh / 2.0
        if 250 <= cx <= 315 and 180 <= cy <= 265:
            pts.append((cx, cy))
    if pts:
        return int(sum(p[0] for p in pts) / len(pts)), int(sum(p[1] for p in pts) / len(pts))
    return HERO_ATTR_NAME_CLICK_DEFAULT


def _attrs_missing_labels(attrs):
    return [k for k in HERO_ATTR_LABELS
            if not isinstance(attrs.get(k), dict) or not isinstance(attrs[k].get("value"), (int, float))]


def _reread_hero_attrs_zoom(context):
    """抓新帧并对右栏属性区 2 倍放大 OCR（返回 roi_items, name_items）。"""
    img = _grab(context)
    if img is None:
        return None, None
    try:
        roi_items = _ocr_crop_on_frame(context, img, HERO_ATTR_PANEL_ROI, zoom_h=510)
        name_items = _ocr_crop_on_frame(context, img, HERO_ATTR_NAME_ROI, zoom_h=360)
        return roi_items, name_items
    except Exception as e:
        print(f"[AttrRecord] 重读属性 OCR 异常: {e}")
        return None, None


HERO_ATTR_ROW_BASE_Y = 179     # 右栏第 1 行「速度」中心 y（box 顶 167 + 高 25/2）
HERO_ATTR_ROW_STEP_Y = 24      # 8 行中心等距：179,203,227,251,275,299,323,347


def _reread_attr_rows_zoom(context, missing):
    """属性变化面板不点名字时，对漏读行做 3 倍局部放大 OCR 补读，返回 [(label, parsed)]。"""
    img = _grab(context)
    if img is None or not missing:
        return []
    out = []
    for label in missing:
        if label not in HERO_ATTR_LABELS:
            continue
        cy = HERO_ATTR_ROW_BASE_Y + HERO_ATTR_LABELS.index(label) * HERO_ATTR_ROW_STEP_Y
        roi = (1015, max(0, int(cy - 16)), 215, 32)
        try:
            items = _ocr_crop_on_frame(context, img, roi, zoom_h=96)
        except Exception as e:
            print(f"[AttrRecord] 单行放大补读 {label} 异常: {e}")
            continue
        for t, b in items or []:
            if not b or not (1105 <= b[0] <= 1230):
                continue
            nums = re.findall(r"[+-]?\d+", t or "")
            if nums:
                out.append((label, {"value": int(nums[0]),
                                    "change": int(nums[1]) if len(nums) >= 2 else 0,
                                    "raw": t}))
                break
    return out


def _record_hero_attrs(items, source="panel", extra_items=None, context=None, allow_name_click=True):
    """识别「武将信息」面板并记录速度等 8 项属性：更新内存缓存 + 落盘 JSON + 打日志。

    非该面板返回 None；返回本次记录 dict（values 为当前实际总加成值，change 仅为界面箭头提示变化量）。
    - 缺项时不记「?」、不借旧值：点击武将名字让面板显示武将属性，重新放大 OCR，最多重试 4 次；
      仍读不齐则本次不写盘、不覆盖 latest（保留上一次完整记录）。
      allow_name_click=False 时（属性变化面板可直接读全 8 项）不点名字，只读不写脏数据。
    - 当前层数 == 1（新一局开局）时重新干净记录：强制覆盖 latest、追加 history 并立即生效到速度筛选。
    """
    if not _speed_feature_enabled():
        return None
    attrs = _parse_hero_attrs(items)
    if attrs is None:
        return None
    now = time.time()
    hero = _hero_attr_name_from((items or []) + (extra_items or []))

    floor = _attr_record_floor(items, context)
    if floor is not None and floor != 1:
        # 离开第 1 层后重新布防：下次新开一局回到第 1 层再次触发重记
        _hero_attr_state["floor1_done"] = False
    first_floor1 = bool(floor == 1 and not _hero_attr_state.get("floor1_done"))

    # 第 1 层重记或存在漏读项时：先点面板左侧武将名字显示 8 项属性 → 放大重读（8 项全部读齐才允许写盘）
    missing = _attrs_missing_labels(attrs)
    if missing and now - _hero_attr_state.get("last_miss_diag", 0.0) >= 10.0:
        _hero_attr_state["last_miss_diag"] = now
        diag = [(t, b[1] + b[3] // 2) for t, b in (items or []) if b and b[0] >= 1015]
        print(f"[AttrRecord] 漏读 {missing}，右栏OCR={diag}")
    need_click_read = allow_name_click and context is not None and (floor == 1 or bool(missing))
    if missing and context is not None and not need_click_read:
        # 属性变化面板可直接读：漏读时只对缺项行做 3× 局部放大补读，不点武将名字
        for k, v in _reread_attr_rows_zoom(context, missing):
            attrs[k] = v
        missing = _attrs_missing_labels(attrs)
    if need_click_read:
        last_burst = _hero_attr_state.get("last_reread_burst", 0.0)
        if floor == 1 or now - last_burst >= HERO_ATTR_REREAD_GAP:
            _hero_attr_state["last_reread_burst"] = now
            click_pt = _hero_name_click_pt(extra_items)
            for attempt in range(1, HERO_ATTR_REREAD_TRIES + 1):
                if _stopping():
                    break
                why = "第1层点名字显示属性" if (floor == 1 and not missing) else f"漏读 {missing} 点名字补读"
                print(f"[AttrRecord] {why}：点面板左侧武将名字 {click_pt}（第{attempt}次）")
                try:
                    context.tasker.controller.post_click(*_jitter_pt(click_pt)).wait()
                except Exception as e:
                    print(f"[AttrRecord] 点武将名字失败: {e}")
                time.sleep(_jitter(1.2))
                roi_items, name_items = _reread_hero_attrs_zoom(context)
                new_attrs = _parse_hero_attrs(roi_items or [])
                if new_attrs is not None:
                    for k, v in new_attrs.items():
                        if isinstance(v, dict) and isinstance(v.get("value"), (int, float)):
                            attrs[k] = v
                if name_items and not hero:
                    hero = _hero_attr_name_from(name_items) or hero
                if name_items:
                    click_pt = _hero_name_click_pt(name_items)
                missing = _attrs_missing_labels(attrs)
                if not missing and floor != 1:
                    break
                # 第 1 层点完第 1 次后 8 项已齐即可收工；若还不齐继续点最多 4 次
                if not missing and floor == 1 and attempt >= 1:
                    break

    missing = _attrs_missing_labels(attrs)
    partial = False
    if missing:
        # 第 1 层干净重记要求 8 项全齐（不污染新局）；速度本身漏读时也无法更新速度守卫，整条不写。
        # 其余场景（如体力上限漏读但速度已读到）做部分记录：只覆盖读到的项，不写 ?/null，
        # 未读到的项沿用上次有效值，确保速度等关键属性不会因单项漏读被整条丢弃。
        if floor == 1 or "速度" in missing:
            print(f"[AttrRecord] ⚠ 仍缺 {missing}，本次不记录（不写 ?、不覆盖原 latest）")
            return None
        partial = True
        prev_latest = _hero_attr_state.get("latest") or {}
        base_attrs = dict(prev_latest.get("attrs") or {})
        base_values = dict(prev_latest.get("values") or {})
        for k in HERO_ATTR_LABELS:
            if isinstance(attrs.get(k), dict) and isinstance(attrs[k].get("value"), (int, float)):
                base_attrs[k] = attrs[k]
                base_values[k] = attrs[k]["value"]
        attrs = base_attrs
        print(f"[AttrRecord] 部分记录：漏读 {missing}，已更新读到项"
              f"（速度={base_values.get('速度')}，其余未读项沿用上次有效值，不写 ?）")

    if floor == 1:
        _hero_attr_state["floor1_done"] = True
    if not hero:
        prev_latest = _hero_attr_state.get("latest") or {}
        hero = prev_latest.get("hero") or ""

    valid = lambda k: isinstance(attrs.get(k), dict) and isinstance(attrs[k].get("value"), (int, float))
    sig = tuple((k, attrs[k]["value"], attrs[k]["change"]) if valid(k) else (k, None, None)
                for k in HERO_ATTR_LABELS)
    rec = {
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ts": round(now, 3),
        "hero": hero,
        "source": source,
        "floor": floor,
        "attrs": attrs,
        "values": {k: attrs[k]["value"] for k in HERO_ATTR_LABELS if valid(k)},
    }
    if partial:
        rec["partial"] = True
        rec["missing_labels"] = missing
    force_reset_rec = source in ("after_reset", "attr_change", "xiaohe_drop")
    if first_floor1:
        rec["re_record_floor1"] = True
    if source == "after_reset":
        rec["after_reset"] = True
    if source == "xiaohe_drop":
        rec["xiaohe_drop"] = True
    if source == "attr_change":
        rec["attr_change"] = True
    changed = sig != _hero_attr_state.get("last_sig")
    _hero_attr_state["latest"] = rec

    # 写盘节流：数值变化立即写；第 1 层首次重记或归零后主动重记无条件写；数值没变最多每 30 秒刷新一次 latest
    if changed or first_floor1 or force_reset_rec or now - _hero_attr_state.get("last_write", 0.0) >= 30.0:
        try:
            bank = {"latest": rec, "history": []}
            if os.path.exists(HERO_ATTR_FILE):
                try:
                    with open(HERO_ATTR_FILE, "r", encoding="utf-8") as f:
                        old = json.load(f)
                    if isinstance(old, dict) and isinstance(old.get("history"), list):
                        bank["history"] = old["history"]
                except Exception:
                    pass
            bank["latest"] = rec
            hist = bank["history"]
            # 与上一条历史数值完全相同则只在 latest 刷新，不重复堆历史（第 1 层首次重记除外）
            last_h_sig = None
            if hist:
                la = hist[-1].get("attrs") or {}
                last_h_sig = tuple((k, la[k]["value"], la[k]["change"]) if la.get(k) else (k, None, None)
                                   for k in HERO_ATTR_LABELS)
            if last_h_sig != sig or first_floor1 or (force_reset_rec and not partial):
                hist.append(rec)
            bank["history"] = hist[-HERO_ATTR_MAX_HISTORY:]
            with open(HERO_ATTR_FILE, "w", encoding="utf-8") as f:
                json.dump(bank, f, ensure_ascii=False, indent=2)
            _hero_attr_state["last_write"] = now
        except Exception as e:
            print(f"[AttrRecord] 写属性记录文件失败: {e}")
        _hero_attr_state["last_sig"] = sig

    _hero_attr_state["last_ok_ts"] = now
    # 属性记录更新后立刻让速度筛选缓存失效，下一帧就用新速度
    rsc = globals().get("_recorded_speed_cache")
    if isinstance(rsc, dict):
        rsc["ts"] = 0.0

    brief = " | ".join(f"{k}={attrs[k]['raw']}" for k in HERO_ATTR_LABELS if valid(k))
    if first_floor1:
        print(f"[AttrRecord] ★ 当前第 1 层，重新记录武将属性：{brief}")
    else:
        fl_txt = f"第{floor}层 " if floor is not None else ""
        print(f"[AttrRecord] {fl_txt}{('武将「' + hero + '」') if hero else ''}记录({source})：{brief}")
    return rec


def _cached_hero_attrs():
    """取最近一次记录到的武将属性缓存（无则 None），供后续条件分支调用。"""
    return _hero_attr_state.get("latest")


def _sample_hero_attrs(context, img):
    """地图主页循环顺带检测：屏幕上若开着「武将信息」属性面板就记录（2 秒节流，复用当前帧）。"""
    if not _speed_feature_enabled():
        return
    now = time.time()
    if now - _hero_attr_state.get("last_try", 0.0) < 2.0:
        return
    _hero_attr_state["last_try"] = now
    try:
        if img is None or img.shape[0] != 720 or img.shape[1] != 1280:
            return
        roi_items = _ocr_crop_on_frame(context, img, HERO_ATTR_PANEL_ROI, zoom_h=510)
        if not roi_items or not any(HERO_ATTR_PANEL_MARK in t for t, _b in roi_items):
            return
        # 属性面板确认存在后，再补读左卡武将名（仅读小块，开销很小）
        name_items = _ocr_crop_on_frame(context, img, HERO_ATTR_NAME_ROI, zoom_h=360)
        _record_hero_attrs(roi_items, source="map_loop", extra_items=name_items, context=context)
    except Exception as e:
        print(f"[AttrRecord] 主页采样异常: {e}")


@AgentServer.custom_recognition("probe_attr_resample")
class ProbeAttrResample(CustomRecognition):
    """回到地图主循环时命中：战斗计数归零后待重记，或吕布保 3 格挪出信物后（持有萧何信物）待重记。"""

    def analyze(self, context: Context, argv):
        if _stopping():
            return None
        if not _speed_switch_sync(_param_dict(argv)):
            # 识别速度关闭：不再挂起/重记武将属性
            _attr_resample_after_reset["pending"] = False
            _xiaohe_resample["pending"] = False
            return None
        now = time.time()
        st = _attr_resample_after_reset
        xh = _xiaohe_resample
        reset_due = bool(st.get("pending")) and now - st.get("last_try", 0.0) >= 6.0
        xh_due = bool(xh.get("pending")) and now - xh.get("last_try", 0.0) >= 6.0
        if not (reset_due or xh_due):
            return None
        if not _on_map_page(context):
            return None
        return [1, 1, 1, 1]


@AgentServer.custom_action("sample_hero_attr_after_reset")
class SampleHeroAttrAfterReset(CustomAction):
    """战斗计数归零后：主动打开武将信息面板 → 点左侧武将名字 → 读全 8 项属性 → 关闭面板回地图。"""

    MAX_TRIES = 5

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        st = _attr_resample_after_reset
        xh = _xiaohe_resample
        do_reset = bool(st.get("pending"))
        do_xh = bool(xh.get("pending"))
        if not (do_reset or do_xh):
            return True
        if not _speed_feature_enabled():
            return True
        now = time.time()
        try:
            if not _on_map_page(context):
                print("[AttrResample] 当前不在地图页，本次先不开面板（保留待重记标记且不消耗重试次数）")
                if do_xh:
                    _xiaohe_anomaly_shot(context, "not_map_before_resample",
                                         "保3格后准备重记速度时画面不在地图页（可能弹出了异常界面）")
                    xh["last_try"] = now   # 仅节流，不增加 tries
                return True
            for item, flag in ((st, do_reset), (xh, do_xh)):
                if flag:
                    item["last_try"] = now
                    item["tries"] = int(item.get("tries", 0)) + 1
            src = "xiaohe_drop" if (do_xh and not do_reset) else "after_reset"
            rec = self._sample(context, source=src)
            vals = (rec or {}).get("values") or {}
            speed_ok = rec is not None and vals.get("速度") is not None
            if do_xh and not speed_ok:
                # 关面板之前截图，保留「没读出速度」时的真实面板画面供用户判断
                _xiaohe_anomaly_shot(context, "speed_read_abnormal",
                                     f"保3格后第{xh['tries']}次重记未读到完整属性/速度（8项齐={rec is not None}）")
            closed = self._ensure_closed(context)
            if do_xh and not closed:
                _xiaohe_anomaly_shot(context, "attr_panel_close_fail", "重记完成后武将属性面板未关掉")
            if rec is not None and closed:
                st["pending"] = False
                xh["pending"] = False
                print(f"[AttrResample] ✓ 主动重记完成并已关面板回地图：武将「{rec.get('hero')}」"
                      f"速度={vals.get('速度')} 体力上限={vals.get('体力上限')} 层数={rec.get('floor')}"
                      f"（source={src}，战斗归零第{st['tries']}次/萧何第{xh['tries']}次尝试）")
                if do_xh:
                    old_sp = xh.get("old_speed")
                    new_sp = vals.get("速度")
                    cmp_txt = (f"速度变化 {old_sp} → {new_sp}" if old_sp != new_sp
                               else f"速度仍为 {new_sp}（本次挪出的信物未改变速度数值）")
                    print(f"[XiaoHe] ✓ 吕布保3格（{xh.get('reason')}）后已重记武将属性：{cmp_txt} → 立即生效到敌方速度筛选")
            else:
                print(f"[AttrResample] 本次未完整完成（8项读齐={rec is not None}，面板已关={closed}，source={src}），"
                      f"战斗归零第{st['tries']}/{self.MAX_TRIES}次 / 萧何第{xh['tries']}/{self.MAX_TRIES}次")
                if st["tries"] >= self.MAX_TRIES or not closed:
                    st["pending"] = False
                if xh["tries"] >= self.MAX_TRIES or not closed:
                    xh["pending"] = False
                if not st["pending"] and not xh["pending"]:
                    print("[AttrResample] ⚠ 多次尝试仍未完整记下属性，放弃本轮自动重记（防卡地图循环，面板交关闭节点兜底）")
            return True
        except Exception as e:
            print(f"[AttrResample] 主动重记异常: {type(e).__name__}: {e}")
            if do_xh:
                _xiaohe_anomaly_shot(context, "resample_exception", f"重记武将速度抛异常：{type(e).__name__}: {e}")
            try:
                self._ensure_closed(context)
            except Exception:
                pass
            if st["tries"] >= self.MAX_TRIES:
                st["pending"] = False
            if xh["tries"] >= self.MAX_TRIES:
                xh["pending"] = False
            return True

    def _sample(self, context, source="after_reset"):
        # 1) 打开面板（点地图左侧竖立武将立绘卡，toggle 语义）
        items = _all_ocr(context) or []
        if not _hero_detail_open(items):
            opened = False
            for _t in range(3):
                if _stopping():
                    return None
                context.tasker.controller.post_click(*_jitter_pt(HERO_DETAIL_CARD)).wait()
                time.sleep(_jitter(1.2))
                items = _all_ocr(context) or []
                if _hero_detail_open(items):
                    opened = True
                    break
            if not opened:
                print(f"[AttrResample] 点立绘卡 {HERO_DETAIL_CARD} 3 次未打开武将详情面板")
                return None

        # 2) 若停在「武将技能」页而非「武将信息」页，先切页签；再点左侧武将名字出 8 项属性
        img = _grab(context)
        roi_items = _ocr_crop_on_frame(context, img, HERO_ATTR_PANEL_ROI, zoom_h=510) if img is not None else []
        name_items = _ocr_crop_on_frame(context, img, HERO_ATTR_NAME_ROI, zoom_h=360) if img is not None else []
        joined_r = "".join(t for t, _b in (roi_items or []))
        if HERO_ATTR_PANEL_MARK not in joined_r:
            tab_hits = [(t, b) for t, b in (_all_ocr(context) or []) if HERO_ATTR_PANEL_MARK in t]
            if tab_hits:
                t0, b0 = tab_hits[0]
                cx, cy = _click_box(context, b0)
                print(f"[AttrResample] 切到「{t0}」页签 @({cx},{cy})")
                context.tasker.controller.post_click(cx, cy).wait()
                time.sleep(_jitter(0.8))

        click_pt = _hero_name_click_pt(name_items or [])
        print(f"[AttrResample] 主动点面板左侧武将名字 {click_pt} 显示 8 项属性")
        context.tasker.controller.post_click(*_jitter_pt(click_pt)).wait()
        time.sleep(_jitter(0.9))

        img = _grab(context)
        roi_items2 = _ocr_crop_on_frame(context, img, HERO_ATTR_PANEL_ROI, zoom_h=510) if img is not None else []
        name_items2 = _ocr_crop_on_frame(context, img, HERO_ATTR_NAME_ROI, zoom_h=360) if img is not None else []
        return _record_hero_attrs(roi_items2 or [], source=source,
                                 extra_items=(name_items2 or name_items or []), context=context)

    def _ensure_closed(self, context):
        items = _all_ocr(context) or []
        if not _hero_detail_open(items):
            return True
        return bool(_close_hero_detail(context, items))


@AgentServer.custom_action("record_attr_change")
class RecordAttrChange(CustomAction):
    """「属性变化」节点动作：出现武将技能/详情面板时，先切到「武将信息」→ 直接放大 OCR 读全 8 项属性写盘（不点武将名字），
    再切回原来的「武将技能」页签，并补一次原节点的底部区域点击，保持后续 next（事件确认/继续战斗等）流程不变。
    """

    CLICK_RECT = (268, 533, 780, 121)   # 原「属性变化」节点 Click target

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            if not _speed_switch_sync(_param_dict(argv)):
                # 识别速度关闭：只做原节点的普通点击关闭面板，不切页签、不 OCR 属性
                rx, ry, rw, rh = self.CLICK_RECT
                cx, cy = random.randint(rx, rx + rw), random.randint(ry, ry + rh)
                context.tasker.controller.post_click(cx, cy).wait()
                time.sleep(_jitter(0.6))
                return True
            items = _all_ocr(context) or []
            joined = " ".join(t for t, _b in items)
            if "武将技能" not in joined and HERO_ATTR_PANEL_MARK not in joined:
                print("[AttrChange] 当前未认出武将详情页签，跳过本次记录")
                return True

            # 1) 切到「武将信息」页签（放慢节奏，等面板切换动画与数值加载稳定）
            pt_info = self._tab_pt(context, HERO_ATTR_PANEL_MARK)
            if pt_info:
                context.tasker.controller.post_click(*_jitter_pt(pt_info)).wait()
                time.sleep(_jitter(1.4))
            else:
                print("[AttrChange] 没找到「武将信息」页签坐标，尝试直接读右栏")

            # 2) 属性变化面板可直接读到 8 项属性，不再点左侧武将名字（仅 OCR 名字条用于识别武将名）
            img = _grab(context)
            name_items = _ocr_crop_on_frame(context, img, HERO_ATTR_NAME_ROI, zoom_h=360) if img is not None else []
            print("[AttrChange] 属性变化面板出现 → 直接放大 OCR 读取 8 项属性（不点武将名字，放慢关面板速度）")
            time.sleep(_jitter(0.8))

            # 3) 放大 OCR 读右栏 8 项并落盘（不点名字补读；仍不齐隔 1.2s 再读一轮，读不齐则不覆盖原记录）
            rec = self._read(context, name_items)
            if rec is None and not _stopping():
                time.sleep(_jitter(1.2))
                rec = self._read(context, name_items)
            if rec is not None:
                vals = rec.get("values") or {}
                print(f"[AttrChange] ✓ 属性变化后已记录：武将「{rec.get('hero')}」速度={vals.get('速度')} "
                      f"体力上限={vals.get('体力上限')}（source=attr_change）")
            else:
                print("[AttrChange] ⚠ 本次未读全 8 项，保留原完整记录不覆盖")

            # 记录完成后让「武将信息」面板再多停留一会，不急着关
            time.sleep(_jitter(1.5))

            # 4) 切回「武将技能」页签（既恢复面板原状，也保证下次「属性变化」OCR 仍能命中）
            pt_skill = self._tab_pt(context, "武将技能")
            if pt_skill:
                context.tasker.controller.post_click(*_jitter_pt(pt_skill)).wait()
                time.sleep(_jitter(0.9))

            # 5) 执行原「属性变化」节点的点击动作（关闭也放慢，点完再稍停）
            rx, ry, rw, rh = self.CLICK_RECT
            cx, cy = random.randint(rx, rx + rw), random.randint(ry, ry + rh)
            context.tasker.controller.post_click(cx, cy).wait()
            time.sleep(_jitter(0.6))
            return True
        except Exception as e:
            print(f"[AttrChange] 记录异常: {type(e).__name__}: {e}")
            return True

    def _tab_pt(self, context, label):
        """在右上页签栏找页签中心点（排除右栏属性标题 x≈1020~1220 的同名文字）。"""
        for t, b in (_all_ocr(context) or []):
            if label in (t or "") and b:
                bx, by, bw, bh = b
                cx, cy = bx + bw / 2.0, by + bh / 2.0
                if 480 <= cx <= 1180 and 80 <= cy <= 200:
                    return int(cx), int(cy)
        return None

    def _read(self, context, name_items):
        img = _grab(context)
        roi_items = _ocr_crop_on_frame(context, img, HERO_ATTR_PANEL_ROI, zoom_h=510) if img is not None else []
        name_items2 = _ocr_crop_on_frame(context, img, HERO_ATTR_NAME_ROI, zoom_h=360) if img is not None else []
        return _record_hero_attrs(roi_items or [], source="attr_change",
                                 extra_items=(name_items2 or name_items or []), context=context,
                                 allow_name_click=False)


@AgentServer.custom_action("close_hero_detail")
class CloseHeroDetail(CustomAction):
    """pipeline 兜底：屏幕上若是「武将详情」面板就关掉，否则什么都不做。

    永远 return True（自定义动作 return False 会触发 Maa 的 error handling loop）。
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        items = _all_ocr(context) or []
        if not _hero_detail_open(items):
            return True
        # 关闭前先记录「武将信息」面板里的速度等属性（非属性面板时 _record_hero_attrs 自动跳过）
        _record_hero_attrs(items, source="close_node", context=context)
        print("[HeroDetail] ◆ 检测到武将详情面板，开始关闭")
        ok = _close_hero_detail(context, items)
        print("[HeroDetail] 关闭%s" % ("成功" if ok else "失败，已存图"))
        return True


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
               "顶号", "重连失败", "断开连接")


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


# ==================== v2.0.1：千里中切换宠物 ====================
# 入口只有一处：地图页左侧宠物下方的「切换」。
# 伙伴界面左侧只有头像没有名字，所以靠右侧信息区的技能名认人
# （混沌的技能叫「混沌未开」，黄毛叫「魔丸吐嗤」），点一下头像读一次。
@AgentServer.custom_action("switch_pet")
class SwitchPet(CustomAction):
    SWITCH_BTN = (342, 516)          # 地图页：宠物下方的「切换」
    BACK_BTN = (1231, 88)            # 伙伴界面：右上角金色返回箭头（实测箭头中心 1231,88）
    MAP_ROI = (40, 40, 240, 60)      # 左上角标题区：这里出现「伙伴」就说明还停在伙伴界面
    SLOT_X = 107                     # 左侧头像列中心 x（实测）
    SLOT_YS = (217, 313, 413, 509, 577)  # 左侧 5 个头像的中心 y（实测，别用等间距推算）
    SLOT_YS_SCAN = (220, 316, 412, 510, 600)  # 采集用：按圆心实测值，比点击值略靠中
    LIST_SWIPE_FROM = (106, 560)     # 伙伴列表向下翻页：手指从下往上划
    LIST_SWIPE_TO = (106, 250)
    PET_SEARCH = (30, 128, 160, 534)  # 头像列表的搜索区 (x, y, w, h)
    PET_BOX = 76                      # 头像裁剪边长
    PET_MIN_SCORE = 0.45              # 模板匹配的最低相似度（滚动到列表边缘时分会掉，所以不设太高）
    # 点开后再拿技能名核对一遍，防止图鉴认错人；技能名是官方的，玩家改不了名字也改不了它
    PET_SKILL = {
        "混沌": "混沌未开",
        "年年": "魔丸吐煞",
        "九尾": "芳心纵火",
        "麒麟": "天上麒麟",
        "傀儡子": "悬线引魄",
    }
    PET_GAP = 96                      # 相邻头像的垂直间距
    # 玩家给伙伴改过名字时，配置里写惯用叫法也能对上（对不上就走技能名兜底）
    PET_ALIAS = {
        "黄毛": "年年", "年年有余": "年年", "年兽": "年年",
        "糊涂蛋": "混沌", "糊泳蛋": "混沌",
        "漩涡鸣人": "九尾", "九尾狐": "九尾",
        "腻哥腻哥腻": "麒麟",
    }
    NAME_ROI = (1035, 135, 220, 42)  # 右上宠物名（可能被玩家改过）
    SKILL_ROI = (955, 425, 340, 32)  # 只取技能名那一行（混沌未开 / 魔丸吐嗤），别把描述卷进来
    SET_BTN = (233, 530)             # 「设置出战 / 已出战」按钮中心（已出战再点无副作用）
    BTN_ROI = (185, 495, 110, 52)    # 按钮上的文字区域

    # 宠物头像图鉴（按图认宠物，名字被玩家改过也不影响）
    RES_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "resource"))
    PET_DIR = os.path.join(RES_DIR, "pet")
    RAW_DIR = os.path.join(RES_DIR, "pet_raw")
    COLLECT_FLAG = os.path.join(RAW_DIR, ".collect")

    @staticmethod
    def _tap(context, pt, delay=1.0):
        context.tasker.controller.post_click(*_jitter_pt(pt)).wait()
        time.sleep(_jitter(delay))

    @staticmethod
    def _swipe(context, start, end, ms=420, wait=1.0):
        context.tasker.controller.post_swipe(int(start[0]), int(start[1]),
                                             int(end[0]), int(end[1]), int(ms)).wait()
        time.sleep(_jitter(wait))

    @staticmethod
    def _text(context, roi):
        return "".join(t for t, _ in _ocr_up(context, roi))

    @staticmethod
    def _clean(text):
        """去掉空白和标点，OCR 出来的名字常带噪点"""
        return re.sub(r"[\s·・,，.。:：;；|/\\()（）\[\]【】<>《》\"'`~!！?？-]+", "", text or "")

    @staticmethod
    def _is_deployed(btn):
        """按钮读到「已出战 / 已出」就是已在出战；「设置出战」才是没出战"""
        btn = btn or ""
        return ("设置" not in btn) and ("出战" in btn or "已" in btn)

    def _on_map(self, context):
        """左上角没有「伙伴」标题就算退出来了。
        以前这里认地图页的「休息」按钮，位置一变就永远判断失败，还会多按三次返回键。"""
        title = "".join(t for t, _ in _all_ocr(context, self.MAP_ROI))
        return "伙伴" not in title


    def _back_to_map(self, context):
        """退出伙伴界面并确认回到地图页：返回箭头 → 安卓返回键，最多 3 轮。
        以前只点一次固定坐标，点空了就留在伙伴界面，continue 循环整个卡 20 秒。"""
        for i in range(3):
            if self._on_map(context):
                return True
            self._tap(context, self.BACK_BTN, 1.2)
            if self._on_map(context):
                return True
            # 返回箭头偶尔点空，用安卓返回键兜底（伙伴界面不会被它退出 App）
            context.tasker.controller.post_press_key(4).wait()
            time.sleep(_jitter(1.2))
            if self._on_map(context):
                return True
            print(f"[Pet] 第 {i + 1} 次尝试后仍不在地图页")
        print("[Pet] 没能自动退回地图页，交给后续节点兜底")
        return False

    # ---------- 采集模式：把伙伴界面 5 个头像连同名字/技能一起存盘，用来做头像模板 ----------
    @staticmethod
    def _avatar_centers(img):
        """在左侧头像列里找圆形头像的圆心。滚动是连续的、位置会漂，不能写死坐标；
        检测难免漏一两个，再用固定间距把整列补齐。"""
        x0, y0, w, h = SwitchPet.PET_SEARCH
        roi = img[y0:y0 + h, x0:x0 + w]
        if roi.size == 0:
            return list(SwitchPet.SLOT_YS_SCAN)
        gray = cv2.medianBlur(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), 5)
        ys = []
        for p2 in (30, 26, 22):
            try:
                c = cv2.HoughCircles(gray, cv2.HOUGH_GRADIENT, dp=1, minDist=40,
                                     param1=120, param2=p2, minRadius=22, maxRadius=42)
            except cv2.error:
                continue
            if c is None:
                continue
            for cx, cy, _r in np.round(c[0]).astype(int):
                if 50 <= cx + x0 <= 165 and 170 <= cy + y0 <= 625:
                    ys.append(int(cy) + y0)
        if not ys:
            return list(SwitchPet.SLOT_YS_SCAN)
        base = min(ys)
        seq, k = [], 0
        while True:
            y = base + SwitchPet.PET_GAP * k
            if y > 625:
                break
            if y >= 170:
                seq.append(y)
            k += 1
        return seq

    @staticmethod
    def _snap(context, path):
        try:
            context.tasker.controller.post_screencap().wait()
            img = _canvas(context.tasker.controller.cached_image)
        except RuntimeError:
            return None
        if img is None:
            return None
        os.makedirs(os.path.dirname(path), exist_ok=True)
        ok, buf = cv2.imencode(".png", img)
        if ok:
            buf.tofile(path)
        return img

    def _collect(self, context):
        """把伙伴列表从头滑到尾：每屏先按圆形检测出头像位置，逐个点一下（右侧会显示它的
        名字和技能），再把头像裁下来存盘。名字可能被玩家改过，所以用技能名当标签。"""
        os.makedirs(self.RAW_DIR, exist_ok=True)
        info = []
        seen = set()
        last_key = None
        for page in range(10):
            img = self._snap(context, os.path.join(self.RAW_DIR, f"page{page + 1}.png"))
            if img is None:
                break
            x0, y0, w, h = self.PET_SEARCH
            strip = img[y0:y0 + h, x0:x0 + w]
            strip_key = hashlib.md5(
                cv2.resize(cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY), (24, 40)).tobytes()).hexdigest() if strip.size else ""
            if strip_key and strip_key == last_key:
                print("[PetCollect] 列表没动，已经滑到底了")
                break
            last_key = strip_key
            ys = self._avatar_centers(img)
            print(f"[PetCollect] 第{page + 1}屏：检测到 {len(ys)} 个头像 {ys}")
            added = 0
            for i, y in enumerate(ys):
                self._tap(context, (self.SLOT_X, y), 0.8)
                name = self._clean(self._text(context, self.NAME_ROI))
                skill = self._clean(self._text(context, self.SKILL_ROI))
                key = skill or name
                if not key or key in seen:
                    continue
                seen.add(key)
                added += 1
                shot = self._snap(context, os.path.join(self.RAW_DIR, f"p{page + 1}_{i + 1}.png"))
                if shot is not None:
                    half = self.PET_BOX // 2
                    patch = shot[max(0, y - half):y + half,
                                 max(0, self.SLOT_X - half):self.SLOT_X + half]
                    if patch.size:
                        cv2.imencode(".png", patch)[1].tofile(
                            os.path.join(self.RAW_DIR, f"cell_{len(info):02d}_{key}.png"))
                info.append({"page": page + 1, "y": y, "name": name, "skill": skill})
                print(f"[PetCollect] 第{len(info)}个（第{page + 1}屏 y={y}）名字「{name}」技能「{skill}」")
            print(f"[PetCollect] 第{page + 1}屏新增 {added} 个，累计 {len(info)} 个")
            self._swipe(context, self.LIST_SWIPE_FROM, self.LIST_SWIPE_TO, 420)
        # 滑回顶部，别把界面停在列表中间
        for _ in range(10):
            self._swipe(context, self.LIST_SWIPE_TO, self.LIST_SWIPE_FROM, 300, wait=0.35)
        try:
            with open(os.path.join(self.RAW_DIR, "slots.json"), "w", encoding="utf-8") as f:
                json.dump(info, f, ensure_ascii=False, indent=2)
        except OSError as e:
            print(f"[PetCollect] 写 slots.json 失败: {e}")
        return True

    # ---------- 头像图鉴：按图认宠物，跟玩家改没改名字无关 ----------
    @staticmethod
    def _load_pets():
        """resource/pet/*.png，文件名（不含扩展名）就是宠物名"""
        pets = []
        if not os.path.isdir(SwitchPet.PET_DIR):
            return pets
        for fn in sorted(os.listdir(SwitchPet.PET_DIR)):
            if not fn.lower().endswith(".png"):
                continue
            try:
                img = cv2.imdecode(np.fromfile(os.path.join(SwitchPet.PET_DIR, fn),
                                               dtype=np.uint8), cv2.IMREAD_COLOR)
            except Exception:
                img = None
            if img is None:
                continue
            pets.append((os.path.splitext(fn)[0], img))
        return pets

    @staticmethod
    def _grab(context):
        try:
            context.tasker.controller.post_screencap().wait()
            return _canvas(context.tasker.controller.cached_image)
        except RuntimeError:
            return None

    def _scan_list(self, context, wants, pets):
        """在左侧列表里直接滑模板找人：每个宠物模板在整条列表里找最佳落点，
        不用先猜圆心，也就不会因为漏检、滚动错位而认错人。"""
        last_key = None
        for page in range(6):
            img = self._grab(context)
            if img is None:
                break
            x0, y0, w, h = self.PET_SEARCH
            strip = img[y0:y0 + h, x0:x0 + w]
            if strip.size == 0:
                break
            key = hashlib.md5(cv2.resize(cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY),
                                         (24, 40)).tobytes()).hexdigest()
            if key == last_key:
                print("[Pet] 列表滑不动了，说明已经到底")
                break
            last_key = key
            hits = []
            for name, tpl in pets:
                if tpl.shape[0] > strip.shape[0] or tpl.shape[1] > strip.shape[1]:
                    continue
                try:
                    r = cv2.matchTemplate(strip, tpl, cv2.TM_CCOEFF_NORMED)
                except cv2.error:
                    continue
                _, mx, _, ml = cv2.minMaxLoc(r)
                hits.append((float(mx), name,
                             x0 + ml[0] + tpl.shape[1] // 2,
                             y0 + ml[1] + tpl.shape[0] // 2))
            hits.sort(reverse=True)
            print(f"[Pet] 第{page + 1}屏：" + "，".join(f"{n} {s:.2f}" for s, n, *_ in hits))
            for score, name, cx, cy in hits:
                if score < self.PET_MIN_SCORE:
                    continue
                if any(w in name or name in w for w in wants):
                    return name, (cx, cy), score
            self._swipe(context, self.LIST_SWIPE_FROM, self.LIST_SWIPE_TO, 420)
        return None, None, 0.0

    def _scan_by_text(self, context, wants):
        """兜底：图鉴里没有这个宠物时，逐个点头像读右侧的技能名（只看前两屏，别太拖时间）"""
        for page in range(2):
            last = ""
            for i, y in enumerate(self.SLOT_YS):
                self._tap(context, (self.SLOT_X, y), 0.9)
                name = self._clean(self._text(context, self.NAME_ROI))
                skill = self._clean(self._text(context, self.SKILL_ROI))
                if not name and not skill:
                    continue
                key = name or skill
                if key == last:
                    continue
                last = key
                if any(w in name or w in skill for w in wants):
                    print(f"[Pet] 技能名认出「{key}」（第{page + 1}屏第{i + 1}个）")
                    return key, y
            self._swipe(context, self.LIST_SWIPE_FROM, self.LIST_SWIPE_TO, 420)
        return None, None

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _param_dict(argv)
        want = str(param.get("pet") or "").strip()
        # 麒麟扫荡：开关打开时先决定这层用麒麟还是默认宠物（只在地图页检查）
        if want and _qilin_enabled(param.get("qilin")) and _on_map_page(context):
            gap = max(1, _int_or(param.get("qilin_gap"), QILIN_FLOOR_GAP))
            picked = _qilin_pick_pet(context, want, gap)
            if picked != want:
                print(f"[Pet] 麒麟扫荡生效：目标从「{want}」换成「{picked}」")
                want = picked
        collect = os.path.exists(self.COLLECT_FLAG)
        if not want and not collect:
            print("[Pet] 没配置宠物名，跳过切换")
            return True
        # 支持「混沌,黄毛」这种多选，任一命中就算
        wants = [w.strip() for w in re.split(r"[,，、;；]", want) if w.strip()]
        wants = [self.PET_ALIAS.get(w, w) for w in wants]
        print(f"[Pet] 目标宠物：{' / '.join(wants)}")

        # 1. 打开伙伴界面（地图页才有「切换」，别处点空也无副作用）
        self._tap(context, self.SWITCH_BTN, 1.5)
        title = "".join(t for t, _ in _all_ocr(context, (40, 40, 240, 60)))
        if "伙伴" not in title:
            print(f"[Pet] 没打开伙伴界面（读到「{title[:20]}」），本次跳过")
            # 这个坐标在别的界面可能点到图鉴之类的面板，补一次返回键别留着挡路
            context.tasker.controller.post_press_key(4).wait()
            time.sleep(_jitter(0.9))
            return True

        # 采集模式（调试用）：resource/pet_raw/.collect 存在时只截图，不做切换
        if collect:
            print("[Pet] 采集模式：把头像一个一个截下来，存到 resource/pet_raw")
            self._collect(context)
            self._back_to_map(context)
            return True

        # 2. 打开伙伴界面时默认选中的就是当前出战宠物：先看它是不是目标，是就直接走
        name0 = self._clean(self._text(context, self.NAME_ROI))
        skill0 = self._clean(self._text(context, self.SKILL_ROI))
        btn0 = self._text(context, self.BTN_ROI)
        if any(w in name0 or w in skill0 for w in wants) and self._is_deployed(btn0):
            print(f"[Pet] 「{name0 or skill0}」本来就在出战，不用切换")
            self._back_to_map(context)
            return True

        # 3. 按头像图鉴找目标（名字被玩家改过也不影响）
        pets = self._load_pets()
        label = ""
        if pets:
            print(f"[Pet] 图鉴里 {len(pets)} 个宠物，按图找「{' / '.join(wants)}」")
            who, pt, score = self._scan_list(context, wants, pets)
            if who:
                label = who
                print(f"[Pet] 找到「{who}」（{pt[0]},{pt[1]}，{score:.2f}），点开它")
                self._tap(context, pt, 1.1)
            else:
                print(f"[Pet] 图鉴没比对出「{' / '.join(wants)}」，改用技能名再找一遍")
        else:
            print(f"[Pet] {self.PET_DIR} 里没有宠物图鉴，只能用技能名找")

        # 4. 图鉴没命中（或还没建图鉴）时，退回逐个点头像读技能名
        if not label:
            who, y = self._scan_by_text(context, wants)
            if not who:
                print(f"[Pet] 伙伴列表里没找到「{' / '.join(wants)}」，保持当前宠物不动")
                self._back_to_map(context)
                return True
            label = who


        # 5. 点开后再核对一次技能名，图鉴认错人的话改走技能名查找
        skill_now = self._clean(self._text(context, self.SKILL_ROI))
        want_skill = next((self.PET_SKILL[w] for w in wants if w in self.PET_SKILL), "")
        if want_skill and want_skill not in skill_now:
            print(f"[Pet] 点开后读到技能「{skill_now[:14]}」，不是「{label}」（应为「{want_skill}」），"
                  f"说明图鉴认错了，改按技能名重找")
            who, _y = self._scan_by_text(context, wants)
            if not who:
                print(f"[Pet] 伙伴列表里没找到「{' / '.join(wants)}」，保持当前宠物不动")
                self._back_to_map(context)
                return True
            label = who

        # 6. 已出战就不点；读不准也点一下——实测在已出战状态下点它不会取消
        btn = self._text(context, self.BTN_ROI)
        if self._is_deployed(btn):
            print(f"[Pet] 「{label}」本来就在出战（按钮「{btn}」），不用点")
        else:
            self._tap(context, self.SET_BTN, 1.3)
            after = self._text(context, self.BTN_ROI)
            if self._is_deployed(after):
                print(f"[Pet] 已把「{label}」设为出战（按钮「{after}」）")
            else:
                print(f"[Pet] 点过设置出战，按钮现在「{after}」，可能没点中")

        # 4. 回地图页（必须确认回到地图，否则「继续战斗」匹配不上会卡死）
        self._back_to_map(context)
        return True


@AgentServer.custom_action("close_stash_panel")
class CloseStashPanel(CustomAction):
    """「背包与仓库」抽屉残留时的兜底。

    2026-11-16 20:21 实测：任务在信物收纳中途被重启（studio 重启/看门狗救援），
    抽屉会一直开着盖住地图，`临时战斗` 认不出任何东西 → 20 秒超时 → 「流程未走通」，
    智能重启也会重复卡在同一个抽屉上。抽屉不吃返回键，只能点面板外的地图空白收起。
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            if _stash_close(context):
                print("[Stash] 已收起「背包与仓库」抽屉")
            else:
                print("[Stash] 抽屉还在，继续往下试（下一轮会再关一次）")
        except Exception as e:  # noqa: BLE001
            print(f"[Stash] 关抽屉异常: {e}")
        return True


@AgentServer.custom_action("close_pet_panel")
class ClosePetPanel(CustomAction):
    """伙伴界面残留时的兜底：按安卓返回键退出，直到左上角不再有「伙伴」标题"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        # 实测伙伴界面不吃安卓返回键（连按返回键纹丝不动），要点右上角金色返回箭头 (1231, 88)
        for i in range(3):
            if _stopping():
                return True
            context.tasker.controller.post_click(1231, 88).wait()
            time.sleep(_jitter(1.2))
            title = "".join(t for t, _ in _all_ocr(context, (40, 40, 240, 60)))
            if "伙伴" not in title:
                print(f"[Pet] 关伙伴界面成功（点返回箭头，第 {i + 1} 次）")
                return True
            context.tasker.controller.post_press_key(4).wait()
            time.sleep(_jitter(0.8))
            title = "".join(t for t, _ in _all_ocr(context, (40, 40, 240, 60)))
            if "伙伴" not in title:
                print(f"[Pet] 关伙伴界面成功（第 {i + 1} 次兜底返回键）")
                return True
        print("[Pet] 连点 3 次返回箭头仍未离开伙伴界面，继续往下试")
        return True


@AgentServer.custom_action("quiz_entry")
class QuizEntry(CustomAction):
    """智能答题（独立任务）：主城 → 活动 → 左栏「每日问对」→ 开券答题。

    2026-11-12 活动重新开放，正式实装。核心逻辑复用 HandleDailyPurchase._do_wendui，
    免得两处各写一套答题流程（以前就是多套顺序互相打架才出的问题）。
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            daily = HandleDailyPurchase()
            daily._recover_to_city(context)
            if not daily._open(context, DP_ACT_BTN, "今日卦象", "点活动", x_range=(0, 250)):
                daily._recover_to_city(context)
                return True
            time.sleep(_jitter(0.8))
            if not daily._act_entry(context, "每日问对"):
                print("[Quiz] 活动列表里没找到「每日问对」")
                daily._recover_to_city(context)
                return True
            # 独立「智能答题」任务：用户要求把券用光（2026-11-18）。
            # 以前沿用日常的 max_rounds=8，跑满 8 轮就走了，库里还剩券没开。
            # 现在给 60 轮上限（180 题）当安全阀，正常停在「看不到开启 / 券不足」。
            daily._do_wendui(context, max_rounds=60)
            daily._recover_to_city(context)
        except Exception as e:  # noqa: BLE001
            print(f"[Quiz] 异常：{e}")
        return True


# 商店门限：太平百钱 < 60 且有别的节点可选时，不选商店
SHOP_BADGE_OK = 0.80      # 人像圆底部金色「商店」徽章的门限（实测真商店 0.94~0.95，普通武将圆 0.47）


def _shop_badge_score(img, box):
    """看「巴清/吕不韦」命中的框下方有没有金色商店徽章，返回得分（0~1）。
    地图上的商店节点 = 圆形人像 + 圆底部的金色「商店」徽章（见顶栏图例「商店」图标）；
    普通武将/事件节点也是同样的圆形人像，但底下没有这个徽章。"""
    if img is None or not box:
        return 0.0
    tpl = _tpl("商店.png")
    if tpl is None:
        return 0.0
    cx, cy = box[0] + box[2] / 2.0, box[1] + box[3] / 2.0
    x0, x1 = max(0, int(cx - 40)), int(cx + 40)
    y0, y1 = max(0, int(cy + 6)), int(cy + 62)
    sub = img[y0:y1, x0:x1]
    if sub.size == 0 or sub.shape[0] < tpl.shape[0] or sub.shape[1] < tpl.shape[1]:
        return 0.0
    try:
        s = float(cv2.matchTemplate(sub, tpl, cv2.TM_CCOEFF_NORMED).max())
        return s if s == s else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


def _shop_face_is_fake(img, box, circles=None):
    """巴清/吕不韦 的脸模板只有 35x27 / 41x33，普通武将的人像圆也会高分命中（实测 0.986~0.994）。
    真商店节点 = 巴清/吕不韦 的人像 + 圆底部金色「商店」徽章（见顶栏图例「商店」图标）；
    命中的框下方没有这个徽章（普通武将/事件圆只有 0.47 左右）就是误命中，返回 True。
    注意：不能只看霍夫圆重叠——徽章本身也参与边缘，缺徽章的圆有时根本检不出来。"""
    return _shop_badge_score(img, box) < SHOP_BADGE_OK


@AgentServer.custom_recognition("shop_money_gate")
class ShopMoneyGate(CustomRecognition):
    OTHER_NODES = ("战斗.png", "十常侍.png", "朏朏.png", "福袋.png", "火堆.png", "狗卡.png")

    @staticmethod
    def _enter(box):
        """决定进店：把门面位置留一份，下一跳点击被动画吞掉时好补点"""
        global _last_shop_box, _last_shop_ts
        _last_shop_box, _last_shop_ts = box, time.time()
        _gate_refuse["key"], _gate_refuse["n"] = None, 0
        _map_poke("shop")
        return box

    def analyze(self, context, argv):
        global _last_money
        param = _param_dict(argv)
        tpl_name = str(param.get("template") or "")
        need = int(param.get("min") or SHOP_MIN_MONEY)
        roi = param.get("roi") or [398, 201, 390, 351]
        threshold = float(param.get("threshold") or 0.8)

        img = _canvas(getattr(argv, "image", None))
        if img is None:
            print("[ShopGate] 没拿到图像")
            return None

        hit = _match(img, tpl_name, roi, threshold)
        if not hit:
            return None
        box, score = hit

        # v3.0.9（2026-12-13 13:00 实机）：地图上的人像节点会被「巴清.png」认成商店
        # （实测 0.994，脸都是工笔画的），于是门限一直判「有商店、钱不够 → 不选」，
        # 而人像节点已经被点空了 → 整条流水线在这里原地空转 20 分钟。
        # v3.3.1 修正：真商店节点本身也是人像（巴清/吕不韦的脸 + 圆底部金色商店徽章），
        # 以前「只要和霍夫圆重叠就不认商店」把真商店也全拒了（日志里从 12-20 起一次店都没进过），
        # 配上权重池「福袋让位给吕不韦 80 分」还会双方互相让位、谁也不点直接卡死。
        # 现在按「命中框下方有没有金色商店徽章」判别（真商店 0.94~0.95，普通武将圆 0.47）：
        # 有徽章=真商店照常走权重池；没徽章=普通武将人像误命中，仍当武将事件不认商店。
        _badge = _shop_badge_score(img, box)
        if _badge < SHOP_BADGE_OK:
            print(f"[ShopGate] {tpl_name} {score} 命中框下方没有商店徽章（{_badge:.2f}）→ 当武将事件，不认商店")
            return None
        _node_wlog(f"[ShopGate] {tpl_name} {score} 下方有商店徽章（{_badge:.2f}）→ 确认真商店", 30)

        money = _read_money(context)
        _last_money = money
        w = _load_weights()
        w_score = int(w.get(NODE_ICON_WKEY.get(tpl_name, ""), 0))

        dec = _pick_special_location(context, img, w, money=money)
        if dec and dec.get("kind") == "icon" and dec.get("tpl") == tpl_name:
            box = dec["box"]
            if money is None:
                print(f"[ShopGate] {tpl_name} {score} 太平百钱读不到、权重{w_score}在特殊地点池胜出 → 进店")
            elif money >= need:
                print(f"[ShopGate] {tpl_name} {score} 太平百钱={money}≥{need}、权重{w_score}在特殊地点池胜出 → 进店")
            else:
                print(f"[ShopGate] 太平百钱={money}<{need}，且无其他特殊地点 → 进店兜底（权重{w_score}，不买）")
            return self._enter(box)
        # 权重池没选商店：如果根本没有任何别的特殊地点（dec=None），而钱够（或读不到），
        # 仍按老规则进店兜底，避免下一步没有任何节点可命中原地空转。
        if dec is None and (money is None or money >= need):
            print(f"[ShopGate] {tpl_name} {score} 权重={w_score} 未胜出，但图上没有其它特殊地点且百钱={money} → 进店兜底")
            return self._enter(box)
        _node_wlog(f"[ShopGate] {tpl_name} 权重={w_score}、百钱={money} 未胜出（让位 {dec.get('label') if dec else '无'}）")
        return None


# ==================== 地图节点防「点了没反应」（2026-12-06 凌晨踩坑） ====================
# 现象：00:00 换图后「福袋」模板在自家地图装饰上假匹配，每 20 秒点一次同一个坐标，
#       什么都没发生也没人管，一直卡到 05:00 地图重roll才脱身——整整 5 小时、891 次。
# 原因：地图选节点这一跳，福袋排在「战斗事件」前面；只要它一直匹配，pipeline 永远到不了
#       下一个节点，而地图页没有战斗那种 stall 看门狗。
# 做法：用「地图区域缩略图的像素差」判断点击到底有没有带来变化：
#   变了（MAD ≥ tol）→ 说明点开了东西，计数器清零，正常返回；
#   连续 limit 次没变 → 认定为假匹配/不可点，返回 None 让 pipeline 落到 战斗事件 等后继，
#                      并进入 cooldown 冷却，过一阵再给一次机会（不永久拉黑）。
def _match_all(img, name, roi, threshold=0.8, max_hits=8):
    """ROI 内取多个模板候选（NMS 去重），按分数从高到低返回 [(box, score), ...]。"""
    tpl = _tpl(name)
    if tpl is None or img is None:
        return []
    x, y, w, h = [int(v) for v in roi]
    x, y = max(0, x), max(0, y)
    sub = img[y:y + h, x:x + w]
    th, tw = tpl.shape[:2]
    if sub.size == 0 or sub.shape[0] < th or sub.shape[1] < tw:
        return []
    res = cv2.matchTemplate(sub, tpl, cv2.TM_CCOEFF_NORMED).copy()
    out = []
    span_x, span_y = max(10, tw // 2), max(10, th // 2)
    for _ in range(max_hits):
        _, mx, _, ml = cv2.minMaxLoc(res)
        if mx < threshold:
            break
        out.append(((x + ml[0], y + ml[1], tw, th), round(float(mx), 3)))
        x0, y0 = max(0, ml[0] - span_x), max(0, ml[1] - span_y)
        x1 = min(res.shape[1], ml[0] + span_x + 1)
        y1 = min(res.shape[0], ml[1] + span_y + 1)
        res[y0:y1, x0:x1] = -1.0
    return out


# ==================== 地图节点选择权重（2026-12-26 用户口径） ====================
# 除「朏朏」和「默认战斗」保持原逻辑不参与外，其余 10 项由权重面板/预设决定先后与去留。
# 分值 ≥0 为愿意去（分高先踩）；负分=不想去（图标不主动踩，人像点开后能跳就点「再想一想」）；
# 全图都因负分避让没得选时，按权重分从高到低（负得最少的优先）兜底选一个，防卡死。
NODE_ICON_ROI = {
    "十常侍.png": (407, 209, 374, 336),
    "火堆.png": (407, 209, 374, 336),
    "福袋.png": (407, 209, 374, 336),
    "巴清.png": (398, 201, 390, 351),
    "吕不韦.png": (398, 201, 390, 351),
}
NODE_ICON_WKEY = {
    "十常侍.png": "node_ten",
    "巴清.png": "node_baqing",
    "吕不韦.png": "node_lvbuwei",
    "火堆.png": "node_fire",
    "福袋.png": "node_bag",
}
NODE_ICON_ORDER = ("十常侍.png", "巴清.png", "吕不韦.png", "火堆.png", "福袋.png")

# (权重键, 中文标签, 弹窗金色标题匹配别名)
NODE_EVENT_CATS = (
    ("node_zuoci", "左慈/疯疯老道", ("左慈", "疯疯老道")),
    ("node_zhanxing", "占星术士/诸葛亮", ("占星术士", "诸葛亮", "卧龙出山", "卧龙")),
    ("node_mozi", "墨家巨子/墨子", ("墨家巨子", "墨子")),
    ("node_xiannv", "神秘修仙女", ("神秘修仙女", "神秘仙女", "神秘修", "修仙女")),
    ("node_gouka", "小狗挡道/狗卡", ("狗卡", "小狗挡道", "卡卡转盘", "卡卡")),
)


_node_wlog_at = {}


def _node_wlog(msg, gap=30.0):
    """同一内容节流打印，避免地图轮询刷相同日志触发值守的「重复日志重启」规则。"""
    now = time.time()
    if now - _node_wlog_at.get(msg, 0.0) >= gap:
        _node_wlog_at[msg] = now
        print(msg)


def _event_node_cat(title):
    """把弹窗标题归到 5 类人事件权重之一；不属于这 5 类返回 (None, None)。"""
    if not title:
        return None, None
    for key, label, aliases in NODE_EVENT_CATS:
        if any(k in title for k in aliases):
            return key, label
    return None, None


def _box_cool_remaining(tpl_name, box, now):
    nodes = (MapNodeGuard._state.get(tpl_name) or {}).get("nodes") or {}
    bx, by = box[0] + box[2] / 2.0, box[1] + box[3] / 2.0
    until = 0.0
    for k, nd in nodes.items():
        if abs(k[0] - bx) < 24 and abs(k[1] - by) < 24:
            until = max(until, float(nd.get("cool", 0.0)))
    return max(0.0, until - now)


_special_pick_cache = {"ts": 0.0, "dec": None}


def _pick_special_location(context, img, w, money=None, circles=None, use_cache=True):
    """地图「特殊地点」统一候选池：图标节点和人像节点不区分身份，全部放进同一个池子按权重比分。

    候选来源：
      - 图标：5 类权重图标在 ROI 内所有「未单点冷却」的匹配坐标，分值为各自 node_* 权重；
        商店（巴清/吕不韦）保留太平百钱 >= 60 门限（钱不够且池里还有别的非商店特殊地点时不进）。
      - 人像圆：未拉黑、非已通关印章的圆候选（朏朏满 3 次仍排除朏朏自己的圆）。
        因点开前看不出具体是哪位，先用「5 类人事件里最高的 node_* 权重」作为这批圆在池中的分值；
        点开后读到标题，再按该类的真实权重决定参与（>=0）还是点「再想一想」跳过（<0）。
    排序规则：分数从高到低；同分按地图坐标从上到下、从左到右。
      完全不给「图标」或「人像」任何固定优先权，也不按 NODE_ICON_ORDER 写死图标内部先后。
    全负兜底：正分池为空时，把负分图标（非冷却）和负分人像圆（未拉黑）放一起按分从高到低兜底；
      若连可选圆都点完了，交给 map_event 里的 _map_event_seen 历史记录兜底强开，保证不卡死。
    """
    now = time.time()
    if use_cache and now - _special_pick_cache["ts"] < 0.25 and _special_pick_cache["dec"] is not None:
        return _special_pick_cache["dec"]
    _special_pick_cache["ts"] = now

    def _mk(kind, tpl, box, sc, label):
        return {"kind": kind, "tpl": tpl, "box": box, "score": int(sc),
                "cx": box[0] + box[2] / 2.0, "cy": box[1] + box[3] / 2.0, "label": label}

    base_cands = []
    poor_shop_cands = []
    # 圆候选人先算出来：巴清/吕不韦 的脸模板只有 35x27 / 41x33，普通武将人像圆也会高分命中，
    # 必须「框和圆重叠 → 看圆底部有没有金色商店徽章」才能区分真商店和误命中（与 ShopMoneyGate 同一口径）。
    if circles is None:
        try:
            circles = _map_event_circles(img) or []
        except Exception:  # noqa: BLE001
            circles = []
        circles = [c for c in circles if not _node_banned(c[0], c[1])]

    has_shop_box = False
    for _st in ("巴清.png", "吕不韦.png"):
        if any(not _shop_face_is_fake(img, _sb, circles)
               for _sb, _ in _match_all(img, _st, NODE_ICON_ROI[_st], 0.8)):
            has_shop_box = True
            break
    if has_shop_box and money is None:
        try:
            money = _read_money(context)
        except Exception:  # noqa: BLE001
            money = None

    for tpl_name in NODE_ICON_ORDER:
        roi = NODE_ICON_ROI[tpl_name]
        sc = int(w.get(NODE_ICON_WKEY[tpl_name], 0))
        for box, _m_sc in _match_all(img, tpl_name, roi, 0.8):
            if _box_cool_remaining(tpl_name, box, now) > 0:
                continue
            # 误命中普通人像圆的「假商店」直接不进池，免得它抢到最高分让位后又点不开（直接卡死）
            if tpl_name in ("巴清.png", "吕不韦.png") and _shop_face_is_fake(img, box, circles):
                continue
            item = _mk("icon", tpl_name, box, sc, f"{tpl_name}({sc}分)")
            if tpl_name in ("巴清.png", "吕不韦.png") and not (money is None or money >= 60):
                poor_shop_cands.append(item)
            else:
                base_cands.append(item)

    # 朏朏作为独立候选进池（按初次/之后取不同权重）；它自己的圆不再混进普通人像圆
    try:
        fh = _match(img, "朏朏.png", _FEIFEI_NODE_ROI, _FEIFEI_NODE_THRESHOLD)
    except Exception:  # noqa: BLE001
        fh = None
    if fh:
        fei_is_first, fei_sc = _feifei_current_weight(w)
        fbox = tuple(fh[0])
        base_cands.append(_mk("feifei", "朏朏.png", fbox, fei_sc,
                              f"朏朏({'初次' if fei_is_first else '之后'},{fei_sc}分)"))
        fx, fy = fbox[0] + fbox[2] / 2.0, fbox[1] + fbox[3] / 2.0
        circles = [c for c in circles if not (abs(c[0] - fx) <= 55 and abs(c[1] - fy) <= 55)]
    else:
        fx = fy = None

    max_ev = max(int(w.get(k, 0)) for k, _l, _kw in NODE_EVENT_CATS)
    for c in circles:
        cx, cy, r = c[0], c[1], c[2]
        base_cands.append(_mk("portrait", None, (int(cx - r), int(cy - r), int(2 * r), int(2 * r)),
                              max_ev, f"人像圆(最高人像权重{max_ev}分)"))

    # 正分池：图标与人像同权竞争，只按分数高低与地图位置排
    pos = [c for c in base_cands if c["score"] >= 0]
    if pos:
        pos.sort(key=lambda c: (-c["score"], c["cy"], c["cx"]))
        dec = pos[0]
        _special_pick_cache["dec"] = dec
        return dec

    # 连正分的「别的特殊地点」都没有时，太平百钱不够的商店若分 >=0 可兜底进店
    poor_pos = [c for c in poor_shop_cands if c["score"] >= 0]
    if poor_pos:
        poor_pos.sort(key=lambda c: (-c["score"], c["cy"], c["cx"]))
        dec = poor_pos[0]
        _special_pick_cache["dec"] = dec
        return dec

    # 全负兜底池：图标与人像同样不区分，谁的负分最浅（最接近 0）选谁
    neg = [c for c in base_cands if c["score"] < 0]
    if not base_cands:
        neg.extend(poor_shop_cands)
    if neg:
        neg.sort(key=lambda c: (-c["score"], c["cy"], c["cx"]))
        dec = neg[0]
        _special_pick_cache["dec"] = dec
        return dec

    _special_pick_cache["dec"] = None
    return None


def _gray_small(img, box, size=(64, 64)):
    x, y, w, h = [int(v) for v in box]
    crop = img[max(0, y):y + h, max(0, x):x + w]
    if crop.size == 0:
        return None
    return cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), size,
                      interpolation=cv2.INTER_AREA).astype(np.float32)


@AgentServer.custom_recognition("map_node_guard")
class MapNodeGuard(CustomRecognition):
    """地图图标节点防呆（福袋 / 火堆 / 十常侍共用）。

    2026-12-26 修复福袋误伤：
    旧版只拿最高分一个坐标点，且冷却记在模板名上——一个不可达/已领的福袋点 3 次没变化，
    就把全图所有福袋拉黑 30 分钟，冷却后回来还点同一个，日志反复「遇到福袋→点完没变化」。
    现在：
      1) ROI 内取多个候选坐标，优先挑「失败次数少、分数高」且未冷却的点，自动轮换不同布袋；
      2) 失败计数和冷却都按单个坐标记录（同坐标距离 <24px 视为同一点），不再整模板一锅端；
      3) 画面变化同时看 地图ROI缩略图 / 全屏缩略图(含顶部货币栏) / 点击点附近局部块 三个信号，
         原地发奖励或货币跳变也算有效点击；一旦有变化立即清空全部 hits 和冷却（换图/移动后重新判断）；
      4) 单坐标冷却封顶 10 分钟（参数 1800s 不再让某点锁死半小时），全部候选冷却时让位后续节点；
      5) 与所有人像圆放进同一个「特殊地点池」纯按权重分竞争，图标/人像不区分先后身份。
    """
    _state = {}  # {tpl_name: {"prev_roi","prev_full","patch_box","prev_patch","last_key","nodes":{key:...}}}

    @staticmethod
    def _node_key(nodes, box):
        cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2
        for key in nodes:
            if abs(key[0] - cx) < 24 and abs(key[1] - cy) < 24:
                return key
        return (cx, cy)

    def analyze(self, context, argv):
        param = _param_dict(argv)
        tpl_name = str(param.get("template") or "福袋.png")
        roi = param.get("roi") or [407, 209, 374, 336]
        threshold = float(param.get("threshold") or 0.8)
        limit = int(param.get("limit") or 3)
        cooldown = min(float(param.get("cooldown") or 1800), 600.0)  # 单坐标冷却封顶 10 分钟
        tol = float(param.get("tol") or 1.5)

        img = _canvas(getattr(argv, "image", None))
        if img is None:
            return None

        # 我方保留：地图主页每轮顺手采样（血量 / 当前层数 / 武将属性面板），
        # 供世子之争、战前痛饮、十常侍判层、武将属性记录使用
        _sample_map_vitals(context, img)
        _sample_map_floor(context, img)
        _sample_hero_attrs(context, img)

        now = time.time()
        st = self._state.setdefault(tpl_name, {
            "prev_roi": None, "prev_full": None,
            "patch_box": None, "prev_patch": None,
            "last_key": None, "nodes": {}, "all_cool_log": 0.0,
        })
        nodes = st["nodes"]
        cur_roi = _gray_small(img, roi)
        cur_full = _gray_small(img, (0, 0, img.shape[1], img.shape[0]), (160, 90))

        # 1) 结算上一次返回点击的结果：须达到「明显变化」才认作点开了，防小火苗/微动画噪声误判
        if st.get("prev_roi") is not None:
            big_change = False
            if cur_roi is not None and cur_roi.shape == st["prev_roi"].shape and \
                    float(np.abs(cur_roi - st["prev_roi"]).mean()) >= max(tol, 2.0):
                big_change = True
            if not big_change and cur_full is not None and st.get("prev_full") is not None and \
                    cur_full.shape == st["prev_full"].shape and \
                    float(np.abs(cur_full - st["prev_full"]).mean()) >= 1.8:
                big_change = True
            if not big_change and st.get("patch_box") is not None and st.get("prev_patch") is not None:
                cp = _gray_small(img, st["patch_box"], (32, 32))
                if cp is not None and cp.shape == st["prev_patch"].shape and \
                        float(np.abs(cp - st["prev_patch"]).mean()) >= 3.5:
                    big_change = True
            st["prev_roi"] = None
            _special_pick_cache["ts"] = 0.0  # 冷却/命中状态更新，强制下一轮重算特殊地点池
            if big_change:
                # 地图推进/换图/弹出过面板：旧站位下的不可达结论作废，全部重新来过
                nodes.clear()
            else:
                lkey = st.get("last_key")
                if lkey in nodes:
                    nd = nodes[lkey]
                    nd["hits"] = int(nd.get("hits", 0)) + 1
                    if nd["hits"] >= limit:
                        nd["cool"] = now + cooldown
                        nd["hits"] = 0
                        print(f"[Map] ⚠「{tpl_name}」@{lkey} 累计 {limit} 次无反应 → "
                              f"仅冷却该坐标 {cooldown / 60:.0f} 分钟，改试其他同图标候选")
                    else:
                        # 立即短冷却该点 45 秒，让本轮优先轮换其他候选
                        nd["cool"] = now + 45.0
                        print(f"[Map] 「{tpl_name}」@{lkey} 点完无明显变化 → 该点休息 45s 换其他候选"
                              f"（累计第 {nd['hits']}/{limit} 次）")

        # 2) 收集当前候选，排除冷却中的，优先 hits 小、分数高
        cands = _match_all(img, tpl_name, roi, threshold)
        if not cands:
            st["last_key"] = None
            return None
        alive = []
        for box, score in cands:
            key = self._node_key(nodes, box)
            nd = nodes.setdefault(key, {"hits": 0, "cool": 0.0})
            if now >= float(nd.get("cool", 0.0)):
                alive.append((box, score, key))
        if not alive:
            if now - float(st.get("all_cool_log", 0.0)) > 200:
                st["all_cool_log"] = now
                soon = min(float(nodes[k].get("cool", now)) for k in nodes) - now
                print(f"[Map] 「{tpl_name}」{len(cands)} 个候选均在单点冷却中"
                      f"（最早 {max(1, int(soon))}s 后恢复），本轮让位后续节点")
            st["last_key"] = None
            return None

        # 统一特殊地点池裁决：与所有人像圆、其他图标放在同一池比权重（让位时 prev_roi 保持 None 不误计失败）
        w = _load_weights()
        if tpl_name in NODE_ICON_WKEY:
            dec = _pick_special_location(context, img, w)
            if not dec or dec.get("kind") != "icon" or dec.get("tpl") != tpl_name:
                st["last_key"] = None
                _node_wlog(f"[Map] 「{tpl_name}」本轮让位特殊地点池赢家：{dec.get('label') if dec else '无'}", 30)
                return None

        alive.sort(key=lambda item: (int(nodes[item[2]].get("hits", 0)), -item[1]))
        box, score, key = alive[0]
        cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2
        patch_box = (max(0, cx - 32), max(0, cy - 32), 64, 64)
        st["prev_roi"] = cur_roi
        st["prev_full"] = cur_full
        st["patch_box"] = patch_box
        st["prev_patch"] = _gray_small(img, patch_box, (32, 32))
        st["last_key"] = key
        return box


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
            r = subprocess.run([adb, "-s", serial, "shell", cmd],
                               capture_output=True, text=True, timeout=25)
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
            frozen = now - _stall["t"] >= self.FREEZE_SEC
            if diff > 2.0:                  # 画面在动 → 冻结计时重来
                _stall["t"] = now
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
                if not _stall.get("marked"):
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


# ==================== 前 15 层避开曹操（普通战斗战前确认面板） ====================
# 2026-12-24 用户口径：普通战斗（默认战斗→开始对局）弹出的三将确认面板（开始有「开始对局 / 再想一想」），
# 若当前层数 <= 15 且三张候选卡名条里出现「曹操」，不进入战斗，点「再想一想」退回地图避开。
# 层数来源：主页循环/所有 _read_floor 步骤共同维护的 _map_floor_cache（面板打开时左卡被遮挡，靠缓存读）。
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
    """判定当前帧是否属于「前15层应避开的曹操对局面板」。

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
        info["why"] = "不是「开始对局 / 再想一想」战前确认面板"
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
    """把当前战前面板对应的最近一次地图战斗点位拉进共享黑名单（曹操/虞姬/高速通用，25px 去重）。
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
            ban_txt = (f"，已拉黑该地图战斗点位 @({pt['cx']},{pt['cy']})"
                       f"（该层累计拉黑 {len(lst)} 个，退回地图不再选它）")
        else:
            ban_txt = "（未查到对应地图点位点击记录，未拉黑具体点位）"
        print(f"{prefix}[AvoidCC] 第{floor}层名条认到「曹操」{list(b)} → 避开对局点「再想一想」"
              f"{ban_txt}（本窗口第 {len(_caocao_skip_hist['times'])} 次跳过）")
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
    """默认战斗的选点识别：找地图上「战斗.png」图标，排除本层已出曹操被拉黑的点位；
    选中后记录点击位置，供「避开曹操」把该点位拉黑（不再重复选同一个战斗点位）。"""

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
                if cands and now - _pick_battle_log_at["t"] > 8.0:
                    _pick_battle_log_at["t"] = now
                    print(f"[PickBattle] 第{cur_floor}层当前可见的 {len(cands)} 个战斗图标点位均已因曹操/虞姬/高速/战斗黑名单拉黑，"
                          f"不再重复点同一战斗点位，交回其它节点")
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
                  f"（本层已拉黑 {len(_caocao_banned_points.get(cur_floor if cur_floor is not None else -1) or [])} 个曹操/虞姬/高速点位）")
            return (int(bx), int(by), int(tw), int(th))
        except Exception as e:
            print(f"[PickBattle] 选点异常：{e}")
            return None


@AgentServer.custom_recognition("avoid_caocao")
class AvoidCaoCao(CustomRecognition):
    """前15层普通战斗面板名条有曹操 → 拉黑对应地图点位并返回「再想一想」按钮框。"""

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


# ==================== 所有层数避开虞姬 ====================
# 实机案例 2026-12-24：「垓下之战」普通战斗确认面板（项羽/虞姬/韩信），虞姬在第2张卡名条。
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
    """判定当前帧是否属于「应避开的虞姬对局确认面板」（所有层数生效，不依赖层数缓存）。"""
    now = time.time()
    floor, _age = _cached_map_floor() if "_cached_map_floor" in globals() else (None, 0.0)
    info = {"floor": floor}
    # 面板特征：同时有「开始对局」和「再想一想」
    start_box = next((b for t, b in page if "开始对局" in str(t)), None)
    skip_box = next((b for t, b in page if "再想一想" in str(t)), None)
    if not start_box or not skip_box:
        info["why"] = "不是「开始对局 / 再想一想」战前确认面板"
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
    """所有层数：普通战斗确认面板名条有「虞姬」→ 拉黑对应地图点位并返回「再想一想」按钮框。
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
                    ban_txt = f"，已拉黑该地图战斗点位 @({pt['cx']},{pt['cy']})（累计拉黑 {len(lst)} 个）"
                else:
                    ban_txt = "（未查到对应地图点位点击记录，未拉黑具体点位）"
                print(f"[AvoidYJ] 名条认到「虞姬」{list(info['yj_box'])}"
                      f"（层数缓存={info.get('floor')}）→ 避开并点「再想一想」{ban_txt}"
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


def _me_sync_map(img):
    """换了一张地图就把节点尝试记录清空。

    节点坐标是固定候选位，跨层残留会把新地图上的真节点误判成「已试满 3 次」而跳过，
    表现就是「明明地图上有头像却一直不点」。用整块地图的 24x12 缩略指纹来判换图。
    """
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


def _me_click(context, x, y):
    context.tasker.controller.post_click(*_jitter_pt((x, y))).wait()
    time.sleep(_jitter(1.4))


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
        snap = _me_snap(context)
        hit = _match(snap, "战斗.png", (398, 203, 390, 349), .80) if snap is not None else None
        if not hit:
            return True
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
            print(f"[BattleBlock] 战斗节点 ({cx},{cy}) 点满 {MAP_EVENT_MAX_TRY} 次仍未离开"
                  f"（识别到 {len(circles)} 个节点）→ 返回失败交回流程重启，不再原地空点")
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
            _me_click(context, sx, sy)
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

    # 2026-12-25 01:05 再复盘：回到地图的过渡帧里人像节点是**逐个淡入**的，
    # 旧逻辑只要圆检测非空就 break → 只捕到 1 个圆（正好是被避让的那个）→
    # 其余节点还没画出来 → 又误判「本层节点全命中」→ 原地强制开打。
    # 改成：只有「连续两次读到 ≥2 个节点且位置一致」才认为地图稳定；
    # 只要「再想一想」按钮还在就重点它（最多 3 次），绝不在已回到地图时乱点坐标
    # （防止点到地图上的「结束挑战」或别的节点）。
    circles = []
    back = None
    cur = []
    clicks = 0
    prev = None
    for _i in range(26):                    # 约 12~15 秒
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
            if clicks < 3:
                _me_click(context, rx, ry)          # 内含 ~1.4s 等待
                clicks += 1
            else:
                time.sleep(0.6)
            continue
        cur = _map_event_circles(back)
        if cur:
            pts = [(c[0], c[1]) for c in cur]
            if (prev is not None and len(cur) >= 2 and len(cur) == len(prev)
                    and all(abs(a[0] - b[0]) <= 20 and abs(a[1] - b[1]) <= 20
                            for a, b in zip(cur, prev))):
                circles = cur
                break
            prev = pts
        else:
            prev = None
            # 模板失配兜底：OCR 认出「再想一想」也算还在预览页 → 点它
            if clicks < 3:
                for t, box in _all_ocr(context, PREVIEW_RETHINK_ROI):
                    if "再想" in t or "想一想" in t:
                        rx, ry = box[0] + box[2] // 2, box[1] + box[3] // 2
                        _me_click(context, rx, ry)
                        clicks += 1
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
        circles = _map_event_circles(img)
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
        # 朏朏已独立成权重候选（初次/之后两项权重），它的圆不再交给通用人像扫描去点
        try:
            fh = _match(img, "朏朏.png", _FEIFEI_NODE_ROI, _FEIFEI_NODE_THRESHOLD)
            if fh:
                fx = fh[0][0] + fh[0][2] / 2.0
                fy = fh[0][1] + fh[0][3] / 2.0
                circles = [c for c in circles
                           if not (abs(c[0] - fx) <= 55 and abs(c[1] - fy) <= 55)]
        except Exception:  # noqa: BLE001
            pass
        _me_sync_map(img)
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
            live = [c for c in _map_event_circles(img) if not _node_banned(c[0], c[1])]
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
            sc = int(w.get(cat_key, 0))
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


_attr_resample_after_reset = {"pending": False, "tries": 0, "last_try": 0.0}


# ==================== 层数读取 ====================
# 战斗界面左上是「第N轮」+「144/164」（当前层/总层），地图页左上标题是「千里单骑无尽118」。
# 麒麟扫荡、战斗日常、整理背包的「每 N 层做一次」都靠它。
MAP_FLOOR_ROI = (105, 165, 250, 50)     # 地图左卡「当前挑战：N层」所在区域（逻辑 1280×720）


MAP_FLOOR_MAX_AGE = 1800.0              # 主页层数缓存有效期（秒）


_map_floor_cache = {"floor": None, "ts": 0.0}   # 只在读到有效层数时更新，弹窗遮挡读不到时保留旧值


def _record_floor(v):
    """统一记录层数缓存：所有读层数的步骤读到有效值都走这里，读不到绝不写 None。"""
    if v is not None and 1 <= int(v) <= 999:
        _map_floor_cache["floor"] = int(v)
        _map_floor_cache["ts"] = time.time()
        _floor_cache["floor"] = int(v)


def _sample_map_floor(context, img):
    """在地图主页当前帧上采样层数写入缓存（节流 2 秒，不额外截屏；供被遮挡的对局面板读层数）。"""
    now = time.time()
    if now - _map_floor_sample_ts[0] < 2.0:
        return
    _map_floor_sample_ts[0] = now
    try:
        if img is None or img.shape[0] != 720 or img.shape[1] != 1280:
            return
        # 顺带确认这一帧是地图主页（有「休息」顶栏或当前挑战字样），防别的界面同位置数字污染层数
        for t, _b in _ocr_crop_on_frame(context, img, MAP_FLOOR_ROI, zoom_h=150):
            m = re.search(r"(\d{1,3})\s*层", str(t))
            if m and 1 <= int(m.group(1)) <= 999:
                old = _map_floor_cache["floor"]
                _record_floor(int(m.group(1)))
                if old != int(m.group(1)):
                    print(f"[Floor] 主页层数缓存更新：{old} → {m.group(1)}层")
                break
    except Exception as e:
        if time.time() - _floor_dbg["t"] > 60:
            _floor_dbg["t"] = time.time()
            print(f"[Floor] 主页采样异常：{e}")


_map_floor_sample_ts = [0.0]


def _cached_map_floor():
    """返回 (层数, 记录于多少秒前)；无缓存或超期返回 (None, 0.0)。只读不写。"""
    v = _map_floor_cache["floor"]
    if v is None or not _map_floor_cache["ts"]:
        return None, 0.0
    age = time.time() - _map_floor_cache["ts"]
    if age > MAP_FLOOR_MAX_AGE:
        return None, age
    return v, age


# 十常侍拿西园账簿口径（2026-12-24 用户确认）：
# 西园账簿不在「请选择一项蛊惑」三选一卡面里（那里永远只出 6 种蛊惑 debuff 卡），而是**打十常侍的战斗**战后给的。
# 触发十常侍战斗的方法：不断点击画面上的「十常侍的战斗.png」（左侧十常侍群像模板位置），把战斗点出来。
TEN_PORTRAIT_TPL = "十常侍的战斗.png"


TEN_PORTRAIT_ROI = (60, 30, 460, 500)        # 群像在左半屏，模板 134x106 在 (130,110) 一带


TEN_BATTLE_CLICK_MAX = 30                    # 触发战斗最多连续点击次数


TEN_POKE_TPL_SCORE = 0.7


TEN_MIN_FLOOR = 20                           # 低于 20 层属性不够打不过：选蛊惑卡回图，绝不点群像触发战斗（2026-12-25 用户口径）


# 低层选蛊惑规则（沿用 2026-12-24 前实机验证过的版本）：优先 蛊惑五 > 蛊惑一 > 蛊惑二 > 蛊惑三 > 蛊惑四；
# 蛊惑六（速度固定为1）尽量不选；点击的是卡片「标题」框而不是长描述文字（描述框跨卡缝会点空）。
TEN_BAN_KEYS = ("速度固定", "固定为1", "速度+")


TEN_PICK_RULES = (
    ("蛊惑五·太平百钱翻倍", ("太平百钱", "百钱")),
    ("蛊惑一·战法转天雷", ("天雷", "战法牌")),
    ("蛊惑二·装备牌增强", ("装备牌",)),
    ("蛊惑三·体力上限翻倍", ("桃", "体力上限")),
    ("蛊惑四·行动牌弃牌", ("弃", "行动牌")),
)


def _pick_ten_guhuo_lowfloor(context) -> bool:
    """低于 20 层专用：在蛊惑三选一面板里选一张蛊惑卡（跳过群像战斗），绝不点群像/人物触发战斗。"""
    items = _all_ocr(context)
    texts = [t for t, _ in items]
    titles = [(t, b) for t, b in items if "蛊惑" in t and "请选择" not in t and len(t) <= 10]
    if not titles:
        # 可能还停在「选择事件」/对话页而非蛊惑卡面：不点群像，交给 pipeline 的「十常侍选择事件」继续推进
        print(f"[TenReward] 低层未读到蛊惑卡标题，不点群像战斗，交回 pipeline 继续推进。屏幕文字: {' | '.join(texts)[:160]}")
        return True

    descs = [(t, b) for t, b in items
             if "请选择" not in t and not ("蛊惑" in t and len(t) <= 10)]

    def desc_of(title_box):
        # 三张卡横向并排，标题 y 几乎一样：必须同时限制 y 带与 x 中心距离，防把邻卡说明拼进来串号/连坐禁选
        ty, tx_c = title_box[1], title_box[0] + title_box[2] / 2.0
        mine = sorted(
            (db[1], db[0], dt) for dt, db in descs
            if ty + 14 <= db[1] <= ty + 115 and abs((db[0] + db[2] / 2.0) - tx_c) <= 115
        )
        return "".join(t for *_pos, t in mine)

    def norm(s):
        out = s or ""
        for ch in " 【】[]（）()，。、,.：:；;「」『』·":
            out = out.replace(ch, "")
        return out

    cards = []
    for t, b in titles:
        d = desc_of(b)
        full = norm(t + d)
        banned = any(k in full for k in TEN_BAN_KEYS)
        cards.append((t, b, full, banned, d))
        print(f"[TenReward] 低层候选卡「{t}」→ {d[:40]}{'（蛊惑六·尽量不选）' if banned else ''}")

    pick = None
    for label, keys in TEN_PICK_RULES:
        for t, b, full, banned, d in cards:
            if not banned and any(k in full for k in keys):
                pick = (t, b)
                print(f"[TenReward] 低层命中「{label}」→ 选「{t}」")
                break
        if pick:
            break
    if pick is None:
        # 关键词都没匹配上时，优先挑非禁选的第一张；绝不能退回去点人物触发战斗
        fallback = next(((t, b) for t, b, _f, bn, _d in cards if not bn), cards[0][:2])
        pick = fallback
        print(f"[TenReward] 低层未匹配到优选关键词，兜底选首张可用蛊惑「{pick[0]}」（仍不点群像）")

    t, box = pick
    cx, cy = _click_box(context, box)
    print(f"[TenReward] 低层选蛊惑「{t}」@({cx},{cy})")
    time.sleep(_jitter(1.5))

    for _ in range(3):
        hit = next(((t2, b2) for t2, b2 in _all_ocr(context) if "确定" in t2 or "确认" in t2), None)
        if not hit:
            break
        cx2, cy2 = _click_box(context, hit[1])
        print(f"[TenReward] 低层确认「{hit[0]}」@({cx2},{cy2})")
        time.sleep(_jitter(1.2))

    # 选完蛊惑若弹「是否更换初始手牌」按原安全逻辑点取消（该函数只在 OCR 认到弹窗时才点，不盲点）
    left = _all_ocr(context)
    if not any("蛊惑" in x for x, _ in left):
        _cancel_hand_change_after_ten(context)
    print("[TenReward] 低层蛊惑选择流程结束（全程未点群像触发战斗）")
    return True


def _note_xiyuan_if_seen(texts, source="TenReward"):
    """在屏幕文字里认到「西园账簿/帐薄」→ 记入本局信物账本 _xinwu_obtained（背包永久受保护、绝不挪仓库）。"""
    joined = "".join((t or "").replace(" ", "") for t in (texts or []))
    if "西园" in joined and any(ch in joined for ch in ("账", "帐", "簿", "薄")):
        _mark_xinwu_stash("十常侍", None)
        print(f"[{source}] 认到「西园账簿」字样 → 已记入本局信物账本（本局已拿到西园账簿，之后不再靠蛊惑面板）")
        return True
    return False


def _ten_battle_ready(context, img):
    """十常侍战斗画面是否已加载出来（左上角回合数「第」或底部托管按钮）。"""
    try:
        r_items = _ocr_crop_on_frame(context, img, (55, 45, 110, 40), zoom_h=160) or []
        if any((t or "").strip().startswith("第") or (t or "").strip() == "回" for t, _ in r_items):
            return True
        b_items = _ocr_crop_on_frame(context, img, (1180, 130, 90, 70), zoom_h=160) or []
        if any("托管" in (t or "") for t, _ in b_items):
            return True
    except Exception:
        pass
    return False


def _wait_ten_battle_start(context, timeout=8.0, tag="TenReward"):
    """取消换手牌后战斗要加载几秒：轮询等战斗画面出来再交回 pipeline，避免在加载页误配节点。"""
    deadline = time.time() + timeout
    while time.time() < deadline and not _stopping():
        img = _grab(context)
        if img is not None:
            # 加载途中若又弹一次换手牌，顺手取消
            if _ten_hand_change_cancel_pt(context, img=img) is not None:
                _cancel_hand_change_after_ten(context, tag=tag)
            elif _ten_battle_ready(context, img):
                print(f"[{tag}] 已进入十常侍战斗画面 ✓ 交回战斗循环接管")
                return True
            # 顺带识别屏幕上的西园账簿提示
            try:
                txts = [t for t, _ in (_ocr_crop_on_frame(context, img, (200, 120, 880, 520), zoom_h=440) or [])]
                _note_xiyuan_if_seen(txts, source=tag)
            except Exception:
                pass
        time.sleep(_jitter(0.8))
    print(f"[{tag}] 等待战斗画面 {int(timeout)}s 未完全加载，交回 pipeline 由临时战斗/战斗内接续接管")
    return True


def _trigger_ten_battle(context, tag="TenReward"):
    """不断点击「十常侍的战斗.png」群像位置触发十常侍战斗，认到换手牌弹窗就点取消让战斗开打。
    全程不点任何蛊惑三选一卡（选蛊惑会直接回地图、拿不到西园账簿）。"""
    _fl = _map_floor_cache.get("floor")
    if _fl is None:
        _fl = _read_floor_cached(context)
    if _fl is not None and _fl < TEN_MIN_FLOOR:
        print(f"[{tag}] 当前层数 {_fl} < {TEN_MIN_FLOOR}，禁止点群像触发十常侍战斗（交回选蛊惑流程）")
        return _pick_ten_guhuo_lowfloor(context)
    for i in range(TEN_BATTLE_CLICK_MAX):
        if _stopping():
            return True
        img = _grab(context)
        if img is None:
            time.sleep(_jitter(0.6))
            continue
        # 1) 若已经弹出「是否需要更换初始手牌？」→ 点取消，战斗即触发
        cancel_pt = _ten_hand_change_cancel_pt(context, img=img)
        if cancel_pt is not None:
            print(f"[{tag}] 战斗已触发（认到换手牌弹窗）→ 点取消进战斗（不选蛊惑）")
            _cancel_hand_change_after_ten(context, tag=tag)
            _wait_ten_battle_start(context, timeout=8.0, tag=tag)
            return True

        # 2) 按十常侍的战斗.png 模板匹配位置点群像（不断点击触发战斗）
        match = _match(img, TEN_PORTRAIT_TPL, TEN_PORTRAIT_ROI, TEN_POKE_TPL_SCORE)
        if match is not None:
            (bx, by, bw, bh), score = match
            px, py = _jitter_pt((bx + bw // 2, by + bh // 2), 8)
            context.tasker.controller.post_click(px, py).wait()
            print(f"[{tag}] 点十常侍战斗群像[{score}]（第{i + 1}下）@({px},{py})")
        else:
            # 模板这帧没对上：看屏幕是不是还停在十常侍事件/蛊惑面板，是则用群像区兜底点
            txts = [t for t, _b in _ocr_crop_on_frame(context, img, (350, 150, 750, 500), zoom_h=400)]
            joined = "".join(t or "" for t in txts)
            if not any(k in joined for k in ("蛊惑", "十常侍", "选择", "阉人", "底线", "好东西")):
                print(f"[{tag}] 群像模板消失且事件文字也没了（第{i + 1}下后），停止点击交回 pipeline（不选蛊惑）")
                if _ten_hand_change_cancel_pt(context, img=img) is not None:
                    _cancel_hand_change_after_ten(context, tag=tag)
                    _wait_ten_battle_start(context, timeout=8.0, tag=tag)
                return True
            px, py = TEN_POKE_PTS[i % len(TEN_POKE_PTS)]
            context.tasker.controller.post_click(*_jitter_pt((px, py), 8)).wait()
            print(f"[{tag}] 群像模板未匹配到，兜底点人物区（第{i + 1}下）@({px},{py})")
        time.sleep(_jitter(0.75))

    print(f"[{tag}] 连点 {TEN_BATTLE_CLICK_MAX} 次仍未见换手牌弹窗，最后做一次安全取消后交回 pipeline")
    _cancel_hand_change_after_ten(context, tag=tag)
    return True


# 运行期自动补录的「信物名 → 归属武将」持久化文件：进程启动/重载动作时自动合并进 XINWU_OWNER
XINWU_AUTO_OWNER_JSON = os.path.normpath(os.path.join(
    CONFIG_DIR, "..", "resource", "xinwu_auto_owner.json"))


def _xinwu_load_auto_owner_into_table():
    try:
        if os.path.exists(XINWU_AUTO_OWNER_JSON):
            data = json.load(open(XINWU_AUTO_OWNER_JSON, encoding="utf-8"))
            if isinstance(data, dict):
                for k, v in data.items():
                    k = (k or "").replace(" ", "").strip()
                    v = (v or "").strip()
                    if k and v and not _xinwu_owner_for_name(k):
                        XINWU_OWNER[k] = v
    except Exception as e:
        print(f"[XinwuTpl] 读取自动补录归属表失败（忽略不影响运行）: {e}")


# 进程启动/重载动作时自动合并运行期补录的「信物名 → 归属武将」表（合并 v3.1.3 时漏了这行调用）
_xinwu_load_auto_owner_into_table()


# v3.0.12：商店门限的「连续拒绝」计数（见 ShopMoneyGate.analyze）
_gate_refuse = {"key": None, "n": 0}


# ==================== 游戏弹窗兜底：新资源更新提示 ====================
# 实机（1280x720 画布）：游戏会冷不丁弹「提示 / 检测到有新资源可下载是否更新？」，
# 正好盖在赠礼、地图、结算上面，助手完全看不到底下的武将卡和按钮，
# 于是每 5 秒空点一次、20 秒判「流程未走通」。2026-10-30 这轮连着中止 3 次就是它。
POPUP_OK = (532, 475)         # 「确定」= 更新（1280x720 画布）


def _entry_sleep(sec: float) -> bool:
    """分段睡眠（可被停止标志打断）；正常睡满返回 True，被停止打断返回 False。"""
    end = time.time() + max(0.0, float(sec))
    while True:
        if _stopping():
            return False
        rem = end - time.time()
        if rem <= 0:
            return True
        time.sleep(min(0.1, rem))


def _map_entry_panel_open(context, kind: str) -> bool:
    """双击进入动作里检查火堆/福袋面板是否已弹出（口径与 fire_panel / fubai_event 识别一致）。"""
    try:
        if kind == "fire":
            return len(_fire_rows(context)) >= 2
        # 福袋：复用 FubaiEvent 识别（_page_ocr 短缓存保证 28 个事件只做 1 次 OCR）
        raw = _grab(context)
        if raw is None:
            return False
        canvas = _canvas(raw)
        _page_ocr_cache.update({"ts": 0.0, "data": None})

        class _Arg:
            image = canvas
            custom_recognition_param = {}

        arg = _Arg()
        probe = FubaiEvent()
        for ev in FUBAI_EVENTS:
            arg.custom_recognition_param = {"event": ev}
            if probe.analyze(context, arg) is not None:
                return True
    except Exception as e:
        print(f"[MapEntry] 面板已开检测异常(按未开继续): {type(e).__name__}: {e}")
    return False


@AgentServer.custom_action("map_icon_entry_click")
class MapIconEntryClick(CustomAction):
    """火堆/福袋地图图标「间隔 1 秒双击进入」动作（2026-12-25 用户口径）：

    日志实证点 1 次图标就开的案例极少（多数成功进入实际点了 2~3 下图标，第一下常被吞）。
    流程：点第 1 下 → 约 1 秒后检查面板是否已开（已开则不点第 2 下，避免误点面板内部）
          → 未开补点第 2 下 → 交回 pipeline next 轮询；仍不开由节点 timeout + on_error 约 2~5 秒回地图重点。
    """

    def run(self, context, argv):
        param = _param_dict(argv)
        node_name = str(getattr(argv, "node_name", "") or "")
        kind = str(param.get("kind") or ("fire" if "火堆" in node_name else "fubai"))
        label = "火堆" if kind == "fire" else "福袋"
        tpl_name = f"{label}.png"

        cx, cy = 0, 0
        box = getattr(argv, "box", None)
        try:
            if box is not None and hasattr(box, "x"):
                bx, by, bw, bh = int(box.x), int(box.y), int(box.w), int(box.h)
            elif box is not None:
                bx, by, bw, bh = [int(v) for v in list(box)[:4]]
            else:
                raise ValueError("box is None")
            cx, cy = bx + bw // 2, by + bh // 2
        except Exception:
            img0 = _grab(context)
            hit = _match(_canvas(img0), tpl_name, (407, 209, 374, 336), 0.8) if img0 is not None else None
            if hit:
                bx, by, bw, bh = hit[0]
                cx, cy = bx + bw // 2, by + bh // 2
            else:
                print(f"[MapEntry] {label} 未拿到识别框且模板兜底未中，本次不盲点")
                return True

        t0 = time.time()
        x1, y1 = _jitter_pt((cx, cy))
        context.tasker.controller.post_click(x1, y1).wait()
        print(f"[MapEntry] {label} 第 1 次点击图标 ({x1},{y1})")

        # 睡到约 0.65s 做面板检查（检查含 OCR 约 0.3s，出结果时距第 1 下正好约 1 秒）
        if not _entry_sleep(0.65):
            return True
        if _map_entry_panel_open(context, kind):
            print(f"[MapEntry] {label} 第 1 次点击已打开面板 ✓ 免点第 2 下")
            return True

        # 补足与第 1 下的间隔 >= 1.0 秒（若 OCR 检查本身已超 1 秒则立即点）
        rem = 1.0 - (time.time() - t0)
        if rem > 0 and not _entry_sleep(rem):
            return True
        x2, y2 = _jitter_pt((cx, cy))
        context.tasker.controller.post_click(x2, y2).wait()
        dt = time.time() - t0
        print(f"[MapEntry] {label} 面板未开，间隔 {dt:.2f}s 补点第 2 次 ({x2},{y2})；若仍未进交由地图超时重试")
        return True


# ==================== 地图页空转看门狗（v3.0.12） ====================
# 2026-12-13 13:00 实机：地图上一个节点都命不中（商店门限被 603 次误判、人像节点全被拉黑、
# 火堆又在节点冷却里），流水线在「继续战斗」原地空转 20 分钟，restartCount 到 5 之后
# 永久停摆，只能靠人看出来。战斗有空转检测（battle_stall），地图一直没有。
# 这里同时看两个信号，任一成立就算空转：
#   ① 地图区域像素 3 分钟没变（MAD < 2）—— 界面冻死，或者点的全都不是节点；
#   ② 距上次「地图上有实质动作」超过 15 分钟 —— 地图还在动（云飘、装饰动画），但流程不推进。
# 命中后：清掉人像拉黑 + 节点冷却、存图、打 ⚠ 日志；两次都救不回来就给外部看门狗留
# tools/tmp/client_frozen.txt，由它重启游戏客户端（agent 自己不能重启任务）。
_map_progress = [0.0]        # 最近一次「地图上有实质动作」的时间


_map_stall = {"prev": None, "last_change": 0.0, "stage": 0,
              "last_call": 0.0, "shots": 0}


def _map_poke(_tag: str = "") -> None:
    """地图上有实质动作（点到人像、放行节点、进店）→ 空转计时重来。"""
    _map_progress[0] = time.time()


@AgentServer.custom_recognition("map_stall")
class MapStall(CustomRecognition):
    CHECK_GAP = 6.0         # 两次判定至少隔 6 秒（「继续战斗」每秒都在跑）
    STATIC_SEC = 180.0      # 地图画面 3 分钟没变化，且
    NO_POKE_SEC = 180.0     # 3 分钟内没有任何实质动作
    HARD_SEC = 900.0        # 兜底：15 分钟没动作，不管画面动没动
    MARKER_SEC = 480.0      # 空转满 8 分钟还没救回来 → 让外部看门狗重启客户端
    SHOT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "tools", "tmp")
    MARKER = os.path.join(SHOT_DIR, "client_frozen.txt")

    def _save(self, img, tag):
        try:
            os.makedirs(self.SHOT_DIR, exist_ok=True)
            p = os.path.join(self.SHOT_DIR,
                             f"mapstall_{time.strftime('%m%d_%H%M%S')}_{tag}.jpg")
            cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 85])[1].tofile(p)
            _map_stall["shots"] += 1
            print(f"[MapStall] 现场图 {p}")
        except Exception:
            pass

    def _marker(self, idle):
        try:
            os.makedirs(self.SHOT_DIR, exist_ok=True)
            with open(self.MARKER, "w", encoding="utf-8") as fp:
                fp.write("%s 地图空转 %ds，请重启游戏客户端\n"
                         % (time.strftime("%Y-%m-%d %H:%M:%S"), int(idle)))
            print("[MapStall] ⚠⚠ 已写 tools/tmp/client_frozen.txt（外部看门狗会重启客户端）")
        except Exception as exc:
            print(f"[MapStall] 写标记失败：{exc}")

    def analyze(self, context, argv):
        try:
            return self._run(context, argv)
        except Exception as exc:
            print(f"[MapStall] 看门狗自身异常（忽略）：{exc}")
        return None

    def _run(self, context, argv):
        now = time.time()
        if now - _map_stall["last_call"] < self.CHECK_GAP:
            return None
        # 上一次调用是很久以前 = 中间离开过地图（去打了一场）→ 当新会话，别拿旧计时误判
        if _map_stall["last_call"] and now - _map_stall["last_call"] > 60:
            _map_stall["stage"] = 0
            _map_stall["prev"] = None
            _map_progress[0] = now
        _map_stall["last_call"] = now

        img = _canvas(getattr(argv, "image", None))
        if img is None:
            return None
        # 只有地图页才有左侧「当前挑战：N层」，战斗/结算/弹窗一律不算空转
        if _read_floor_cached(context, ttl=20) is None:
            return None
        if not _map_progress[0]:
            _map_progress[0] = now

        x0, y0, w, h = MAP_AREA
        sub = img[y0:y0 + h, x0:x0 + w]
        if sub.size == 0:
            return None
        small = cv2.resize(cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY), (64, 64),
                           interpolation=cv2.INTER_AREA).astype(np.float32)
        prev = _map_stall["prev"]
        if prev is None or prev.shape != small.shape:
            _map_stall["prev"], _map_stall["last_change"] = small, now
            return None
        mad = float(np.abs(small - prev).mean())
        _map_stall["prev"] = small
        if mad >= 2.0:
            _map_stall["last_change"] = now

        static = now - _map_stall["last_change"]
        idle = now - _map_progress[0]
        # 心跳：每 5 分钟报一次，证明看门狗真的在跑（不然它静默工作，出问题看不出是不是它没加载）
        if idle >= 300 and now - _map_stall.get("beat", 0.0) >= 300:
            _map_stall["beat"] = now
            print(f"[MapStall] 在线：地图已 {int(idle)}s 没有实质动作（画面 {int(static)}s 没变）")
        if not ((static >= self.STATIC_SEC and idle >= self.NO_POKE_SEC) or idle >= self.HARD_SEC):
            return None

        _map_stall["stage"] += 1
        stage = _map_stall["stage"]
        _map_progress[0] = now
        _map_stall["last_change"] = now
        self._save(img, f"stage{stage}")

        # ① 一律先清掉「人像拉黑 + 节点冷却」：13:00 那次就是这两样把路全堵死的
        with _map_event_lock:
            n_try, n_ban = len(_map_event_tries), len(_map_event_ban_at)
            _map_event_tries.clear()
            _map_event_ban_at.clear()
        n_cool = 0
        for st in MapNodeGuard._state.values():
            if st.get("cool", 0.0) > now:
                st["cool"], st["hits"] = 0.0, 0
                n_cool += 1
        print(f"[MapStall] ⚠ 地图空转 {int(idle)}s（画面 {int(static)}s 没变，第 {stage} 次）"
              f"→ 清掉人像拉黑 {n_try}/{n_ban}、节点冷却 {n_cool}，重新探路")

        # ② 两次都没救回来 → 大概率是客户端本身不接受触摸（13:00 那种），交给外部看门狗
        if stage >= 2 or idle >= self.MARKER_SEC:
            self._marker(idle)
        return None


_map_event_ban_at = {}       # {格子: 拉黑时间}，超过 MAP_EVENT_BAN_TTL 自动解封（v3.0.9）


# 2026-12-25 用户口径：「小狗挡道」不参与，且该事件并不固定出现在同一点位，
# 拉黑点位没用 → 用原地图模板 狗卡.png 做图片识别，命中即跳过该事件本身（不点开）。
KAKA_TPL = "狗卡.png"


KAKA_MATCH_THRESHOLD = 0.55


KAKA_ORANGE_MIN = 0.18   # 狗卡模板橙色占比 ~0.325，地图云/沙地误报 ~0.002


def _is_kaka_node(img, cx, cy, r):
    """判断地图人像圆是否为「小狗挡道/狗卡」节点：模板匹配 + 橙色特征双重确认。"""
    tpl = _tpl(KAKA_TPL)
    if img is None or tpl is None:
        return False
    pad = 6
    x1, y1 = max(0, cx - r - pad), max(0, cy - r - pad)
    x2, y2 = min(img.shape[1], cx + r + pad), min(img.shape[0], cy + r + pad)
    sub = img[y1:y2, x1:x2]
    if sub.shape[0] < tpl.shape[0] or sub.shape[1] < tpl.shape[1]:
        return False
    res = cv2.matchTemplate(sub, tpl, cv2.TM_CCOEFF_NORMED)
    _, mx, _, ml = cv2.minMaxLoc(res)
    if mx < KAKA_MATCH_THRESHOLD:
        return False
    m = sub[ml[1]:ml[1] + tpl.shape[0], ml[0]:ml[0] + tpl.shape[1]]
    hsv = cv2.cvtColor(m, cv2.COLOR_BGR2HSV)
    orange = float(((hsv[:, :, 0] >= 8) & (hsv[:, :, 0] <= 28)
                    & (hsv[:, :, 1] >= 100) & (hsv[:, :, 2] >= 120)).mean())
    return orange >= KAKA_ORANGE_MIN


def _filter_kaka_circles(img, circles):
    """按图片识别剔除「小狗挡道/狗卡」人像节点，返回 (保留列表, 剔除数)。"""
    kept = []
    skipped = 0
    for c in circles:
        if _is_kaka_node(img, c[0], c[1], c[2]):
            skipped += 1
            print(f"[MapEvent] 图片识别到「小狗挡道/狗卡」节点 ({c[0]},{c[1]}) → 跳过该事件，不点开")
            continue
        kept.append(c)
    return kept, skipped


# 绿字识别受光线/动画影响偶尔判 0 时，用明确的正面效果词兜底，
# 避免「该拿的增益项」和「纯空选项」同分后误点左边第一个。
EVENT_GOOD = (
    ("获得技能", 18), ("体力上限+", 16), ("体力上限＋", 16),
    ("回复", 12), ("恢复", 12), ("伤害+", 12), ("伤害＋", 12),
    ("手牌上限+", 10), ("太平百钱+", 10), ("摸牌+", 8),
)


def _event_three_visible(context):
    """底部三选一面板是否还在（识别与点击后复核共用同一把尺子）"""
    page = _all_ocr(context)
    if not page:
        return False
    text = " ".join(t for t, _ in page)
    # 战斗界面底部也是「三段都有字」的手牌区，不排除的话会疯狂点手牌，
    # 实测能连点一分多钟把整场战斗卡死
    if any(k in text for k in EVENT_NOT_THREE):
        return False
    if sum(1 for k in CITY_KEYS if k in text) >= 2:
        return False
    y1, y2 = EVENT_BAR[1], EVENT_BAR[1] + EVENT_BAR[3]
    width = 1280
    hit = [0, 0, 0]
    for _t, box in page:
        if not (y1 <= box[1] + box[3] // 2 <= y2):
            continue
        cx = box[0] + box[2] // 2
        hit[min(2, max(0, int(cx * 3 // width)))] += 1
    # 以前要求三段全有字，但 OCR 偶尔漏掉一整段 → 识别直接判"不是三选一"、
    # 动作层却允许两段，结果两边不一致掉进"流程未走通"。这里统一成 ≥2 段。
    return sum(1 for n in hit if n) >= 2


# ==================== 火堆休息：三选一，按九项候选池优先级挑 ====================
# 实际面板是三选一：系统从下面九个候选里随机抽三个展示。
# 旧「火堆选择」是 OCR(expected=["以逸待劳","稳中求进","固本培元","劫营速战"],
# order_by="Expected") + Click：ROI 只盖 [85,533,519,44]（左半屏），右半选项根本读不到；
# 而且 order_by=Expected 永远点列表第一个，认不到就点空、面板留着直到 3 秒超时。
# 现在全宽放大 OCR 认出当前抽到的三项，按九项全局优先级从这三项里挑最高的一项，
# 点完复查面板有没有关。
# 用户口径（2026-12-23）：九项候选池优先级固定为
# 秣马厉兵 > 劫营速战 > 以逸待劳 > 固本培元 > 稳中求进 > 养精蓄锐 > 积草屯粮 > 研读兵法 > 广纳贤才
FIRE_OPTIONS = (
    "秣马厉兵", "劫营速战", "以逸待劳", "固本培元", "稳中求进",
    "养精蓄锐", "积草屯粮", "研读兵法", "广纳贤才",
)


FIRE_ROI = (0, 510, 1280, 170)      # 底部三张选项卡（标题 + 效果说明）


FIRE_FALLBACK = (190, 588)          # OCR 全丢时点第一张卡中心


def _fire_rows(context):
    """火堆面板上认得出的选项 [(选项名, 标题框)]，按画布 x 从左到右。"""
    found = []
    seen = set()
    for t, box in _ocr_up(context, FIRE_ROI, zoom_h=420):
        for name in FIRE_OPTIONS:
            if name in t and name not in seen:
                seen.add(name)
                found.append((name, box))
                break
    return sorted(found, key=lambda x: x[1][0])


@AgentServer.custom_recognition("fire_panel")
class FirePanel(CustomRecognition):
    """火堆三选一面板：认到至少两个选项名才算，避免在主城/地图上误触发"""

    def analyze(self, context, argv):
        rows = _fire_rows(context)
        if len(rows) < 2:
            return None
        return (FIRE_ROI[0], FIRE_ROI[1], FIRE_ROI[2], FIRE_ROI[3])


# ==================== 福袋分支：三组旧事件 + 九组新事件 + 2026-12-24 新增十六组 ====================
# 用户 2026-12-23 提供的事件分支。福袋点开后按 pipeline 的福袋.next 依次试探；
# 命中后由 handle_fubai_event 逐级读屏，按下面的分数挑当层收益最高的一项，
# 点完复核画面是否推进。**分数越低越优先（与赠礼一致）**：10 最高、20 次选、30 兜底……同分同档。
# 分数只在同一层内比较（不同层的选项不会同时出现在屏幕上），要改偏好直接调数字即可，不必动逻辑。
FUBAI_EVENTS = {
    "蜀汉二杰": {
        # 注意：「张飞」现属于「战前痛饮」，不能放在这里当标题词，否则会抢流程
        "titles": ("蜀汉二杰", "蜀汉双杰"),
        # 2026-12-24 用户实测的完整选项树与出现顺序（分数按层级递增，不同分支不会同屏）：
        # 第1层：还是走吧 / 看看热闹 / 上前调解
        #   选「还是走吧」→ 第2层A：连夜抓紧赶路 / 找个客栈休息(-5钱,体+2) / 去喝一杯再说(-5钱,添3张酒)
        #     选「连夜抓紧赶路」→ 第3层A：给钱 / 硬刚 / 装疯
        #     选「找个客栈休息」→ 第3层B：质问 / 佯装睡着 / 求饶
        #     选「去喝一杯再说」→ 事件结束
        #   选「看看热闹」(速度-1,添2牌) → 第2层C：说走就走(添2酒) / 着急赶路(速度+2,体-1) / 不会喝酒(删5张【杀】)
        #     选「说走就走」→ 第3层C：猪肉 / 绿豆 / 都好吃（任选其一后结束）
        #     选「着急赶路」或「不会喝酒」→ 事件结束
        #   选「上前调解」(速度-2) → 第2层D：溜之大吉 / 苦口婆心 / 严厉斥责（任选其一后结束）
        "pick": {
            # ---- 第1层（初始三选一）----
            "还是走吧": 10,        # 速度+1，删 1 青龙偃月刀 + 1 丈八蛇矛
            "看看热闹": 20,        # 速度-1，随机添 2 张牌
            "上前调解": 30,        # 速度-2
            # ---- 第2层A（选「还是走吧」后）----
            "连夜抓紧赶路": 40,    # → 第3层A（给钱 / 硬刚 / 装疯）
            "找个客栈休息": 50,    # -5 钱，体+2；→ 第3层B（质问 / 佯装睡着 / 求饶）
            "去喝一杯再说": 60,    # -5 钱，添 3 张酒；结束
            # ---- 第2层C（选「看看热闹」后）----
            "说走就走": 70,        # 添 2 酒；→ 第3层C（猪肉 / 绿豆 / 都好吃）
            "着急赶路": 80,        # 速度+2，体力-1；结束
            "不会喝酒": 90,        # 删 5 张【杀】；结束
            # ---- 第3层A（选「连夜抓紧赶路」后）----
            "给钱": 100,           # 速度+10，失去全部钱
            "硬刚": 110,           # 【杀】伤害+2
            "装疯": 120,           # 行动牌转随机战法牌，战法伤害转移至【杀】伤害
            # ---- 第3层B（选「找个客栈休息」后）----
            "质问": 130,           # 【杀】伤害+2
            "佯装睡着": 140,       # 战法伤害+4，失全部钱
            "求饶": 150,           # 【杀】伤害随机转其他属性，失一半钱
            # ---- 第3层C（选「说走就走」后）----
            "猪肉": 160,           # 战法增伤-1，得张飞信物
            "绿豆": 170,           # 得关羽信物
            "都好吃": 180,         # 随机添武将牌
            # ---- 第2层D（选「上前调解」后）----
            "溜之大吉": 190,       # 得 1 行囊
            "苦口婆心": 200,       # 战法增伤+2
            "严厉斥责": 210,       # 初始手牌+2
        },
    },
    "仙人来访": {
        "titles": ("仙人来访",),
        # 用户口径：只走「不予搭理 → 径直离去」（速度+1+2，之后两战每战结束再+1），
        # 其余分支（含原次选「帮他办事 → 上前阻拦」）全部删除，不参与识别与点击。
        "pick": {
            "不予搭理": 10,       # 速度+1
            "径直离去": 20,       # 速度+2，之后 2 战每战结束速度+1
        },
    },
    "汉家集市": {
        "titles": ("汉家集市", "刘邦", "刘备"),
        # 用户口径：主选「买一双鞋」，备选「还是走吧」；其余分支删除。
        # 保留「一双草鞋」作入口词：第一层若先显示它，点开后才会出现买一双鞋/还是走吧。
        "pick": {
            "买一双鞋": 10,       # 主选项：-8 钱，速度+3
            "还是走吧": 20,       # 备选：速度+1
            "一双草鞋": 30,       # 入口：添 1 张【杀】
        },
    },
    # ---------- 以下九组为用户新增的福袋事件 ----------
    "造船大业": {
        "titles": ("造船大业", "甘宁"),
        # 2026-12-25 按真实采集【】标题校正键名与分值（效果与原口径一一对应）
        "pick": {
            "出钱": 10,           # 太平百钱-15，速度+4
            "出力": 20,           # 之后 3 战每战结束 -1 体，之后速度+4
            "不关我事": 30,       # 速度+2（原键「无视」与真实标题不符）
        },
    },
    "盗贼作祟": {
        "titles": ("盗贼作祟", "蔡文姬"),
        "pick": {
            "无视": 10,           # 速度+4，之后 3 战每战失 5 钱（用户指定：最高优先）
            "帮忙追捕": 20,       # -2 体，得蔡文姬武将牌
            "帮忙报官": 30,       # 速度-2，战法伤害+1
        },
    },
    "琴弦裂帛": {
        "titles": ("琴弦裂帛", "周瑜"),
        "pick": {
            "假意应允": 10,       # 速度+4，删 8 张火属性牌
            "渡江送信": 20,       # 速度+2，-10 钱
            "拆信偷看": 30,       # 速度-1，添 2 张「易」
        },
    },
    "世子之争": {
        "titles": ("世子之争", "扶苏"),
        "pick": {
            "静待时机": 10,       # 默认首选：每战结束若体力>15 与赵高战，胜后全属性+1
            "远逃海外": 20,       # 速度+4，【杀】伤-2，战法伤+1
            "兴兵夺权": 30,       # 默认末选（高风险）；主页缓存血量>15 时在动作里动态提到第一
        },
    },
    "鸿门执剑": {
        "titles": ("鸿门执剑", "范增"),
        "pick": {
            "赶紧溜走": 10,       # 速度+3，3 战后与项羽范增战（用户指定：最高优先）
            "啊？我？": 20,       # 战法增伤+2，随机删 6 张行动牌
            "啊我": 20,           # OCR 漏标点时的别名
            "说干就干": 30,       # 增强 6 张装备，与刘邦樊哙战
        },
    },
    "余音绕梁": {
        "titles": ("余音绕梁", "韩娥"),
        # 2026-12-25 按真实采集【】标题校正键名与分值（效果与原口径一一对应）
        "pick": {
            "另寻他法": 10,       # 失一半钱，速度+3
            "恳请放歌退敌": 20,   # 【杀】伤+2，之后 3 战行动后弃 2 牌
            "献己为质保她平安": 30, # 体力上限-3，3 战后韩娥入队（原键「以身担保」）
        },
    },
    "醉酒奉孝": {
        "titles": ("醉酒奉孝", "郭嘉"),
        # 用户指定：一口回绝 > 表示质疑（兜底）> 请他喝酒（也可以选，优先度最低）
        "pick": {
            "一口回绝": 10,       # 速度+2（首选）
            "表示质疑": 20,       # 2 张战法牌转行动牌（次选/兜底）
            "请他喝酒": 30,       # -8 钱，添郭嘉武将牌（最低优先，前两项都没认到/没点动时才选）
        },
    },
    "长坂孤灯": {
        "titles": ("长坂孤灯", "赵云"),
        # 2026-12-25 按真实采集【】标题校正键名与分值（效果与原口径一一对应）
        "pick": {
            "从密道撤离": 10,     # 速度+2
            "捂住他的嘴": 20,     # 速度+1，3 战后得赵云武将牌（原键「封口」）
            "引开追兵": 30,       # 与曹操张郃战，胜利得赵云信物
        },
    },
    "战前痛饮": {
        "titles": ("战前痛饮", "张飞"),
        "pick": {
            "痛饮": 10,           # 默认首选：回 1 体，之后 2 战每战结束速度+1
            "规劝": 20,           # 默认次选：删 2 张【闪】，得张飞武将牌
            "连夜离开": 30,       # 默认末选：得行囊；主页缓存背包满(N==M)时动态提到第一（8/8→8/9）
        },
    },
    # ---------- 2026-12-24 用户新增十六组福袋事件（王异·复仇烛火内容相同只配一份） ----------
    # titles 只放四字专属事件名，不放人名：人名（如曹操/甘宁）会出现在别的事件选项说明里，避免抢识别。
    "治国之道": {
        "titles": ("治国之道",),
        # pick 的键对应【武】【仁】【法】标签字（匹配逻辑见 _fubai_options 治国之道专支）
        "pick": {
            "武": 10,            # 【杀】伤+2，之后 3 战手牌上限-1（延续原治国之道选武口径）
            "仁": 20,            # 【杀】伤害全部转战法伤害
            "法": 30,            # 李斯入队
        },
    },
    "篝火狐鸣": {
        "titles": ("篝火狐鸣",),
        "pick": {
            "大声恐吓": 10,      # 战法增伤-1，【杀】伤+1（用户指定：最高优先）
            "悄悄靠近": 20,      # 添2张「狐鸣」，得30钱
            "继续休息": 30,      # 随机删2牌，回1体
        },
    },
    "遭遇黥布": {
        "titles": ("遭遇黥布",),
        # 2026-12-25 按真实采集【】标题校正键名与分值（效果与原口径一一对应）
        "pick": {
            "正面交锋": 10,      # 【杀】伤+1，与强化英布战（用户指定：最高优先）
            "交个朋友": 20,      # 删全部休养生息，英布并肩作战
            "躲在暗处": 30,      # 战法增伤+1
        },
    },
    "垓下去留": {
        "titles": ("垓下去留",),
        # 2026-12-25 按真实采集【】标题校正键名与分值（效果与原口径一一对应）
        "pick": {
            "坚持留下": 10,      # 【杀】伤+1，与强化刘邦战（用户指定：最高优先）
            "答应离开": 20,      # 【杀】伤害翻倍并随机转移至其他属性
            "再等等看": 30,      # 速度随机转移至其他属性
        },
    },
    "奸雄相邀": {
        "titles": ("奸雄相邀",),
        "pick": {
            "谈谈条件": 10,      # 得30钱，8战后失30钱并战曹操
            "一口答应": 20,      # 得曹操信物，8战后失去，对战强化曹操
            "婉拒": 30,          # 连续3战每战添武将牌，之后战强化曹操
        },
    },
    "重金买计": {
        "titles": ("重金买计",),
        # 2026-12-25 按真实采集【】标题校正键名与分值（效果与原口径一一对应）
        "pick": {
            "另寻他人": 10,      # 2战后得张良太公六韬（原键「换人」）
            "讨价还价": 20,      # 连续6战每战添1陈平战法并-5钱（原键「砍价」）
            "忍痛散财": 30,      # -40钱，添陈平6专属战法牌（原键「散财」）
        },
    },
    "复仇烛火": {
        "titles": ("复仇烛火",),
        "pick": {
            "承诺完成": 10,      # 复制全部行动牌加入牌堆
            "向官府告发": 20,    # 随机删8张牌
            "从长计议": 30,      # 连续10战每战添1张【杀】
        },
    },
    "铜雀春深": {
        "titles": ("铜雀春深",),
        "pick": {
            "英雄救美": 10,      # 得半数水属性牌数的钱，战曹操
            "告知曹操": 20,      # 【杀】伤-1，添大乔武将牌
            "旁观": 30,          # 随机删8张水属性牌
        },
    },
    "虎符在手": {
        "titles": ("虎符在手",),
        "pick": {
            "杀帅夺军": 10,      # -2体，复制8张装备牌
            "威逼利诱": 20,      # 50%消耗6钱，50%失2点随机属性，复制8张行动牌
            "晓之以理": 30,      # 速度-2，复制8张战法牌
        },
    },
    "辕门射戟": {
        "titles": ("辕门射戟",),
        "pick": {
            "同意赌约": 10,      # 随机2个战役属性+1（用户指定：最高优先）
            "拒绝": 20,          # 战吕布，胜利得吕布武将牌
            "干扰": 30,          # 战张辽，胜利得张辽武将牌
        },
    },
    "窃符事泄": {
        "titles": ("窃符事泄",),
        "pick": {
            "放她离开": 10,      # 3战后如姬入队
            "夺兵符": 20,        # 战如姬信陵君，胜利得魏虎符
            "揭发": 30,          # 添魏虎符，2战后删虎符及2张随机牌
        },
    },
    "天公作法": {
        "titles": ("天公作法",),
        # 2026-12-25 按真实采集【】标题校正键名与分值（效果与原口径一一对应）
        "pick": {
            "拒绝迷信": 10,      # 无类型牌全转行动牌（用户指定：最高优先）
            "欣然接受": 20,      # 双方各添2张符水，回2体
            "报告朝廷": 30,      # 战三兄弟，胜利得三人武将牌（原键「上报朝廷」）
        },
    },
    "锦帆夜渡": {
        "titles": ("锦帆夜渡",),
        "pick": {
            "隐瞒消息": 10,      # 战法伤+1，下场战后-2体
            "搜查船只": 20,      # 删2防具，增强4装备
            "引开敌船": 30,      # 战曹操，胜利得甘宁武将牌
        },
    },
    "老将之忧": {
        "titles": ("老将之忧",),
        # 2026-12-24 用户指定：上书绝对不选（pick 里保留仅供事件识别计数，动作中强制剔除、重试也不碰）
        "pick": {
            "吃喝": 10,          # 添2桃2酒（首选）
            "披甲": 20,          # 随机添4装备（次选）
            "上书": 30,          # 得40钱，【杀】伤-1（绝不选！仅用于识别占位）
        },
    },
    "三顾茅庐": {
        "titles": ("三顾茅庐",),
        # 2026-12-24 用户指定：只能选「叫醒」并多次点，绝不去选另两项（另两项仅留作识别占位）
        "pick": {
            "叫醒": 10,          # 随机删2战法牌，得诸葛亮武将牌（唯一会点的选项）
            "另寻他人": 20,      # 速度-2，得陈宫武将牌（绝不点，仅识别占位）
            "等待": 30,          # 速度-4，得诸葛亮信物（绝不点，仅识别占位）
        },
    },
    "火噬连营": {
        "titles": ("火噬连营",),
        # 2026-12-24 用户指定：删除「点火」选项（不再进候选），只留 换计策 > 逆风突袭
        "pick": {
            "换计策": 10,        # 添1张「七星祭风」（首选）
            "逆风突袭": 20,      # 删4张火属性牌，添2张「夺粮劫营」（次选）
        },
    },
}


# 「无视」在造船大业与盗贼作祟里都存在；「拒绝」在辕门射戟与天公作法、
# 「等待」在垓下去留与三顾茅庐、「离开」也可能是「放她离开」的子串，单凭一个词不能判定事件
FUBAI_SHARED_OPTIONS = frozenset(("无视", "拒绝", "等待", "离开"))


_FUBAI_STUCK_MAX = 4                 # 同一层连点几次没推进就停手，交给兜底


# 2026-12-24 严格禁选事件：候选过滤后只点允许项，绝不回退到禁选项
#   老将之忧：只点 吃喝/披甲（上书绝对不选）
#   三顾茅庐：只点 叫醒，允许多次重复点（另寻他人/等待 绝不点）
#   火噬连营：点火已删除（只点 换计策/逆风突袭）
FUBAI_STRICT_ONLY = ("老将之忧", "三顾茅庐", "火噬连营")


_fubai_strict_wait = {"log_ts": 0.0}  # 允许项暂时未 OCR 到时的节流日志时间戳


def _fubai_strict_filter(event, opts):
    if event == "三顾茅庐":
        return [o for o in opts if o[1] == "叫醒"]
    if event == "老将之忧":
        return [o for o in opts if o[1] != "上书"]
    if event == "火噬连营":
        return [o for o in opts if o[1] != "点火"]
    return list(opts)


_fubai_stuck = [0, ""]               # [次数, 上次选项签名]


# 2026-12-24 23:28 用户口径：蜀汉二杰固定走速度路线「还是走吧 → 连夜抓紧赶路 → 给钱」，
# 不按太平百钱分叉（≥60 也不改选「硬刚」），由 FUBAI_EVENTS["蜀汉二杰"]["pick"] 静态分数直接决定。
# 2026-12-24 23:25 用户口径：解除「蜀汉二杰」命中即停，改由 handle_fubai_event
# 按已核对的完整选项树自动选点；保留下面 fail-fast 异常停任务作为安全网
# （识别/点击/异常 bug 仍立即停止，保留现场与日志，不静默交给兜底继续跑）。
# agent 与 studio 是父子进程，用 stdout 哨兵行通知 studio 调 stop_task()；
# 每个任务周期只触发一次，停止标志存在时重新武装，避免刷屏或重复停。
FUBAI_STOP_EVENTS = ()


_fubai_stop_armed = [True]


def _fubai_stop_now(reason):
    """请求 studio 立即停止任务；返回本次是否真的发出停止请求。"""
    if _stopping():
        _fubai_stop_armed[0] = True
        return False
    if not _fubai_stop_armed[0]:
        return False
    _fubai_stop_armed[0] = False
    print(f"[STOP_BY_EVENT] {reason}，已停止任务，请查看日志与画面", flush=True)
    time.sleep(1.0)
    return True


def _fubai_stop_once(event):
    if event not in FUBAI_STOP_EVENTS:
        return False
    return _fubai_stop_now(f"遇到{event}，请手动处理")


def _fubai_bug_stop(event, reason):
    """新功能测试期 fail-fast：识别/点击/异常出 bug 就停任务，保留现场。"""
    _fubai_stop_now(f"新功能异常 [{event}] {reason}")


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


if __name__ == "__main__":
    main()
    # version = sys.argv[1]
    # os_name = sys.argv[2]
    # arch = sys.argv[3]
    # install_maafw(os_name, arch)
    # install_resource(version)
    # install_chores()
    # install_agent(os_name)
