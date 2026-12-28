"""agent 模块 12_watchdog_fire_fubai（由 main.py 顺序加载；同命名空间，直接使用 main 的全局量）。
源码来源：原 agent/main.py 行 18126-19132。新增功能请新建文件，勿改已有文件名/序号。
"""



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
            _map_stall["floor"] = None
            _map_progress[0] = now
        _map_stall["last_call"] = now

        img = _canvas(getattr(argv, "image", None))
        if img is None:
            return None
        # 只有地图页才有左侧「当前挑战：N层」，战斗/结算/弹窗一律不算空转
        cur_floor = _read_floor_cached(context, ttl=20)
        if cur_floor is None:
            return None
        if not _map_progress[0]:
            _map_progress[0] = now
        # 2026-12-29 假阳性修复：层数变了 = 流程确实在推进。
        # 只有商店/事件/福袋调了 _map_poke，战斗节点、赠礼、火堆都不调，
        # 连续十几分钟只打战斗时 idle 会涨到 15 分钟误写 client_frozen.txt（12-29 02:11 实测：
        # 当时 105→121 层一直在推，却报「地图空转 908s」）。层数变化照样算实质动作。
        prev_floor = _map_stall.get("floor")
        if prev_floor is not None and cur_floor != prev_floor:
            _map_progress[0] = now
        _map_stall["floor"] = cur_floor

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
