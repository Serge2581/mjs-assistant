"""agent 模块 03_feifei_ocr_bag（由 main.py 顺序加载；同命名空间，直接使用 main 的全局量）。
源码来源：原 agent/main.py 行 3097-4662。新增功能请新建文件，勿改已有文件名/序号。
"""



# ---------------------------------------------------------------- 偶遇朏朏：按实际描述选效果
# 2026-12-25 13:31 实机确认：**选项名每次随机，不能按名字判断效果**。
# 同一张未点击截图里三个描述与当时选项名的对应是：
#   商店道具价格降低10%（效果唯一） / 你的伙伴技能触发概率+8% / 需要战斗的概率降低（效果唯一）
# 用户口径：根据实际描述选择。朏朏事件自身三项优先级：
#   伙伴技能触发概率+8% > 需要战斗的概率降低 > 商店道具价格降低10%；
# 选项名只用于定位点击坐标，不再参与排序。
# 地图节点层纳入权重面板「特殊地点池」统一选点：
#   2026-12-27 用户口径：不再分「初次/再次」，朏朏节点权重统一用 node_feifei（表内 10）。
#   「先拿几次」= 先拿几次伙伴概率（node_feifei_boost，0~3）：
#     0=不改优先级；N=本局伙伴概率已拿次数 < N 时该节点权重取 max(基础, 100)，拿满 N 次后恢复基础分；
#     三项奖励全部拿完（伙伴 3 次 + 战斗降低 1 次 + 商店 9 折 1 次）后权重降为 0。
#   面板内按 伙伴×N → 战斗 → 商店（N=0 即 战斗→商店；最后补满剩余伙伴）拿（见规则表第 11 节 / 15_score_bridge）。
_feifei_picked_once = [False]      # 兼容旧日志：本局是否已拿过至少 1 次朏朏
_feifei_pick_count = [0]           # 本局已拿朏朏次数（每次面板确认关闭后 +1，新局清零）
_feifei_boost_cache = {"ts": 0.0, "val": 0}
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


def _feifei_boost_n():
    """「先拿几次朏朏并提高优先级」设置（node_feifei_boost）：环境变量 MJS_FEIFEI_BOOST > profile.json；缓存 2 秒。"""
    raw = os.environ.get("MJS_FEIFEI_BOOST", "").strip()
    if raw:
        try:
            return max(0, min(_FEIFEI_PARTNER_MAX, int(float(raw))))
        except Exception:  # noqa: BLE001
            pass
    now = time.time()
    c = _feifei_boost_cache
    if now - c["ts"] < 2.0:
        return int(c["val"])
    val = 0
    try:
        # 注意：模块是 exec 进 main 的命名空间，__file__ 是 agent/main.py → 上一级 .. 就是 ROOT
        prof = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "studio", "profile.json")
        with open(prof, encoding="utf-8-sig") as f:
            vals = (json.load(f) or {}).get("values") or {}
        raw2 = str((vals.get("无尽千里单骑") or {}).get("node_feifei_boost") or "").strip()
        if raw2:
            val = max(0, min(_FEIFEI_PARTNER_MAX, int(float(raw2))))
    except Exception:  # noqa: BLE001
        val = 0
    c["ts"], c["val"] = now, val
    return val


_FEIFEI_REWARD_MAX = {"partner": 3, "encounter": 1, "shop": 1}
_FEIFEI_PARTNER_MAX = _FEIFEI_REWARD_MAX["partner"]   # 伙伴概率最多叠 3 次，「先拿几次」上限 3


def _feifei_partner_taken():
    """本局「伙伴技能触发概率 +8%」已拿次数（0~3）。"""
    hist = globals().get("_BR_FEIFEI_HISTORY") or {}
    try:
        return max(0, min(_FEIFEI_PARTNER_MAX, int(hist.get("partner", 0) or 0)))
    except Exception:  # noqa: BLE001
        return 0


