# 2.0.0 验收记录

本记录区分 **v2.0.0 本机自动化回归与协议/插件/升级实测**、**沿用自 v1.8.3 的实机宿主对照边界**，以及 **仍待外部环境补充验证的发布门禁项**。严禁将离线或模拟测试外推为未实测宿主的真实保证。

## 2.0.0 自动化与集成验证（2026-12-25，Windows x64 · Python 3.12.10 · Node.js v24.22.2）

| 验证项 | 覆盖范围 | 实跑结果 |
| --- | --- | --- |
| Python 离线单元测试套件 (`python -m unittest discover -s tests`) | 382 项（覆盖 20 类客户端契约矩阵、多模式编排状态机、25 工具并发 MCP、反重力模型目录与快捷切模、本地更新检测与重启更新流程、DSH 工作树能力对齐、PDF/DOCX 提取、Schema v1→v2 迁移、Protocol v2 握手及全量回归测试） | **382 项运行，382 项通过，0 失败，0 错误，0 跳过** |
| Node.js DSH 插件行为测试 (`node --test tests/test_dsh_plugin.mjs`) | 令牌读取、损坏 outbox 自动隔离恢复、Protocol v2 握手、`/poll` → `agent.abort()` → 只读恢复 → `/cancel-ack` 闭环及异常回执恢复 | **4/4 通过**（~2.84s） |
| `node --check dsh-plugin-harness-bridge/lib/index.js` | Cordis 插件语法检查 | **通过** |
| 桥接与发布回归 (`verify_bridge.py`、`verify_release.py`) | 25 个 MCP 工具、20 类客户端目录与外科手术挂载/卸载、总线事务、投递认领、HTTP 鉴权、传输层断线与防重放 | **全部通过** |
| 独立适配器自测 CLI (`python bridge_cli.py adapter-selftest --agent codex`) | 零计费验证 Protocol v2 协议协商与版本漂移、能力契约 Schema、25 工具真实 MCP stdio 握手及 `ModelAdapter` / `AcpSession` 回环契约 | **通过**（4/4 检查项绿灯） |
| 真实 Chrome 浏览器 v2.0 UI E2E (`check_v2_ui.py`、`check_ui83.py`) | 设置抽屉 Protocol v2 能力标签、插件版本漂移告警横幅、一键导出 `.zip` 脱敏诊断包、顶栏快捷更新按钮/提醒横幅/静音与跳过版本闭环、自定义流水线阶段编辑器与推进、主从子任务新建/完成/取消、独立争议仲裁弹窗，以及 1.8.3 桌面回执/草稿隔离/争议对立回归 | **源码版与打包版全部通过** |
| 脱敏三模式同题对照与 STM32 实践回归 (`tests/benchmark_3modes_stm32.py`) | 3 组脱敏样例（简单修正、STM32 跨领域硬件+数学复核、多文件迁移）× 3 模式（`single` / `quick_review` / `full_team`）独立会话对照 + 完整 STM32 实践回归（分工建议、反重力仅同步排队确认、异步提案、定向纠偏+撤回+显式回报、替补换人、争议仲裁与人工结项） | **全部通过**（对照表见下方） |
| MiniMax Code（`mcode@0.9.2`）、Qwen Code（`0.31.0`）、Kimi Code（`2.11.0`）BYOK 实测与 Gemini/CodeBuddy/Cursor/Devin 仿真 | 官方 `mcode@0.9.2`、`qwen@0.31.0`、`kimi@2.11.0` 均以 DeepSeek BYOK 跑通真实双轮流式续聊（MiniMax/Qwen 同步验证真实 Token 用量入库）；官方 `gemini@0.74.1`、`codebuddy@2.191.6` 核验真实只读参数并连同 `cursor` 跑通双轮流式/用量/中途取消仿真；`devin` 跑通隔离挂载/卸载与 25 工具 stdio 跨端收发 | **全部通过** |
| 并发压力与重启恢复 (`acceptance_stress.py --rounds 20 --concurrency 5`) | 5 并发 20 轮 120 作业、60 会话与重启核对 (`reopen_verified=true`) | **全部通过** |
| 离线总线与控制台耐力 (`soak_bus.py`、`soak_console.py`) | 多轮总线读写（`max_wal_bytes=0`、`quick_check`）与控制台耐力（重试、迟到回执隔离、重启复核） | **全部通过** |
| 真实旧版升级与回退演练 (`check_upgrade.py`) | 直接使用 `v1.8.3` 源码树生成旧库（revision 1），演练 `db-info` → `db-backup` → `db-restore` → 升级至 `v2.0.0`（revision 2）与原快照旧版回退，`original_unchanged=true`、`identical_restore=true` | **通过** |
| Windows 独立运行包与双归档验收 (`build_exe.py` + `package_release.py` + `tests/check_package.py`) | 构建未签名独立 `AI-Harness-Mesh.exe`（内含 `pypdf==6.21.4`、`websocket-client==1.8.0` 与全部模块），打包源码包 + `windows-x64` 运行包，于中文+空格临时路径核验哈希、PDF/DOCX 提取、SQLite、重复安装、3 端预检、MCP 握手与无损卸载 | **通过**（具体校验和见 `dist/SHA256SUMS.txt`） |

