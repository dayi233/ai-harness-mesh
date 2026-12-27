# AI Harness Mesh 2.0.1 验收测试记录

本记录汇总 `ai-harness-mesh` 自基线提交 `61c590dae0f842111b886d17530d7afb877c4b17` 完成 2.0.1 安全加固、DOCX 运行库升级、旧版 Expat 安全停用及异步暂存/Windows 切换助手修复后，在**独立临时 Python `3.14.11` 洁净虚拟环境**、**旧运行库对照环境（`3.12.10`）**及**隔离临时目录**下的实际命令、结果、构建产物摘要及未验证边界。未修改或覆盖线上/真实宿主配置、全局默认 Python、正在使用的本机实例及仓库 `dist/` 下已发布的 `2.0.0` 签名资产。

## 1. 测试环境与候选构建产物

- **系统与基础工具链**：Windows 11（AMD64）、Node.js（DSH 插件实测通过）、Git、Playwright Chromium
- **独立验证 Python 运行时（未全局安装、未替换默认 Python `3.12.10`）**：
  - 官方 CPython `3.14.11`（`python-3.14.11-amd64.zip`，`33,331,552` B，SHA-256 `3cc72b5a42e613a1927f9fcf8c595760164fb488ec86db37bda4d6c6f0e75d6e`）
  - 来源与真实性校验：`windows-3.14.11.json` 经 `windows-3.14.11.json.sigstore`（Sigstore ECDSA 验签通过，SAN `hugo@python.org`，Issuer `CN=sigstore-intermediate,O=sigstore.dev`，Rekor `logIndex: 4299638557`）与 `python-3.14.11-amd64.zip.spdx.json`（CPython 3.14.11 Official SBOM）双重核对；解压后的 `python.exe`、`python314.dll`、`pyexpat.pyd`、`_elementtree.pyd`、`sqlite3.dll`、`libcrypto-3.dll`、`libssl-3.dll`、`tcl90.dll`、`tcl9tk90.dll` 均具备 Python Software Foundation 有效 Authenticode 签名
- **洁净虚拟环境依赖（不含 Pillow / PIL）**：
  - `pypdf==7.4.2`
  - `cryptography==51.0.1`（内置 `OpenSSL 4.1.1 1 Dec 2026`）
  - `cffi==2.1.1`、`pycparser==3.12`
  - `websocket-client==1.8.0`
  - `pyinstaller==6.22.3`、`pyinstaller-hooks-contrib==2026.11`
  - `pytest==9.2.0`、`pip==26.3.1`（`pip check` 通过，`No broken requirements found`）
- **CPython 包内原生运行库**：`OpenSSL 3.5.10 1 Dec 2026`、`SQLite 3.50.4`、`Expat expat_2.11.0`
- **隔离构建目录**：`<artifact>/scratch/release-201-hotfix-20261227/dist`
  - `AI-Harness-Mesh.exe`：`20,271,842` 字节，SHA-256 `55ee779e61c941502d0a1993f4c23731797afbbf1215004e4f61dbf67d3705ef`（CArchive `58` 项，`PIL/Pillow/JDK/api-ms-win` 均未打包；包含 `mesh_updates.py` 异步暂存解锁、Windows `spawn_helper=True` 切换助手启动参数与 PyInstaller `_PYI_*`/`_MEIPASS*` 环境变量清理修复）
  - `sbom-2.0.1-win32.json`：公开 SBOM 已对 `clean_build_path` 做脱敏替换（`<venv>/Scripts;<python-runtime>;<SystemRoot>/...`），不含本机或用户个人路径
  - 源码包 `ai-harness-mesh-2.0.1-source.zip`、`windows-x64` 包 `ai-harness-mesh-2.0.1-windows-x64.zip`、`SHA256SUMS.txt` 与使用既有发布密钥签名的 `SHA256SUMS.txt.sig` 由 `package_release.py --dist-dir <outDist> --sign` 基于定稿后的本报告生成并经固定公钥复核；最终压缩包摘要、打包检查与热更新/手动迁移实测结论汇总于未入包独立验收报告（不回写本文件，避免入包文档递归变更）。

## 2. 实际执行命令与实测结果

