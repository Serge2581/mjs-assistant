"""agent 模块 19_xinwu_icon_learn — 信物图标自学习 + 仓库拖动落位图标复核。

按 3.2「新增功能写新模块」独立成文件，不改 01/02 里跑熟的收纳主流程；
按 3.5「统一评分」只做身份识别与落位确认，不引入任何独立优先级/权重表。

来源：本机实测版 agent/main.py 的信物图标自学习链路（56x56 灰度样本 + 多尺度
掩角标 ZNCC，长按读名后学习，之后毫秒级直认替代长按），以及与自学习配套的
拖动落位图标复核（目标格图标确认为同一信物才算挪走，含自动补位/弱图标长按兜底）。

依赖：复用 18_map_event_learn 提供的 _learned_norm_frame；XINWU_OWNER 由 03 提供。
路径：exec 进 agent/main.py 的 globals，__file__ 恒为 agent/main.py，故相对路径与单体版一致。
"""

# 外置图标配置与灰度缓存（本机外置 JSON 的 "_图标" 项，v3.4.1 主线原缺）
XINWU_ICON: dict[str, str] = {}
_XINWU_ICON_GRAY_CACHE: dict = {}

STASH_ICON_MATCH_THRESHOLD = 0.78      # 实测名单内图标最低 0.797（龟甲），表外误配最高 <0.78
STASH_ICON_MATCH_MARGIN = 0.06         # 前两名均过线时分差小于该值且归属不同武将则拒判（防串号）
STASH_ICON_ROI_HALF = 44               # 格子中心 ±44（89 格距内不串到相邻格图标）
_STASH_ICON_CAT_CACHE = {"sig": None, "items": []}
_STASH_ICON_FULL_COUNT = {}   # key -> tlist 前部「完整模板」数量（供掩码 ZNCC 只取完整模板、跳过无角标子块）

def _stash_icon_catalog():
    """构建（并缓存）背包格子匹配用的多尺度模板表 [(key, owner, [预缩放模板...])]。

    尺度分两类（磁盘模板尺寸保持不变，仅匹配时预缩放）：
    - 实机小模板（长边 <=76px，如自学习覆盖的 57×57 实机图标）：以自身像素尺寸为 1.0 基准、裁 0 边，不强制缩到 64；
    - 历史大图/原画模板（长边 >76px，如 161×161 / 256×256）：先裁 4% 外框，再按屏幕图标基准 64px 等比缩放到
      51~80px（相对原长边 0.32~0.50 倍），保证落进 88×88 搜索窗并与屏幕约 56~70px 的图标同尺度。
    同一归属下几乎一样的模板仍只留一个代表防互相拒判。
    """
    _load_xinwu_owner_external()
    sig = (len(XINWU_ICON), hash(frozenset(XINWU_ICON.items())))
    if _STASH_ICON_CAT_CACHE["sig"] == sig and _STASH_ICON_CAT_CACHE["items"]:
        return _STASH_ICON_CAT_CACHE["items"]

    def _prep_var(img_g):
        # 返回 (处理后的灰度模板, 是否实机小模板)
        small = max(img_g.shape[:2]) <= 76
        if not small and min(img_g.shape) > 40:
            mx = max(2, int(round(min(img_g.shape) * 0.04)))
            img_g = img_g[mx:img_g.shape[0] - mx, mx:img_g.shape[1] - mx]
        return img_g, small

    raw_g = {}       # key -> 主模板灰度（用于跨信物去重与归属代表）
    raw_vars = {}    # key -> [(灰度模板, 是否实机小模板), ...]（未选中主图 + 带金框 + 带角标）
    for k, p in list(XINWU_ICON.items()):
        g0 = _xinwu_icon_gray(p)
        if g0 is not None and g0.size > 0:
            g, g_small = _prep_var(g0)
            raw_g[k] = g
            variants = [(g, g_small)]
            for st in ("selected", "badge"):
                vp = _xinwu_variant_path(k, st)
                if vp and os.path.isfile(vp):
                    vg0 = _xinwu_icon_gray(vp)
                    if vg0 is not None and vg0.size > 0 and min(vg0.shape) >= 16:
                        variants.append(_prep_var(vg0))
            raw_vars[k] = variants

    def _prio(k):
        s = k.strip("《》")
        return (len(s), k != s, len(k))

    def _dedup_vec(arr):
        # 等比缩放嵌入 64×64 画布（保持长宽比，不拉伸变形），用于同归属近似模板去重
        h, w = arr.shape[:2]
        sc = 64.0 / max(h, w)
        nw, nh = max(1, int(round(w * sc))), max(1, int(round(h * sc)))
        r = cv2.resize(arr, (nw, nh), interpolation=cv2.INTER_AREA).astype(np.float32)
        canvas = np.full((64, 64), float(r.mean()), np.float32)
        canvas[(64 - nh) // 2:(64 - nh) // 2 + nh, (64 - nw) // 2:(64 - nw) // 2 + nw] = r
        a = canvas - canvas.mean()
        n = float(np.sqrt((a * a).sum()) + 1e-6)
        return a, n

    reps = []
    for k in sorted(raw_g, key=_prio):
        g = raw_g[k]
        a, na = _dedup_vec(g)
        owner = XINWU_OWNER.get(k, "")
        dup = False
        for rk, _rg, rna, *_rest in reps:
            if XINWU_OWNER.get(rk, "") != owner:
                continue
            b, _bn = _dedup_vec(_rg)
            c = float((a * b).sum() / (na * rna + 1e-6))
            if c > 0.97:
                dup = True
                break
        if dup:
            continue
        full_ts, nb_ts = [], []
        # 同一信物的多张状态图（未选中/带金框/带角标）各自生成多尺度模板，合并到同一 key 取最高分：
        # 实机小模板按自身尺寸 1.0 缩放，历史大图按屏幕图标基准（长边 64*f）缩放，均保持长宽比。
        for vg, small in raw_vars.get(k, [(g, True)]):
            vh, vw = vg.shape[:2]
            for f in (0.80, 0.85, 0.90, 0.95, 1.0, 1.05, 1.10, 1.15, 1.20, 1.25):
                sc = f if small else (64.0 * f) / max(vw, vh)
                tw_f, th_f = max(8, int(round(vw * sc))), max(8, int(round(vh * sc)))
                full_ts.append(cv2.resize(vg, (tw_f, th_f),
                                          interpolation=cv2.INTER_AREA if sc < 1.0 else cv2.INTER_LINEAR))
            # 额外加“左下 85%×85%（y=15%~100%, x=0%~85%）”参考块避开右上角数字（同步基准等比缩放）：
            g_no_badge = vg[int(vh * 0.15):vh, 0:int(vw * 0.85)]
            nb_h, nb_w = g_no_badge.shape[:2]
            for f in (0.85, 0.95, 1.05, 1.15):
                sc = f if small else (64.0 * f) / max(vw, vh)
                tw_f, th_f = max(8, int(round(nb_w * sc))), max(8, int(round(nb_h * sc)))
                nb_ts.append(cv2.resize(g_no_badge, (tw_f, th_f),
                                        interpolation=cv2.INTER_AREA if sc < 1.0 else cv2.INTER_LINEAR))
        tlist = full_ts + nb_ts
        reps.append((k, g, na, tlist, len(full_ts)))

    _STASH_ICON_FULL_COUNT.clear()
    for (k, _g, _n, _tl, n_full) in reps:
        _STASH_ICON_FULL_COUNT[k] = n_full
    items = [(k, XINWU_OWNER.get(k, ""), tl) for (k, _g, _n, tl, _nf) in reps]
    _STASH_ICON_CAT_CACHE["sig"] = sig
    _STASH_ICON_CAT_CACHE["items"] = items
    return items

def _stash_match_cell_ranked(img, x, y):
    """返回格子 (x,y) 处所有模板的得分降序列表 [(score, key, owner)]（供诊断未识图格子用）。"""
    if img is None:
        return []
    half = STASH_ICON_ROI_HALF
    x0, y0 = int(x) - half, int(y) - half
    sub = img[max(0, y0):int(y) + half, max(0, x0):int(x) + half]
    if sub.size == 0 or sub.shape[0] < 40 or sub.shape[1] < 40:
        return []
    sub_g = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY) if sub.ndim == 3 else sub
    sh, sw = sub_g.shape[:2]
    scored = []
    for key, owner, tlist in _stash_icon_catalog():
        best = -1.0
        for t in tlist:
            th, tw = t.shape[:2]
            if tw > sw or th > sh or tw < 16 or th < 16:
                continue
            r = cv2.matchTemplate(sub_g, t, cv2.TM_CCOEFF_NORMED)
            _, mx, _, _ = cv2.minMaxLoc(r)
            if mx > best:
                best = float(mx)
        scored.append((best, key, owner))
    scored.sort(key=lambda t: t[0], reverse=True)
    return scored

_STASH_ZNCC_CAT_CACHE = {"sig": None, "groups": []}

def _stash_zncc_groups():
    """带角标掩码的 ZNCC 模板分组（按模板尺寸分组共享掩码与窗口统计量，降低二次识别耗时）。

    右上角矩形 (x>=0.62w, y<=0.38h) 及外圈 2px 权重置 0，匹配时完全不计入角标遮挡像素；
    掩码固定在模板坐标上，不做非等比拉伸裁剪，保留完整的长宽比与图标主体特征。
    """
    sig = _STASH_ICON_CAT_CACHE["sig"]
    if _STASH_ZNCC_CAT_CACHE["sig"] == sig and _STASH_ZNCC_CAT_CACHE["groups"]:
        return _STASH_ZNCC_CAT_CACHE["groups"]
    _stash_icon_catalog()
    sig = _STASH_ICON_CAT_CACHE["sig"]
    grouped = {}
    for key, owner, tlist in _stash_icon_catalog():
        n_full = _STASH_ICON_FULL_COUNT.get(key, min(10, len(tlist)))
        for t in tlist[:n_full]:
            th, tw = t.shape[:2]
            grouped.setdefault((th, tw), []).append((key, owner, t))
    groups = []
    for (th, tw), items in sorted(grouped.items()):
        mask = np.ones((th, tw), np.float32)
        mask[0:int(round(th * 0.38)), int(round(tw * 0.62)):tw] = 0.0
        mask[:2, :] = 0.0
        mask[-2:, :] = 0.0
        mask[:, :2] = 0.0
        mask[:, -2:] = 0.0
        n = float(mask.sum())
        if n <= 0:
            continue
        entries = []
        for key, owner, t in items:
            tf = t.astype(np.float32)
            mean_t = float((tf * mask).sum() / n)
            var_t = float((((tf - mean_t) * mask) ** 2).sum())
            if var_t < 1e-6:
                continue
            entries.append((key, owner, np.ascontiguousarray(tf * mask), mean_t, var_t))
        groups.append((th, tw, mask, n, entries))
    _STASH_ZNCC_CAT_CACHE["sig"] = sig
    _STASH_ZNCC_CAT_CACHE["groups"] = groups
    return groups

