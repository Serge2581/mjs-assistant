# agent/modules — 功能模块（v3.4.0 起，当前 v3.4.2）

`agent/main.py` 只保留**核心调度**：导入、路径、版本号、`_load_agent_modules()`。
其余代码按功能拆在这里，加载器按文件名顺序把 `NN_xxx.py` 执行进 main 的命名空间
（同一 globals），所以模块之间可直接互相调用、共享全局变量，**不需要 import**。

| 文件 | 内容 |
|---|---|
| 01_core_gift_stash.py | 停止信号、全局状态、驰援档位、通用辅助、赠礼黑名单/优先级、信物背包与仓库 |
| 02_qilin.py | 麒麟扫荡 |
| 03_feifei_ocr_bag.py | 朏朏选项、OCR 结果缓存、战斗内做日常/十常侍/买行囊、层数读取、自动整理背包 |
| 04_shop_close_attr.py | 关店回地图、武将详情面板、武将信息属性记录 |
| 05_ocr_popup_redpacket.py | 放大 OCR、太平百钱门限、选将、弹窗兜底、自动抢红包 |
| 06_pet_mapnode.py | 切换宠物、地图节点防「点了没反应」、地图选点权重 |
| 07_qianqi_watchdog.py | 千骑凌雪、战斗卡死看门狗 |
| 08_node_avoid_heroes.py | 地图人像节点、避曹操/虞姬、按速度筛选、神秘修仙女 |
| 09_event_fire_daily.py | 事件三选一、火堆三选一、开始挑战、千里单骑守护、每日日常、主城红点、登录页弹窗恢复 |
| 10_gongxing_guiyin.py | 龚行天罚、伙伴头像模板、亲率武将、自动归隐 |
| 11_liuhe_legacy.py | 六合品阶、合并保留的旧功能、优先级标准（第二份） |
| 12_watchdog_fire_fubai.py | 层数/弹窗（第二份）、地图页空转看门狗、火堆休息、福袋分支 |
| 13_fubai_cache_ocr.py | 地图主页血量/背包缓存、福袋事件全屏 OCR 采集 |
| 14_score_table.py | 评分表只读引擎（赠礼节点选择评分表.xlsx）：赠礼四类分值/动态与黑名单、事件节点一级/二级、福袋、兜底关键字引擎、朏朏拿取序列。纯标准库，可离线 import 测试；对外 `st_*` 函数 |
| 15_score_bridge.py | 评分表接线层（v3.4.1 / v3.4.2 更新）：把 14 的引擎接到 `_option_score`、赠礼 `_reward_prio`、地图 `_load_weights` 的 node_*、朏朏 `_feifei_pick_choice`、福袋 `FUBAI_EVENTS[*].pick` 五个入口；`MJS_SCORE_ENGINE=legacy` 可一键回退旧逻辑。朏朏节点权重统一 `node_feifei`（10），面板拿取顺序先战斗后商店（N=0 即 战斗→商店；N≥1 伙伴×N→战斗→商店；`MJS_FEIFEI_SEQ` 仅测试用），先拿 N 次提权读 profile `node_feifei_boost`（评分页「朏朏选取设置」可改）；伙伴 3 次 + 战斗降低 1 次 + 商店 9 折 1 次全部拿完后权重降为 0（`_feifei_rewards_done()`） |
| 16_pick_log.py | 每局拿取记录（v3.4.2）：包装 `_reset_gift_state` / `_gift_mark` / `_mark_xinwu_stash` / `_chiyuan_remember` / `FeifeiPick.run`，每局开始生成 run，拿到赠礼奖励 / 信物 / 驰援 / 朏朏都追加到 `studio/logs/拿取记录.jsonl`（一行一条 JSON）；`_pick_log_add("战令", ...)` 可继续接战令/事件；`_pick_log_snapshot()` / `_pick_log_has(kind, item)` 给局内逻辑查询。`MJS_PICK_LOG` 可覆盖落盘路径 |
| 17_selfheal.py | 通用事件面板自愈（内置脱困第二层）：`custom_recognition("selfheal_panel")` + `custom_action("selfheal_handle")`，对应 `临时战斗.json` 的「通用面板自愈」节点；外置规则 `agent/selfheal_rules.json` 按 mtime 热加载 |
| 18_map_event_learn.py | 地图人像事件头像自学习（纯身份识别）：点开确认标题归属后从点击前干净帧裁 56×56 灰度样本存 `agent/learned_map_events/`（每类最多 5，ZNCC ≥ 0.80 免点开识别），分值仍实时读评分表引擎 |
| 19_xinwu_icon_learn.py | 信物图标自学习 + 仓库拖动落位图标复核：56×56 灰度样本 + 多尺度掩角标 ZNCC，长按读名后从干净帧学样本并存 `agent/learned_icons/manifest.json`，之后毫秒级直认替代长按；配套图标级落位复核（目标格图标确认为同一信物才算挪走，含自动补位/弱图标长按详情兜底），覆盖 `_stash_read_name` / `_stash_drag` / `_stash_drag_visible` 做最小接线。只做身份与落位确认，不引入独立优先级/权重表，符合统一评分口径 |
| 20_pet_learn.py | 宠物头像 / 技能自学习：伙伴界面头像实机采样 56×56 灰度样本（`agent/learned_pets`），多尺度掩角标 ZNCC 匹配主图+全部样本取最高分，兼容换皮/出战金框/角标；技能名实机读到的自动回写 `PET_SKILL` 并存 `resource/pet_skill.json`，头像高分定身份→技能名反查规范名。重新注册 `switch_pet` 覆盖 `SwitchPet`（唯一接线），只认身份不涉评分 |
| 21_chiyuan_chain.py | 驰援名单星标与顺序解锁链语法：支持「*马超」（驰援优先于信物）与「范增\|龙且」（顺序解锁链）。按 3.5 映射为评分表标尺内的否决条件与提权（带星驰援→95 分，\| 链未解锁→否决 -100），不新增独立优先级表；仅包装 `_parse_list` / `_get_active_list` / `_allowed_rewards` / `_reward_prio`，名单含 `*` 或 `\|` 才介入，其余透传 |
| 22_event_pref.py | 事件选项偏好（PR9）：包装 13/15 的 `_fubai_options`，对已预设事件把偏好选项置 100 分、其余 0 分（未预设事件不动原分值）；配置由 `studio/event_option_prefs.py` 管理，mtime 热加载，禁选过滤仍在之后兜底 |
| 23_stash_ledger.py | 仓库台账逻辑优化（PR12，从旧版 v3.2.18 移植）：后加载覆盖 01/02 模块的仓库编排函数，引入逻辑槽位台账 `_stash_slot_map`（跨轮记忆货物槽位、免翻页直达、长按图标指纹缓存复用、全程面板不开关、安全通道回顶 `_stash_box_to_top`、小步滑 `_stash_scroll_box(short=)`），缩短仓库整理耗时；刻意保留 02 的新版 `StashXinwu`（吕布保3格/模板补扫/萧何速度重记）与 PR5 图标识别底座 |

## 协作 / 发版约定
- **只提交增量文件**：改哪块就只交哪个 `NN_xxx.py`，不要整包覆盖；新功能加新文件（序号往后排）。
- **不要改已有文件名和序号**（加载顺序 = 文件名排序）。
- 版本号：只改模块/补丁 → 末位 +1（3.4.0 → 3.4.1）；改 `main.py` 核心调度 → 第二位 +1（3.4.x → 3.5.0）。
- **评分表接入开关**：默认 `MJS_SCORE_ENGINE=table`；设 `MJS_SCORE_ENGINE=legacy` 重启即完全退回旧 weights.json / 旧静态分。
- Release 只发补丁包（本次改动的 `agent/modules/xx.py` + 需要的 studio 文件）。
