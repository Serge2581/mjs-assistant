"""agent 模块 24_xinwu_pick：战后「挑选信物」面板（2026-12-31 游戏更新后新增）。

实机 12-31 19:44：结算「确定」之后，地图上盖出「挑选信物」面板（3 张信物卡 +
「可挑选信物数量：0/2」+「确定」），右侧同时展开「背包与仓库」。
旧流程不认识它：卡在「结算：本局战绩→点确定」40s 超时 → 智能重启 → 启动识别又把
「背包与仓库」当卡点反复点（日志「抽屉还在」）绕了 2 分钟才被误打误撞点掉。

面板几何（canvas 1280x720，12-31 实机量）：
  三张信物卡中心 (386,268) / (469,268) / (552,268)
  确定按钮中心   (551,502)
处理：点左起两张卡 → 点确定 → 复核「挑选信物」已消失。
"""
# —— 面板坐标（canvas 1280x720）——
XW_PICK_CARDS = [(386, 268), (469, 268), (552, 268)]
XW_PICK_OK = (551, 502)
XW_PICK_MARK = "挑选信物"


def _xw_pick_text(context):
    try:
        items = _all_ocr(context) or []
    except Exception as exc:  # noqa: BLE001
        print(f"[XinwuPick] OCR 失败: {exc}")
        return ""
    return " ".join(t for t, _ in items)


@AgentServer.custom_action("pick_xinwu")
class PickXinwu(CustomAction):
    """挑选信物：选左起两张 → 确定 → 复核面板消失（永远 return True，兜底交给 pipeline）。"""

    def run(self, context, argv):
        try:
            txt = _xw_pick_text(context)
            if XW_PICK_MARK not in txt:
                print("[XinwuPick] 没看到「挑选信物」面板，跳过")
                return True
            print("[XinwuPick] 认到「挑选信物」面板 → 点左起两张卡")
            for pt in XW_PICK_CARDS[:2]:
                context.tasker.controller.post_click(*_jitter_pt(pt)).wait()
                time.sleep(_jitter(0.7))
            time.sleep(0.4)
            context.tasker.controller.post_click(*_jitter_pt(XW_PICK_OK)).wait()
            time.sleep(1.1)
            txt2 = _xw_pick_text(context)
            if XW_PICK_MARK in txt2:
                print("[XinwuPick] 点了确定面板还在 → 再点一次")
                context.tasker.controller.post_click(*_jitter_pt(XW_PICK_OK)).wait()
                time.sleep(1.0)
                txt2 = _xw_pick_text(context)
            if XW_PICK_MARK in txt2:
                print("[XinwuPick] 面板仍未关闭，交给流程兜底")
            else:
                print("[XinwuPick] 挑选信物面板已关闭 ✓")
        except Exception as exc:  # noqa: BLE001
            print(f"[XinwuPick] 异常：{exc}")
        return True
