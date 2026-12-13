# Contributing to AI Harness Mesh

使用临时项目和隔离的客户端配置。请在提案或 PR 中说明改动针对哪个客户端、版本、入口和配置档。欢迎提交成功与失败的实测记录，格式见[公测清单](TESTING.md)。

## 本地回归

新增控制台文案时，在 `mesh_i18n.py` 中为固定界面文字登记英文译文，渲染时使用 `uiLabel`。任务内容、附件名、客户端路径、模型 ID 和回复应原样显示。运行 `tests/test_i18n.py` 对应的单元测试，并用两种语言复核改动过的页面。

源码使用 Python 3.10+。插件语法测试使用 Node.js 22。下面的命令在项目根目录执行。请在独立 PowerShell 窗口运行，保留临时目录用于检查结果。环境变量只对当前窗口及子进程生效。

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
python -m unittest discover -s tests -v
python tests/verify_bridge.py
python tests/verify_release.py
python tests/acceptance_stress.py --rounds 20 --concurrency 5
python tests/soak_bus.py --seconds 60 --interval 10 --report build/soak.json
python tests/soak_console.py --seconds 30 --interval 5 --retry-every 2 --report build/console.json
```

以上用例不需要模型额度。持续运行测试使用独立的 SQLite 库和三名模拟接单者。`soak_bus.py` 直接验证消息交付与流式状态。`soak_console.py` 另起回环 HTTP 服务，逐轮创建、互评、签发、结项并在结束时重开数据库核对。`--retry-every 2` 让每两份任务中的一份出现模拟主责失败，验证手动重派和旧回复隔离。需要更长观察时调整时长与间隔。报告中的耗时是单调时钟的实测值。

## 可选宿主验收

另开终端，使用临时项目。以下检查需要相应客户端，运行前阅读测试脚本，避免把自己的工作会话作为测试对象。

- `python tests/check_shared_codex.py` 使用 Windows Codex app-server 的两个连接核对同一共享会话。需要 `codex.exe` 和 `websocket-client==1.8.0`。
- `python tests/check_browser.py` 另需 Chrome、Node.js 和 Playwright。将 `PW_MODULE` 指向可供 Node.js 加载的 playwright 包目录。使用临时 Codex 配置和模拟的反重力目录。
- 在 Windows 打包后运行 `python tests/check_desktop.py` 可直接检查解压出来的 EXE。需安装 Chrome、Node.js 和 Playwright，配置方式同上。脚本使用独立用户目录与随机本机端口，检查中英文切换、草稿、附件和语言记忆，模拟英文自动任务、中文手动任务、失败重试和重启，结束时关闭它自己启动的测试程序。
- `python tests/check_dsh.py installed` 使用用户目录中已安装的 DSH Web 启动入口，在临时配置档里连接本地模拟模型。开发版用 `MESH_DSH_DEV_ROOT` 指定已准备好依赖的 DSH 源码目录，再运行 `python tests/check_dsh.py dev`。宿主首次加载可能超过半分钟。
- 真实模型测试可能计费，请按[手动验收步骤](TESTING.md)记录实际结果。区分发现、挂载、接单、原生续聊、会话回读、真实模型输出和文件落盘。

## 构建发布包

在带 Tcl/Tk 的 Windows x64 Python 3.12 全新环境中运行。源码打包可单独执行 `python package_release.py --source-only`。需要两种交付物时请使用以下完整流程。

```powershell
python -m pip install pyinstaller==6.22.3 websocket-client==1.8.0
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

仓库所有者确认变更并上传后，先核对 Actions 中的离线测试结果。发布标签与代码版本须一致，例如 `v1.5.0`。从同一轮构建取出源码包、Windows 包和校验清单，避免混用不同构建的哈希。公测阶段请在发布说明中写清原生验证范围及已知限制。

## 提交检查

- 对新客户端说明宿主接口、同步方向、实际作用范围、失败时提示和卸载方式。新增测试和模块请一并更新打包清单。
- 保留 MIT 许可证，说明第三方代码的出处与条款。提交前移除用户资料、原始日志、二进制文件、配置备份、截图和数据库。
- README 的适配级别只依据可复验记录调整。请列出未测部分和已知问题。隐私相关的反馈遵照[私密报告流程](SECURITY.md)。