## 脱敏三模式同题对照（`tests/benchmark_3modes_stm32.py`，离线引擎编排基准）

> 口径说明：以下对照在隔离新会话中由真实 v2.0.0 总线、后台编排器与指标引擎执行（无跨会话答案共享），仅验证编排请求数、发现计数、不可复现单列与未全量回报时保留 `unknown` 用量/费用的指标口径；真实付费大模型推理耗时与正确率仍需按实际模型与任务另行实测。

| 脱敏样例 | 模式 | 成员数 | 提案/互评请求数 | 主责交接 | 人工核实发现数 | 不可复现单列 | 未全量回报用量/费用 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| T1 库存增减逆算（简单修正） | `single` | 1 | 1 | 1 | 1 | 0 | `unknown` / `unknown` |
| T1 库存增减逆算（简单修正） | `quick_review` | 3 | 3 | 1 | 2 | 0 | `unknown` / `unknown` |
| T1 库存增减逆算（简单修正） | `full_team` | 3 | 6 | 1 | 3 | 0 | `unknown` / `unknown` |
| T2 STM32 TIM2/DMA（跨领域复核） | `single` | 1 | 1 | 1 | 1 | 0 | `unknown` / `unknown` |
| T2 STM32 TIM2/DMA（跨领域复核） | `quick_review` | 3 | 3 | 1 | 3 | 0 | `unknown` / `unknown` |
| T2 STM32 TIM2/DMA（跨领域复核） | `full_team` | 3 | 6 | 1 | 4 | 1 | `unknown` / `unknown` |
| T3 多文件迁移边界（多文件修改） | `single` | 1 | 1 | 1 | 1 | 0 | `unknown` / `unknown` |
| T3 多文件迁移边界（多文件修改） | `quick_review` | 3 | 3 | 1 | 2 | 0 | `unknown` / `unknown` |
| T3 多文件迁移边界（多文件修改） | `full_team` | 3 | 6 | 1 | 3 | 0 | `unknown` / `unknown` |

## 沿用自 1.8.3 的实机宿主边界

- **Codex**：Windows 原生实写仍保持只读建议；Linux/WSL 2 隔离实写与原生 `turn/interrupt` 已在 1.8.3 实测。
- **Antigravity**：桌面全局默认模型写回仍受宿主接口边界限制；2.0.0 增加了 Windows `agentapi` 命令行长度保护与侧栏循环退避。
- **DSH**：DSH Web 0.3.0-rc.2 与 headless 0.3.0-rc.2 在 1.8.3 完成隔离实测；2.0.0 插件新增的原生中止本轮与独立令牌配置已通过 Node.js 行为测试与本地 HTTP 回环联调，DSH Desktop 实机仍待独立设备验证。
- **Claude Code / OpenCode / DS Bot**：沿用 1.8.3 真实客户端实测等级（详见 [客户端验收矩阵](CLIENT-MATRIX.md)）。
- **MiniMax Code / Qwen Code / Kimi Code**：2.0.0 已在隔离环境通过 DeepSeek BYOK 完成官方二进制真实双轮流式续聊（MiniMax/Qwen 同步验证真实 Token 用量入库）。
- **Gemini CLI / CodeBuddy / Cursor / Devin / VS Code / 其余通用 MCP 客户端**：2.0.0 已完成配置挂载、25 工具 stdio 握手、仿真流式/中止或安全护栏验证，独立桌面 GUI 端到端拾取仍标注为模拟/待测（详见 [客户端验收矩阵](CLIENT-MATRIX.md)）。

## 仍需外部环境补充的稳定版门禁

- 单一 2.0.0 候选构建上的连续 24 小时模拟长测尚未在本轮短时提交中执行（已提供 `soak_bus.py` / `soak_console.py` 含 WAL 监控）。
- 干净外部 Windows 设备首次安装、真实 macOS / Linux 实机运行及商业代码签名仍属公开发布前独立验收项；GitHub Actions CI 已补齐 `macos-latest` 与 Node 插件行为测试矩阵。
