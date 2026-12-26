"""按「工具界面里用户实际勾选」的开关启动每日日常。

2026-11-29 踩坑：启动时手工传 values 覆盖了用户的勾选（用户勾了黄金转盘，脚本传了 No），
于是黄金转盘当天没做。以后一律用这个脚本：它从 studio/profile.json 读 values 原样发送。

用法（先确认 studio 在跑、设备已 connect）：
    ./python/python.exe tools/start_daily.py
    ./python/python.exe tools/start_daily.py 千里单骑无尽     # 换个任务，同样读 profile
"""
import io
import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API = "http://127.0.0.1:8765/api/start"
# v2.9.71 起任务名带了提示后缀，旧名统一映射过来，脚本不用改
ALIAS = {
    "每日日常": "每日日常（建议 WorkBuddy 托管）",
    "自动归隐": "自动归隐（建议 WorkBuddy 托管）",
    "巅峰挑战": "2V2巅峰自动投降（未实装）",
    "千里单骑": "无尽千里单骑",
    "千里单骑无尽": "无尽千里单骑",
}
_argv = (sys.argv[1] if len(sys.argv) > 1 else "每日日常").strip()
TASK = ALIAS.get(_argv, _argv)


def main():
    prof_path = os.path.join(ROOT, "studio", "profile.json")
    with io.open(prof_path, encoding="utf-8") as fp:
        prof = json.load(fp)
    values = (prof.get("values") or {}).get(TASK) or {}
    body = json.dumps({"task": TASK, "persist": False, "values": values}).encode("utf-8")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 不走系统代理
    req = urllib.request.Request(API, data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    with opener.open(req, timeout=30) as resp:
        print(resp.read().decode("utf-8", "replace"))
    print(f"[start] 任务={TASK}")
    print("[start] 用界面保存的开关：" + json.dumps(values, ensure_ascii=False))


if __name__ == "__main__":
    main()
