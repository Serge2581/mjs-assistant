# 参与贡献（CONTRIBUTING）

感谢愿意一起维护「名将杀助手」！不管是提 Bug、写流程节点还是改文档，都欢迎。下面是几种参与方式。

> 说明：本项目的代码、流程配置和文档**全部由 AI 生成**（WorkBuddy）。你完全可以同样借助 AI 工具来读代码、改流程、写补丁——仓库里不少修复就是这么来的；提 PR 时说明实机验证过哪几步即可。

## 1. 报 Bug / 提需求（不需要会写代码）

到 [Issues](../../issues) 新建一条，尽量包含：

- 助手版本号（`interface.json` 里的 `version`，或控制台左下角）
- 当时在做什么任务：日常 / 千里单骑 / 周轮换活动 / 其它
- 卡在哪：界面截图（能看出停在哪个画面）+ 日志片段（`studio/logs/run-YYYYMMDD.log` 里报错或 `focus` 附近的行）
- 复现步骤：点了几次「开始」、之前有没有中断过

> 注意打码：截图和日志里可能带有游戏账号、好友昵称、设备名，发之前遮一下。

## 2. 改流程配置（门槛最低）

卡点多半能在 `resource/pipeline/*.json` 里补节点解决：

- 一个节点由 `recognition`（OCR 区域 / 点击目标）+ `action` + `next` 组成；
- 坐标是**设备坐标**，等于画布坐标 × 1.5（模拟器窗口按 100% 缩放截图更准）；
- 改完运行一遍对应任务，确认卡点消失，再把改动的 JSON 提上来；
- 新增的兜底节点尽量排在 `next` 列表前面，并注意不要造成死循环。

## 3. 改代码 / 提 Pull Request

1. Fork 本仓库，切一个分支，例如 `fix/qianli-stall`；
2. 小步提交，提交说明写清楚「修了什么问题、怎么验证的」；
3. 提 PR 时附上运行日志或截图；
4. 维护者有空会看并合并。

### 开发环境

仓库只含源码与配置，运行时依赖（`python/`、`tools/pylibs/`、模型、图片）不进仓库：

1. 从 Releases 下载完整 zip 解压作为运行目录；
2. 把本仓库 `git clone` 到别处，改完把 `agent/`、`studio/`、`resource/`、`interface.json` 等覆盖进运行目录调试；
3. **不要提交** `studio/profile.json`、`studio/logs/`、`tools/tmp/`、`*.bak*`、打包产物；
4. **抓图 / 收集的资料不要进仓库**：跑数据时自动存的截图、统计表会越攒越大，仓库会被撑到几百 MB。`.gitignore` 已屏蔽常见图片与压缩包，需要跟踪的图片用 `git add -f` 单独处理；资料建议放仓库外的本地目录，或另开分支/仓库。

改动 Python 后先做语法检查：

```bash
python -m py_compile agent/main.py studio/main.py studio/server.py studio/core/*.py tools/*.py
```

## 4. 想长期一起维护（协作者）

把你的 GitHub 用户名发给我（GitHub Issue、B站私信都可以），我确认后把你加进仓库 Collaborators，你就能直接建分支推代码、参与审核与发版。第一次进来建议先挑一个小的 Issue 练手。

## 5. 发版流程（协作者）

1. 发版前先 `git pull` 拉最新 `main`，避免版本号和更新日志冲突；
2. 改四处：`interface.json` 的 `version` / `title`、`更新日志.md` 顶部新增条目、`使用说明.md` 标题版本号；
3. 在完整运行目录里执行 `python tools/make_release.py` 出包；
4. 提交改动并推送 `main`（或走 PR）；
5. 在 GitHub 建同名 tag 与 Release，上传 zip 附件，正文贴本次更新日志。

> GitHub 会自动去掉 Release 附件名里的中文字符，所以上传后附件名可能是 `mingjiangsha-helper-vX.Y.Z.zip`，属正常现象。

## 6. 需要遵守的底线

- 本项目**免费、仅供学习交流**，不接商业代练、不倒卖、不搞收费版；
- 不加入破解、改内存、改客户端之类的功能；
- 提交内容不要包含他人的账号信息、好友昵称或私人配置。
