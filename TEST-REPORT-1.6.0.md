# AI Harness Mesh 1.6.0 验收记录

**2026 年 12 月 15 日 · Windows x64 · 1.6.0 中英文公测版**

本报告记录 **v1.6.0**（整合 1.5.1 统一接单与三层追踪、1.5.2 故障分类与防重派恢复、1.6.0 收敛设置与四层模型核对，及 `b9e300f` DSH 0.3+ 兼容修复）的自动化回归、跨端审计与源码打包验证结果。真实三端模型与长时运行基线沿用 1.5.0 实机记录（见 `RELEASE-1.5.0.md` / 历史提交）。

## 1. 自动化回归与打包验证（2026-12-15，Windows x64，Python 3.12.10 + Node 24）

| 检查项 | 结果 | 覆盖范围 |
|---|---|---|
| Node.js 插件语法检查 | **通过** | `node --check dsh-plugin-harness-bridge/lib/index.js`（含 DSH 0.3+ 消息 `id` 与签名兼容） |
| 单元测试全量回归 | **176 项通过，0 失败，0 跳过**（39.69 秒） | 原 161 项 + 新增 15 项（`test_readiness.py`、`test_recovery.py`、`test_models_v2.py`、`test_v160_http.py`），覆盖双语词条静态覆盖率与固定发布清单校验 |
| `tests/verify_bridge.py` | **全部 9 组通过 (`ok: true`)** | 三端与动态第 4 端（`claude-code`）15 项 MCP 工具握手、协议协商、章程权限拦截、Cordis 4/DSH 0.3 兼容、Antigravity Sidecar 与 18 类客户端目录 |
| `tests/verify_release.py` | **全部 6 组通过** | `bus`、`app-server`、`desktop writer handoff`、`HTTP`、`sync workers`、`upgrade` |
| `package_release.py --source-only` | **通过（96 个文件）** | 固定清单完整性、零私密/构建残留、所有 Markdown 相对链接校验及可复现 ZIP 校验 |

## 2. 跨智能体只读独立审计（Mesh → DeepSeek Harness）

- 审计线程：`thr_576b4c3f7c61`（只读委托 `req_b8f90a98be6a`，耗时 115.4 秒，回执 `msg_51e17c78b175`，已独立核验并标记 `integrated`）。
- 核实并落地修复的关键缺陷：
  1. **P0-1 (`mesh_recovery.classify_error`)**：修复否定语境（如 `not retrying` / `no timeout`）误命中及 `401/403` 与 `write_denied` 优先级混淆，引入正则词边界与脱敏辅助函数 `redact_diagnostic_text`。
  2. **P0-2 (`mesh_models_v2.discover_agy_cli_models`)**：移除对不受控 `PATH` 上 `shutil.which("agy")` 的直接执行，改为仅信任显式配置或官方安装路径白名单，并增加 256 KiB 输出截断保护。
  3. **P1 (`mesh_readiness.py` / `mesh_recovery.py` / `mesh_models_v2.py`)**：调整 Antigravity `busy` 优先于 `sync_only`；防重派 `active_claims` 升级为 `(message_id, agent_id)` 复合键并校验迟到回复 `sender`；`verify_write_delivery` 增加 `lstat` + `O_NOFOLLOW` + 实路径校验防 symlink/TOCTOU；收紧 `agy models` 纯文本解析避免误收帮助文案；修正 `last_actual` 历史回读与三层 `artifact` 仅在显式核验或已验收主责回执时标记 `verified`。

## 3. 新增核心验收项摘要

- **1.5.1 统一接单与三层追踪**：已通过 HTTP (`/api/readiness`、`/api/track`) 与 MCP (`bridge_check_readiness`、`bridge_query_status`) 一致性测试；验证 Antigravity 开启自动同步、关闭主动派发时双端均返回 `sync_only`（“仅同步对话，无法主动接单”），同时保留异步入箱留言；验证收到回复后 `artifact.state` 严格停留在 `pending_verification`，直到人工核验后变为 `verified`。
- **1.5.2 故障分类、耗时与防重派**：覆盖 11 类错误分类、排队/首响/静默/总耗时拆解、活跃认领与流式输出期间防重派、取消/跳过时 `dispatch_stopped=true` 与 `host_stop_confirmed=false` 计费提示，以及隔离 RO/RW 目录实写核验（含 RO 篡改拦截与无路径脱敏证据导出）。
- **1.6.0 设置收敛与四层模型**：验证 DSH 插件健康时隐藏更新按钮、异常时显示修复入口；验证折叠「高级设置与诊断」；验证四层模型结构（目录来源、无损强度、`raw_id` 保留、范围/回读标签及不一致提示）。

## 4. 仍需实机验证的范围

- Windows 下 Codex 真实写入仍保持实验标记；请按 [公测清单](TESTING.md) 先做只读验收，授权写入后核对实际落盘文件。
- Windows 独立 EXE 打包与干净环境安装回归需在含 PyInstaller 的构建环境或 GitHub Actions `packages.yml` 中运行（详见 [贡献与构建](CONTRIBUTING.md)）。
