"""agent 模块 20_pet_learn — 宠物头像 / 技能自学习识别。

按 3.2「新增功能写新模块」独立成文件，不改 06_pet_mapnode 里跑熟的其他逻辑；
按 3.5「统一评分」只做身份与技能名识别，不引入独立优先级/权重表。

来源：本机实测版 agent/main.py 的宠物自学习链路：
- 伙伴界面头像按实机采样 56x56 灰度样本（agent/learned_pets），多尺度掩角标 ZNCC
  匹配「主图 + 全部样本」取最高分，兼容换皮/出战金框/角标；
- 技能名按实机读到的自动回写 PET_SKILL 并存 resource/pet_skill.json，
  头像高分定身份 → 技能名反查规范名，解决「换皮认不出/技能串号」。

依赖：复用 19_xinwu_icon_learn 提供的 _learned_norm_frame / _learned_masked_ncc_best。
覆盖：@custom_action("switch_pet") 重新注册 SwitchPet（MaaFramework 字典覆盖，后注册生效），
      仅此一处接线；宠物选择分仍走评分表引擎，自学习只认身份。
"""

PET_LEARNED_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "agent", "learned_pets")
PET_LEARNED_MAX_PER_KEY = 5
PET_LEARNED_DEDUP_SCORE = 0.96
PET_LEARNED_MIN_SIM = 0.35
PET_LEARNED_MAIN_REFRESH = 0.90   # 同风格微调才刷主图，差异更大只留样本不覆盖干净主图

PET_SKILLS_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "resource", "pet_skill.json")
PET_SKILL_LEARN_MIN_SCORE = 0.75  # 头像高分命中才拿读到的技能名回写，低分疑似认错不学
PET_SKILL_LEARN_CONFIRM = 2       # 覆盖已有技能名需连续 2 次读到一致，防单次 OCR 形近误读
PET_SKILL_DESC_PREFIX = ("每回合", "回合", "摸牌", "出牌", "弃牌", "受到", "造成",
                         "获得", "打出", "使用", "你的", "可以", "然后", "手牌数")
_PET_LEARNED_LIB = {"loaded": False, "samples": [], "version": 0}

def _pet_learned_load(force=False):
    if _PET_LEARNED_LIB["loaded"] and not force:
        return _PET_LEARNED_LIB
    _PET_LEARNED_LIB["loaded"] = True
    _PET_LEARNED_LIB["samples"] = []
    try:
        with open(os.path.join(PET_LEARNED_DIR, "manifest.json"), "r", encoding="utf-8") as f:
            data = json.load(f) or {}
    except Exception:  # noqa: BLE001
        data = {}
    samples = []
    for it in (data.get("samples") or []):
        try:
            key, fname = it.get("key", ""), it.get("file", "")
            if not key or not fname or os.path.basename(fname) != fname:
                continue
            g = cv2.imdecode(np.fromfile(os.path.join(PET_LEARNED_DIR, fname), dtype=np.uint8),
                             cv2.IMREAD_GRAYSCALE)
            if g is None:
                continue
            g = np.ascontiguousarray(cv2.resize(g, (56, 56), interpolation=cv2.INTER_AREA), dtype=np.uint8)
            samples.append({"key": key, "file": fname, "gray": g,
                            "hits": int(it.get("hits", 0) or 0)})
        except Exception:  # noqa: BLE001
            continue
    _PET_LEARNED_LIB["samples"] = samples
    _PET_LEARNED_LIB["version"] += 1
    return _PET_LEARNED_LIB

def _pet_learned_save():
    st = _pet_learned_load()
    os.makedirs(PET_LEARNED_DIR, exist_ok=True)
    rows = [{"key": s["key"], "file": s["file"], "hits": int(s.get("hits", 0))}
            for s in st["samples"]]
    mpath = os.path.join(PET_LEARNED_DIR, "manifest.json")
    tmp = mpath + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "samples": rows}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, mpath)

