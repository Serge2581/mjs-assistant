# 名将杀助手

自建的本地客户端，直接驱动 MaaFramework，取代 MFAAvalonia 的界面层。
自动化逻辑（pipeline + agent 自定义动作）沿用原本的 `resource/` 与 `agent/`，功能一个不少。

**这个目录是完整独立的**：自带 Python 运行时、MaaFramework、资源包和自定义动作，
不需要 `Maa_mjs_ace-win-x86_64-v1.0.6` 里的任何文件（那个目录可以整个删掉）。

## 启动

双击本目录的 **`启动名将杀助手.bat`**。

- 不会弹控制台；起不来时会弹窗提示，并把堆栈写进 `studio/logs/error.log`。
- 窗口用 Edge 的应用模式渲染（无地址栏、无标签页）。
- 关窗口或点右上角 ✕ 会连带结束后台进程，不留残余。
- 设备配置记在 `studio/profile.json`（adb 路径、`127.0.0.1:16384`、MuMu extras），换机器或换模拟器端口才需要改。

## 界面

| 区域 | 作用 |
| --- | --- |
| 左栏 · 任务 | 三个任务：千里单骑无尽 / 巅峰赛自动投降 / 龚行天罚。点一下切换 |
| 左栏 · 设备 | 模拟器名、连接地址、分辨率、adb 路径，底部「重新连接」 |
| 中间 · 任务设置 | 按 interface.json 自动生成的表单，输入框占满整行；点「千里选点偏好」打开评分表联动页 |
| 中间 · 运行日志 | agent 输出 + pipeline 的 focus 关键步骤（金色）。可「只看关键步骤」 |
| 右栏 · 实时画面 | 约 2.5 帧/秒的设备截图 |
| 右栏 · 当前步骤 | 正在执行的节点文案，来自 pipeline 的 `focus` 字段 |
| 右栏 · 引擎信息 | MaaFramework 版本、界面版本、快捷键 |

快捷键：`Ctrl+Enter` 开始，`Esc` 停止。

## 目录

```
名将杀助手/
  python/            Python 运行时（含 maa 绑定与 MaaFramework 原生库，不用另装）
  resource/          pipeline、图像模板、公告
  agent/             自定义动作：选将 OCR、赠礼、商店门限、战斗内做日常
  interface.json     任务与选项定义（版本号在 version / title 两处）
  studio/            本界面
    main.py          启动器（起服务 + 开窗口 + 修正窗口尺寸）
    server.py        本地 HTTP 服务：静态页 + SSE 日志 + /api/frame 画面
    scoreboard.py    千里选点偏好：读写《赠礼节点选择评分表.xlsx》、同步黑名单 -100、朏朏拿取序列
    core/backend.py  MaaFramework 驱动：AdbController / Resource / Tasker / AgentClient
    core/options.py  解析 interface.json，生成 pipeline_override（含 {占位符} 替换）
    web/             index.html + app.css + app.js
    profile.json     记住上次填的武将列表与设备信息
    score_table_state.json   黑名单写入前的原分/原备注（移出黑名单时恢复用）
    score_presets.json       千里选点偏好的 3 套预设（新 ±100 标尺；旧的 weights_presets.json 已停用）
    logs/            启动失败日志（正常不会有）
```

Edge 窗口的配置目录放在 `%LOCALAPPDATA%\MingJiangShaHelper\window`，不占程序目录。

## 结尾日志怎么看

| 日志 | 含义 |
| --- | --- |
| `任务结束：全部流程走完` | 正常跑完整条流程 |
| `任务已停止（手动）` | 你点了停止 |
| `任务中止：流程未走通` + `最后卡在：xxx` | 流程自己断了，看卡住的那一步 |
| `任务异常：xxx` | 驱动层抛错 |

## 常见问题

**点开始提示设备未连接**：先点「连接设备」；确认 MuMu 已启动，`adb devices` 里能看到 `127.0.0.1:16384`。

**端口被占**：服务会从 8765 往后找可用端口，正常不需要管。

**日志没有金色关键步骤**：说明 pipeline 里对应节点还没配 `focus` 字段。

**想改窗口大小**：拖边框即可，页面是自适应的；下次启动会按屏幕重新居中。

