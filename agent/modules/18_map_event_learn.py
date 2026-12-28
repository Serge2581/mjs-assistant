"""地图人像事件头像自学习（纯身份识别，权重仍实时读评分表引擎）。

由 agent/main.py 的 _load_agent_modules() 按文件名顺序加载进 main 命名空间。
点开人像圆确认标题归属 5 类后，从点击前的干净地图帧裁 56x56 灰度头像样本，
存 agent/learned_map_events/（每类最多 5，ZNCC>=0.80 免点开识别身份）。
只认身份、不固化分数；命中后按该类实时 node_* 权重参与「特殊地点池」比分，
符合「所有自动选择统一走评分系统」口径。战斗节点由双剑角标（战斗.png）分离。
"""

def _learned_norm_frame(img):
    """把任意分辨率截图按比例归一到基准 1280×720（坐标系恒为 1280×720 逻辑坐标）；标准尺寸零开销直接返回。"""
    if img is None:
        return None
    h, w = img.shape[:2]
    if abs(w - 1280) <= 4 and abs(h - 720) <= 4:
        return img
    interp = cv2.INTER_AREA if w > 1280 or h > 720 else cv2.INTER_LINEAR
    return cv2.resize(img, (1280, 720), interpolation=interp)


# ---------------------------------------------------------------- 地图人像事件自学习
# 2026-12-28 复盘：左慈/诸葛亮既是事件层人像（无双剑角标），也是战斗层敌将（圆下方带
# 白色交叉双剑，即 战斗.png）。实机量化：战斗层 3/3 圆角标匹配 0.955~0.977，事件层人像
# 0 命中（最高 0.454），所以「双剑角标」能在点开前把战斗节点与事件节点干净分开。
# 只从「无双剑」的圆学 5 类事件头像；命中直接用该类实时 node_* 权重，未命中退回旧的
# 最高权重试错路径。权重永远实时读 _load_weights()，自学习只认身份、不固化分数。
MAP_EVENT_LEARNED_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                      "agent", "learned_map_events")
MAP_EVENT_SAMPLE_SIZE = 56
MAP_EVENT_LEARN_MAX = 5
MAP_EVENT_LEARN_DEDUP = 0.96
MAP_EVENT_LEARN_MIN_SIM = 0.35
MAP_EVENT_LEARN_CROSS_MAX = 0.90   # 与别的类别撞图则拒收，防同一头像被学成两类
MAP_EVENT_RECOGNIZE_THRESHOLD = 0.80
_MAP_EVENT_LEARNED_LIB = {"loaded": False, "samples": [], "version": 0}
_map_event_click_ctx = {"img": None, "cx": 0, "cy": 0, "r": 0, "ts": 0.0}


def _map_event_learned_load(force=False):
    if _MAP_EVENT_LEARNED_LIB["loaded"] and not force:
        return _MAP_EVENT_LEARNED_LIB
    _MAP_EVENT_LEARNED_LIB["loaded"] = True
    _MAP_EVENT_LEARNED_LIB["samples"] = []
    try:
        with open(os.path.join(MAP_EVENT_LEARNED_DIR, "manifest.json"), "r", encoding="utf-8") as f:
            data = json.load(f) or {}
    except Exception:  # noqa: BLE001
        data = {}
    samples = []
    for it in (data.get("samples") or []):
        try:
            key, fname = it.get("key", ""), it.get("file", "")
            if not key or not fname or os.path.basename(fname) != fname:
                continue
            g = cv2.imdecode(np.fromfile(os.path.join(MAP_EVENT_LEARNED_DIR, fname), dtype=np.uint8),
                             cv2.IMREAD_GRAYSCALE)
            if g is None:
                continue
            g = np.ascontiguousarray(cv2.resize(g, (MAP_EVENT_SAMPLE_SIZE, MAP_EVENT_SAMPLE_SIZE),
                                                interpolation=cv2.INTER_AREA), dtype=np.uint8)
            samples.append({"key": key, "file": fname, "gray": g, "hits": int(it.get("hits", 0) or 0)})
        except Exception:  # noqa: BLE001
            continue
    _MAP_EVENT_LEARNED_LIB["samples"] = samples
    _MAP_EVENT_LEARNED_LIB["version"] += 1
    return _MAP_EVENT_LEARNED_LIB