def _stash_match_cell_zncc_ranked(sub_g):
    """对子图灰度图做掩码 ZNCC（精确零均值归一化），返回降序 [(score, key, owner)]。"""
    sub = np.ascontiguousarray(sub_g, dtype=np.float32)
    sh, sw = sub.shape[:2]
    sub2 = sub * sub
    best_map = {}
    for th, tw, mask, n, entries in _stash_zncc_groups():
        if tw > sw or th > sh:
            continue
        s1 = cv2.matchTemplate(sub, mask, cv2.TM_CCORR)
        s2 = cv2.matchTemplate(sub2, mask, cv2.TM_CCORR)
        var_i = np.maximum(s2 - (s1 * s1) / n, 1e-6)
        for key, owner, t_w, mean_t, var_t in entries:
            st = cv2.matchTemplate(sub, t_w, cv2.TM_CCORR)
            r = (st - mean_t * s1) / np.sqrt(var_t * var_i)
            _, mx, _, _ = cv2.minMaxLoc(r)
            cur = best_map.get(key)
            if cur is None or mx > cur[0]:
                best_map[key] = (float(mx), owner)
    scored = sorted(((s, k, o) for k, (s, o) in best_map.items()), key=lambda x: x[0], reverse=True)
    return scored

LEARNED_ICON_DIR = ""          # 留空时惰性取项目根目录下 agent/learned_icons（避免顶层引用后定义的根常量）
LEARNED_ICON_SIZE = 56
LEARNED_ICON_MAX_PER_KEY = 3
LEARNED_ICON_MIN_SCORE = 0.86
LEARNED_ICON_DEDUP_SCORE = 0.96  # 去重阈值（配合 ±2px 偏移容差；跨信物最佳偏移 NCC 实测上限 ~0.83，0.96 不误并不同信物）

LEARNED_ICON_SCALES_EXTRA = (0.85, 0.92, 1.08, 1.15)
LEARNED_ICON_MULTI_MIN_SCORE = 0.88   # 非 1.0 尺度兜底略收紧门槛（防缩放后跨信物误配）
LEARNED_ICON_SEARCH_HALF = 48

_LEARNED_ICON_LIB = {"loaded": False, "samples": [], "version": 0}
_LEARNED_ZNCC_CACHE = {"version": -1, "groups": None}

def _learned_dir():
    global LEARNED_ICON_DIR
    if not LEARNED_ICON_DIR:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        LEARNED_ICON_DIR = os.path.join(root, "agent", "learned_icons")
    return LEARNED_ICON_DIR

def _learned_mask_and_n():
    sz = LEARNED_ICON_SIZE
    mask = np.ones((sz, sz), np.float32)
    mask[0:int(round(sz * 0.38)), int(round(sz * 0.62)):sz] = 0.0
    mask[:2, :] = 0.0
    mask[-2:, :] = 0.0
    mask[:, :2] = 0.0
    mask[:, -2:] = 0.0
    return mask, float(mask.sum())

def _learned_build_entry(key, gray):
    sz = LEARNED_ICON_SIZE
    g = np.asarray(gray, dtype=np.float32)
    if g.shape != (sz, sz):
        g = cv2.resize(g, (sz, sz), interpolation=cv2.INTER_AREA)
    mask, n = _learned_mask_and_n()
    mean_t = float((g * mask).sum() / n)
    var_t = float((((g - mean_t) * mask) ** 2).sum())
    if var_t < 1e-6:
        return None
    return {"key": key, "owner": XINWU_OWNER.get(key, ""), "gray": g.astype(np.uint8),
            "t_w": np.ascontiguousarray(g * mask), "mean_t": mean_t, "var_t": var_t}

def _learned_load_state():
    if _LEARNED_ICON_LIB["loaded"]:
        return _LEARNED_ICON_LIB
    _LEARNED_ICON_LIB["loaded"] = True
    _LEARNED_ICON_LIB["samples"] = []
    _load_xinwu_owner_external()
    d = _learned_dir()
    mpath = os.path.join(d, "manifest.json")
    data = {}
    try:
        if os.path.exists(mpath):
            with open(mpath, "r", encoding="utf-8") as f:
                data = json.load(f) or {}
    except Exception:  # noqa: BLE001
        data = {}
    samples = []
    for it in (data.get("samples") or []):
        try:
            key, fname = it.get("key", ""), it.get("file", "")
            if not key or not fname or os.path.basename(fname) != fname:
                continue
            fpath = os.path.join(d, fname)
            gray = cv2.imdecode(np.fromfile(fpath, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
            ent = _learned_build_entry(key, gray) if gray is not None else None
            if ent is not None:
                ent["file"] = fname
                ent["hits"] = int(it.get("hits", 0) or 0)
                samples.append(ent)
        except Exception:  # noqa: BLE001
            continue
    _LEARNED_ICON_LIB["samples"] = samples
    _LEARNED_ICON_LIB["version"] += 1
    return _LEARNED_ICON_LIB

def _learned_save_manifest():
    st = _learned_load_state()
    d = _learned_dir()
    os.makedirs(d, exist_ok=True)
    rows = [{"key": s["key"], "file": s["file"], "hits": int(s.get("hits", 0))} for s in st["samples"]]
    mpath = os.path.join(d, "manifest.json")
    tmp_path = mpath + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "samples": rows}, f, ensure_ascii=False, indent=1)
    os.replace(tmp_path, mpath)

def _learned_mask_for_size(ts):
    """按模板边长 ts 等比生成右上角角标掩码与外圈掩码。"""
    m = np.ones((ts, ts), np.float32)
    m[0:int(round(ts * 0.38)), int(round(ts * 0.62)):ts] = 0.0
    b = max(1, int(round(ts * 2.0 / LEARNED_ICON_SIZE)))
    m[:b, :] = 0.0
    m[-b:, :] = 0.0
    m[:, :b] = 0.0
    m[:, -b:] = 0.0
    return m, float(m.sum())

def _learned_zncc_groups(scales=(1.0,)):
    """按请求尺度列表构建掩码 ZNCC 分组 [(th, tw, mask, n, entries)]，按 version+scales 缓存。"""
    st = _learned_load_state()
    key_sc = tuple(scales)
    if (_LEARNED_ZNCC_CACHE["version"] == st["version"]
            and _LEARNED_ZNCC_CACHE.get("key_sc") == key_sc
            and _LEARNED_ZNCC_CACHE["groups"] is not None):
        return _LEARNED_ZNCC_CACHE["groups"]
    groups = []
    if st["samples"]:
        sz = LEARNED_ICON_SIZE
        for sc in key_sc:
            ts = int(round(sz * float(sc)))
            if ts < 20:
                continue
            mask, n = _learned_mask_for_size(ts)
            entries = []
            for s in st["samples"]:
                g0 = s["gray"]
                t_img = g0 if ts == sz else cv2.resize(g0, (ts, ts), interpolation=cv2.INTER_AREA if ts < sz else cv2.INTER_LINEAR)
                tf = t_img.astype(np.float32)
                mean_t = float((tf * mask).sum() / n)
                var_t = float((((tf - mean_t) * mask) ** 2).sum())
                if var_t < 1e-6:
                    continue
                entries.append((s["key"], s["owner"], np.ascontiguousarray(tf * mask), mean_t, var_t, s))
            if entries:
                groups.append((ts, ts, mask, n, entries))
    _LEARNED_ZNCC_CACHE["version"] = st["version"]
    _LEARNED_ZNCC_CACHE["key_sc"] = key_sc
    _LEARNED_ZNCC_CACHE["groups"] = groups
    return groups

def _stash_match_learned_cell(img, x, y, scales=(1.0,)):
    """用自学习实机模板对格子 (x,y) 做多尺度掩码 ZNCC（滑窗对心），返回 (按 key 最优分降序 [(sc,key,owner)], 最高分样本entry)。

    - img 非 1280×720 时先等比归一到 1280×720（兼容高/低分辨率截图）；
    - 在 ±48 窗口内滑 56×56（或缩放后）模板，容忍坐标偏离图标中心最大 ±20px；
    - 同一 key 取其所有样本与所有给定尺度的最高分。
    """
    if img is None:
        return [], None
    groups = _learned_zncc_groups(scales)
    if not groups:
        return [], None
    img = _learned_norm_frame(img)
    half = LEARNED_ICON_SEARCH_HALF
    xi, yi = int(round(x)), int(round(y))
    x0, y0 = xi - half, yi - half
    sub = img[max(0, y0):yi + half, max(0, x0):xi + half]
    if sub.size == 0 or sub.shape[0] < 40 or sub.shape[1] < 40:
        return [], None
    sub_g = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY) if sub.ndim == 3 else sub
    sub = np.ascontiguousarray(sub_g, dtype=np.float32)
    sh, sw = sub.shape[:2]
    best_map = {}
    best_overall = (0.0, None)
    for th, tw, mask, n, entries in groups:
        if tw > sw or th > sh:
            continue
        sub2 = sub * sub
        s1 = cv2.matchTemplate(sub, mask, cv2.TM_CCORR)
        s2 = cv2.matchTemplate(sub2, mask, cv2.TM_CCORR)
        var_i = np.maximum(s2 - (s1 * s1) / n, 1e-6)
        for key, owner, t_w, mean_t, var_t, entry in entries:
            st = cv2.matchTemplate(sub, t_w, cv2.TM_CCORR)
            r = (st - mean_t * s1) / np.sqrt(var_t * var_i)
            _, mx, _, _ = cv2.minMaxLoc(r)
            mx = float(mx)
            cur = best_map.get(key)
            if cur is None or mx > cur[0]:
                best_map[key] = (mx, owner, entry)
            if mx > best_overall[0]:
                best_overall = (mx, entry)
    scored = sorted(((v[0], k, v[1]) for k, v in best_map.items()), key=lambda z: z[0], reverse=True)
    return scored, best_overall[1]

