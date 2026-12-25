# AI Harness Mesh 2.0.0

v2.0.0 · MITNC-1.0 · 无商业代码签名（请核对 `SHA256SUMS.txt` 与发布签名）

[使用说明](README.md) · [English](README_EN.md) · [验收记录](TEST-REPORT-2.0.0.md) · [测试清单](TESTING.md) · [客户端矩阵](CLIENT-MATRIX.md) · [恢复指南](RECOVERY.md)

## 2.0.0 核心架构与能力升级（相对 1.8.3）

- **SQLite Schema Revision 2 事务迁移与并发加固**　新增版本化增量表结构（`adapter_capabilities`、`cancel_requests`、`mission_stages`、`subtasks`），完整兼容 `1.5.0` / `1.8.x` 旧库快照升级与无损回退演练；`_init_db()` 对已就绪数据库采用零写锁快速路径；嵌套 `BridgeBus.transaction()` 升级为 SQLite `SAVEPOINT` 局部回滚；`create_mission`、`claim_delivery`、`upsert_live_stream` 全部原子化；`list_live_streams` 与 `sync_catalog_roster` 消除高频只读轮询导致的无谓写锁。
- **启动恢复与进程稳定性**　`bridge_gui.py` 主入口补齐 `.instance.lock` 与端口互斥绑定后再执行 `recover_background_jobs()`，避免重复启动破坏在途作业；恢复流程补充清理崩溃遗留的 `running` 无头回执、过期认领与陈旧流；`app_launcher.py` 支持 `SIGTERM` 优雅停机、`desktop_app.log` 2 MiB 滚动限长及 `auto_advance` 待流转任务退出排空；修复 `member_dispatch` 恢复暂停时可能错派旧阶段无头作业的竞态。
- **统一适配器能力契约、Protocol v2.0 握手与独立自测 CLI**　新增 `mesh_capabilities.py`、`/api/mesh/<agent_id>/handshake` 与 `bridge adapter-selftest [--agent <id>]`，声明全部 20 类客户端（新增 **MiniMax Code** `cli_stream` 实时流式与 **Devin** 标准 MCP 接入，并升级 Qwen/Kimi/Gemini/CodeBuddy/Cursor 为按需开启的只读 `cli_stream`）的能力矩阵与协议版本协商，并在设置页直接渲染 20 端能力徽章、预检状态与插件版本漂移告警；修复 `mesh_readiness.py` 中 DSH 工作树写入能力口径；DSH/DS Bot 改用独立私有令牌文件取代明文写入配置，并修复 macOS/Linux 打包二进制校验与 `sys.stderr.reconfigure` 笔误。
- **DSH Cordis v2.0 插件与跨端中止本轮扩展**　DSH 插件新增损坏 outbox 自动隔离恢复、Protocol v2 握手以及基于 `/poll` + `/cancel-ack` 的原生中止本轮推理（含中止后自动恢复只读权限）；`cli_stream_bridge.py` 修复管道句柄泄漏（零 `ResourceWarning`）、改为进程树级中止并修复失败后误调用 `confirm_delivery`；`ModelAdapter` v2 支持持久化原子 outbox 与 `on_cancel`；`AcpSession` 支持版本协商与 `session/cancel`；`codex_appserver_bridge.py` 修复 `_next_id` 并发竞争；`agy_sidebar_bridge.py` 增加 Windows 命令行长度保护与异常退避。
- **v2.0 多模式编排引擎与并发 MCP 服务器**　新增 `mesh_workflows_v2.py`，在保留 `single` / `quick_review` / `full_team` 的同时新增 **流水线编排 (`pipeline`，含前端自定义阶段编辑器与自动推进)**、**主从分工 (`master_slave`，主责拆解 → 从属只读子任务并行回执 → 主责自动汇总，前端支持子任务新建/完成/取消)** 与 **独立争议仲裁 (`dispute_arbitration`)**，并将 `build_dispatch_packet()` 统一派发包接入提案、互评、章程、补充指令、工作树与 MCP 主派发链路；MCP 服务器扩容至 **25 个工具**（新增 `bridge_manage_subtasks`、`bridge_arbitrate_dispute`），支持并发非阻塞 `serve_stdio`、`notifications/cancelled` 取消支持及统一结构化错误码。
- **GUI 模块化拆分与一键脱敏诊断包**　拆出 `mesh_gui_services.py` 与 `mesh_diagnostics.py`；新增 CLI `diagnostics --out bundle.zip`、HTTP `GET /api/diagnostics/bundle` 与控制台一键导出脱敏 `.zip` 诊断包（覆盖 20 类客户端预检/能力、数据库完整性/WAL、脱敏日志尾部）；新增反重力对话栏快捷切模（官方公开档位 `pro` / `flash` / `flash_lite` 与收藏 ID）；补全缺失样式与中英文译文。
- **跨平台 CI 与 Node.js 行为测试门禁**　CI 新增 `macos-latest` 矩阵与 `node --test tests/test_dsh_plugin.mjs` DSH 插件行为测试；`build_exe.py` 从 `pyproject.toml` 自动同步全部 `--hidden-import`。
- **可选本地版本更新提醒与重启热更**　新增本地版本检测、顶栏按需显示的快捷更新按钮（无新版本时完全隐藏）与「开启推送 / 仅保留快捷按钮 / 长期关闭 / 30·90·365 天暂缓 / 跳过此版本」控制；Windows 独立打包版支持用户主动点击后后台下载并校验签名，就绪后点击「立即重启并更新」自动备份本地数据库并重启切换至新版（源码版保持手动下载或 `git pull`）。

## 升级与回退边界

升级前请关闭旧版并按 [恢复指南](RECOVERY.md) 备份 `~/.ai-harness-bridge/bridge.db` 与宿主配置。v2.0.0 首次正常启动会自动将 revision 0 / 1 数据库事务性升级至 revision 2，并保留历史记录；回退时停止新版并使用升级前备份配合旧版程序。
