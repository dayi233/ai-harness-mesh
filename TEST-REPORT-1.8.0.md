# AI Harness Mesh 1.8.0 验收记录

本记录严格区分 **已实测通过（真实 Git 工作树自动化 / 实机 DSH 宿主 / 实机浏览器）**、**跨智能体两轮对抗性审计与闭环复验** 与 **明确未测范围**。所有自动化与实机浏览器测试均使用独立临时状态目录、临时 Git 仓库与临时数据库，未改动用户真实配置或 `~/.ai-harness-bridge/bridge.db`。

## 1. 全量自动化与实机验证结果（全部在最终修复后重跑通过）

| 验收项 | 命令 / 入口 | 结果 | 关键指标 |
|---|---|---|---|
| DSH Cordis 插件语法校验 | `node --check dsh-plugin-harness-bridge/lib/index.js` | **PASS** | 0 语法错误 |
| 全量单元测试与真实 Git 工作树集成 | `python -m unittest discover -s tests -p "test_*.py"` | **PASS** | **198 / 198 OK**（含 `test_worktree` 全部 7 组真实 Git 仓库测试：`独立文件并行修改+用户脏文件保护+统一测试+安全回退`、`同文件行级冲突检测与零污染阻断`、`成员中途退出丢弃`、`重命名源路径冲突`、`越界/凭据/符号链接/命令注入/MCP越权拦截`、`非Git目录回退`、`HTTP/MCP 22工具端到端`；以及 `test_i18n`、`test_release_packaging`、全 `<script>` `node --check`） |
| 跨端总线 / MCP / 合规集成验证 | `python tests/verify_bridge.py` | **PASS** | 9 / 9 模块通过；Antigravity / Codex / DSH / 动态 4 号节点 `claude-code` 均校验 **22 个 MCP 工具** |
| 发布烟雾测试 | `python tests/verify_release.py` | **PASS** | 6 / 6 通过（bus / app-server / desktop writer handoff / HTTP / sync workers / upgrade） |
| 并发压力与重开验证 | `python tests/acceptance_stress.py` | **PASS** | 20 轮并发（5 并发），120 jobs、60 sessions、`reopen_verified=true` |
| 实机 DSH Web 宿主 + Cordis 插件验证 | `python tests/check_dsh.py` | **PASS** | 真实 DSH Web 宿主启动挂载、同会话续聊、模型/强度切换与新会话默认值全通 |
| 源码发布包校验 | `python package_release.py --source-only` | **PASS** | 生成 `ai-harness-mesh-1.8.0-source.zip`（106 个文件，ZIP 完整性与相对链接校验通过） |
| 实机浏览器交互与双语验收 | 隔离实例 `http://127.0.0.1:18767`（真实临时 Git 仓库 + 双隔离工作树） | **PASS** | 5 / 5 交互项通过：隔离工作树卡片与 Diff 预览、点击「采纳合并」切换「已采纳/安全回退」、真实运行「合并后运行统一测试」通过（0.23s）、中英文切换、**0 控制台错误、0 未捕获异常** |

## 2. 跨智能体两轮只读对抗性审计（DSH）闭环记录

由独立模型宿主 `dsh`（`permission_mode=read-only`，线程 `thr_576b4c3f7c61`）执行两轮严格对抗审计与复验：

### 2.1 v1.7.0 修复复验（`msg_3fef879d86e6`）：**6 / 6 全部 PASS**
- `P0-1 require_mission_actor`、`P0-2 update_claim_status`（仅人类 `adopted` + 禁自证）、`P0-3 cleanup_mission_attachments` 无界 SQL 扫描、`P1-4` 匿名互评去 `msg_id=`、`P1-6 MissionOrchestratorWorker.is_healthy()`、`P1-7 _TICK_LOCK`、`P1-9` 原子 `save_mission_policy` 均实证 **PASS**。

### 2.2 v1.8.0 首轮对抗审计（`msg_3fef879d86e6`）与二轮复验（`msg_f70d7654f7fd`）：**6 / 6 全部修复并复验 PASS**
- **P0-1 测试命令白名单**：`mesh_worktree._validate_test_argv` 仅允许受支持测试运行器（`pytest`/`ctest`/`python -m unittest|pytest|doctest`/`node --test`/`npm|pnpm|yarn|cargo|go|dotnet|mvn|gradle test`），硬拒 `powershell`、`cmd`、`python -c` 及任意非测试可执行程序。
- **P0-2 阻断 MCP `workdir` 探库与越权查询**：`_mission_repo_candidate` 对 MCP 创建的任务绝不信任未经人类挂载的 `workdir`；`bridge_worktree_status` 强制 `require_mission_actor(..., "read_worktree")` 且对 MCP 隐藏主仓库 `dirty_files`。
- **P1-3 并发锁包裹**：对 `provision`/`adopt`/`rollback`/`discard` 全部使用进程内 `_WORKTREE_LOCK` + 跨进程 `local_process_lock`。
- **P1-4 符号链接硬阻断**：`_has_symlink_component`（`os.lstat` 逐级核查）+ 补丁 `mode 120000` 兜底扫描，禁止符号链接逃逸进入主工作区。
- **P1-5 重命名/删除源路径冲突检测**：`_parse_porcelain` 完整捕获 `old_file`，`_entry_paths` 全链路参与权限范围、冲突矩阵与用户脏文件保护。
- **P1-6 真正只读查询**：`_export_worktree_patch` 使用 `TemporaryDirectory()` 内临时 `GIT_INDEX_FILE` 生成补丁与 Diff，绝不触碰成员工作树真实 Git 索引。

## 3. 明确未测范围（诚实披露）

- **Windows EXE 打包（PyInstaller）**：本轮仅执行 `--source-only` 源码归档校验，未构建新的 `AI-Harness-Mesh.exe`。
- **Playwright 自动化桌面套壳脚本（`tests/desktop_flow.cjs` / `tests/shared_browser.cjs`）**：本机未安装全局 `playwright` 包，已由内置浏览器子智能体在真实临时 Git 仓库上完成等价交互验收。
- **Codex Windows 沙箱真实落盘写入 & 其他客户端官网实装联调**：受当前账号额度与宿主策略限制未做付费实写验证；可写工作树机制已在本地真实 Git 仓库与单元测试中闭环验证，实际宿主写入仍须人类核对磁盘文件后采纳。

详见 [发布说明](RELEASE-1.8.0.md) 与 [公测清单](TESTING.md)。
