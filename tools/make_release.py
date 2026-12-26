# -*- coding: utf-8 -*-
"""把名将杀助手打成一个可解压即用的 zip（排除调试/日志/备份/临时文件）。

用法：
    ./python/python.exe tools/make_release.py
产物：
    E:/Desktop/名将杀/发布/名将杀助手-v{version}.zip
"""
import fnmatch
import io
import json
import os
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.normpath(os.path.join(ROOT, "..", "发布"))
TOP = "名将杀助手"          # 压缩包内的根目录名，解压后就是一个干净文件夹

# 整个目录直接排除（相对 ROOT 的前缀）
SKIP_DIRS = [
    ("agent", "debug"),
    ("agent", "logs"),
    ("studio", "logs"),
    ("tools", "tmp"),
    ("resource", "pipeline_bak_v2767"),
]
SKIP_NAMES = {"__pycache__", ".git", ".idea", ".vscode", "overlay_pos.json", "night_run.py", "夜间自动.bat", "weights_presets.json"}
# overlay_pos.json 是「浮层上一次被拖到哪」的本机状态：打进包会让新用户一装好，
# 浮层就出现在打包机那台显示器的坐标上（还会被当成"用户自己定的位"锁住不再自动摆位）。
SKIP_GLOBS = ["*.bak", "*.bak*", "*.pyc", "*.pyo", "*.log", "*.tmp", "Thumbs.db", ".DS_Store",
              "*.stop", "only_step.txt", "*.bak[0-9]*"]

# 只带这些顶层文件
TOP_FILES = ["interface.json", "启动名将杀助手.bat", "使用说明.md", "更新日志.md", "README.md", "信物对照表_补充模板.csv"]


def ver():
    with io.open(os.path.join(ROOT, "interface.json"), encoding="utf-8") as fp:
        return json.load(fp).get("version", "v0")


def skip(rel):
    parts = rel.split(os.sep)
    if any(p in SKIP_NAMES for p in parts):
        return True
    for a, b in SKIP_DIRS:
        if len(parts) >= 2 and parts[0] == a and parts[1] == b:
            return True
    name = parts[-1]
    for g in SKIP_GLOBS:
        if fnmatch.fnmatch(name, g):
            return True
    return False


def walk():
    files = []
    for top in ("python", "resource", "agent", "studio", "tools"):
        base = os.path.join(ROOT, top)
        if not os.path.isdir(base):
            continue
        for dp, dns, fns in os.walk(base):
            dns[:] = [d for d in dns if d not in SKIP_NAMES]
            for fn in fns:
                full = os.path.join(dp, fn)
                rel = os.path.relpath(full, ROOT)
                if skip(rel):
                    continue
                files.append(rel)
    for fn in TOP_FILES:
        full = os.path.join(ROOT, fn)
        if os.path.isfile(full):
            files.append(fn)
    return files


def release_profile_bytes():
    """发布版 profile.json：把「设备」清空成自动检测，任务开关原样保留。

    以前直接把本机的 profile.json 打进包，里面写死了打包机的 adb/MuMu 路径
    （D 盘），别人把 MuMu 装在 C 盘就会「命令行 adb 正常、助手连不上」。
    现在出厂即空：第一次连接自动找 adb 和 MuMu 目录，也可以在界面「设备设置」里改。
    """
    path = os.path.join(ROOT, "studio", "profile.json")
    with io.open(path, encoding="utf-8") as fp:
        data = json.load(fp)
    dev = data.get("device") or {}
    dev["name"] = "MuMu模拟器"
    dev["adb_path"] = ""
    dev["serial"] = "127.0.0.1:16384"
    cfg = dev.get("config")
    if isinstance(cfg, dict):
        mumu = ((cfg.get("extras") or {}).get("mumu") or {})
        if isinstance(mumu, dict):
            mumu["path"] = ""
    data["device"] = dev
    # 送花好友名是打包者的私人好友昵称，不带进发布包（新用户自己在界面里填）
    daily = (data.get("values") or {}).get("每日日常（建议 WorkBuddy 托管）")
    if isinstance(daily, dict) and "送花好友" in daily:
        daily.pop("送花好友", None)
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


def release_interface_bytes():
    """发布版 interface.json：把「送花好友」的默认值清空。

    源码里默认值本来就是空的；这里再兜一次底，防止以后有人在本机界面里
    填了自己的好友名、保存回 interface.json 后被打进发布包。
    """
    path = os.path.join(ROOT, "interface.json")
    with io.open(path, "r", encoding="utf-8") as fp:
        data = json.load(fp)
    opt = (data.get("option") or {}).get("送花好友")
    if isinstance(opt, dict):
        for f in (opt.get("inputs") or []):
            if isinstance(f, dict) and "好友名" in str(f.get("label", "")):
                f["default"] = ""
            if isinstance(f, dict) and f.get("name") == "送花好友":
                f["default"] = ""
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


def release_hero_attr_bytes():
    """发布版 hero_attr_record.json：清空成空对象。

    这是打包者自己账号里「武将信息」面板读到的属性/速度历史记录（含层数、时间），
    属于本机运行数据，不带给新用户；清空后首次读取得到 None，跑起来会重新记录。
    """
    return b"{}\n"


def main():
    v = ver()
    os.makedirs(OUT_DIR, exist_ok=True)
    out = os.path.join(OUT_DIR, "名将杀助手-%s.zip" % v)
    files = walk()
    total = sum(os.path.getsize(os.path.join(ROOT, f)) for f in files)
    print("版本 %s，文件 %d 个，原始 %.1f MB" % (v, len(files), total / 1048576.0))
    t0 = time.time()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for i, rel in enumerate(files, 1):
            if rel.replace("/", os.sep) == os.path.join("studio", "profile.json"):
                zf.writestr(os.path.join(TOP, rel), release_profile_bytes())
            elif rel.replace("/", os.sep) == os.path.join("interface.json"):
                zf.writestr(os.path.join(TOP, rel), release_interface_bytes())
            elif rel.replace("/", os.sep) == os.path.join("resource", "hero_attr_record.json"):
                zf.writestr(os.path.join(TOP, rel), release_hero_attr_bytes())
            else:
                zf.write(os.path.join(ROOT, rel), os.path.join(TOP, rel))
            if i % 2000 == 0:
                print("  ... %d/%d  %.1fs" % (i, len(files), time.time() - t0), flush=True)
    size = os.path.getsize(out)
    print("完成：%s" % out)
    print("压缩后 %.1f MB（%.0fs，压缩率 %.0f%%）" % (
        size / 1048576.0, time.time() - t0, 100.0 * size / max(total, 1)))


if __name__ == "__main__":
    sys.exit(main())