def _pet_canon_from_skill(skill):
    """只用技能名反查标准宠物名；玩家给伙伴改的名字不做身份依据，认不出就返回 None 不学。
    单字技能只按精确匹配认，避免它在别的宠物多字技能名里误命中。"""
    sk = (skill or "").strip()
    if not sk:
        return None
    for pet, official in SwitchPet.PET_SKILL.items():
        if official and official == sk:
            return pet
    for pet, official in SwitchPet.PET_SKILL.items():
        if official and len(official) > 1 and official in sk:
            return pet
    return None

_PET_SKILL_LOAD_STATE = {"sig": None, "builtin": None}

def _pet_skill_load(force=False):
    """启动时/每次进入宠物流程前热加载外置对照表 resource/pet_skill.json。
    内置 PET_SKILL 只作初值，文件里删掉某条也能立即生效，不用停任务、不用重启。
    按文件内容签名判断变化（同秒内连续保存也能生效，不依赖 mtime 精度）。"""
    try:
        with open(PET_SKILLS_FILE, "rb") as f:
            raw = f.read()
        sig = hashlib.md5(raw).hexdigest()
    except OSError:  # noqa: BLE001
        raw, sig = b"", None
    if not force and sig == _PET_SKILL_LOAD_STATE["sig"] and _PET_SKILL_LOAD_STATE["builtin"] is not None:
        return
    if _PET_SKILL_LOAD_STATE["builtin"] is None:
        _PET_SKILL_LOAD_STATE["builtin"] = dict(SwitchPet.PET_SKILL)
    SwitchPet.PET_SKILL.clear()
    SwitchPet.PET_SKILL.update(_PET_SKILL_LOAD_STATE["builtin"])
    _PET_SKILL_LOAD_STATE["sig"] = sig
    try:
        data = json.loads(raw.decode("utf-8")) if raw else {}
    except Exception:  # noqa: BLE001
        return
    skills = data.get("skills") if isinstance(data, dict) else None
    if not isinstance(skills, dict):
        return
    changed = []
    for pet, skill in skills.items():
        if not isinstance(pet, str):
            continue
        if skill is None:  # 删除墓碑：界面删掉的内置宠物不再回退到内置表
            if pet in SwitchPet.PET_SKILL:
                SwitchPet.PET_SKILL.pop(pet, None)
                changed.append(pet)
        elif isinstance(skill, str) and skill.strip():
            if SwitchPet.PET_SKILL.get(pet) != skill.strip():
                SwitchPet.PET_SKILL[pet] = skill.strip()
                changed.append(pet)
    if changed:
        print(f"[Pet] 已加载宠物对照表 {len(SwitchPet.PET_SKILL)} 条（相对内置变更 {len(changed)} 条）", flush=True)

