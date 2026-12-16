# AI Harness Mesh 1.7.0 验收记录

本记录区分 **已实测通过（自动化 / 实机宿主 / 实机浏览器）**、**跨智能体对抗审计与修复** 与 **明确未测范围**。所有测试均使用独立临时状态目录与临时数据库，未改动用户真实配置与 `~/.ai-harness-bridge/bridge.db`。

## 1. 自动化与实机验证结果（全部在最终修复后重跑通过）

| 验收项 | 命令 / 入口 | 结果 | 关键指标 |
|---|---|---|---|
| DSH Cordis 插件语法校验 | `node --check dsh-plugin-harness-bridge/lib/index.js` | **PASS** | 0 语法错误 |
| 全量单元测试与打包静态校验 | `python -m unittest discover -s tests -p "test_*.py"` | **PASS** | **191 / 191 OK**（含 `test_orchestrator`、`test_evidence`、`test_v170_http`、`test_i18n` 全量英译、`test_release_packaging`、`bridge_gui.HTML_PAGE` 全 `<script>` `node --check`） |
| 跨端总线 / MCP / 合规集成验证 | `python tests/verify_bridge.py` | **PASS** | 9 / 9 模块通过；Antigravity / Codex / DSH / 动态 4 号节点 `claude-code` 均校验 **21 个 MCP 工具** |
| 发布烟雾测试 | `python tests/verify_release.py` | **PASS** | 6 / 6 通过（bus / app-server / desktop writer handoff / HTTP / sync workers / upgrade） |
| 并发压力与重开验证 | `python tests/acceptance_stress.py` | **PASS** | 20 轮并发（5 并发），120 jobs、60 sessions、`reopen_verified=true` |
| 实机 DSH Web 宿主 + Cordis 插件验证 | `python tests/check_dsh.py` | **PASS** | 真实 DSH Web 宿主启动挂载、同会话续聊、模型/强度切换与新会话默认值均通过 |
| 源码发布包校验 | `python package_release.py --source-only` | **PASS** | 生成 `ai-harness-mesh-1.7.0-source.zip`（103 个文件，ZIP 完整性与相对链接校验通过） |
| 实机浏览器交互与中英双语验收 | 隔离实例 `http://127.0.0.1:18766` | **PASS** | 6 / 6 交互项通过：证据与分结论页签、观测指标与诚实 `未知（宿主未上报）`、单条结论标为已证实、共享任务记录新增、协作深度/预设/匿名互评开关/发送前披露、中英文实时切换；**0 控制台错误、0 未捕获异常** |

## 2. 跨智能体只读对抗性审计（DSH）与闭环修复

由独立模型宿主 `dsh`（`permission_mode=read-only`，线程 `thr_576b4c3f7c61`，审查消息 `msg_9bc88855cd0b`）对 1.7.0 全量未提交改动执行只读对抗审计，共核实并闭环修复以下全部实证问题（含自查视觉截图发现）：

- **P0-1 跨任务未授权操作**：引入统一任务级鉴权门控 `mesh_evidence.require_mission_actor`，阻断非任务创建方/非主责智能体调用 `bridge_cancel_mission`，阻断外部智能体调用 `bridge_dispatch_mission`、`bridge_request_acceptance`、`bridge_manage_claims`。
- **P0-2 智能体自证/伪造已采纳指标**：`update_claim_status` 强制 `adopted` 仅限人类操作者（`user`），`verified` 仅限人类或当前主责且禁止智能体自证自己提出的结论；观测指标拆分暴露 `human_verified_findings_count`。
- **P0-3 附件独享判定 500 任务截断**：`mesh_inputs.cleanup_mission_attachments` 改为无 `LIMIT` 的全库 SQL 扫描，彻底消除超过 500 个任务时的共享附件误删风险。
- **P1-4 匿名互评 `msg_id` 泄漏**：`_review_prompt(..., anonymous=True)` 去除提案头中的 `msg_id=` 并按任务哈希稳定重排为纯 `### 方案 A / 方案 B / …`，防止评审智能体通过总线反查真实作者。
- **P1-6 后台编排器异常假活**：`MissionOrchestratorWorker` 记录 `last_tick_at`、`consecutive_errors` 与脱敏 `last_error`，连续异常达到 3 次即 `is_healthy() == False`，避免静默吞错卡死。
- **P1-7 / P1-9 并发竞态**：为 `tick_orchestrator` 增加进程内锁并在并发已完成状态跃迁时不误暂停 `auto_advance`；将 `bridge_bus.save_mission_policy` 读-改-写整体移入单个 SQLite 事务消除 lost update。
- **P2-5 / P2-2b / UI 细节**：将 `directive_stage` 的 `read` 阶段诚实命名为 `read_in_progress`（不再宣称 `applied_current_turn`）；统一 `bridge_create_mission` 预设与显式参数覆盖优先级；修正「共享任务记录」分类下拉框标签为「记录分类」。

## 3. 代码结构治理

- `bridge_gui.py` 抽离 `mesh_ui_styles.py`（CSS 样式）与 `mesh_collab_ui.py`（1.7.0 协作交互模块），总行数由 v1.6.0 的 **4,906 行** 降至 **4,194 行**（净减 712 行）。

## 4. 明确未测范围（诚实披露）

- **Windows EXE 打包（PyInstaller）**：本轮仅执行 `--source-only` 源码归档校验，未构建新的 `AI-Harness-Mesh.exe`。
- **Playwright 脚本化桌面套壳（`tests/desktop_flow.cjs` / `tests/shared_browser.cjs`）**：本机未安装全局 `playwright` npm 包，已由实机内置浏览器子智能体完成交互与视觉验收替代。
- **Codex Windows 真实目录实写 & 多客户端真机实装联调**：仍受当前环境与额度限制未做真实付费模型实写测试；未来版本多客户端适配将按路线图采用「官网实装 + Computer Use 实机对齐」策略逐端推进。

详见 [发布说明](RELEASE-1.7.0.md) 与 [公测清单](TESTING.md)。
