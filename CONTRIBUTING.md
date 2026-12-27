# Contributing to AI Harness Mesh

使用临时项目和隔离的客户端配置。请在提案或 PR 中说明改动针对哪个客户端、版本、入口和配置档。欢迎提交成功与失败的实测记录，格式见[公测清单](TESTING.md)。

## 本地回归

仓库的离线检查矩阵覆盖 Windows、Ubuntu、macOS 和 Python 3.10 至 3.13（含 Node.js DSH 插件行为测试）。云端执行记录与本地复测分开记录。Windows 安装包、浏览器及原生客户端检查另行运行。

新增控制台文案时，在 `mesh_i18n.py` 中为固定界面文字登记英文译文，渲染时使用 `uiLabel`。任务内容、附件名、客户端路径、模型 ID 和回复应原样显示。运行 `tests/test_i18n.py` 对应的单元测试，并用两种语言复核改动过的页面。

源码使用 Python 3.10+。插件语法测试使用 Node.js 22。下面的命令在项目根目录执行。请在独立 PowerShell 窗口运行，保留临时目录用于检查结果。环境变量只对当前窗口及子进程生效。

完整复测建议在隔离虚拟环境安装 `python -m pip install pytest==9.2.0 pypdf==7.4.2 cryptography==51.0.1 websocket-client==1.8.0`。PDF 子进程以隔离模式运行，请把依赖装进同一个解释器。缺少可选依赖时部分集成项会标为跳过，报告中须注明。

```powershell
$testHome = Join-Path ([IO.Path]::GetTempPath()) ("mesh-tests-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $testHome | Out-Null
$env:PYTHONUTF8 = "1"
$env:AI_BRIDGE_STATE_DIR = Join-Path $testHome "state"
$env:AI_BRIDGE_WORKSPACE_DIR = Join-Path $testHome "work"
$env:CODEX_HOME = Join-Path $testHome "codex"
$env:DSH_HOME = Join-Path $testHome "dsh"
$env:AGY_CONFIG_DIR = Join-Path $testHome "agy"
node --check dsh-plugin-harness-bridge/lib/index.js
node --test tests/test_dsh_plugin.mjs
python -m unittest discover -s tests -v
python bridge_cli.py adapter-selftest
python tests/verify_bridge.py
python tests/verify_release.py
python tests/benchmark_3modes_stm32.py
python tests/acceptance_stress.py --rounds 20 --concurrency 5
python tests/soak_bus.py --seconds 60 --interval 10 --report build/soak.json
python tests/soak_console.py --seconds 30 --interval 5 --retry-every 2 --report build/console.json
```

以上用例不需要模型额度。持续运行测试使用独立的 SQLite 库和三名模拟接单者。`soak_bus.py` 直接验证消息交付与流式状态。`soak_console.py` 另起回环 HTTP 服务，逐轮创建、互评、签发、结项并在结束时重开数据库核对。`--retry-every 2` 让每两份任务中的一份出现模拟主责失败，验证手动重派和旧回复隔离。需要更长观察时调整时长与间隔。报告中的耗时是单调时钟的实测值。

## 可选宿主验收

另开终端，使用临时项目。以下检查需要相应客户端，运行前阅读测试脚本，避免把自己的工作会话作为测试对象。