def _map_event_learned_save():
    st = _map_event_learned_load()
    os.makedirs(MAP_EVENT_LEARNED_DIR, exist_ok=True)
    rows = [{"key": s["key"], "file": s["file"], "hits": int(s.get("hits", 0))}
            for s in st["samples"]]
    mpath = os.path.join(MAP_EVENT_LEARNED_DIR, "manifest.json")
    tmp = mpath + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "samples": rows}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, mpath)


def _map_event_zncc(a, b):
    """去均值归一化互相关，容许 ±2px 抖动；用于人像圆裁片比对。"""
    a = np.asarray(a, dtype=np.float32)
    b = np.asarray(b, dtype=np.float32)
    if a.shape != b.shape:
        return 0.0
    best = 0.0
    for dy in range(-2, 3):
        ya0, ya1 = max(0, dy), min(a.shape[0], a.shape[0] + dy)
        yb0, yb1 = max(0, -dy), min(b.shape[0], b.shape[0] - dy)
        for dx in range(-2, 3):
            xa0, xa1 = max(0, dx), min(a.shape[1], a.shape[1] + dx)
            xb0, xb1 = max(0, -dx), min(b.shape[1], b.shape[1] - dx)
            x, y = a[ya0:ya1, xa0:xa1], b[yb0:yb1, xb0:xb1]
            if x.size < 64:
                continue
            x = x - x.mean()
            y = y - y.mean()
            den = float(np.linalg.norm(x) * np.linalg.norm(y))
            if den <= 1e-6:
                continue
            v = float((x * y).sum() / den)
            if v > best:
                best = v
                if best >= 0.995:
                    return best
    return best


def _is_battle_circle(img, cx, cy, r):
    """圆正下方是否有白色交叉双剑角标（战斗.png）；有则是战斗敌将节点而非事件节点。"""
    if img is None:
        return False
    tpl = _tpl("战斗.png")
    if tpl is None:
        return False
    th, tw = tpl.shape[:2]
    y0 = max(0, int(cy + r - 16))
    x0 = max(0, int(cx - tw))
    roi = img[y0:y0 + 36, x0:x0 + 2 * tw]
    if roi.shape[0] < th or roi.shape[1] < tw:
        return False
    res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
    _, mx, _, _ = cv2.minMaxLoc(res)
    return float(mx) >= 0.80


def _event_circle_candidates(img):
    """地图人像圆中剔除战斗节点（带双剑角标）；只留事件/武将/伙伴类圆。"""
    return [c for c in (_map_event_circles(img) or [])
            if not _is_battle_circle(img, c[0], c[1], c[2])]


def _has_battle_circle(img):
    return any(_is_battle_circle(img, c[0], c[1], c[2]) for c in (_map_event_circles(img) or []))


def _map_event_crop(img, cx, cy, r):
    """按圆半径归一化裁 56×56 灰度头像（只取头像本体，避开外圈金框和底部角标）。"""
    if img is None:
        return None
    img = _learned_norm_frame(img)
    half = max(14, int(round(r * 0.85)))
    xi, yi = int(round(cx)), int(round(cy))
    h, w = img.shape[:2]
    if xi - half < 0 or yi - half < 0 or xi + half > w or yi + half > h:
        return None
    crop = img[yi - half:yi + half, xi - half:xi + half]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    return np.ascontiguousarray(cv2.resize(gray, (MAP_EVENT_SAMPLE_SIZE, MAP_EVENT_SAMPLE_SIZE),
                                           interpolation=cv2.INTER_AREA), dtype=np.uint8)