def _learned_ncc_on_slice(a, b, m):
    """在已裁好的同形子块上按掩码 m 算 ZNCC（避免 np.roll 边缘绕回污染）。"""
    n = float(m.sum())
    if n < 500.0:
        return 0.0
    af = a.astype(np.float32)
    bf = b.astype(np.float32)
    sa = float((af * m).sum())
    sb = float((bf * m).sum())
    ma = sa / n
    mb = sb / n
    s11 = float((((af - ma) * (af - ma)) * m).sum())
    s22 = float((((bf - mb) * (bf - mb)) * m).sum())
    sab = float((((af - ma) * (bf - mb)) * m).sum())
    if s11 <= 1e-6 or s22 <= 1e-6:
        return 0.0
    return sab / float(np.sqrt(s11 * s22))

def _learned_masked_ncc(g1, g2):
    """两个同尺寸 56x56 灰度图在掩码内的直接对齐 ZNCC（零偏移）。"""
    mask, _ = _learned_mask_and_n()
    a = np.asarray(g1)
    b = np.asarray(g2)
    return _learned_ncc_on_slice(a, b, mask)

def _learned_masked_ncc_best(g1, g2, radius=2):
    """带小偏移容差的掩码 ZNCC：在 (-radius..radius)^2 平移内取重叠区掩码内 NCC 的最大值。

    实机背包面板纵向可能轻微抖动 1~2px 或格心取整偏差，直接对齐会把同一样式 NCC 从 ~0.98 拉到 0.86，
    导致去重失效、3 个样本名额被同一外观占满；加入 ±2px 容差后与正式匹配（滑窗对齐）行为一致。
    """
    a = np.asarray(g1)
    b = np.asarray(g2)
    if a.shape != b.shape or a.ndim != 2:
        return _learned_masked_ncc(a, b)
    h, w = a.shape[:2]
    mask, _ = _learned_mask_and_n()
    best = 0.0
    for dy in range(-radius, radius + 1):
        ya0, ya1 = max(0, dy), min(h, h + dy)
        yb0, yb1 = max(0, -dy), min(h, h - dy)
        for dx in range(-radius, radius + 1):
            xa0, xa1 = max(0, dx), min(w, w + dx)
            xb0, xb1 = max(0, -dx), min(w, w - dx)
            v = _learned_ncc_on_slice(a[ya0:ya1, xa0:xa1], b[yb0:yb1, xb0:xb1],
                                      mask[ya0:ya1, xa0:xa1])
            if v > best:
                best = v
                if best >= 0.995:
                    return best
    return best

def _detect_real_icon_crop(img, xi, yi, half=34, pad=3):
    """在基准 1280×720 逻辑画面上检测格子中心 (xi,yi) 处图标主体的真实像素边界并 1:1 裁出（不缩放）。

    原理：格子外框是带品质色渐变的方框，内框约 ±34；用 25×25 局部中值滤波估计每点底色，
    差值 > 28 视为图标主体像素，屏蔽右上角数量角标区后做连通域筛选（只保留靠近中心的块），
    取外接矩形加 pad=3 边距，但绝不超出内框边界。返回 (彩色裁片, (x0, y0, w, h))。
    """
    h_img, w_img = img.shape[:2]
    x0, y0 = max(0, int(xi) - half), max(0, int(yi) - half)
    x1, y1 = min(w_img, int(xi) + half), min(h_img, int(yi) + half)
    sub = img[y0:y1, x0:x1]
    sh, sw = sub.shape[:2]
    m = 5
    if sh <= 2 * m + 8 or sw <= 2 * m + 8:
        c = sub.copy()
        if c.ndim == 2:
            c = cv2.cvtColor(c, cv2.COLOR_GRAY2BGR)
        return c, (x0, y0, sw, sh)
    inner = sub[m:sh - m, m:sw - m]
    ih, iw = inner.shape[:2]
    bg = np.stack([cv2.medianBlur(inner[:, :, c], 25) for c in range(3)], axis=2)
    diff = np.sqrt(((inner.astype(np.float32) - bg.astype(np.float32)) ** 2).sum(axis=2))
    valid = np.ones((ih, iw), np.uint8)
    by1 = max(0, int(round(sh * 0.36)) - m)
    bx0 = max(0, int(round(sw * 0.56)) - m)
    valid[:by1, bx0:] = 0
    fg = ((diff > 28) & (valid > 0)).astype(np.uint8)
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(fg, 8)
    keep = np.zeros_like(fg)
    ccx0, ccy0 = iw / 2.0, ih / 2.0
    for i in range(1, n):
        x, y, cw, ch, area = stats[i]
        if area < 14:
            continue
        if abs((x + cw / 2.0) - ccx0) < iw * 0.38 and abs((y + ch / 2.0) - ccy0) < ih * 0.38:
            keep[labels == i] = 1
    ys, xs = np.where(keep > 0)
    if len(xs) < 30:
        c = inner.copy()
        return c, (x0 + m, y0 + m, iw, ih)
    bx_a = max(m, int(xs.min()) + m - pad)
    bx_b = min(sw - m, int(xs.max()) + m + 1 + pad)
    by_a = max(m, int(ys.min()) + m - pad)
    by_b = min(sh - m, int(ys.max()) + m + 1 + pad)
    c = sub[by_a:by_b, bx_a:bx_b].copy()
    return c, (x0 + bx_a, y0 + by_a, bx_b - bx_a, by_b - by_a)

def _xinwu_variant_path(key, state):
    """三状态变体模板路径：base 返回 XINWU_ICON[key]（主对照图），selected/badge 存 _variants 子目录。"""
    if state == "base":
        rel = XINWU_ICON.get(key) or f"resource/xinwu_tpl/{key}.png"
        return (rel if os.path.isabs(rel)
                else os.path.normpath(os.path.join(_XINWU_AGENT_ROOT, rel)))
    safe = "".join("_" if ch in '\\/:*?"<>|' else ch for ch in str(key)).strip() or "icon"
    return os.path.normpath(os.path.join(
        _XINWU_AGENT_ROOT, "resource", "xinwu_tpl", "_variants", f"{safe}_{state}.png"))

def _xinwu_cell_visual_state(img, xi, yi):
    """判定格子里图标的视觉状态，返回 (state, has_gold, has_badge)：
    state ∈ {"base"(未选中无金框无角标), "selected"(已选中带金框), "badge"(带数量角标)}。
    - 角标：右上角数字锚定区 [yi-31:yi-17, xi+18:xi+34] 内纯白低饱和像素 >=12 个（白狐裘等白色主体实测为 0）；
    - 金框：在中心半径 35~38 四边各取连续亮金像素比例，四边最小比例 >=0.45 才认定整条选中金框（金色品质底框单边偏色不误判）。
    """
    h_img, w_img = img.shape[:2]
    rx0, ry0 = max(0, xi + 18), max(0, yi - 31)
    rx1, ry1 = min(w_img, xi + 34), min(h_img, yi - 17)
    roi = img[ry0:ry1, rx0:rx1]
    has_badge = False
    if roi.size > 0 and roi.ndim == 3:
        b, g, r = [roi[:, :, i].astype(np.int16) for i in range(3)]
        white = (r > 205) & (g > 205) & (b > 205) & ((np.maximum(np.maximum(r, g), b)
                                                        - np.minimum(np.minimum(r, g), b)) < 30)
        has_badge = int(white.sum()) >= 12

    has_gold = False
    for rad in (35, 36, 37, 38):
        if xi - rad < 0 or yi - rad < 0 or xi + rad >= w_img or yi + rad >= h_img:
            continue
        # 一次性按四条边索引取样
        top = img[yi - rad, xi - rad + 4:xi + rad - 3]
        bot = img[yi + rad, xi - rad + 4:xi + rad - 3]
        lef = img[yi - rad + 4:yi + rad - 3, xi - rad]
        rig = img[yi - rad + 4:yi + rad - 3, xi + rad]
        fr = []
        for line in (top, bot, lef, rig):
            if line.size == 0:
                fr.append(0.0)
                continue
            b = line[:, 0].astype(np.int16)
            g = line[:, 1].astype(np.int16)
            r = line[:, 2].astype(np.int16)
            fr.append(float(((r > 205) & (g > 170) & (b < 135) & ((r - b) > 85)).mean()))
        if min(fr) >= 0.45:
            has_gold = True
            break

    if has_gold:
        return "selected", True, has_badge
    if has_badge:
        return "badge", False, True
    return "base", False, False