def _feifei_rewards_done():
    """本局朏朏三项奖励是否已全部拿完（伙伴 3 次 + 战斗概率降低 + 商店 9 折）。拿完后权重降为 0。"""
    hist = globals().get("_BR_FEIFEI_HISTORY") or {}
    try:
        return all(int(hist.get(k, 0) or 0) >= mx for k, mx in _FEIFEI_REWARD_MAX.items())
    except Exception:  # noqa: BLE001
        return False


def _feifei_current_weight(w=None):
    """返回 (boosted, weight_score)。

    口径（v3.4.6）：
      · 三项奖励已全部拿完（伙伴 3 次 + 战斗降低 1 次 + 商店 9 折 1 次）→ 权重 0（不再主动去，也不提权）；
      · 未拿完：基础权重 node_feifei（表内 10）；「先拿几次」= 先拿几次**伙伴概率**：
        本局伙伴概率已拿次数 < N 时取 max(基础, 100)，伙伴拿满 N 次后恢复基础分。
    """
    if w is None:
        w = _load_weights()
    if _feifei_rewards_done():
        return False, 0
    base = int(w.get("node_feifei", 10) if w.get("node_feifei") is not None else 10)
    boost = min(_feifei_boost_n(), _FEIFEI_PARTNER_MAX)
    boosted = boost > 0 and _feifei_partner_taken() < boost
    sc = max(base, 100) if boosted else base
    return boosted, sc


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
    """地图上的朏朏节点：按 node_feifei 权重参与特殊地点统一池竞争（先拿 N 次时临时提到 100）。"""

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

        done = _feifei_rewards_done()
        boosted, fei_sc = _feifei_current_weight()
        dec = _pick_special_location(context, img, _load_weights())
        tag = ("已拿完·权重 0" if done else
               (f"提权·伙伴已拿 {_feifei_partner_taken()}/{min(_feifei_boost_n(), _FEIFEI_PARTNER_MAX)}" if boosted
                else f"常规·伙伴已拿 {_feifei_partner_taken()}"))
        if dec and dec.get("kind") == "feifei":
            _feifei_yield_log(
                f"{source} → 特殊地点池选中朏朏（{tag}，权重 {dec['score']} 分）")
            return box
        _feifei_yield_log(
            f"[Feifei] 朏朏（{tag}）权重 {fei_sc} "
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
            if not is_panel and attempt < 3:
                # BUG-12：防 OCR 抖动把仍开着的面板误判成「已关闭」而虚记次数：
                # 还见得到伙伴描述或标题则继续等下一帧清晰图
                still_open = any(r.get("effect") for r in rows)
                if not still_open and img is not None:
                    still_open = any("朏" in t for t, _ in _ocr_image(context, img, (320, 30, 640, 120), None))
                if still_open:
                    print(f"[Feifei] 第 {attempt}/3 次面板疑似仍开着但未完整识出选项，继续等待清晰帧")
                    time.sleep(0.4)
                    continue
            if not is_panel:
                # 面板已关闭：本轮点中过选项 → 本局已拿朏朏次数 +1（先拿 N 次提权用）
                last = _feifei_chosen[0]
                _feifei_chosen[0] = ""
                if last:
                    if not _feifei_picked_once[0]:
                        _feifei_picked_once[0] = True
                    _feifei_pick_count[0] += 1
                    boost = min(_feifei_boost_n(), _FEIFEI_PARTNER_MAX)
                    pt = _feifei_partner_taken()
                    print(f"[Feifei] 面板已关闭（本次选「{last}」），本局已拿朏朏 {_feifei_pick_count[0]} 次（伙伴 {pt}/3）"
                          + (f"，先拿 {boost} 次伙伴概率还剩 {max(0, boost - pt)} 次" if boost else "，未设提权"))
                return True
            chosen, box, tag = _feifei_pick_choice(found, rows)
            if chosen is None:
                print(f"[Feifei] 第 {attempt}/3 次暂不点击：{tag}")
                time.sleep(0.5)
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
    # 每局状态：朏朏已拿次数（node_feifei 权重 + node_feifei_boost 提权共用）、地图事件尝试/跳过、战斗黑名单
    _feifei_picked_once[0] = False
    _feifei_pick_count[0] = 0
    _feifei_boost_cache["ts"] = 0.0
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
          f"朏朏已拿次数/地图事件尝试/战斗黑名单复位")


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