| 类别 | 执行命令 | 实测结果 |
|---|---|---|
| 依赖完整性（最终环境） | `<clean-venv-314>/python.exe -m pip check` | 通过（`No broken requirements found`；`pypdf: 7.4.2`, `cryptography: 51.0.1`, `websocket: 1.8.0`, `expat_2.11.0`, `PIL: None`） |
| Node 插件语法与单测（最终代码） | `node --check dsh-plugin-harness-bridge/lib/index.js`；`node --test tests/test_dsh_plugin.mjs` | 通过（**4/4** DSH 插件单测通过，`2858.8616 ms`，0 失败 0 跳过） |
| Python 全量离线单测（最终代码，3.14.11） | `<clean-venv-314>/python.exe -m unittest`（分批覆盖全仓全部 38 个 `test_*.py` 模块，含 `discover -s tests -p test_inputs.py`） | 通过（**390/390** 用例全部通过：`162 + 12 + 110 + 106 = 390`，0 失败 0 错误 0 跳过；含 A2、B1 浏览器会话级引导与 4h/24h 模拟时钟过期、B2 证明重验、**`POST /api/updates/stage` 异步并发/失败重试**、**Windows `spawn_helper=True` 实子进程退出后 PowerShell 换包与 `_PYI_*` 环境变量清理**、B3 跨成员防重启用与历史 `0` 保持/长期连接门禁、B4 最小子环境、C1–C3 微软 `0x20000000` Name Surrogate 与 Q1） |
| 旧版运行库 DOCX 安全停用对照（最终代码，3.12.10） | 在 `3.12.10`（`expat_2.7.1`）运行 `-m unittest discover -s tests -p test_inputs.py`（12/12 OK in `3.729s`）与 `-m unittest discover -s tests -p test_v2_diagnostics_security.py`（8/8 OK in `7.400s`）；`test_release_packaging.py` 6/6 OK（`2.299s`，触发 legacy Expat 拦截返回 `build_exe.main([]) == 1`） | 通过（旧版 Expat 环境安全停用 DOCX XML 预览并返回升级提示，纯文本与 PDF 路径正常；默认打包对 `Expat < 2.9.0` 拒绝退出码 `1`） |
| 打包 EXE 运行库与文档边界实测（最终 EXE `55ee779e...`） | `AI-Harness-Mesh.exe --cli diagnostics`；注入毒化秘密环境变量实测 `--document-preview docx 1`（正常与 `<!DOCTYPE/!ENTITY` 样本）及 `pdf 2`；`--cli adapter-selftest --agent codex` | 通过（`python: "3.14.11"`、`expat: "expat_2.11.0"`、`openssl: "OpenSSL 3.5.10 1 Dec 2026"`、`sqlite: "3.50.4"`、`docx_xml_preview: true`、`pypdf: "7.4.2"`、`cryptography: "51.0.1"`、`websocket: "1.8.0"`、`logs_included: false`；DOCX 正常样本在含毒化 env 下返回 `FrozenHotfix-OK`（退出码 `0`）、含 DTD 实体样本退出码 `2`、PDF 第 2 页返回 `[p. 2]\nSecond sample`、自检 `ok: true` / `mesh_version: "2.0.1"`） |
| 源码适配器自检与桥接/发布工具回归（最终代码） | `<clean-venv-314>/python.exe bridge_cli.py adapter-selftest --agent codex`；`verify_bridge.py`；`tests/verify_release.py` | 通过（`adapter-selftest` `ok: true`、`verify_bridge.py` 全部模块 `passed`、`verify_release.py` 6/6 `PASS`） |
| 三模式与 STM32 基准回归（最终代码） | `<clean-venv-314>/python.exe tests/benchmark_3modes_stm32.py` | 通过（`ok: true`、`stm32_regression.ok: true`） |
| 总线与控制台短周期浸泡及压力测试（最终代码，3.14.11） | `soak_bus.py --seconds 15 --interval 5`；`acceptance_stress.py --rounds 20 --concurrency 5`；`soak_console.py --seconds 15 --interval 5 --retry-every 2` | 通过（`soak_bus`: 4 轮 12 回复、`max_wal_bytes=0`、`status: "passed"`、`15.47s`；`acceptance_stress`: 20/20 轮 120 作业 `reopen_verified=true`、`37.344s`；`soak_console`: 4 轮 28 回复 `reopen_verified=true`、`status: "passed"`、`22.25s`） |
| 最终签名包检查、`v2.0.0` 手动升级与修复版热更新演练（见未入包报告） | `package_release.py --dist-dir ... --sign`；`tests/check_package.py --dist-dir ...`；`check_desktop.py`、`check_v2_ui.py --packaged`、`check_worktree_ui.py --packaged` 与 A/B 隔离演练 | **注**：原版 `v2.0.0` 内置更新器因异步 `/api/updates/stage` 锁死锁与 Windows 分离助手问题无法自行热更，请 `v2.0.0` 用户备份后完整解压 `2.0.1` 至新目录手动升级一次；上述最终签名包检查与修复后热更新实测记录于独立未入包验收报告 |

## 3. 显式边界与未在本轮验证的项

1. **未触及生产与已发布资产**：未推送代码或联网发布 GitHub Release、未执行 Windows Authenticode 商业代码签名；未修改仓库 `dist/` 内的 `2.0.0` 签名包、本机真实宿主配置、全局默认 Python 或正在使用的旧版 Mesh 实例。
2. **远程 GitHub 仓库控制（B6 外部项）与真实 CI**：`.github/workflows/packages.yml` 已切换为 `python-version: "3.14.11"`、`.github/workflows/tests.yml` 已加入 `"3.14"` 矩阵，但工作流未在真实 GitHub Actions runner 触发执行；主分支/标签保护、不可变发布、Dependabot、CodeQL 与私密漏洞报告入口需管理员在远端开启。
3. **跨平台实机与真机宿主**：仅在真实 Windows 11 x64 环境验证源码与独立 EXE；macOS（`darwin`）与 Linux（`ubuntu-latest`）尚未在真机执行打包或 `RLIMIT` 实跑（仅在 Windows 单元测试验证 macOS 资源上限逻辑）；当前源码仓库亦保留 `3.10+` 兼容边界——若用户在低于 `Expat 2.9.0` 的旧版 Python 运行源码，程序按设计主动停用 DOCX XML 预览，仅纯文本与 PDF 路径可用。
4. **长期运维场景**：未开展真实账号/API 端联调、24 小时持续浸泡、两台独立构建机 EXE 字节对比复现，或针对本机真实在用安装目录的物理热更新覆盖演练。