**改了界面不生效**：`studio/web/` 是静态文件，刷新窗口即可；改 `main.py` / `server.py` / `core/` 需要重启程序。

## 回退

`Maa_mjs_ace-win-x86_64-v1.0.6\MFAAvalonia.exe` 仍然可用，它是独立的一份。
注意两套共用的是各自目录里的 `resource/`，改 pipeline 时两边要分别改。

## v3.4.2 补充 1（2026-12-27）

- **去重**：`interface.json` 的「赠礼黑名单 / 墨家制造黑名单 / 朏朏拿取设置」标 `hidden: true`，首页任务卡不再显示（仍参与默认值与 pipeline 注入）；黑名单与朏朏统一只在「千里选点偏好」页维护。
- **朏朏优先级统一 10**：`事件节点` 表只保留一行「朏朏（node_feifei）」10 分；原「初次 100 / 再次 10」两行已合并。
- **朏朏选取设置**：评分页新增「先拿几次」`node_feifei_boost`（0=不改优先级；N=本局已拿朏朏次数 < N 时权重临时提到 100，拿满 N 次后恢复 10）；`/api/score/feifei` GET/POST 同时读写 `seq` 与 `boost`，并写进规则表第 11 节。
- **拿取记录**：agent 的 `16_pick_log.py` 每局把赠礼/信物/驰援/朏朏写进 `studio/logs/拿取记录.jsonl`；`/api/score` 返回 `records`（最后一局），评分页新增「最近一局拿取记录」只读列表（刷新按钮重新读取）。

## v3.4.2 补充 2（2026-12-27）

- **朏朏设置只剩「先拿几次」**：评分页 `#feifeiBlock` 只有 `#feifeiBoost` 数字框 + 保存；`/api/score/feifei` 只收发 `boost`，`score_payload().feifei` 为 `{boost, seq}`（seq 固定 `战,商`，不再暴露预设/序列）。
- **拿取顺序固定**：agent 端面板按 **先战斗后商店** 拿（战/商拿过自动跳过）；保存设置时 profile `node_feifei_seq` 会写回 `战,商`，旧的「拿取方案 / 序列」设置作废。
- **规则表**：第 11 节「面板拿取顺序」行改为固定说明，不再带当前序列注记。

## v3.4.2 补充 3（2026-12-27）

- **朏朏全拿完 → 权重 0**：伙伴 3 次 + 战斗降低 1 次 + 商店 9 折 1 次全部拿完后，`_feifei_current_weight()` 返回 `(False, 0)`，`06` 不再把朏朏放进特殊地点候选池（避免 0 分落进正分池被选中）。
- **说明同步**：规则表第 11 节、第 9 节权重说明、页面提示均写明「三项全拿完后权重降为 0，不再主动去也不提权」。

## v3.4.2 补充 4（2026-12-27）

- **「先拿几次」= 先拿几次伙伴概率**：`node_feifei_boost` 取值 0~3（`FEIFEI_BOOST_MAX=3`）。本局伙伴概率已拿次数 < N 时朏朏权重 `max(基础,100)`，拿满 N 次恢复 10；三项全拿完仍是 0。
- **面板顺序随 N**：`_br_feifei_seq()` = `伙伴×N → 战斗 → 商店`，N=0 为 `战斗 → 商店`（先战斗后商店）；`score_payload().feifei` 带 `max: 3`。
- 前端标题/标签改为「先拿几次伙伴概率」，数字框上限 3。

## v3.4.2 补充 5（2026-12-27）

- **先战斗后商店**：朏朏面板拿取顺序改为 `战斗 → 商店`（原 `商店 → 战斗`）；`node_feifei_boost` N=0 时直接 `战斗 → 商店`（不先拿伙伴、不提权），N≥1 为 `伙伴×N → 战斗 → 商店`，之后补满剩余伙伴。
- **同步**：`14_score_table._ST_FEIFEI_DEFAULT_SEQ`、`15_score_bridge._br_feifei_seq()`、`scoreboard._FEIFEI_SEQ_FIXED="战,商"` 与规则表第 11 节说明、前端提示、`interface.json` 一致。