def _xinwu_overwrite_ref_icon(img, xi, yi, key, gray56=None, tag="信物", force_state=None):
    """自学习确认干净图标后，按三种视觉状态分别保存实机原尺寸彩色模板（每种信物最多 3 张状态图）：

    - base（未选中、无金框、无角标）→ 覆盖主对照图 resource/xinwu_tpl/<key>.png（前端对照表同步显示干净图）；
    - selected（已选中、带金框）→ 存 resource/xinwu_tpl/_variants/<key>_selected.png（裁 74×74 含完整金框，
      若同时带角标则修复角标），不污染干净主图；
    - badge（带角标）→ 存 resource/xinwu_tpl/_variants/<key>_badge.png（保留原始角标像素并扩框包全数字）；
    - 同一目标文件与旧图中心重叠掩码相似度 >=0.97 时跳过写盘；主图首次覆盖备份到 _bak_auto_overwrite/；
    - 原子替换并立即失效模板缓存（常规匹配与掩码 ZNCC 对三状态合并取每信物最高分），无需重启即生效。
    """
    det_state, has_gold, has_badge = _xinwu_cell_visual_state(img, xi, yi)
    state = force_state if force_state in ("base", "selected", "badge") else det_state
    rel = XINWU_ICON.get(key)
    had_rel = bool(rel)
    if not rel:
        rel = f"resource/xinwu_tpl/{key}.png"
        XINWU_ICON[key] = rel

    if state == "selected":
        # 带金框：裁中心 ±37（74×74）完整包含金色选中框
        h_img, w_img = img.shape[:2]
        y0, y1 = max(0, yi - 37), min(h_img, yi + 37)
        x0, x1 = max(0, xi - 37), min(w_img, xi + 37)
        color = img[y0:y1, x0:x1].copy()
        cx0, cy0, cw0, ch0 = x0, y0, x1 - x0, y1 - y0
    else:
        color, cbox = _detect_real_icon_crop(img, xi, yi)
        cx0, cy0, cw0, ch0 = [int(v) for v in cbox]
        if state == "badge":
            # 扩框确保右上角数字角标完整落在裁片内（不裁掉数字顶部/右侧）
            h_img, w_img = img.shape[:2]
            x0 = max(cx0, xi - 30, 0)
            y0 = min(cy0, max(yi - 33, 0))
            x1 = min(max(cx0 + cw0, xi + 34), min(xi + 32, w_img))
            y1 = max(cy0 + ch0, min(yi - 12, yi + 30))
            x1, y1 = min(x1, w_img), min(y1, h_img)
            if x1 > x0 + 10 and y1 > y0 + 10:
                color = img[y0:y1, x0:x1].copy()
                cx0, cy0, cw0, ch0 = x0, y0, x1 - x0, y1 - y0

    if color.ndim == 2:
        color = cv2.cvtColor(color, cv2.COLOR_GRAY2BGR)

    # base/selected 保持干净无角标（有角标才 inpaint）；badge 变体保留原始角标不抹除
    if state == "badge":
        color_clean = color
    else:
        bmask = np.zeros(color.shape[:2], np.uint8)
        sx0, sx1 = max(cx0, xi + 12), min(cx0 + cw0, xi + 34)
        sy0, sy1 = max(cy0, yi - 33), min(cy0 + ch0, yi - 13)
        if sx1 > sx0 and sy1 > sy0 and (has_badge or state == "base"):
            bmask[sy0 - cy0:sy1 - cy0, sx0 - cx0:sx1 - cx0] = 255
        color_clean = cv2.inpaint(color, bmask, 3, cv2.INPAINT_TELEA) if bmask.any() else color
    new_g = cv2.cvtColor(color_clean, cv2.COLOR_BGR2GRAY)
    full = _xinwu_variant_path(key, state)

    # 已是同一样式则跳过覆盖：中心对齐取重叠区（掩右上角角标）算 ZNCC
    def _overlap_sim(g_old_arr, g_new):
        ho, wo = g_old_arr.shape[:2]
        hn, wn = g_new.shape[:2]
        if abs(wo / float(max(1, ho)) - wn / float(max(1, hn))) > 0.15:
            return 0.0
        oh, ow = min(ho, hn), min(wo, wn)
        if oh < 20 or ow < 20:
            return 0.0
        a = g_old_arr[(ho - oh) // 2:(ho - oh) // 2 + oh, (wo - ow) // 2:(wo - ow) // 2 + ow].astype(np.float32)
        b = g_new[(hn - oh) // 2:(hn - oh) // 2 + oh, (wn - ow) // 2:(wn - ow) // 2 + ow].astype(np.float32)
        m = np.ones((oh, ow), np.float32)
        m[:int(round(oh * 0.38)), int(round(ow * 0.62)):] = 0.0
        n = float(m.sum())
        ma, mb = float((a * m).sum() / n), float((b * m).sum() / n)
        da, db = (a - ma) * m, (b - mb) * m
        denom = float(np.sqrt((da * da).sum() * (db * db).sum())) + 1e-6
        return float((da * db).sum() / denom)

    try:
        g_old = _xinwu_icon_gray(full) if full and os.path.isfile(full) else None
    except Exception:
        g_old = None
    if g_old is not None and g_old.size > 0:
        old_sim = _overlap_sim(g_old, new_g)
        if old_sim >= 0.97:
            return False
    else:
        old_sim = 0.0

    os.makedirs(os.path.dirname(full), exist_ok=True)
    # 首次覆盖备份原始对照图（只备一次）
    if os.path.isfile(full):
        import shutil
        bak_dir = os.path.join(os.path.dirname(full), "_bak_auto_overwrite")
        os.makedirs(bak_dir, exist_ok=True)
        bak_path = os.path.join(bak_dir, os.path.basename(full))
        if not os.path.exists(bak_path):
            shutil.copy2(full, bak_path)

    ok, buf = cv2.imencode(".png", color_clean)
    if not ok:
        return False
    tmp_path = full + ".learn_tmp"
    with open(tmp_path, "wb") as fp:
        fp.write(buf.tobytes())
    os.replace(tmp_path, full)

    if not had_rel:
        XINWU_ICON[key] = rel
        # 同步写入外置 _图标 表，防重启后丢路径（已存在则不动）
        try:
            opath = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                 "resource", "xinwu_owner.json")
            if os.path.isfile(opath):
                with open(opath, "r", encoding="utf-8-sig") as fp:
                    obj = json.load(fp) or {}
                icons = obj.get("_图标")
                if isinstance(icons, dict) and key not in icons:
                    icons[key] = rel
                    with open(opath, "w", encoding="utf-8") as fp:
                        json.dump(obj, fp, ensure_ascii=False, indent=2)
        except Exception:
            pass

    # 立即清缓存：_xinwu_icon_gray 按 mtime 自动重读，catalog 签名置空后下一轮重建
    _STASH_ICON_CAT_CACHE["sig"] = None
    _STASH_ICON_CAT_CACHE["items"] = []
    _STASH_ZNCC_CAT_CACHE["sig"] = None
    _STASH_ZNCC_CAT_CACHE["groups"] = []
    _STASH_ICON_FULL_COUNT.clear()
    st_cn = {"base": "未选中(无金框)", "selected": "已选中(带金框)", "badge": "带角标"}[state]
    print(f"[{tag}] 已保存信物「{key}」实机状态模板「{st_cn}」（尺寸 {color_clean.shape[1]}×{color_clean.shape[0]}，该状态原相似度 {old_sim:.2f}），三状态合并模板缓存已即时刷新", flush=True)
    return True

def _xinwu_capture_selected_variant(context, img_pre, x, y, key, tag="信物"):
    """长按读到信物名后（格子此时带金色选中框），抓一帧提取「已选中(带金框)」变体模板。

    保护：必须检测到金框，且中心 24×24 图标主体与长按前画面平均色差 <12（防详情条遮挡图标本体误学）；
    若已有金框变体且相似度 >=0.97，_xinwu_overwrite_ref_icon 内部会直接跳过写盘，平时几乎零开销。
    """
    if img_pre is None or not key:
        return False
    img_post = _grab(context)
    if img_post is None:
        return False
    pre_n = _learned_norm_frame(img_pre)
    post_n = _learned_norm_frame(img_post)
    xi, yi = int(round(x)), int(round(y))
    st, has_gold, _hb = _xinwu_cell_visual_state(post_n, xi, yi)
    if not has_gold:
        return False
    a = pre_n[yi - 12:yi + 12, xi - 12:xi + 12].astype(np.float32)
    b = post_n[yi - 12:yi + 12, xi - 12:xi + 12].astype(np.float32)
    if a.size == 0 or b.shape != a.shape:
        return False
    mad = float(np.abs(a - b).mean())
    if mad > 12.0:
        print(f"[{tag}] 「{key}」长按后图标中心被遮挡（MAD={mad:.1f}），跳过采集带金框模板", flush=True)
        return False
    return _xinwu_overwrite_ref_icon(post_n, xi, yi, key, None, tag=tag, force_state="selected")

def _stash_learn_icon_from_frame(img, x, y, key, tag="信物"):
    """长按确认出 key 后，从长按前干净帧 img 的 (x,y) 裁 56x56 学习实机图标模板。返回是否新增/替换样本。

    若 img 非标准 1280×720 分辨率，先等比归一到 1280×720 再按逻辑坐标 (x,y) 采样，保证模板尺度一致。
    """
    if img is None or not key or key not in XINWU_OWNER:
        return False
    img = _learned_norm_frame(img)
    sz = LEARNED_ICON_SIZE
    half = sz // 2
    xi, yi = int(round(x)), int(round(y))
    h_img, w_img = img.shape[:2]
    if xi - half < 0 or yi - half < 0 or xi + half > w_img or yi + half > h_img:
        return False
    roi = img[yi - half:yi + half, xi - half:xi + half]
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
    gray = np.ascontiguousarray(gray, dtype=np.uint8)
    if float(gray[8:-8, 8:-8].std()) < 10.0 or float(gray.std()) < 11.0:
        return False   # 空格、纯暗过渡帧、黑帧不学习

    try:
        _xinwu_overwrite_ref_icon(img, xi, yi, key, gray, tag=tag)
    except Exception as e:  # noqa: BLE001
        print(f"[{tag}] 覆盖原对照图异常（不影响自学习）：{e}", flush=True)

    st = _learned_load_state()
    same = [s for s in st["samples"] if s["key"] == key]
    for s in same:
        if _learned_masked_ncc_best(gray, s["gray"]) >= LEARNED_ICON_DEDUP_SCORE:
            s["hits"] = int(s.get("hits", 0)) + 1   # 已有样本已覆盖此样式，不重复存盘
            return False
    if same:
        best_sim = max(_learned_masked_ncc_best(gray, s["gray"]) for s in same)
        if best_sim < 0.35:
            print(f"[{tag}] 长按学到「{key}」的新裁图与该信物已有模板差异过大（{best_sim:.2f}），疑似过渡帧，跳过学习", flush=True)
            return False

    os.makedirs(_learned_dir(), exist_ok=True)
    prefix = hashlib.md5(key.encode("utf-8")).hexdigest()[:10]
    if len(same) < LEARNED_ICON_MAX_PER_KEY:
        used_names = {s["file"] for s in st["samples"]}
        fname = None
        for idx in range(100):
            cand = f"{prefix}_{idx}.png"
            if cand not in used_names and not os.path.exists(os.path.join(_learned_dir(), cand)):
                fname = cand
                break
        if fname is None:
            return False
        ent = _learned_build_entry(key, gray)
        ent["file"], ent["hits"] = fname, 1
        st["samples"].append(ent)
        n_samples = len(same) + 1
    else:
        # 满 3 个样本：淘汰使用次数最少的旧样本（平手取列表靠前者，通常最旧）
        victim = min(same, key=lambda s: int(s.get("hits", 0)))
        idx_keep = st["samples"].index(victim)
        ent = _learned_build_entry(key, gray)
        ent["file"], ent["hits"] = victim["file"], 1
        st["samples"][idx_keep] = ent
        n_samples = len(same)

    try:
        ok, buf = cv2.imencode(".png", ent["gray"])
        if not ok:
            return False
        buf.tofile(os.path.join(_learned_dir(), ent["file"]))
        _learned_save_manifest()
    except Exception as e:  # noqa: BLE001
        print(f"[{tag}] 学习模板写盘失败（内存已生效）：{e}", flush=True)
    st["version"] += 1
    print(f"[{tag}] 已学习实机图标模板「{key}」（当前 {n_samples}/{LEARNED_ICON_MAX_PER_KEY} 个样本），后续优先按图标直认", flush=True)
    return True

def _stash_match_cell_icon(img, x, y, threshold=None, margin=None):
    """在格子 (x,y) 区域做图标模板匹配，返回 (信物名 or "", 相似度)。

    常规模板匹配未过时，若格子内腔确有内容（std>=7），追加一次右上角角标屏蔽的 ZNCC 二次识别。
    只针对常规识别失败的格子触发（平时零开销）；沿用相同的 0.78 阈值与 0.06 跨武将分差保护，宁缺毋滥。
    """
    threshold = STASH_ICON_MATCH_THRESHOLD if threshold is None else threshold
    margin = STASH_ICON_MATCH_MARGIN if margin is None else margin

    def _judge(scored_list, th=None, mg=None):
        th = threshold if th is None else th
        mg = margin if mg is None else mg
        if not scored_list:
            return "", 0.0
        top_s, top_k, top_o = scored_list[0]
        if top_s < th:
            return "", top_s
        if len(scored_list) > 1:
            sec_s, _sec_k, sec_o = scored_list[1]
            if sec_s >= th and (top_s - sec_s) < mg and _norm_hero(sec_o) != _norm_hero(top_o):
                return "", top_s
        return top_k, top_s

    # 第一优先：长按学来的实机图标模板（掩角标 ZNCC，阈值 >=0.86）。库为空时零开销直接跳过。
    # 先跑标准 1.0 尺度；未过再跑多尺度兜底（图标比样本大/小 8%~15% 也能对齐，阈值略收紧到 >=0.88）。
    l_scored, l_best_ent = _stash_match_learned_cell(img, x, y, scales=(1.0,))
    if l_scored:
        lkey, lsc = _judge(l_scored, th=max(threshold, LEARNED_ICON_MIN_SCORE))
        if lkey:
            if l_best_ent is not None and l_best_ent.get("key") == lkey:
                l_best_ent["hits"] = int(l_best_ent.get("hits", 0)) + 1
            return lkey, lsc
    else:
        lkey, lsc = "", 0.0
    l_scored2, l_best_ent2 = _stash_match_learned_cell(img, x, y, scales=LEARNED_ICON_SCALES_EXTRA)
    if l_scored2:
        mkey, msc = _judge(l_scored2, th=max(threshold, LEARNED_ICON_MULTI_MIN_SCORE))
        if mkey and msc > lsc:
            if l_best_ent2 is not None and l_best_ent2.get("key") == mkey:
                l_best_ent2["hits"] = int(l_best_ent2.get("hits", 0)) + 1
            return mkey, msc

    scored = _stash_match_cell_ranked(img, x, y)
    key, sc = _judge(scored)
    if key:
        return key, sc
    if img is None or not scored:
        return "", sc
    half = STASH_ICON_ROI_HALF
    x0, y0 = int(x) - half, int(y) - half
    sub = img[max(0, y0):int(y) + half, max(0, x0):int(x) + half]
    if sub.size == 0 or sub.shape[0] < 40 or sub.shape[1] < 40:
        return "", sc
    sub_g = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY) if sub.ndim == 3 else sub
    h, w = sub_g.shape[:2]
    inner_std = float(sub_g[h // 4:3 * h // 4, w // 4:3 * w // 4].std())
    if inner_std < 7.0:
        return "", sc
    zkey, zsc = _judge(_stash_match_cell_zncc_ranked(sub_g))
    if zkey:
        return zkey, zsc
    return "", sc

_HAND_CHANGE_PAIR_ROI = (440, 365, 400, 95)
_HAND_CHANGE_TITLE_ROI = (480, 305, 320, 85)

_GRAY_TPL_CACHE = {}

def _match_gray_tpl(img, name, roi, threshold):
    """灰度归一化模板匹配：半透明弹窗底色随背景明暗变化时依然稳。"""
    if img is None:
        return None
    tpl = _tpl(name)
    if tpl is None:
        return None
    if name not in _GRAY_TPL_CACHE:
        _GRAY_TPL_CACHE[name] = cv2.cvtColor(tpl, cv2.COLOR_BGR2GRAY)
    gtpl = _GRAY_TPL_CACHE[name]
    x, y, w, h = [int(v) for v in roi]
    x, y = max(0, x), max(0, y)
    sub = img[y:y + h, x:x + w]
    if sub.size == 0 or sub.shape[0] < gtpl.shape[0] or sub.shape[1] < gtpl.shape[1]:
        return None
    gsub = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
    r = cv2.matchTemplate(gsub, gtpl, cv2.TM_CCOEFF_NORMED)
    _, mx, _, ml = cv2.minMaxLoc(r)
    if mx < threshold:
        return None
    return [x + ml[0], y + ml[1], gtpl.shape[1], gtpl.shape[0]], round(float(mx), 3)

def _detect_hand_change(context, img=None):
    """识别「是否需要更换初始手牌？」弹窗，返回 (命中框, 依据说明) 或 None。"""
    if img is None:
        img = _me_snap(context)
    if img is not None:
        pair = _match_gray_tpl(img, "hand_change_pair.png", _HAND_CHANGE_PAIR_ROI, 0.78)
        if pair:
            return pair[0], f"双按钮模板{pair[1]:.3f}"
        title = _match_gray_tpl(img, "hand_change_title.png", _HAND_CHANGE_TITLE_ROI, 0.80)
        if title:
            return title[0], f"标题模板{title[1]:.3f}"
    # OCR 兜底只认完整问句，不再单凭「初始手牌」或「更换+手牌」误认增益选项。
    rows = _ocr_up_on(context, img, (450, 300, 390, 100), zoom_h=400) if img is not None else []
    for t, box in rows:
        s = (t or "").replace(" ", "")
        if ("更换初始手牌" in s or ("是否" in s and "初始手牌" in s and "更换" in s)):
            return list(box), f"问句OCR:{s}"
    return None

_XINWU_OWNER_BUILTIN = dict(XINWU_OWNER)

_XINWU_AGENT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_XINWU_OWNER_EXT_PATH = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "resource", "xinwu_owner.json"))
_XINWU_OWNER_EXT_STATE = {"sig": None, "bad_sig": None, "last_check": 0.0, "alias_orig": {}}

