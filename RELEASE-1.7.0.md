# AI Harness Mesh 1.7.0 发布说明

本次 1.7.0 大版本围绕「后台持久化编排」「证据驱动的多智能体协作」与「主模块治理」完成三项核心升级，同时保持只读默认与人工拍板写入/结项的安全红线不变。

## 本版重点

### 1. 后台任务编排器与协作深度（1.6.x）
- **后台持久化自动流转（`mesh_orchestrator.py`）**：将 `auto_advance`、协作深度（`single` / `quick_review` / `full_team`）、快捷预设（`quick_review` / `deep_review` / `cost_saving`）与匿名互评开关持久化到 SQLite `mission_policies` 表；新增后台 `MissionOrchestratorWorker` 守护线程，在关闭控制台页面后仍按安全边界推进已授权的只读阶段。
- **硬安全门禁**：存在 `candidate_write_paths` 或 `RW` 挂载目录、或出现超字数回复时，后台自动暂停并写入状态说明；**永不自动结项（`resolved`）**，最终验收严格归人类控制。
- **扩展 MCP 任务工具（15 → 21 个）**：新增 `bridge_create_mission`、`bridge_dispatch_mission`、`bridge_mission_progress`、`bridge_cancel_mission`、`bridge_request_acceptance`、`bridge_manage_claims`。MCP 创建任务强制只读，提请验收不代为结项。
- **诚实观测指标（`/api/missions/<mid>/metrics`）**：仅统计本机可观测的作业数、重试数、人工补充数、排队/执行耗时和已证实/采纳结论数；宿主未上报 Token/费用时诚实显示 `unknown`。

### 2. 证据驱动协作、分结论审核与数据隔离（1.7.x）
- **可选匿名交叉互评**：开启后，互评提示中以 `方案 A / 方案 B / …` 呈现提案（隐藏作者名以降低偏见），总线数据库仍完整保留真实作者与 `message_id` 供人工核查。
- **按分结论独立审核（`mesh_evidence.py`）**：新增「证据与分结论」页签，可将单条长回复拆分为多条独立结论，分别标记为 `待验证 / 已证实 / 已采纳 / 已驳回 / 暂不可复现`，强制阻止跨任务消息引用，明确 **多数票不等于已证实**。
- **共享任务记录与替补接棒隔离**：新增 `mission_ledger`（需求变更 / 已决事项 / 分歧点 / 分工 / 证据 / 后续步骤），替补成员接棒时仅自动注入当前任务的记录与分结论进度，杜绝跨任务信息泄露。
- **补充指令阶段显化**：精准区分 `已排队 (queued)` 与 `下一轮生效 (next_turn)`（目标成员正在流式/认领中时），不打断其他并行成员。
- **发送前数据披露与按任务清理附件**：新建任务下发前明确列出接收成员、挂载目录与本地附件；支持按任务清理 `STATE_DIR/attachments` 中独享的暂存附件副本（保留共享附件与对话记录，拒绝外部路径或符号链接）。

### 3. 前端与主模块拆解
- 从 `bridge_gui.py` 抽离独立模块 `mesh_ui_styles.py`（930+ 行样式）与 `mesh_collab_ui.py`（1.7.0 协作交互模块），`bridge_gui.py` 体积净降 700+ 行，全量中英文覆盖通过静态检查与 `node --check` 校验。

## 兼容与限制
- 数据库 Schema 通过 `CREATE TABLE IF NOT EXISTS` 向后兼容旧版 `bridge.db`。
- Windows 下 Codex 可写目录实写仍受宿主策略限制；可写目录继续保持人工逐成员授权与实写核验机制。
- 详见 [验收记录](TEST-REPORT-1.7.0.md) 与 [公测清单](TESTING.md)。