def _map_event_learn_avatar(img, cx, cy, r, cat_key):
    """点开确认标题归属 5 类后，从点击前的干净地图帧自学习该类事件头像。"""
    if not cat_key or _is_battle_circle(img, cx, cy, r):
        return False
    gray = _map_event_crop(img, cx, cy, r)
    if gray is None:
        return False
    if float(gray[6:-6, 6:-6].std()) < 9.0 or float(gray.std()) < 10.0:
        return False   # 黑帧、纯色过渡帧不学
    st = _map_event_learned_load()
    same = [s for s in st["samples"] if s["key"] == cat_key]
    others = [s for s in st["samples"] if s["key"] != cat_key]
    for s in same:
        if _map_event_zncc(gray, s["gray"]) >= MAP_EVENT_LEARN_DEDUP:
            s["hits"] = int(s.get("hits", 0)) + 1
            return False
    # 撞图保护：与别的事件类高度相似说明身份有歧义，宁可不学
    if others and max(_map_event_zncc(gray, s["gray"]) for s in others) >= MAP_EVENT_LEARN_CROSS_MAX:
        print(f"[MapEventLearn] 「{cat_key}」新裁头像与其他事件类撞图，拒收", flush=True)
        return False
    refs = [s["gray"] for s in same]
    best_sim = max((_map_event_zncc(gray, x) for x in refs), default=0.0)
    if refs and best_sim < MAP_EVENT_LEARN_MIN_SIM:
        print(f"[MapEventLearn] 「{cat_key}」与已有样本差异过大（{best_sim:.2f}），疑似过渡帧，跳过", flush=True)
        return False
    os.makedirs(MAP_EVENT_LEARNED_DIR, exist_ok=True)
    prefix = hashlib.md5(cat_key.encode("utf-8")).hexdigest()[:10]
    fname = f"{prefix}_{len(same)}_{int(time.time() * 1000)}.png"
    ok, buf = cv2.imencode(".png", gray)
    if not ok:
        return False
    with open(os.path.join(MAP_EVENT_LEARNED_DIR, fname), "wb") as fp:
        fp.write(buf.tobytes())
    st["samples"].append({"key": cat_key, "file": fname, "gray": gray, "hits": 1})
    while len([s for s in st["samples"] if s["key"] == cat_key]) > MAP_EVENT_LEARN_MAX:
        cur = [s for s in st["samples"] if s["key"] == cat_key]
        victim = min(cur, key=lambda s: int(s.get("hits", 0)))
        try:
            os.remove(os.path.join(MAP_EVENT_LEARNED_DIR, victim["file"]))
        except Exception:  # noqa: BLE001
            pass
        st["samples"].remove(victim)
    st["version"] += 1
    _map_event_learned_save()
    print(f"[MapEventLearn] 已学习「{cat_key}」事件头像（{fname}）", flush=True)
    return True


def _map_event_learn_from_click(cat_key):
    """从最近一次「点开人像圆」留存的干净帧学习；超过 30s 或没有留存则不学。"""
    ctx = _map_event_click_ctx
    # 注意 img 是 numpy 数组，不能用 `not ctx.get("img")` 判空（会抛真值歧义异常导致每次都学不到）
    if ctx.get("img") is None or time.time() - float(ctx.get("ts") or 0.0) > 30:
        return False
    return _map_event_learn_avatar(ctx["img"], ctx["cx"], ctx["cy"], ctx["r"], cat_key)


def _map_event_recognize_circle(img, cx, cy, r):
    """用自学习头像认事件圆身份，返回 (cat_key, score)；未达阈值返回 (None, score)。"""
    gray = _map_event_crop(img, cx, cy, r)
    if gray is None:
        return None, 0.0
    st = _map_event_learned_load()
    best_key, best = None, 0.0
    for s in st["samples"]:
        v = _map_event_zncc(gray, s["gray"])
        if v > best:
            best, best_key = v, s["key"]
    if best >= MAP_EVENT_RECOGNIZE_THRESHOLD:
        return best_key, round(best, 3)
    return None, round(best, 3)


def _map_event_weight(cat_key, w=None):
    """事件权重统一读实时评分表/权重（_load_weights 已由 15_score_bridge 接入评分表引擎）。"""
    try:
        return int((w if w is not None else _load_weights()).get(cat_key, 0))
    except Exception:  # noqa: BLE001
        return 0


def _map_event_max_weight(w=None):
    return max((_map_event_weight(k, w) for k, _l, _a in NODE_EVENT_CATS), default=0)