def _xinwu_owner_seed_file():
    payload = {
        "_说明": [
            "信物对照表（信物名 -> 归属武将标准名）。改完保存即可，约 2~3 秒自动生效，无需重启助手。",
            "1. 加新信物：照下面格式加一行 \"信物名\": \"武将名\"（信物名去空格后不超过 6 字）。",
            "2. 改归属：直接改该信物后面的武将名（写标准名，甄姬会自动归一为甄宓）。",
            "3. 删内置项：把它的值改成 null（留空字符串也行）。以 _ 开头的键是说明，不参与识别。",
            "4. 补武将别名：在下面的 _别名 里加 \"OCR错名\": \"标准名\"。文件删掉则恢复代码内置表。"
        ],
        "_别名": {},
        "_图标": {},
    }
    payload.update(_XINWU_OWNER_BUILTIN)
    tmp = _XINWU_OWNER_EXT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, _XINWU_OWNER_EXT_PATH)

def _load_xinwu_owner_external(force=False):
    now = time.time()
    if not force and now - _XINWU_OWNER_EXT_STATE["last_check"] < 2.0:
        return
    _XINWU_OWNER_EXT_STATE["last_check"] = now
    path = _XINWU_OWNER_EXT_PATH

    def _reset_to_builtin(reason):
        for k, old_v in list(_XINWU_OWNER_EXT_STATE["alias_orig"].items()):
            if old_v is None:
                HERO_ALIAS.pop(k, None)
            else:
                HERO_ALIAS[k] = old_v
        _XINWU_OWNER_EXT_STATE["alias_orig"].clear()
        XINWU_OWNER.clear()
        XINWU_OWNER.update(_XINWU_OWNER_BUILTIN)
        XINWU_ICON.clear()
        _brc = globals().get("_BATTLE_ROSTER_CACHE")
        if isinstance(_brc, dict):
            _brc["names"] = None
        _XINWU_OWNER_EXT_STATE["sig"] = None
        print(f"[Xinwu表] {reason}，已恢复内置信物对照表（{len(XINWU_OWNER)} 条）", flush=True)

    if not os.path.isfile(path):
        if _XINWU_OWNER_EXT_STATE["sig"] is not None:
            _reset_to_builtin(f"外置文件 {path} 已被删除")
        else:
            try:
                _xinwu_owner_seed_file()
            except OSError as e:
                print(f"[Xinwu表] 生成外置对照表失败（{e}），本次用内置表", flush=True)
                _XINWU_OWNER_EXT_STATE["last_check"] = now + 28  # 失败别每 2 秒刷报错
        return

    try:
        st = os.stat(path)
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return
    if not force and sig == _XINWU_OWNER_EXT_STATE["sig"]:
        return

    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("顶层必须是 JSON 对象（{\"信物名\": \"武将名\"}）")
    except Exception as e:
        if _XINWU_OWNER_EXT_STATE["bad_sig"] != sig:
            _XINWU_OWNER_EXT_STATE["bad_sig"] = sig
            print(f"[Xinwu表] 外置对照表读取失败（{e}），继续使用上一份有效配置，请检查 JSON 引号/逗号", flush=True)
        return

    merged = dict(_XINWU_OWNER_BUILTIN)
    for k, v in data.items():
        if not isinstance(k, str) or k.startswith("_") or not k.strip():
            continue
        item_key = k.replace(" ", "").strip()
        if v is None or (isinstance(v, str) and not v.strip()):
            merged.pop(item_key, None)
        elif isinstance(v, str):
            merged[item_key] = _norm_hero(v.strip())

    # 自定义别名：先回退上一次加过的别名，再应用新的 _别名
    for k, old_v in list(_XINWU_OWNER_EXT_STATE["alias_orig"].items()):
        if old_v is None:
            HERO_ALIAS.pop(k, None)
        else:
            HERO_ALIAS[k] = old_v
    _XINWU_OWNER_EXT_STATE["alias_orig"].clear()
    raw_alias = data.get("_别名")
    if isinstance(raw_alias, dict):
        for ak, av in raw_alias.items():
            if isinstance(ak, str) and isinstance(av, str) and ak.strip() and av.strip():
                ak_c, av_c = ak.strip(), _norm_hero(av.strip())
                if ak_c not in _XINWU_OWNER_EXT_STATE["alias_orig"]:
                    _XINWU_OWNER_EXT_STATE["alias_orig"][ak_c] = HERO_ALIAS.get(ak_c)
                HERO_ALIAS[ak_c] = av_c

    icons = {}
    raw_icons = data.get("_图标")
    if isinstance(raw_icons, dict):
        for ik, iv in raw_icons.items():
            if isinstance(ik, str) and isinstance(iv, str) and ik.strip() and not ik.startswith("_"):
                key_c = ik.replace(" ", "").strip()
                if key_c in merged and iv.strip():
                    icons[key_c] = iv.strip()
    XINWU_OWNER.clear()
    XINWU_OWNER.update(merged)
    XINWU_ICON.clear()
    XINWU_ICON.update(icons)
    _brc = globals().get("_BATTLE_ROSTER_CACHE")
    if isinstance(_brc, dict):
        _brc["names"] = None
    first = _XINWU_OWNER_EXT_STATE["sig"] is None
    _XINWU_OWNER_EXT_STATE["sig"] = sig
    _XINWU_OWNER_EXT_STATE["bad_sig"] = None
    if not first:
        print(f"[Xinwu表] 已热加载外置信物对照表：{len(XINWU_OWNER)} 条（{path}）", flush=True)

