"""agent 模块 04_shop_close_attr（由 main.py 顺序加载；同命名空间，直接使用 main 的全局量）。
源码来源：原 agent/main.py 行 4663-5568。新增功能请新建文件，勿改已有文件名/序号。
"""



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
