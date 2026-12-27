# AI Harness Mesh 2.0.1

v2.0.1 · MIT · 发布清单含 Ed25519 签名（Windows EXE 无商业 Authenticode 签名，请核对 `SHA256SUMS.txt`、`SHA256SUMS.txt.sig` 与 SBOM）

[使用说明](README.md) · [English](README_EN.md) · [验收记录](TEST-REPORT-2.0.1.md) · [测试清单](TESTING.md) · [客户端矩阵](CLIENT-MATRIX.md) · [恢复指南](RECOVERY.md)

## 2.0.1 安全加固与可靠性修复（相对 2.0.0）

- **A2 · PDF 预览依赖升级与 macOS 资源约束**：全链路升级 `pypdf` 至 `7.4.2`（`pyproject.toml`、`build_exe.py`、CI、文档与许可证声明），并为 `mesh_documents.py` 增加 macOS（`darwin`）`RLIMIT_CPU`/`RLIMIT_DATA`/`RLIMIT_AS` 与 `tracemalloc` 堆分配上限守卫。
- **B5 · 洁净构建、运行时补丁与供应链固定**：Windows 打包采用经校验的 Python `3.14.11`（嵌入 `Expat 2.11.0`、`OpenSSL 3.5.10`、`SQLite 3.50.4`），源码/运行态在 `Expat < 2.9.0` 时安全停用 DOCX XML 预览（保留纯文本与升级提示）；锁定 `cryptography==51.0.1` 与 `pypdf==7.4.2`，显式排除无用 `Pillow`（`PIL`），新增 `_clean_build_env()` 限定打包期 `PATH` 消除宿主机无关运行时 DLL 渗入，补充 `licenses/cryptography.txt` / `cffi.txt` / `pycparser.txt` 与构建 SBOM 导出。
- **B1 · 管理会话最小暴露与浏览器会话级隔离**：控制台改用短时单次引导码兑换**浏览器会话级** `HttpOnly; SameSite=Strict` 会话 Cookie 与对应会话的 `page_csrf`（同一浏览器配置中的多标签页共享 Cookie，不承诺逐标签隔离），限制空闲/总寿命并在关闭/重启/显式撤权时失效，启动命令行与终端输出不再复用长期管理凭据。
- **B2 · 热更新切换前独立重验发布证明及更新器修复**：`stage_update_sync()` 保留原始 `SHA256SUMS.txt`、`SHA256SUMS.txt.sig` 与已校验 ZIP 归档于受限 `proof/` 目录；`_load_valid_staged()` 与 `apply_staged_update()` 在切换前均基于固定公钥重新验签并从原始压缩包重算文件清单与摘要。同时修复了 `2.0.0` 中 `/api/updates/stage` 的 `_STAGE_LOCK` 自死锁、Windows 分离切换助手（`-WindowStyle Hidden` + `DETACHED_PROCESS`）无法执行，以及单文件 EXE 派生助手继承 `_PYI_*` 环境变量导致自动重启卡死的问题；**请已部署 `2.0.0` 的用户先备份状态目录并完整解压 `2.0.1` 至全新独立目录完成一次手动升级**（原版 `2.0.0` 不支持直接界面内一键热更至 `2.0.1`）。
- **B3 · 成员禁用与最后解绑持久撤权**：区分未注册、已启用（`1`）、解绑禁用（`0`）与手动禁用（`-1`），阻止 `BridgeMCPServer.__init__` 与被动轮询静默重启用已禁用成员；HTTP 与 MCP 入口持续校验启用状态；最后解绑或卸载时轮换代理令牌代数并清除 `.token` 文件。
- **B4 · 子进程最小化环境变量**：`bridge_config.build_minimal_child_env()` 按 `git` / `test` / `client` 用途拆分白名单，仅透传必要系统路径与对应适配器声明的变量，隔离无关云、仓库与会话凭据。
- **Q1 · 独立打包测试解释器解析**：`mesh_worktree.py` 在冻结运行时中拒绝将 `AI-Harness-Mesh.exe` 自身作为测试解释器，改用经独立身份校验且不在待测仓库内的 Python 3 解释器。
- **B6 · 仓库控制收口**：递增唯一补丁号 `2.0.1`，将 GitHub Actions 固定到完整提交 SHA 并禁用默认凭证持久化，更新 `SECURITY.md` 三层签名边界说明。
- **C1–C3 · 隐私、边界与规则收敛**：诊断导出默认仅输出结构化字段（日志尾部改为显式勾选与二次确认）；MCP stdio 与工作树测试补齐头/批/队列/流式输出上限与超时进程树回收；统一凭据文件名与多入口重解析点祖先校验。