def _xinwu_icon_gray(path_or_rel):
    """按路径读灰度模板（兼容中文文件名），按文件 mtime_ns 缓存，覆盖图片后自动重读。"""
    if not path_or_rel:
        return None
    full = path_or_rel if os.path.isabs(path_or_rel) else os.path.normpath(os.path.join(_XINWU_AGENT_ROOT, path_or_rel))
    try:
        mt = os.stat(full).st_mtime_ns
    except OSError:
        return None
    hit = _XINWU_ICON_GRAY_CACHE.get(full)
    if hit and hit[0] == mt:
        return hit[1]
    try:
        g = cv2.imdecode(np.fromfile(full, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    except Exception:
        g = None
    _XINWU_ICON_GRAY_CACHE[full] = (mt, g)
    return g

def _match_xinwu_icon_roi(img, roi, threshold=0.78):
    """在卡片图标区域 roi=(x,y,w,h) 里匹配所有配置了图标的信物模板。

    返回 (最可信信物key, 相似度, 亚军分)；无候选或前两名太接近（怕串号）时返回 (None, 0, 0)。
    模板会按当前游戏帧宽度（基准 1280）加微调做多尺度匹配，兼容用户从 1080P 截图截来的图标。
    """
    if img is None or not XINWU_ICON:
        return None, 0.0, 0.0
    x, y, w, h = [int(v) for v in roi]
    ih, iw = img.shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(iw, x + w), min(ih, y + h)
    if x1 - x0 < 20 or y1 - y0 < 20:
        return None, 0.0, 0.0
    sub = img[y0:y1, x0:x1]
    sub_g = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY) if sub.ndim == 3 else sub
    base_scale = float(iw) / 1280.0
    scored = []
    for key in list(XINWU_ICON.keys()):
        tpl_g = _xinwu_icon_gray(XINWU_ICON.get(key))
        if tpl_g is None or tpl_g.size == 0:
            continue
        best = -1.0
        # 兼容原画大模板与自学习背包实机小尺寸模板：背包图标比商店卡片图标小，补充 1.3~1.6 放大档
        for factor in (0.86, 1.0, 1.15, 1.30, 1.45, 1.60):
            sc = base_scale * factor
            tw, th = int(round(tpl_g.shape[1] * sc)), int(round(tpl_g.shape[0] * sc))
            if tw < 10 or th < 10 or tw > sub_g.shape[1] or th > sub_g.shape[0]:
                continue
            t_resized = cv2.resize(tpl_g, (tw, th), interpolation=cv2.INTER_AREA if sc < 1 else cv2.INTER_LINEAR)
            r = cv2.matchTemplate(sub_g, t_resized, cv2.TM_CCOEFF_NORMED)
            _, mx, _, _ = cv2.minMaxLoc(r)
            if mx > best:
                best = float(mx)
        scored.append((best, key))
    scored.sort(reverse=True)
    if not scored or scored[0][0] < threshold:
        return None, (scored[0][0] if scored else 0.0), 0.0
    top_s, top_k = scored[0]
    second_s = scored[1][0] if len(scored) > 1 else 0.0
    # 与第二名分差太小（图标太像或同一图标配给了两个信物）→ 不猜，交给文字/详情确认
    if second_s >= threshold and (top_s - second_s) < 0.05:
        return None, top_s, second_s
    return top_k, top_s, second_s


# ==================== 仓库拖动落位图标复核（与自学习配套）====================

STASH_BOX_Y_MIN = 140
STASH_BOX_Y_MAX = 620

def _stash_canon_xinwu_name(raw):
    """把长按详情条 OCR 出的名字归一成 XINWU_OWNER / 图标目录的标准信物 key（对不上或有歧义返回 ""）。

    顺序：精确匹配 → 西园特殊写法 → 全表唯一互相包含（多条匹配宁可拒判也不随机取第一个）
    → 同长度仅错 1 字且最优唯一（防「地公/人公将军令」这类近名串号）。
    """
    t = re.sub(r"\s+", "", (raw or "")).strip("《》「」【】[]()（）·。.,，")
    if not t or len(t) > 8:
        return ""
    _load_xinwu_owner_external()
    if t in XINWU_OWNER:
        return t
    if "西园" in t:
        for k in XINWU_OWNER:
            if "西园" in k:
                return k
        return ""
    if len(t) >= 2:
        subs = [k for k in XINWU_OWNER if t in k or k in t]
        if len(subs) == 1:
            return subs[0]
        if len(subs) > 1:
            return ""
    if len(t) >= 3:
        best, best_same, tie = "", 0, False
        for k in XINWU_OWNER:
            if len(t) != len(k):
                continue
            same = sum(1 for a, b in zip(t, k) if a == b)
            if same < len(t) - 1:
                continue
            if same > best_same:
                best, best_same, tie = k, same, False
            elif same == best_same:
                tie = True
        if best and not tie:
            return best
    return ""

def _stash_clear_box_selection(context, img=None):
    """长按读完详情后轻点一个亲眼确认无货的仓库空格，消掉金色选中框与详情条（不关面板、不动滚动位置）。

    注意：带着金色选中框去滑仓库列表会被游戏当成「拖动物品」，必须先清选中再翻页。
    若当前屏满 18 格找不到空格，交给后续滚动位移检测（滑不动会自动走干净重开面板流程）。
    """
    cur = _grab(context)
    if cur is None:
        cur = img
    if cur is None:
        return False
    dy = _box_grid_dy(cur)
    for yb in STASH_BOX_ROWS:
        ys = yb + dy
        if not (STASH_BOX_Y_MIN <= ys <= STASH_BOX_Y_MAX):
            continue
        for bx in STASH_BOX_COLS:
            try:
                if not _box_cell_filled(cur, bx, ys):
                    context.tasker.controller.post_click(int(bx), int(ys)).wait()
                    time.sleep(0.3)
                    return True
            except Exception:  # noqa: BLE001
                continue
    return False

def _stash_clear_bag_selection(context, img=None, bag_cap=None):
    """背包长按读完详情后，轻点一个亲眼确认无货的背包空格清选中框/详情条；背包无空格时退到仓库空格。"""
    cur = _grab(context)
    if cur is None:
        cur = img
    if cur is not None:
        for bx, by in _bag_slots(bag_cap):
            try:
                if not _cell_filled(cur, bx, by):
                    context.tasker.controller.post_click(int(bx), int(by)).wait()
                    time.sleep(0.3)
                    return True
            except Exception:  # noqa: BLE001
                continue
    return _stash_clear_box_selection(context, cur)

_stash_drag_info = {"landed_at": None}

def _stash_target_slot_filled(img, x, y, target_is_box):
    return _box_cell_filled(img, x, y) if target_is_box else _cell_filled(img, x, y)

def _stash_find_key_in_dest(img, expect_key, target_is_box, bag_cap=None):
    """在目标容器当前可见槽位里找 expect_key（应对游戏「自动填补空位」把货放到别的空格）。返回 (x,y) 或 None。"""
    if img is None or not expect_key:
        return None
    if target_is_box:
        dy = _box_grid_dy(img)
        slots = [(bx, yb + dy) for yb in STASH_BOX_ROWS for bx in STASH_BOX_COLS
                 if STASH_BOX_Y_MIN <= yb + dy <= STASH_BOX_Y_MAX and _box_cell_filled(img, bx, yb + dy)]
    else:
        slots = [(bx, by) for bx, by in _bag_slots(bag_cap or STASH_BAG_CAP)
                 if _cell_filled(img, bx, by)]
    for fx, fy in slots:
        try:
            k, _sc = _stash_match_cell_icon(img, fx, fy)
        except Exception:  # noqa: BLE001
            k = ""
        if k == expect_key:
            return (int(fx), int(fy))
    return None

def _stash_drag_visible(context, before, x1, y1, x2, y2, timeout=1.8,
                        expect_key=None, target_is_box=False):
    """拖完以后看画面确认落位。

    - 传 expect_key 时（默认收纳/取回都传）：必须「目标格有货且图标匹配 expect_key」才认成功，
      不再只看源格变空+落点像素亮（防拖到偏位/交换位/自动补位时谎报落点）。
    - 未传 expect_key（兼容旧调用）时才退回源格变空 + 目标格占用判据。
    """
    if before is None and not expect_key:
        return None
    deadline = time.monotonic() + timeout
    while True:
        after = _grab(context)
        if after is not None:
            try:
                if expect_key:
                    if _stash_target_slot_filled(after, x2, y2, target_is_box):
                        k, _sc = _stash_match_cell_icon(after, x2, y2)
                        if k == expect_key:
                            _stash_drag_info["landed_at"] = (int(x2), int(y2))
                            return True
                else:
                    source_empty = not _cell_filled(after, x1, y1)
                    target_filled = _cell_filled(after, x2, y2)
                    if source_empty and target_filled:
                        return True
            except Exception:  # noqa: BLE001
                pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.2)