def _pet_skill_update(pet, skill, score=1.0, tag="Pet"):
    """头像高分定身份后，按实机反复读到的技能名回写 PET_SKILL 并持久化。

    只收 1~5 个汉字、非描述行开头的技能名（兼容单字技能）；覆盖已有技能名要连续 2 次读到一致，
    避免「A」「每回合摸牌数」「魔丸吐嗤」这类单次 OCR 误读污染表。
    """
    if not pet or not skill or score < PET_SKILL_LEARN_MIN_SCORE:
        return False
    sk = str(skill).strip()
    # 技能名都是 1~5 个汉字；滤掉单字母、数字、带标点的属性/描述行
    if not re.fullmatch(r"[\u4e00-\u9fff]{1,5}", sk):
        return False
    if sk.startswith(PET_SKILL_DESC_PREFIX):
        return False
    old = SwitchPet.PET_SKILL.get(pet, "")
    if old == sk:
        return False
    # 别让新读法跟另一只宠物的技能名撞车，否则 _pet_canon_from_skill 会认错人
    if any(other != pet and official == sk for other, official in SwitchPet.PET_SKILL.items()):
        return False
    try:
        with open(PET_SKILLS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f) or {}
        if not isinstance(data, dict):
            data = {}
        skills = data.get("skills")
        if not isinstance(skills, dict):
            skills = {}
    except Exception:  # noqa: BLE001
        data, skills = {}, {}
    # 已有技能名：连续两次读到同一新读法才覆盖；冷启动空条目一次即可
    if old:
        pending = data.get("pending")
        if not isinstance(pending, dict):
            pending = {}
        prev = pending.get(pet)
        hits = int(prev.get("hits", 0) or 0) + 1 if isinstance(prev, dict) and prev.get("skill") == sk else 1
        if hits < PET_SKILL_LEARN_CONFIRM:
            pending[pet] = {"skill": sk, "hits": hits}
            data["pending"] = pending
            try:
                os.makedirs(PET_LEARNED_DIR, exist_ok=True)
                tmp = PET_SKILLS_FILE + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
                os.replace(tmp, PET_SKILLS_FILE)
            except Exception as e:  # noqa: BLE001
                print(f"[{tag}] 暂存技能名候选失败（不影响切换）：{e}", flush=True)
            print(f"[{tag}] 待确认「{pet}」新技能「{sk}」（{hits}/{PET_SKILL_LEARN_CONFIRM}，暂保留「{old}」）", flush=True)
            return False
        data.pop("pending", None)
    skills[pet] = sk
    data["version"] = 1
    data["skills"] = skills
    try:
        os.makedirs(PET_LEARNED_DIR, exist_ok=True)
        tmp = PET_SKILLS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, PET_SKILLS_FILE)
    except Exception as e:  # noqa: BLE001
        print(f"[{tag}] 保存技能名覆盖失败（不影响切换）：{e}", flush=True)
        return False
    SwitchPet.PET_SKILL[pet] = sk
    note = f"连续 {PET_SKILL_LEARN_CONFIRM} 次一致" if old else "冷启动新条目"
    print(f"[{tag}] 已按实机读到更新「{pet}」技能名：「{old or '空'}」→「{sk}」（头像 {score:.2f}，{note}），已存 pet_skills.json", flush=True)
    return True

