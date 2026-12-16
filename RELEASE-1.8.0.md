# AI Harness Mesh 1.8.0 发布说明

本次 1.8.0 大版本落实路线图 1.8.x 核心目标：**从只读协作迈向可控的 Git 隔离并行开发**，让获授权成员在独立工作树中分工修改、预览差异、定位行级冲突、由人类按成员选择性采纳或安全回退，并在合并后运行统一测试；同时补齐 Codex `actual_model` 回读追踪。

## 本版重点

### 1. 可控并行开发与 Git 工作树隔离（`mesh_worktree.py`）
- **权限交集与回退策略**：仅对**人类已签发章程中获得写入授权**且落于任务 Git 仓库内的成员允许创建独立工作树（`STATE_DIR/worktrees/<mission_id>/<agent_id>`，分支 `mesh/<mission_id>/<agent_id>`）；非 Git 目录或无初始提交仓库诚实回退为 `single_writer_fallback`（单一写入者 + 其余成员只读审查），绝不假装具备隔离能力。
- **保留用户原工作区未提交改动**：隔离工作树从 `HEAD` 单独检出，主工作区中用户原有的未跟踪/未提交文件全程不动；采纳合并前若检测到成员修改与用户主工作区脏文件重叠，直接硬拦截以防覆盖用户工作。
- **真 Git 冲突检测与越界拦截**：按成员展示独立 Diff、变更列表与章程范围核查；对超出 `allowed_write_paths` 或触及敏感凭据文件名的变更硬阻断采纳；利用 `git apply --check` 无落盘检测多成员并行编辑的行级合并冲突。
- **选择性采纳、拒绝、退出丢弃与精准回退**：支持按成员执行 `采纳合并 (adopt)`、`拒绝清理 (rejected)`、`标记退出 (abandoned)` 与 `安全回退 (rollback)`，未采纳修改绝不进入主工作区，回退单个成员时保留其他成员修改与用户原有未提交文件。
- **人工触发的成员测试与合并后统一测试**：支持在成员工作树或合并后的主工作区执行无 Shell 注入（`shell=False`、拦截管道/重定向元字符）的测试命令，并同步结果至任务时间线。

### 2. 严格人机边界与 22 个 MCP 工具
- 新增只读 MCP 工具 `bridge_worktree_status`（`readOnlyHint=true`，总计 **22 个 MCP 工具**），智能体可查阅隔离状态、自身工作树路径与冲突矩阵；创建/采纳/回退/丢弃工作树与执行测试命令严格限定为人类操作者通过总控制台触发。
- 控制台「代码变更审阅」页签集成模块化组件 `mesh_worktree_ui.py`，全量中英双语翻译通过静态检查。

### 3. 三端模型实际执行追踪补齐
- `codex_appserver_bridge.py` 补齐 Codex 轮次完成后主机上报 `actual_model` / `actual_effort` 落库（`model_traces`），实现 Antigravity、DSH、Codex 三端统一的模型执行可追溯闭环。

## 兼容与限制
- 数据库通过 `CREATE TABLE IF NOT EXISTS mission_worktrees` 向后兼容旧版 `bridge.db`。
- Windows 下 Codex 原生沙箱实写仍以宿主策略为准；可写目录与并行工作树均默认关闭、需人类签发章程后显式启用。
- 详见 [验收记录](TEST-REPORT-1.8.0.md) 与 [公测清单](TESTING.md)。
