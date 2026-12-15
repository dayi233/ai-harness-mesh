# AI Harness Mesh 1.6.0 验收记录

**2026 年 12 月 15 日 · Windows x64 · 1.6.0 中英文公测版**

本报告如实记录 **v1.6.0**（含 1.5.1 统一接单与三层追踪、1.5.2 故障分类与防重派恢复、1.6.0 收敛设置与四层模型核对、DSH 0.3+ 兼容修复，以及两轮跨模型对抗审计加固）的全部本机实测证据与已知边界。

## 1. 自动化与实机验证汇总（2026-12-15，Windows x64，Python 3.12.10 + Node 24）

| 检查项 | 结果 | 实测证据与覆盖范围 |
|---|---|---|
| Node.js 插件语法检查 | **通过** | `node --check dsh-plugin-harness-bridge/lib/index.js`（含 DSH 0.3+ 消息 `id`、签名兼容与 `turn/end` `actual_model` 回传） |
| 全量单元测试（含前端 JS 语法） | **178 项通过，0 失败，0 跳过**（46.25 秒） | 原 161 项 + 新增 17 项（`test_readiness.py`、`test_recovery.py`、`test_models_v2.py`、`test_v160_http.py`），含整包 `<script>` 的 `node --check`、100% 双语词条静态覆盖、挂载目录越权拦截与服务端 RO 基线篡改检测 |
| `tests/verify_bridge.py` | **全部 9 组通过 (`ok: true`)** | 四端（antigravity / codex / dsh / claude-code）15 项 MCP 工具握手、协议协商、章程权限拦截、Cordis 4/DSH 0.3 兼容、Antigravity Sidecar 与 18 类客户端目录 |
| `tests/verify_release.py` | **全部 6 组通过** | `bus`、`app-server`、`desktop writer handoff`、`HTTP`、`sync workers`、`upgrade` |
| `tests/acceptance_stress.py` | **通过**（15.03 秒） | 20 轮并发压测（并发 5，20 份任务全部结项，120 个作业、60 个会话绑定，重开数据库核对通过） |
| `tests/check_dsh.py`（真实 DSH Web 宿主） | **通过** | 在临时配置档启动真实 `@deepseek-ai/dsh` Web 宿主 + 本机模拟提供方（冷启动 15.02 秒），完成暂停接单、恢复续聊、同会话 `mesh-test/low → mesh-second/high` 切换、默认值修改及新会话生效验证 |
| 真实浏览器端到端 UI 验收 | **5/5 项通过，0 JS 控制台报错** | 在隔离临时实例（`http://127.0.0.1:18765`）验证：指挥舱发前 `sync_only` 提示、新建任务页统一接单警告、设置抽屉卡片收敛（DSH 正常时隐藏更新按钮 + 3 组折叠高级设置）、审计页按 `job_id` 三层状态查询与 `inspect-recovery` 恢复决策、中英文即时切换与还原 |
| `package_release.py --source-only` | **通过（96 个文件）** | 固定清单完整性、零私密/构建残留、全部 Markdown 相对链接校验及可复现 ZIP 校验 |

## 2. 两轮跨模型独立对抗审计（Mesh → DeepSeek Harness，`thr_576b4c3f7c61`）

### 第一轮审计（`req_b8f90a98be6a`，`msg_51e17c78b175`，已核验整合）
- **P0-1 (`mesh_recovery.classify_error`)**：修复否定语境误判与 401/403 分类混淆，引入 `redact_diagnostic_text`。
- **P0-2 (`mesh_models_v2.discover_agy_cli_models`)**：移除不受控 `PATH` 的 `shutil.which("agy")` 执行，改为显式配置与官方安装路径白名单 + 256 KiB 输出截断。
- **P1/P2**：调整 Antigravity `busy` 优先于 `sync_only`；`active_claims` 升级为 `(message_id, agent_id)` 复合键；迟到回复增加 `sender` 校验；`parse_agy_models_output` 过滤保留帮助词；修正 `last_actual` 历史取值与 `artifact` 核验条件。

### 第二轮对抗复核（`req_057a5e6dbc67`，`msg_d606f26c8317`，已核验整合）
- **真实四层模型追溯（`bridge_bus.model_traces` + `mesh_models_v2`）**：修复第一轮中 `actual` 缺失与只读查询继承 `readback_confirmed` 的语义放宽问题——只读查询严格标为 `host_reported`（仅写入+回读成功标 `readback_confirmed`），线程查询自动继承默认 `requested_model` 并与实测 `actual_model` 对比产出真实 `execution_mismatch` / `host_drift`。
- **`/api/missions/<mid>/verify-delivery` 授权与服务端 RO 基线**：强制所有 `ro_roots` / `rw_roots` 经 `brief.mounts` 与 `validate_write_paths` 约束；章程签发（`approve_charter`）自动留存服务端 `ro_baseline` 快照，防止客户端自供假快照绕过只读篡改检测。
- **防 TOCTOU 与大文件截断告警（`verify_write_delivery`）**：改为打开 `fd` 后 `os.fstat(fd)` + 二次 `lstat` 核验并报告真实 `size_bytes` 与 `truncated` 标志（>4 MiB 拒绝宣称 `exact` 匹配）。
- **错误优先级与多模式接单透传**：将 `401/403` 置于 `write_denied` 之前；扩展否定词剥离正则；`_collect_phase_messages` 按作业真实 `mode`（`interactive` / `headless`）评估接单状态；`recover_background_jobs` 重启对账已到回执与失败并脱敏错误信息。

## 3. 如实披露的剩余边界与未覆盖项

- **Codex 真实写入**：Windows 下 Codex 真实文件写入仍维持实验只读标记；请按 [公测清单](TESTING.md) 以只读协作起步，授权写入后务必使用实写核验或磁盘复查。
- **Windows 独立 EXE 构建与真机 Codex 浏览器测试**：本机未安装 Playwright 且未重编未签名 EXE（保留给 GitHub Actions `packages.yml` 或本地 PyInstaller 构建），`tests/check_browser.py` 与 `tests/check_desktop.py` 需在含 Playwright 与 EXE 的环境单独复跑。
- **三端真实付费模型联调与 24 小时模拟长测**：本轮未消耗付费模型额度重跑三端真实任务，真实模型基线与 17h51m 总线长测沿用 1.5.0 记录。