def _pet_learn_avatar(img, x, y, key, tag="Pet", refresh=True):
    """确认宠物身份后，从干净帧 (x,y) 裁 56×56 头像自学多状态样本，并按条件刷新主图。"""
    if img is None or not key:
        return False
    img = _learned_norm_frame(img)
    xi, yi = int(round(x)), int(round(y))
    half = 28
    h, w = img.shape[:2]
    if xi - half < 0 or yi - half < 0 or xi + half > w or yi + half > h:
        return False
    crop = img[yi - half:yi + half, xi - half:xi + half].copy()
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop.copy()
    gray = np.ascontiguousarray(gray, dtype=np.uint8)
    if float(gray[6:-6, 6:-6].std()) < 9.0 or float(gray.std()) < 10.0:
        return False   # 黑帧、纯色过渡帧不学
    st = _pet_learned_load()
    same = [s for s in st["samples"] if s["key"] == key]
    for s in same:
        if _learned_masked_ncc_best(gray, s["gray"]) >= PET_LEARNED_DEDUP_SCORE:
            s["hits"] = int(s.get("hits", 0)) + 1
            return False
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    main_path = os.path.join(root, "resource", "pet", f"{key}.png")
    main_g = None
    if os.path.isfile(main_path):
        m = cv2.imdecode(np.fromfile(main_path, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        if m is not None:
            main_g = np.ascontiguousarray(cv2.resize(m, (56, 56), interpolation=cv2.INTER_AREA), dtype=np.uint8)
    refs = [s["gray"] for s in same] + ([main_g] if main_g is not None else [])
    best_sim = max((_learned_masked_ncc_best(gray, r) for r in refs), default=0.0)
    if refs and best_sim < PET_LEARNED_MIN_SIM:
        print(f"[{tag}] 「{key}」新裁头像与已有模板差异过大（{best_sim:.2f}），疑似过渡帧/认错，跳过学习", flush=True)
        return False
    # 主图：冷启动自动新建；已有主图仅在同风格微调（>=0.90）时备份刷新，换皮/金框只留样本
    if main_g is None:
        try:
            os.makedirs(os.path.dirname(main_path), exist_ok=True)
            ok, buf = cv2.imencode(".png", crop)
            if ok:
                tmp = main_path + ".learn_tmp"
                with open(tmp, "wb") as fp:
                    fp.write(buf.tobytes())
                os.replace(tmp, main_path)
            print(f"[{tag}] 冷启动：已为「{key}」新建主图 resource/pet/{key}.png", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[{tag}] 新建「{key}」主图失败（不影响样本学习）：{e}", flush=True)
    elif refresh and PET_LEARNED_MAIN_REFRESH <= best_sim < PET_LEARNED_DEDUP_SCORE:
        try:
            import shutil
            bak_dir = os.path.join(os.path.dirname(main_path), "_bak_auto_overwrite")
            os.makedirs(bak_dir, exist_ok=True)
            bak = os.path.join(bak_dir, os.path.basename(main_path))
            if not os.path.exists(bak):
                shutil.copy2(main_path, bak)
            ok, buf = cv2.imencode(".png", crop)
            if ok:
                tmp = main_path + ".learn_tmp"
                with open(tmp, "wb") as fp:
                    fp.write(buf.tobytes())
                os.replace(tmp, main_path)
            print(f"[{tag}] 已刷新「{key}」主图（相似度 {best_sim:.2f}，原图已备份）", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[{tag}] 刷新「{key}」主图失败（不影响样本学习）：{e}", flush=True)
    # 存多状态样本（每只最多 5 个，满额淘汰 hits 最少的旧样本）
    os.makedirs(PET_LEARNED_DIR, exist_ok=True)
    prefix = hashlib.md5(key.encode("utf-8")).hexdigest()[:10]
    if len(same) < PET_LEARNED_MAX_PER_KEY:
        used = {s["file"] for s in st["samples"]}
        fname = None
        for idx in range(100):
            cand = f"{prefix}_{idx}.png"
            if cand not in used and not os.path.exists(os.path.join(PET_LEARNED_DIR, cand)):
                fname = cand
                break
        if fname is None:
            return False
        st["samples"].append({"key": key, "file": fname, "gray": gray, "hits": 1})
        n_samples = len(same) + 1
    else:
        victim = min(same, key=lambda s: int(s.get("hits", 0)))
        idx = st["samples"].index(victim)
        st["samples"][idx] = {"key": key, "file": victim["file"], "gray": gray, "hits": 1}
        fname = victim["file"]
        n_samples = PET_LEARNED_MAX_PER_KEY
    try:
        ok, buf = cv2.imencode(".png", gray)
        if ok:
            buf.tofile(os.path.join(PET_LEARNED_DIR, fname))
        _pet_learned_save()
    except Exception as e:  # noqa: BLE001
        print(f"[{tag}] 写宠物学习样本失败：{e}", flush=True)
    _pet_learned_load(force=True)
    print(f"[{tag}] 已学习「{key}」实机头像样本（{n_samples}/{PET_LEARNED_MAX_PER_KEY}，该样式原相似度 {best_sim:.2f}），后续按图标直认", flush=True)
    return True

class SwitchPet(CustomAction):
    SWITCH_BTN = (342, 516)          # 地图页：宠物下方的「切换」
    BACK_BTN = (1231, 88)            # 伙伴界面：右上角金色返回箭头（实测箭头中心 1231,88）
    MAP_ROI = (40, 40, 240, 60)      # 左上角标题区：这里出现「伙伴」就说明还停在伙伴界面
    SLOT_X = 107                     # 左侧头像列中心 x（实测）
    SLOT_YS = (217, 313, 413, 509, 577)  # 左侧 5 个头像的中心 y（实测，别用等间距推算）
    SLOT_YS_SCAN = (220, 316, 412, 510, 600)  # 采集用：按圆心实测值，比点击值略靠中
    LIST_SWIPE_FROM = (106, 560)     # 伙伴列表向下翻页：手指从下往上划
    LIST_SWIPE_TO = (106, 250)
    # 采集专用：小幅慢滑，避免快速甩动惯性跳过中间伙伴（约 2.5 格一滑，留 2.5 格重叠）
    # 重叠步进：头像间距 96px，一次只滑 2 格(192px)，相邻屏必重叠 3 个头像，
    # 配合慢滑 1000ms，从机制上保证不会滑太快跨过未读伙伴
    COLLECT_SWIPE_FROM = (106, 520)
    COLLECT_SWIPE_TO = (106, 328)
    COLLECT_SWIPE_MS = 1000
    PET_SEARCH = (30, 128, 160, 534)  # 头像列表的搜索区 (x, y, w, h)
    PET_BOX = 76                      # 头像裁剪边长
    PET_MIN_SCORE = 0.45              # 模板匹配的最低相似度（滚动到列表边缘时分会掉，所以不设太高）
    # 点开后再拿技能名核对一遍，防止图鉴认错人；技能名是官方的，玩家改不了名字也改不了它
    PET_SKILL = {
        "上清童子": "金玉护体",
        "麒麟": "天上麒麟",
        "九尾": "芳心纵火",
        "混沌": "混沌未开",
        "傀儡子": "悬线引魄",
        "年年": "魔丸吐煞",
        "鲲鹏": "抟风运海",
        "玉兔": "玉兔东升",
        "乌角鲨": "乌乌叫",
        "笑面虎": "笑嘻嘻",
        "乌雅": "时利骓驰",
        "赤兔": "与日同赤",
        "绝影": "绝影无影",
        "朏朏": "朏到擒来",
        "卡卡": "手牌宝盒",
        "白泽": "瑞泽同春",
        "穷奇": "掠袭利爪",
        "相柳": "荼毒九土",
        "大面": "摧前锋",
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
    SKILL_ROI = (955, 420, 340, 80)      # 覆盖「战役属性」(技能行 y≈435) 与「属性特性」(y≈470) 两种六维图
    SKILL_ROI_CARD = (955, 215, 340, 48) # 卡卡特例：没有六维属性图，技能名在上方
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

    SKILL_TITLE_WORDS = ("战役属性", "属性特性", "故事", "详情", "养成", "获得途径")

    def _read_skill(self, context):
        """读右侧技能名：两种六维图技能行高度不同，卡卡无六维图按特例读上方行。"""
        for roi in (self.SKILL_ROI, self.SKILL_ROI_CARD):
            rows = sorted(_ocr_up(context, roi), key=lambda r: r[1][1])
            for t, _box in rows:
                sk = self._clean(t)
                if not re.fullmatch(r"[\u4e00-\u9fff]{1,5}", sk):
                    continue
                if sk.startswith(PET_SKILL_DESC_PREFIX) or sk in self.SKILL_TITLE_WORDS:
                    continue
                return sk
        return ""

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
        # 三档 param2 会把同一个头像检出多个圆，min(ys) 容易被偏上的误检带偏整列，
        # 导致裁头像时只截到上半截。按 PET_GAP 分桶取多数簇的中位数当基准。
        buckets = {}
        for y in ys:
            k0 = int(round((y - 170) / SwitchPet.PET_GAP))
            buckets.setdefault(k0, []).append(y)
        best_k = max(buckets, key=lambda k0: (len(buckets[k0]), -float(np.median(buckets[k0]))))
        base = int(round(float(np.median(buckets[best_k]))))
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

    @staticmethod
    def _strip_sig(img):
        """头像列表缩略灰度指纹：用于判断滑动后列表有没有动。
        不用 md5 精确相等——点选头像后金框/高亮会变，精确比对会一直以为还在动，到底后空翻十几屏。"""
        x0, y0, w, h = SwitchPet.PET_SEARCH
        strip = img[y0:y0 + h, x0:x0 + w]
        if strip.size == 0:
            return None
        return cv2.resize(cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY), (24, 40)).astype(np.float32)

    def _collect(self, context):
        """把伙伴列表从头滑到尾：每屏先按圆形检测出头像位置，逐个点一下（右侧会显示它的
        名字和技能），再把头像裁下来存盘。名字可能被玩家改过，所以用技能名当标签。"""
        os.makedirs(self.RAW_DIR, exist_ok=True)
        info = []
        seen = set()
        for page in range(30):
            img = self._snap(context, os.path.join(self.RAW_DIR, f"page{page + 1}.png"))
            if img is None:
                break
            sig = self._strip_sig(img)
            ys = self._avatar_centers(img)
            print(f"[PetCollect] 第{page + 1}屏：检测到 {len(ys)} 个头像 {ys}")
            added = 0
            for i, y in enumerate(ys):
                # 点开前重截一帧并按当前帧重算圆心：详情动画/列表惯性会让位置漂移，
                # 沿用屏首的旧 y 会把头像下半截切掉、截到列表底边
                clean = self._snap(context, os.path.join(self.RAW_DIR, f"p{page + 1}_{i + 1}.png"))
                y_now = y
                if clean is not None:
                    cur_ys = self._avatar_centers(clean)
                    if cur_ys:
                        y_now = min(cur_ys, key=lambda v: abs(v - y))
                        if abs(y_now - y) > 12:
                            time.sleep(0.4)
                            clean = self._snap(context, os.path.join(self.RAW_DIR, f"p{page + 1}_{i + 1}.png"))
                            cur_ys = self._avatar_centers(clean) if clean is not None else []
                            y_now = min(cur_ys, key=lambda v: abs(v - y)) if cur_ys else y
                self._tap(context, (self.SLOT_X, y_now), 1.0)
                name = self._clean(self._text(context, self.NAME_ROI))
                skill = self._read_skill(context)
                self._snap(context, os.path.join(self.RAW_DIR, f"info{page + 1}_{i + 1}.png"))
                # 身份只认官方技能名反查，玩家改过的名字不建模板、不参与去重
                key = _pet_canon_from_skill(skill)
                if not key or key in seen:
                    continue
                seen.add(key)
                added += 1
                if clean is not None:
                    # 头像贴着列表上下边会被边框挡住，只跳过这一帧的头像学习，技能照常读
                    safe_y = 205 <= y_now <= 590
                    if safe_y:
                        # 采集只为新宠物冷启动建主图 + 补样本，不覆盖已有完整主图
                        try:
                            _pet_learn_avatar(clean, self.SLOT_X, y_now, key,
                                              tag="PetCollect", refresh=False)
                        except Exception as e:  # noqa: BLE001
                            print(f"[PetCollect] 头像自学异常（不影响采集）：{e}", flush=True)
                    half = self.PET_BOX // 2
                    patch = clean[max(0, y_now - half):y_now + half,
                                  max(0, self.SLOT_X - half):self.SLOT_X + half]
                    if patch.size:
                        cv2.imencode(".png", patch)[1].tofile(
                            os.path.join(self.RAW_DIR, f"cell_{len(info):02d}_{key}.png"))
                info.append({"page": page + 1, "y": y_now, "name": name, "skill": skill})
                print(f"[PetCollect] 第{len(info)}个（第{page + 1}屏 y={y_now}）名字「{name}」技能「{skill}」")
            print(f"[PetCollect] 第{page + 1}屏新增 {added} 个，累计 {len(info)} 个")
            # 这一屏读完了就滑下一屏；滑完核对列表是否真的动了，没动就再滑（最多 3 次），
            # 确认滑不动才算到底，避免手势被详情动画吞掉导致停在原地空转
            moved = False
            for retry in range(3):
                time.sleep(0.4)
                self._swipe(context, self.COLLECT_SWIPE_FROM, self.COLLECT_SWIPE_TO,
                            self.COLLECT_SWIPE_MS, wait=1.2)
                nxt = self._snap(context, os.path.join(self.RAW_DIR, "_chk.png"))
                ns = self._strip_sig(nxt) if nxt is not None else None
                if ns is not None and sig is not None and float(np.abs(ns - sig).mean()) >= 8.0:
                    moved = True
                    break
            if not moved:
                print("[PetCollect] 连续滑动列表都没动，已经到底，停止")
                break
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

    @staticmethod
    def _pet_all_templates():
        """主图 + 内置自学习多状态样本：同一宠物的多个样式一起参与匹配，取最高分"""
        pets = [(name, tpl, "") for name, tpl in SwitchPet._load_pets()]
        for s in _pet_learned_load()["samples"]:
            bgr = cv2.cvtColor(s["gray"], cv2.COLOR_GRAY2BGR)
            pets.append((s["key"], bgr, f"(学{s['hits']})"))
        return pets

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
            for name, tpl, src in pets:
                if tpl.shape[0] > strip.shape[0] or tpl.shape[1] > strip.shape[1]:
                    continue
                try:
                    r = cv2.matchTemplate(strip, tpl, cv2.TM_CCOEFF_NORMED)
                except cv2.error:
                    continue
                _, mx, _, ml = cv2.minMaxLoc(r)
                hits.append((float(mx), name,
                             x0 + ml[0] + tpl.shape[1] // 2,
                             y0 + ml[1] + tpl.shape[0] // 2, src))
            hits.sort(reverse=True)
            print(f"[Pet] 第{page + 1}屏：" + "，".join(f"{n}{src} {s:.2f}" for s, n, *_x, src in hits[:6]))
            for score, name, cx, cy, _src in hits:
                if score < self.PET_MIN_SCORE:
                    continue
                if any(w in name or name in w for w in wants):
                    return name, (cx, cy), score
            self._swipe(context, self.LIST_SWIPE_FROM, self.LIST_SWIPE_TO, 420)
        return None, None, 0.0

    @staticmethod
    def _strip_key(img):
        """左侧头像列表的指纹，用来判断有没有滑到底"""
        x0, y0, w, h = SwitchPet.PET_SEARCH
        strip = img[y0:y0 + h, x0:x0 + w]
        if strip.size == 0:
            return ""
        return hashlib.md5(cv2.resize(cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY),
                                      (24, 40)).tobytes()).hexdigest()

    def _scroll_to_top(self, context):
        """把伙伴列表滑回顶部，保证遍寻从第一个头像开始"""
        last = None
        for _ in range(8):
            img = self._grab(context)
            if img is None:
                return
            key = self._strip_key(img)
            if key and key == last:
                return
            last = key
            self._swipe(context, self.LIST_SWIPE_TO, self.LIST_SWIPE_FROM, 300, wait=0.45)

    def _scan_by_text(self, context, wants, max_pages=2, exhaustive=False):
        """OCR 逐个点头像读右侧技能名；默认只扫前两屏，遍寻时传 max_pages=10"""
        self._scroll_to_top(context)
        seen = set()
        last_key = None
        want_skills = [self.PET_SKILL[w] for w in wants if self.PET_SKILL.get(w)]
        for page in range(max_pages):
            img = self._grab(context)
            if img is None:
                break
            key = self._strip_key(img)
            if key and key == last_key:
                if exhaustive:
                    print(f"[Pet] 列表滑不动了，已遍寻到第 {page + 1} 屏")
                break
            last_key = key
            ys = self._avatar_centers(img) or list(self.SLOT_YS)
            for i, y in enumerate(ys):
                self._tap(context, (self.SLOT_X, y), 1.0)
                name = self._clean(self._text(context, self.NAME_ROI))  # 玩家可改，只记日志不认人
                skill = self._read_skill(context)
                if not skill:
                    continue
                if skill in seen:
                    continue
                seen.add(skill)
                if exhaustive:
                    print(f"[Pet] 遍寻第{page + 1}屏第{i + 1}个：技能「{skill}」（玩家名「{name}」）")
                if any(s in skill for s in want_skills):
                    canon = _pet_canon_from_skill(skill)
                    print(f"[Pet] 技能名认出「{canon or skill}」（第{page + 1}屏第{i + 1}个，玩家名「{name}」）")
                    if canon:
                        try:
                            _pet_learn_avatar(img, self.SLOT_X, y, canon)
                        except Exception as e:  # noqa: BLE001
                            print(f"[Pet] 头像自学习异常（不影响切换）：{e}", flush=True)
                    return canon or skill, y
            self._swipe(context, self.LIST_SWIPE_FROM, self.LIST_SWIPE_TO, 420)
        if exhaustive:
            print(f"[Pet] 已遍寻 {len(seen)} 个伙伴仍没找到「{' / '.join(wants)}」")
        return None, None

    def _find_by_ocr(self, context, wants):
        """常规 OCR 先扫前两屏；只有识别不到时才启用全列表遍寻作为备选"""
        who, y = self._scan_by_text(context, wants)
        if who:
            return who, y
        print(f"[Pet] 常规 OCR 没识别到「{' / '.join(wants)}」，启用遍寻兜底")
        return self._scan_by_text(context, wants, max_pages=10, exhaustive=True)

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _param_dict(argv)
        _pet_skill_load()  # 界面保存对照表后 2~3 秒内热加载，不用停任务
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

        # 2. 打开伙伴界面时默认选中的就是当前出战宠物：只按官方技能名核对，是就直接走
        name0 = self._clean(self._text(context, self.NAME_ROI))  # 玩家可改，只记日志
        skill0 = self._read_skill(context)
        btn0 = self._text(context, self.BTN_ROI)
        want_skill0 = next((self.PET_SKILL[w] for w in wants if self.PET_SKILL.get(w)), "")
        if want_skill0 and want_skill0 in skill0 and self._is_deployed(btn0):
            print(f"[Pet] 「{_pet_canon_from_skill(skill0) or wants[0]}」本来就在出战（技能「{skill0}」，玩家名「{name0}」），不用切换")
            self._back_to_map(context)
            return True

        # 3. 按头像图鉴 + 自学习多状态样本找目标（名字被玩家改过也不影响）
        main_pets = self._load_pets()
        pets = self._pet_all_templates()
        label = ""
        label_score = 0.0
        learn_from = None
        if main_pets:
            print(f"[Pet] 图鉴里 {len(main_pets)} 个主图 + {len(pets) - len(main_pets)} 个自学习样本，按图找「{' / '.join(wants)}」")
            who, pt, score = self._scan_list(context, wants, pets)
            if who:
                label = who
                label_score = score
                print(f"[Pet] 找到「{who}」（{pt[0]},{pt[1]}，{score:.2f}），点开它")
                learn_from = self._grab(context)
                self._tap(context, pt, 1.1)
            else:
                print(f"[Pet] 图鉴没比对出「{' / '.join(wants)}」，改用技能名再找一遍")
        else:
            print(f"[Pet] {self.PET_DIR} 里没有宠物图鉴，只能用技能名找")

        # 4. 图鉴没命中（或还没建图鉴）时，退回逐个点头像读技能名
        if not label:
            who, y = self._find_by_ocr(context, wants)
            if not who:
                print(f"[Pet] 伙伴列表里没找到「{' / '.join(wants)}」，保持当前宠物不动")
                self._back_to_map(context)
                return True
            label = who

        # 5. 点开后按实机读到的技能名回写 PET_SKILL（头像高分已定身份，技能名以读到的为准）
        skill_now = self._read_skill(context)
        if learn_from is not None and label and skill_now:
            try:
                _pet_skill_update(label, skill_now, label_score)
            except Exception as e:  # noqa: BLE001
                print(f"[Pet] 技能名自更新异常（不影响切换）：{e}", flush=True)
        want_skill = next((self.PET_SKILL[w] for w in wants if w in self.PET_SKILL), "")
        if want_skill and want_skill not in skill_now:
            print(f"[Pet] 点开后读到技能「{skill_now[:14]}」，不是「{label}」（应为「{want_skill}」），"
                  f"说明图鉴认错了，改按技能名重找")
            who, _y = self._find_by_ocr(context, wants)
            if not who:
                print(f"[Pet] 伙伴列表里没找到「{' / '.join(wants)}」，保持当前宠物不动")
                self._back_to_map(context)
                return True
            label = who
            learn_from = None

        # 5.5 图鉴命中且官方技能核对通过：以标准宠物名（非玩家名）纳入自学习样本库
        if learn_from is not None and label and label in self.PET_SKILL:
            try:
                _pet_learn_avatar(learn_from, pt[0], pt[1], label)
            except Exception as e:  # noqa: BLE001
                print(f"[Pet] 头像自学习异常（不影响切换）：{e}", flush=True)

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