def _stash_drag(adb, serial, x1, y1, x2, y2, hold_ms=250, steps=10, step_ms=110,
                *, context=None, tag="Stash", expect_key=None, target_is_box=False, bag_cap=None):
    """把格子 (x1,y1) 拖到 (x2,y2)，拖动前先双击源格确保进入可拖动状态。

    传 context 且给 expect_key 时按「目标区图标确认为同一信物」复核落位（含游戏自动补位到其他格的兜底查找）；
    若源格已空或已变成别的图标则不再盲目重拖。不传 context 时保持旧的单命令行为。
    """
    _stash_drag_info["landed_at"] = None
    w, h = _adb_dev_size(adb, serial)
    sx, sy = int(x1 * w / 1280), int(y1 * h / 720)
    ex, ey = int(x2 * w / 1280), int(y2 * h / 720)
    cmd = f"input motionevent DOWN {sx} {sy}; sleep {hold_ms / 1000:.2f}"
    for i in range(1, steps + 1):
        mx = sx + (ex - sx) * i // steps
        my = sy + (ey - sy) * i // steps
        cmd += f"; input motionevent MOVE {mx} {my}; sleep {step_ms / 1000:.2f}"
    cmd += f"; sleep 0.15; input motionevent UP {ex} {ey}"

    def _hold_confirm_in_dest(cur, limit=3):
        """落位图标认不出 expect_key 时的兜底：对目标区已占用、图标未确认为本信物的格
        长按读详情条复核是不是 expect_key（弱图标模板冷启动阶段，如草鞋首学 1/3 样本、
        相似度 0.43 时拖动其实已成功却认不出落位）。按自学习方案，某信物学过模板后
        不会再出现弱图标，故这是首次接触的偶发兜底，不常触发。
        返回确认到的 (x,y) 或 None；长按后清掉金色选中框与详情条，避免污染后续帧。"""
        if context is None or cur is None or _stopping():
            return None
        if target_is_box:
            dy = _box_grid_dy(cur)
            slots = [(bx, yb + dy) for yb in STASH_BOX_ROWS for bx in STASH_BOX_COLS
                     if STASH_BOX_Y_MIN <= yb + dy <= STASH_BOX_Y_MAX
                     and _box_cell_filled(cur, bx, yb + dy)]
        else:
            slots = [(bx, by) for bx, by in _bag_slots(bag_cap or STASH_BAG_CAP)
                     if _cell_filled(cur, bx, by)]
        # 优先复核靠近落点 (x2,y2) 的格；图标已明确认成别的信物的格跳过
        slots.sort(key=lambda p: abs(p[0] - x2) + abs(p[1] - y2))
        confirmed = None
        checked = 0
        for fx, fy in slots:
            if _stopping():
                break
            try:
                k, _sc = _stash_match_cell_icon(cur, fx, fy)
            except Exception:  # noqa: BLE001
                k = ""
            if k == expect_key:
                confirmed = (int(fx), int(fy))
                break
            if k:
                continue
            if checked >= limit:
                break
            checked += 1
            raw = _stash_read_name(context, adb, serial, fx, fy, tries=1)
            canon = _stash_canon_xinwu_name(raw)
            if canon and (canon == expect_key or _name_like(canon, expect_key) >= 0.5):
                confirmed = (int(fx), int(fy))
                break
        if checked > 0:
            if target_is_box:
                _stash_clear_box_selection(context, cur)
            else:
                _stash_clear_bag_selection(context, cur, bag_cap)
        return confirmed

    def _post_check(cur, hold_confirm=False):
        """超时未在目标 (x2,y2) 确认后的一次性复查：1=已落目标区（含自动补位），0=可重试，-1=禁止重拖源格。"""
        if cur is None:
            return 0
        if not expect_key:
            return 1 if not _cell_filled(cur, x1, y1) else 0
        found = _stash_find_key_in_dest(cur, expect_key, target_is_box, bag_cap=bag_cap)
        if found is not None:
            _stash_drag_info["landed_at"] = found
            if found != (int(x2), int(y2)):
                print(f"[{tag}] 「{expect_key}」由游戏自动补位到目标区 ({found[0]},{found[1]})，已核实图标一致", flush=True)
            return 1
        # 目标区找不到本信物：源格若已空或已是别的图标，绝不重拖
        s_filled = _cell_filled(cur, x1, y1) if target_is_box else _box_cell_filled(cur, x1, y1)
        if not s_filled:
            # 源格已空=东西确实挪走了；弱图标模板下目标区新落位可能认不出，长按详情复核
            # 落点区被占格，确认是不是本信物，避免把成功拖动误判为失败反复重拖/开背包。
            if hold_confirm:
                confirm = _hold_confirm_in_dest(cur)
                if confirm is not None:
                    _stash_drag_info["landed_at"] = confirm
                    note = "（含自动补位）" if confirm != (int(x2), int(y2)) else ""
                    print(f"[{tag}] 「{expect_key}」图标未认出，长按详情复核确认已落目标区 {confirm}{note}", flush=True)
                    return 1
            return -1
        s_key, _s_sc = _stash_match_cell_icon(cur, x1, y1)
        if s_key and s_key != expect_key:
            return -1
        return 0

    # 先双击源格，让信物进入可拖动状态（而不是沿用上一格的高亮）
    if not _stash_dblclick(adb, serial, x1, y1):
        return False
    time.sleep(0.25)
    before = _grab(context) if context is not None else None
    sent = _adb_shell(adb, serial, cmd)
    if context is None:
        return sent
    landed = (_stash_drag_visible(context, before, x1, y1, x2, y2,
                                  expect_key=expect_key, target_is_box=target_is_box)
              if sent else False)
    if landed:
        return True
    if before is None and not expect_key:
        return sent
    if landed is False or before is None:
        st = _post_check(_grab(context), hold_confirm=True)
        if st == 1:
            return True
        if st == -1:
            print(f"[{tag}] 源格 ({x1},{y1}) 已空或已换成其他信物，但目标区未确认「{expect_key or ''}」，停止重拖并交回重扫", flush=True)
            return False
    # 第一次没动：补一次长按选中再拖（兼容「长按详情条后拖走」的老手感）
    print(f"[{tag}] 双击后拖动未确认，补长按选中再试 ({x1},{y1})→({x2},{y2})", flush=True)
    _stash_hold(adb, serial, x1, y1)
    time.sleep(0.15)
    if _adb_shell(adb, serial, cmd) and _stash_drag_visible(
            context, before, x1, y1, x2, y2, expect_key=expect_key, target_is_box=target_is_box):
        print(f"[{tag}] 长按后拖动已确认", flush=True)
        return True
    if _post_check(_grab(context)) == 1:
        return True
    # 再不行：换系统原生 draganddrop，重试前重新双击源格
    print(f"[{tag}] 改用原生 draganddrop 重试 ({x1},{y1})→({x2},{y2})", flush=True)
    _stash_dblclick(adb, serial, x1, y1)
    time.sleep(0.25)
    _adb_shell(adb, serial, f"input draganddrop {sx} {sy} {ex} {ey} 1200")
    landed = _stash_drag_visible(context, before, x1, y1, x2, y2,
                                 expect_key=expect_key, target_is_box=target_is_box)
    if landed or _post_check(_grab(context)) == 1:
        print(f"[{tag}] 原生 draganddrop 拖动已确认", flush=True)
        return True
    print(f"[{tag}] 拖动后目标区未确认「{expect_key or '源格变空'}」，判定本次没挪动 ({x1},{y1})→({x2},{y2})", flush=True)
    return False

STASH_BOX_REF_PATH = os.path.normpath(os.path.join(
    os.path.dirname(CONFIG_DIR), "resource", "xinwu_empty_box.png"))
_BOX_EMPTY_REF_CACHE = {"img": None, "tried": False}

def _box_empty_ref():
    if not _BOX_EMPTY_REF_CACHE["tried"]:
        _BOX_EMPTY_REF_CACHE["tried"] = True
        try:
            _BOX_EMPTY_REF_CACHE["img"] = cv2.imdecode(
                np.fromfile(STASH_BOX_REF_PATH, dtype=np.uint8), cv2.IMREAD_COLOR)
        except Exception:
            _BOX_EMPTY_REF_CACHE["img"] = None
    return _BOX_EMPTY_REF_CACHE["img"]

def _box_cell_filled(img, x, y, box_used=None):
    """仓库格是否有物品：取格子正中心 40×40 纯内腔灰度标准差，>10 判有货（box_used==0 直接判空）。

    2026-12-27 07:45 实机修正：原 6 行 NCC 基准图（xinwu_empty_box.png）采集时列表停在非整行偏移位置，
    48×48 模板正中横了一条亮边框（std≈15），导致当前对齐帧的真空格中心（std≈2.85）与模板完全不相关
    （1-NCC≈0.84），把所有真空格判成有货 → 18 个假未识图、找空格全落空、移 1 件重开面板翻到第 4 屏。
    改用均值不变（不受半透明面板明暗/渐变影响）的中心标准差：实测 36 个真实空格最大 2.85，
    104 个图标及真实背包物品贴块最小 18.8，取阈值 10 两边余量充足，且无需循环 matchTemplate 更快。"""
    if img is None:
        return False
    if box_used is not None and box_used <= 0:
        return False
    if 20 <= y - 20 and y + 20 <= img.shape[0] and 20 <= x - 20 and x + 20 <= img.shape[1]:
        p = img[y - 20:y + 20, x - 20:x + 20]
        g = cv2.cvtColor(p, cv2.COLOR_BGR2GRAY)
        return float(g.std()) > 10.0
    p = img[y - 24:y + 24, x - 24:x + 24]
    if p.size == 0:
        return True
    g = cv2.cvtColor(p, cv2.COLOR_BGR2GRAY)
    sat = cv2.cvtColor(p, cv2.COLOR_BGR2HSV)[:, :, 1]
    return float(g.std()) > 32 or float(sat.mean()) > 85

def _box_slot_pair_diff(a, b, x, y, half=28, shift=6):
    """两图同一仓库格在 ±shift 像素偏移内的最小平均像素差（吸收轻抖与局部回弹）。"""
    pa = a[y - half:y + half, x - half:x + half].astype("int16")
    if pa.size == 0:
        return 0.0
    best = 1e9
    for dy in range(-shift, shift + 1):
        y1, y2 = y - half + dy, y + half + dy
        if y1 < 0 or y2 > b.shape[0]:
            continue
        for dx in range(-shift, shift + 1):
            x1, x2 = x - half + dx, x + half + dx
            if x1 < 0 or x2 > b.shape[1]:
                continue
            pb = b[y1:y2, x1:x2].astype("int16")
            if pb.shape != pa.shape:
                continue
            d = float(np.abs(pa - pb).mean())
            if d < best:
                best = d
    return best if best < 1e8 else 999.0

