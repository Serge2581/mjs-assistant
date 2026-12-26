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
| 中间 · 任务设置 | 按 interface.json 自动生成的表单，输入框占满整行 |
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
    core/backend.py  MaaFramework 驱动：AdbController / Resource / Tasker / AgentClient
    core/options.py  解析 interface.json，生成 pipeline_override（含 {占位符} 替换）
    web/             index.html + app.css + app.js
    profile.json     记住上次填的武将列表与设备信息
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
