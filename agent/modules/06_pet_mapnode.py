"""agent 模块 06_pet_mapnode（由 main.py 顺序加载；同命名空间，直接使用 main 的全局量）。
源码来源：原 agent/main.py 行 6794-7708。新增功能请新建文件，勿改已有文件名/序号。
"""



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
            circles = _event_circle_candidates(img) or []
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

    # 朏朏作为独立候选进池（基础权重 node_feifei；先拿 N 次时临时提到 100）；它自己的圆不再混进普通人像圆
    try:
        fh = _match(img, "朏朏.png", _FEIFEI_NODE_ROI, _FEIFEI_NODE_THRESHOLD)
    except Exception:  # noqa: BLE001
        fh = None
    if fh:
        fbox = tuple(fh[0])
        if _feifei_rewards_done():
            # 三项奖励全部拿完 → 权重 0：不进候选池（0 分仍会被当成正分池选中，所以直接不加）
            _feifei_yield_log("[Feifei] 三个奖励已全部拿完 → 权重 0，不进特殊地点候选池")
        else:
            fei_boosted, fei_sc = _feifei_current_weight(w)
            base_cands.append(_mk("feifei", "朏朏.png", fbox, fei_sc,
                                  f"朏朏({'提权' if fei_boosted else '常规'},{fei_sc}分)"))
        fx, fy = fbox[0] + fbox[2] / 2.0, fbox[1] + fbox[3] / 2.0
        circles = [c for c in circles if not (abs(c[0] - fx) <= 55 and abs(c[1] - fy) <= 55)]
    else:
        fx = fy = None

    max_ev = _map_event_max_weight(w)
    cat_labels = {k: label for k, label, _a in NODE_EVENT_CATS}
    for c in circles:
        cx, cy, r = c[0], c[1], c[2]
        # 战斗节点（圆下方白色交叉双剑角标）不是事件人像，不参与特殊地点池
        try:
            if _is_battle_circle(img, cx, cy, r):
                continue
        except Exception:  # noqa: BLE001
            pass
        # 自学习头像命中 → 直接用该类真实权重；未命中才退回「最高人像权重」试错路径
        try:
            cat_key, cat_sc = _map_event_recognize_circle(img, cx, cy, r)
        except Exception:  # noqa: BLE001
            cat_key, cat_sc = None, 0.0
        if cat_key is not None:
            ev_sc = _map_event_weight(cat_key, w)
            ev_label = f"{cat_labels.get(cat_key, cat_key)}(头像{cat_sc},权重{ev_sc}分)"
        else:
            ev_sc = max_ev
            ev_label = f"人像圆(最高人像权重{max_ev}分)"
        base_cands.append(_mk("portrait", None, (int(cx - r), int(cy - r), int(2 * r), int(2 * r)),
                              ev_sc, ev_label))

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
        tap_gap = max(1.0, float(param.get("tap_gap") or 3.0))
        min_check = max(1.0, float(param.get("min_check") or 2.5))
        st = self._state.setdefault(tpl_name, {
            "prev_roi": None, "prev_full": None,
            "patch_box": None, "prev_patch": None,
            "last_key": None, "last_click_ts": 0.0,
            "nodes": {}, "all_cool_log": 0.0, "gap_log": 0.0,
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
            elapsed = max(0.0, now - float(st.get("last_click_ts") or 0.0))
            if not big_change and elapsed < min_check:
                # BUG-6：弹窗/路径动画还没走完（正常火堆面板要 2~4s 才出来）：不判失败、不清冷却、
                # 保留点击前基准帧，下一轮继续拿同一基准比对，避免慢弹窗被误判。
                return None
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
                        print(f"[Map] ⚠「{tpl_name}」@{lkey} 连续 {limit} 次点击均无反应 → "
                              f"仅冷却该坐标 {cooldown / 60:.0f} 分钟，改试其他同图标候选")
                    else:
                        # 首击常被动画吞：不冷却 45s，满足 tap_gap 后在下方原地补点
                        nd["cool"] = 0.0
                        print(f"[Map] 「{tpl_name}」@{lkey} 点击 {elapsed:.1f}s 仍无变化 → 原地补点"
                              f"（即将第 {nd['hits'] + 1}/{limit} 次尝试，暂不冷却）")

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

        # 距上次点同一坐标不足 tap_gap 秒的暂不重发点击，防连点打断弹窗动画（BUG-6）
        ready = [it for it in alive if now - float(nodes[it[2]].get("last_tap") or 0.0) >= tap_gap]
        if not ready:
            if now - float(st.get("gap_log", 0.0)) > 30:
                st["gap_log"] = now
                left = max(tap_gap - (now - float(nodes[it[2]].get("last_tap") or 0.0)) for it in alive)
                print(f"[Map] 「{tpl_name}」候选刚点过不到 {tap_gap:.0f}s，等动画约 {max(1, int(left))}s 再定")
            st["last_key"] = None
            return None

        # 统一特殊地点池裁决：与所有人像圆、其他图标放在同一池比权重（让位时不记失败、清掉旧观察基准）
        w = _load_weights()
        if tpl_name in NODE_ICON_WKEY:
            dec = _pick_special_location(context, img, w)
            if not dec or dec.get("kind") != "icon" or dec.get("tpl") != tpl_name:
                st["last_key"] = None
                st["prev_roi"] = None
                _node_wlog(f"[Map] 「{tpl_name}」本轮让位特殊地点池赢家：{dec.get('label') if dec else '无'}", 30)
                return None

        ready.sort(key=lambda item: (int(nodes[item[2]].get("hits", 0)), -item[1]))
        box, score, key = ready[0]
        cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2
        patch_box = (max(0, cx - 32), max(0, cy - 32), 64, 64)
        st["prev_roi"] = cur_roi
        st["prev_full"] = cur_full
        st["patch_box"] = patch_box
        st["prev_patch"] = _gray_small(img, patch_box, (32, 32))
        st["last_key"] = key
        st["last_click_ts"] = now
        nodes[key]["last_tap"] = now
        return box