def _stash_box_page_changed(a, b, box_used_a=None, box_used_b=None):
    """判断仓库列表是否真的翻到了新内容：不拿像素总均值差当证据（触摸光效会让均值差 >2 但实际没翻页）。

    必须满足：前后两屏至少一屏有真实货物，且至少 2 个槽位内容在 ±6px 局部对齐后仍发生明显变化。
    """
    if a is None or b is None:
        return True
    occ_a = sum(1 for y in STASH_BOX_ROWS for x in STASH_BOX_COLS if _box_cell_filled(a, x, y, box_used_a))
    occ_b = sum(1 for y in STASH_BOX_ROWS for x in STASH_BOX_COLS if _box_cell_filled(b, x, y, box_used_b))
    if occ_a == 0 and occ_b == 0:
        return False
    changed = sum(1 for y in STASH_BOX_ROWS for x in STASH_BOX_COLS if _box_slot_pair_diff(a, b, x, y, half=28, shift=6) >= 15.0)
    return changed >= 2

def _stash_scroll_shift_px(a, b):
    """估算仓库列表在 a->b 之间向上滚动的像素距离 D（b 中 y 处内容对应 a 中 y+D 处）。

    2026-12-27 修正假翻页：仓库格子以 89px 周期重复，当画面基本没动（或全是空格）时，
    旧全局 argmin 会挑中 d=89/178 等假位移（MSE 仅比 d=0 小一点点），导致仓库只有 7 件却连翻 5 屏白耗 22s。
    现规则：候选 d 限制在 [0,260]；若 d=0 的 MSE 本身就在最优 MSE 容差内（说明画面没滚），直接返回 0；
    否则取「MSE 不超过最优容差」的最小 d（避免多跳一行周期）。
    """
    if a is None or b is None:
        return 0
    try:
        x0, x1, y0, y1 = 960, 1220, 120, 640
        af = a[y0:y1, x0:x1].astype("float32")
        bf = b[y0:y1, x0:x1].astype("float32")
        mses = {}
        for d in range(0, 261):
            pa = af[d::2]
            pb = bf[:y1 - y0 - d:2]
            mses[d] = float(np.mean((pa - pb) ** 2))
        best_d = min(mses, key=lambda d: (mses[d], d))
        best_mse = mses[best_d]
        if best_d < 15:
            return 0
        thresh = best_mse + max(18.0, best_mse * 0.22)
        if mses[0] <= thresh:
            return 0
        for d in range(15, 261):
            if mses[d] <= thresh:
                return d
        return 0
    except Exception:
        return 0

def _bag_hold_patch(img, x, y):
    """取格子中心 32x32 灰度块作指纹（避开外圈高亮环 r≈33+ 与右上角数量角标）。"""
    if img is None:
        return None
    try:
        roi = img[int(y) - 16:int(y) + 16, int(x) - 16:int(x) + 16]
        g = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
        if g.shape != (32, 32):
            return None
        return g.astype(np.float32)
    except Exception:  # noqa: BLE001
        return None

def _bag_hold_patch_same(p1, p2, min_ncc=0.85):
    """同一背包格前后指纹比对：归一化相关系数 >=0.85（全表不同信物两两实测最高 0.668）。"""
    if p1 is None or p2 is None or p1.shape != p2.shape:
        return False
    a = p1 - p1.mean()
    b = p2 - p2.mean()
    denom = float(np.sqrt((a * a).sum() * (b * b).sum()))
    if denom <= 1e-6:
        return False
    return float((a * b).sum() / denom) >= min_ncc

def _box_grid_dy(img):
    """仓库列表滚动后不一定停在整数行，按当前帧自动找行中心纵向偏移 dy（模 89 全周期 [-44,44]）。

    2026-12-27 修正（09:37 大泉当千漏识复盘：真偏移 0，旧法选了 -14 导致匹配分 0.854→0.678）：
    旧法在「暗格数」打平的平台上用暗格方差最小决胜——但方差小 0.3 纯属噪声，平台范围是 [-14,+14] 对称区间，
    决胜却跳到平台边缘 -14，使所有格子中心偏 14px、图标下沿被搜索窗裁掉。
    现改为：52×52 内腔暗格（std<7.5）最大数量平台的「最长连续区间中点」锁定真中心附近，
    再在平台内用格子顶边框亮线（yb+dy-35）对比度微调定准到 ±1~3px；全空格少（仓库几乎满格）时用全区间边框对比。
    """
    if img is None:
        return 0
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
    h_img, w_img = g.shape[:2]
    if h_img < 660 or w_img < 1240:
        return 0
    curve = []
    for dy in range(-44, 45):
        dark = 0
        for y in STASH_BOX_ROWS:
            yy = y + dy
            if yy - 26 < 156 or yy + 26 > 604:
                continue
            for x in STASH_BOX_COLS:
                if float(g[yy - 26:yy + 26, x - 26:x + 26].std()) < 7.5:
                    dark += 1
        curve.append((dy, dark))
    mx = max(d for _dy, d in curve)
    lo, hi = -44, 44
    if mx >= 2:
        runs, run_cur = [], []
        for dy, d in curve:
            if d == mx:
                run_cur.append(dy)
            elif run_cur:
                runs.append(run_cur)
                run_cur = []
        if run_cur:
            runs.append(run_cur)
        best_run = max(runs, key=lambda r: (len(r), -abs((r[0] + r[-1]) / 2.0)))
        lo, hi = best_run[0], best_run[-1]
    prof = g[:, 968:1212].mean(axis=1).astype(np.float32)
    best_key, best_dy = None, 0
    for dy in range(lo, hi + 1):
        vals = []
        for yb in STASH_BOX_ROWS:
            by = int(round(yb + dy - 35))
            if by - 8 < 128 or by + 8 > 632:
                continue
            vals.append(float(prof[by - 1:by + 2].mean()
                              - 0.5 * (prof[by - 7:by - 3].mean() + prof[by + 4:by + 8].mean())))
        s = sum(vals) / len(vals) if vals else -1e9
        key = (s, -abs(dy))
        if best_key is None or key > best_key:
            best_key, best_dy = key, dy
    return int(best_dy)


# ============================================================
# 最小接线（不改 01/02 老文件，仿 15_score_bridge / 16_pick_log 的包装模式）
# ------------------------------------------------------------
# 1) _stash_read_name：先自学习/图标直认秒认（替代长按），认不出再走 v3.4.1 原版长按 OCR；
#    长按读出规范名后，从长按前干净帧学习实机图标样本 + 采集带金框变体，供后续直认。
# 2) _stash_drag：已在本模块以「图标级落位复核」版覆盖 01 的像素占用版（含自动补位、
#    弱图标长按详情兜底、三重重试），与自学习配套；只做身份与落位确认，不涉及任何评分。
# ============================================================
_ORIG_STASH_READ_NAME = _stash_read_name


def _stash_read_name_hold_fallback(context, adb, serial, x, y, tries=2):
    """长按读详情条信物名（图标直认失败时的兜底；并入自 OPT-4 旧版优化）。

    相对 v3.4.1 原版长按兜底的两点改进：
    - 第 2 次起长按加长 STASH_HOLD_MS+300 且 dy=-6 微移，避免同一落点被吞；
    - 用 time.monotonic() 轮询窗口，详情条一出现立即返回，不空等固定 sleep。
    读名成功后仍走 _xinwu_maybe_record_off_table 补库，保持与原版一致。
    """
    for attempt in range(tries):
        if _stopping():
            return ""
        if attempt == 0:
            held = _stash_hold(adb, serial, x, y)
        else:
            held = _stash_hold(adb, serial, x, y, duration_ms=STASH_HOLD_MS + 300, dx=0, dy=-6)
        if not held:
            continue
        started = time.monotonic()
        time.sleep(STASH_DETAIL_FIRST_WAIT)
        while True:
            items = _ocr_up(context, STASH_DETAIL_SCAN, zoom_h=1200)
            q = next((b for t, b in items if t in STASH_RARITY), None)
            if not q:
                q = next((b for t, b in items
                          if len(t) <= 6 and any(w in t for w in STASH_RARITY)), None)
            if q:
                qx, qy = q[0], q[1]
                cand = []
                for t, b in items:
                    bx, by = b[0], b[1]
                    if bx <= 350 or bx >= qx or abs(by - qy) > 25:
                        continue
                    if not (2 <= len(t) <= 8):
                        continue
                    if not re.fullmatch(r"[\u4e00-\u9fa5《》]+", t):
                        continue
                    cand.append((bx, t))
                if cand:
                    cand.sort()
                    nm = cand[-1][1]
                    r_txt = next((t for t, b in items if b == q), "")
                    try:
                        _xinwu_maybe_record_off_table(nm, rarity=r_txt,
                                                      source=f"格子({x},{y})", context=context)
                    except Exception:  # noqa: BLE001
                        pass
                    return nm
            remaining = STASH_DETAIL_FALLBACK_WAIT - (time.monotonic() - started)
            if remaining <= 0.05:
                if not q and _stash_debug_cnt[0] < 3:
                    _stash_debug_cnt[0] += 1
                    print(f"[Stash] 长按({x},{y}) 后 OCR 到 {len(items)} 条: "
                          + " | ".join(t for t, _ in items)[:240], flush=True)
                break
            time.sleep(remaining)
    return ""


def _stash_read_name(context, adb, serial, x, y, tries=2):
    img0 = _grab(context)
    try:
        tname, _ts = _stash_match_cell_icon(img0, x, y)
        if tname:
            return tname
    except Exception:  # noqa: BLE001
        pass
    raw = _stash_read_name_hold_fallback(context, adb, serial, x, y, tries=tries)
    if raw:
        canon = _stash_canon_xinwu_name(raw)
        key = canon or (raw if raw in XINWU_OWNER else "")
        if key:
            try:
                _stash_learn_icon_from_frame(img0, x, y, key, tag="信物")
            except Exception as e:  # noqa: BLE001
                print(f"[XinwuIconLearn] 学习图标异常（不影响主流程）：{e}")
            try:
                _xinwu_capture_selected_variant(context, img0, x, y, key, tag="信物")
            except Exception:  # noqa: BLE001
                pass
    return raw