def _shop_icon_supplement(img, items, names):
    """商店货架：标题 OCR 没认出是已知信物的卡，试着用「图标对照」认一下，补上 (信物名, 标题框) 候选。

    BUG-13：只补当前信物名单（names）需要的信物，且后续 _buy_shop_card 仍会开详情弹窗做文字确认，
    不会盲买。复用 19 模块的 XINWU_ICON / _match_xinwu_icon_roi / _load_xinwu_owner_external。
    """
    _load_xinwu_owner_external()
    if not XINWU_ICON or img is None:
        return items
    seen_boxes = []
    extra = []
    for t, box in items:
        if not box or len(box) < 4:
            continue
        if not (SHOP_CARD_Y[0] <= box[1] <= SHOP_CARD_Y[1]):
            continue
        if box[2] > 115 or box[3] > 40:
            continue
        raw_t = (t or "").replace(" ", "").strip()
        if any(w in raw_t for w in ("专区", "行囊", "刷新", "售罄", "购买")):
            continue
        if _shop_xinwu_owner(raw_t):
            continue                      # 文字已经认出是已知信物，无需图标兜底
        # 同一标题框附近已有候选则跳过
        if any(abs(box[0] - bx) < 30 and abs(box[1] - by) < 20 for bx, by in seen_boxes):
            continue
        seen_boxes.append((box[0], box[1]))
        cx = box[0] + box[2] // 2
        # 商店卡片布局：标题在上方（y≈166~170），图标画在标题下方约 4~112px 区域（点卡中心约 +80px）
        roi = (cx - 52, box[1] + box[3] + 4, 104, 108)
        key, sc, sec = _match_xinwu_icon_roi(img, roi)
        if not key:
            continue
        owner = XINWU_OWNER.get(key, "")
        if owner and (owner in names or key in names):
            extra.append((key, box))
            print(f"[ShopIcon] 图标认出信物「{key}」（{owner}的信物，相似度 {sc:.2f}，原标题 OCR「{raw_t or '空'}」）", flush=True)
    if extra:
        return list(items) + extra
    return items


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
        if not re.fullmatch(r"[\u4e00-\u9fa5《》]{2,6}", s):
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
        # BUG-13：标题 OCR 漏读的卡，用图标对照补候选（不盲买，仍走详情文字确认）
        items = _shop_icon_supplement(_grab(context), items, names)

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
            if re.fullmatch(r"[\u4e00-\u9fa5《》]{2,6}", (t or "").replace(" ", ""))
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
            items = _shop_icon_supplement(_grab(context), items, names)
            if items and not any(m in " ".join(t for t, _ in items) for m in SHOP_MARKS):
                print("[ShopBuy] 不在商店了，收手")
                break
            titles = [
                (t, b)
                for t, b in items
                if re.fullmatch(r"[\u4e00-\u9fa5《》]{2,6}", (t or "").replace(" ", ""))
                and SHOP_CARD_Y[0] <= b[1] <= SHOP_CARD_Y[1]
            ]
            print(f"[ShopBuy] 货架补货了，再看一轮（已买 {'、'.join(bought) or '无'}）")

        tail = f"，点开确认过 {'、'.join(tried)}（没买）" if tried else ""
        print(f"[ShopBuy] 结束，买了 {'、'.join(bought) if bought else '无（名单信物没货）'}{tail}")
        _shop_close_popup(context)      # 别把详情弹窗留给后面的买行囊
        return True