- `python tests/check_v2_ui.py`（可加 `--packaged` 直接验证打包版 `AI-Harness-Mesh.exe`）使用真实 Chrome、Node.js 与 Playwright 验证 v2.0.0 新增界面：Protocol v2 能力标签、插件版本漂移横幅、一键 `.zip` 脱敏诊断包下载、自定义流水线阶段编辑器与推进、主从子任务新建/完成/取消以及独立争议仲裁弹窗。
- `python tests/check_worktree_ui.py` 使用真实临时 Git 仓库、浏览器和两名模拟接单者。需要 Git、Chrome、Node.js、Playwright，环境变量 `PW_MODULE` 可指向 Playwright 包。检查服务端暂停、双语派发、测试、采纳与选择性回退。使用 `--packaged` 时，请把同批 Windows 压缩包和 `SHA256SUMS.txt` 放到源码下的 `dist/`。测试会校验压缩包并在临时目录解压、安装和启动其中的程序。
- `python tests/check_codex_worktree.py` 在 Windows 上用全新的临时配置、真实 Codex 和本地模拟模型核对授权。使用 `--windows-profile` 另测非提权的 Windows 工作区模式。退出码 0 表示文件创建、采纳、只读检查及回退均通过。退出码 3 表示宿主未确认写入或工具拒绝访问，写入验收仍未通过。请勿为此扩大常用配置的权限。 可加 `--project-parent` 指向已有临时项目父目录、`--prefer-mxc` 单独测试 MXC 后端，或 `--native-patch` 单独测试原生编辑工具。工具未提供也不能算成功。
- `python tests/check_dsh.py --worktree` 在 DSH Web 里实际调用文件工具。加 `--team` 可让 Codex 作为只读成员共同提案和互评。需要 Git、Node.js、已安装的 DSH Web 及可选的 `codex.exe`。可设置 `QA_DSH_MODULES` 指向 DSH 的 `node_modules`。两个模型接口均由临时回环服务提供。
- `python tests/check_shared_codex.py` 使用 Windows Codex app-server 的两个连接核对同一共享会话。需要 `codex.exe` 和 `websocket-client==1.8.0`。
- `python tests/check_browser.py` 另需 Chrome、Node.js 和 Playwright。将 `PW_MODULE` 指向可供 Node.js 加载的 playwright 包目录。使用临时 Codex 配置和模拟的反重力目录。
- 在 Windows 打包后运行 `python tests/check_desktop.py` 可直接检查解压出来的 EXE。需安装 Chrome、Node.js 和 Playwright，配置方式同上。脚本使用独立用户目录与随机本机端口，检查中英文切换、草稿、附件和语言记忆，模拟英文自动任务、中文手动任务、失败重试和重启，结束时关闭它自己启动的测试程序。
- `python tests/check_dsh.py installed` 使用用户目录中已安装的 DSH Web 启动入口，在临时配置档里连接本地模拟模型。开发版用 `MESH_DSH_DEV_ROOT` 指定已准备好依赖的 DSH 源码目录，再运行 `python tests/check_dsh.py dev`。宿主首次加载可能超过半分钟。
- 真实模型测试可能计费，请按[手动验收步骤](TESTING.md)记录实际结果。区分发现、挂载、接单、原生续聊、会话回读、真实模型输出和文件落盘。
- `python tests/check_real_clients.py --client claude --exe PATH` 指向真实 CLI。也可选 `opencode`、`agy`、`kimi`、`qwen` 和 `gemini`。三种 Node 客户端使用 npm 包 `package.json` 的 `bin` 入口脚本。测试使用独立配置和本地服务。Gemini 和 agy 仅检查服务或目录，返回 3 表示信任或登录条件受限。Claude 另行报告 MCP 结果。
- `python tests/check_upgrade.py OLD_SOURCE_ROOT` 可依次传入多个已核对的旧源码根目录。可加 `--exe dist/AI-Harness-Mesh.exe`。每轮生成模拟任务、消息、会话和附件引用，检查新旧版本分别重开、源文件不变与还原摘要一致。
- `test_catalog_profiles.py` 验证 14 类配置档（含 MiniMax Code 与 Devin）的生成命令、真实 stdio 握手、25 工具列表、重复接入、技能文件保护和卸载。实际客户端测试另见[矩阵](CLIENT-MATRIX.md)。
- `python tests/soak_console.py --seconds 3600 --interval 45 --retry-every 3 --report report.json` 记录源码摘要和运行进度。对冻结源码运行，最后核对 `status`、`reopen_verified` 和心跳间隔。中断应另起一份报告，不能把多段用时相加。

## 构建发布包

在带 Tcl/Tk 与已修复 Expat（建议 Windows x64 Python 3.14.11+ / Expat 2.11.0，或 POSIX Python 3.12.16+ / Expat >= 2.9.0）的全新环境中运行。源码打包可单独执行 `python package_release.py --source-only`。需要两种交付物时请使用以下完整流程。

```powershell
python -m pip install pyinstaller==6.22.3 websocket-client==1.8.0 pypdf==7.4.2 cryptography==51.0.1 pytest==9.2.0
python build_exe.py
python package_release.py
python tests/check_package.py
```

`dist/` 生成源码包、Windows 压缩包和 `SHA256SUMS.txt`。打包脚本只收录清单内的文件，核对版本、文件路径、文档链接和 ZIP 内容。解压检查在临时目录验证 SHA-256、SQLite、双次安装、MCP 初始化与卸载还原。如果能找到 Git，还会验证源码清单和临时索引完全一致。GitHub Actions 的构建工作流只上传测试产物，正式对外发布由维护者决定。

## 首次建立公开仓库

建议从核对过的源码压缩包开始。完整解压后在包含 README 的目录工作，保留 `.github`、`.gitignore` 和 `.gitattributes`。请勿上传整个日常工作目录。Windows 下第一次暂存时，可使用以下命令核对脚本的执行位和将要提交的文件。

```sh
git init -b main
git add --all
git update-index --chmod=+x bridge start-mesh-console.sh
git diff --cached --stat
```

仓库所有者确认变更并上传后，先核对 Actions 中的离线测试结果。发布标签与代码版本须一致，例如 `v2.0.0`。从同一轮构建取出源码包、Windows 包和校验清单，避免混用不同构建的哈希。公测阶段请在发布说明中写清原生验证范围及已知限制。

## 提交检查

- 对新客户端说明宿主接口、同步方向、实际作用范围、失败时提示和卸载方式。新增测试和模块请一并更新打包清单。
- 保留 MIT 许可证，说明第三方代码的出处与条款。提交前移除用户资料、原始日志、二进制文件、配置备份、截图和数据库。
- README 的适配级别只依据可复验记录调整。请列出未测部分和已知问题。隐私相关的反馈遵照[私密报告流程](SECURITY.md)。
