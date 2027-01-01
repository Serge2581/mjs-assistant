# 名将杀助手

《名将杀》日常与「无尽千里单骑」自动化助手，基于图像识别（MaaFramework + RapidOCR / ONNX Runtime）与 ADB 控制 MuMu 模拟器。

> 当前源码版本：**v3.4.8**（与 `interface.json` 一致）

## 关于本项目：全 AI 生成

**本项目的代码、流程配置、文档和发布脚本全部由 AI 生成**（WorkBuddy，基于大模型的编程助手），作者负责提需求、实机试用、反馈和发布。

- `agent/`、`studio/`、`resource/pipeline/*.json`、`tools/` 以及所有文档，都是 AI 根据真实运行日志、界面截图和 OCR 结果逐步编写、调试、迭代出来的；
- 每个版本的修复（看日志找卡点 → 改流程 / 改代码 → 实机验证 → 打包）同样由 AI 完成，并非人工手写；
- 也正因如此，代码风格可能不够统一、部分位置留有历史补丁痕迹，欢迎一起整理改进。

> 能力边界就是「作者自己够用」。维护者平时上班工作忙，没有精力持续跟进游戏更新；新版本能不能适配，看缘分，也欢迎社区接手。

## 免责声明

- 本项目仅供**学习交流**使用，**免费**提供，禁止任何形式的商业用途、倒卖或收费代练。
- 本项目与《名将杀》官方及模拟器官方无任何关联，未提供任何破解、修改客户端或内存修改功能。
- 使用自动化工具可能违反游戏用户协议并带来账号风险，请自行评估并承担后果；作者不承担任何责任。
- 请遵守当地法律法规及游戏平台规则。

## 下载与安装

1. 前往本仓库的 **[Releases](../../releases)** 页面，下载最新版本附件（形如 `mingjiangsha-helper-vX.Y.Z.zip`；GitHub 附件名不含中文，内容就是 `名将杀助手-vX.Y.Z.zip`）。
2. 解压到任意固定目录（路径不要含特殊符号），首次使用前请阅读 [`使用说明.md`](使用说明.md)。
3. 需要安装并登录 MuMu 模拟器，且已进入游戏。

## 更新方法

1. 下载新版本的完整 zip。
2. 解压后覆盖旧目录中的文件；**务必保留你自己的 `studio/profile.json`**（个人开关、设备与送花好友等配置），不要用新包里的默认配置覆盖它。
3. 重新启动助手即可。

## 仓库内容

本仓库只包含**源码、流程配置和文档**，不包含体积较大的运行环境（Python 运行时、OCR 模型、第三方依赖库），完整可用版本请从 Releases 下载。

```
agent/          自动化主逻辑（main.py 调度 + modules/ 功能模块：日常、千里单骑、战斗、活动等）
resource/       流程 JSON、图片模板、题库与数据表（不含 OCR 模型，模型在发布包里）
studio/         本地控制台（Web 界面 + 任务调度）
interface.json  任务与选项配置
tools/          启动/看门狗/打包脚本
使用说明.md     用户手册
更新日志.md     版本更新记录
CONTRIBUTING.md 参与贡献指南
```

## 反馈与共创

- **遇到卡点 / 有想法**：直接到 [Issues](../../issues) 提，带上版本号、日志片段（`studio/logs/`）和界面截图，注意给账号、好友昵称打码。
- **改了代码想合并**：Fork 本仓库，改完提 Pull Request；或者把你的 GitHub 用户名发给我，我拉你进 Collaborators，直接就能推分支。
- 详细约定见 [`CONTRIBUTING.md`](CONTRIBUTING.md)。

## 开发与协作

### 获取完整开发环境

仓库不含运行时依赖，推荐做法：

1. 下载 Release 中的完整 zip 并解压作为开发目录；
2. 将本仓库 `git clone` 到临时目录，把修改后的源码文件（`agent/`、`studio/`、`resource/`、`interface.json`、文档等）覆盖到完整目录中运行调试；
3. 不要把你本地的 `studio/profile.json`、日志、临时文件提交进仓库。

也可以自行准备 Python 3.12 环境，参考 `requirements.txt` 安装核心依赖（版本以完整发布包内的 `python/` 与 `tools/pylibs/` 为准）。

### 打包发布

```bash
python tools/make_release.py
```

产物为上级目录 `发布/名将杀助手-v{version}.zip`。发布新版本请同步：

1. `interface.json` 的 `version` / `title`；
2. `更新日志.md` 顶部新增对应版本条目；
3. `使用说明.md` 标题版本号；
4. 打包后在 GitHub 创建同名 tag 和 Release，上传 zip 并在正文贴更新日志。

### 版本号约定

`v主版本.次版本.修订号`。多人协作时，发版前先拉取最新 `main`，避免版本号与更新日志冲突。

## 第三方组件

- [MaaFramework](https://github.com/MaaXYZ/MaaFramework)（LGPL-3.0）
- [RapidOCR](https://github.com/RapidAI/RapidOCR) / ONNX Runtime
- OpenCV、NumPy、Pillow 等，均遵循各自开源许可证

## 版权

本项目仅供学习交流；未经作者许可，不得用于商业用途或收费分发。第三方组件的版权归各自作者所有。
