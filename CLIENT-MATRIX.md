# 2.0.0 客户端验收矩阵 · Client validation matrix

2026-12-18 至 25 日，基于 1.8.3 Windows x64 / WSL 2 Ubuntu 22.04 实机对照与 2.0.0 离线/Node.js 插件行为及 BYOK 实测验证。基础对照推理使用本机模拟模型；反重力另在用户授权的专用测试会话核对真实模型目录、桌面菜单、换模回执与监听连接；MiniMax Code（0.9.2）、Qwen Code（0.31.0）与 Kimi Code（2.11.0）另经用户授权使用自带 DeepSeek API 密钥（BYOK，仅驻留临时进程内存，未落盘）完成隔离双轮流式续聊验证。未提交真实生产项目。测试对象和可复跑入口见 [验收记录](TEST-REPORT-2.0.0.md) 和 [贡献指南](CONTRIBUTING.md)。

**实** 表示通过该项的真实客户端测试。**模** 表示只验证临时配置、模拟传输或 Mesh 侧契约。**部** 表示部分条件可用，限制见表后。**待** 表示没有足够证据。**无** 表示本版本未提供该接入方式。

Windows x64 (plus WSL 2 Ubuntu 22.04 cross-platform write checks), December 18–25, 2026. Baseline checks used local model fixtures; Antigravity was additionally verified in an authorized dedicated session, and MiniMax Code 0.9.2 / Qwen Code 0.31.0 / Kimi Code 2.11.0 passed isolated two-turn live streaming tests using user-authorized DeepSeek BYOK credentials in memory only. **实** means an actual client passed that check. **模** means a profile, simulator or Mesh-side protocol check only. **部** means partial support, **待** unverified and **无** unavailable in this integration. A registration alone does not demonstrate pickup or a live provider response.

## 客户端、配置与会话

「挂载」检查客户端能否辨认 Mesh 配置。「续聊」要求第二轮保留第一轮上下文。「自动」为 Mesh 自动领取任务。「桌面」为独立桌面窗口同步。「恢复」指模拟模型报错后清理状态并沿原会话续跑。「解除」指移除本次注册。

| 客户端及入口 | 日期 | 发现 | 挂载 | 自动 | 续聊 | 流式 | 桌面 | 恢复 | 解除 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Codex app-server 0.178.0-alpha.5 / 0.179.0 | 12/19–22 | 实 | 部 | 实 | 实 | 实 | 部 | 实 | 模 |
| Antigravity Desktop 2.42.0、agy 1.6.1 | 12/18–21 | 实 | 实 | 部 | 实 | 模 | 部 | 模 | 模 |
| DSH Web 0.3.0-rc.2，Cordis 插件 | 12/19–22 | 实 | 实 | 实 | 实 | 实 | 待 | 模 | 部 |
| DSH headless 0.3.0-rc.2，`--json` | 12/22 | 实 | 实 | 无 | 实 | 实 | 无 | 待 | 实 |
| Claude Code CLI 2.1.234、2.1.352 | 12/19–22 | 实 | 部 | 实 | 实 | 实 | 待 | 实 | 实 |
| OpenCode CLI 1.19.6、2.6.3 | 12/19–22 | 实 | 实 | 实 | 实 | 实 | 待 | 实 | 实 |
| MiniMax Code CLI 0.9.2 (`mcode`) | 12/24 | 实 | 实 | 实 | 实 | 实 | 待 | 模 | 实 |
| DS Bot 0.4.13，指定文字对话 | 12/19–22 | 实 | 实 | 部 | 实 | 部 | 待 | 实 | 部 |
| Kimi Code 2.11.0，Node CLI | 12/20–24 | 实 | 实 | 实 | 实 | 实 | 待 | 模 | 实 |
| Qwen Code 0.31.0，Node CLI | 12/20–24 | 实 | 实 | 实 | 实 | 实 | 待 | 模 | 实 |
| Gemini CLI 0.74.1 | 12/20–24 | 实 | 部 | 模 | 模 | 模 | 无 | 模 | 实 |
| VS Code 1.151.0，用户 mcp.json | 12/20–22 | 部 | 部 | 无 | 待 | 待 | 无 | 待 | 部 |
| Cursor，cursor-agent / mcp.json | 12/20–24 | 模 | 模 | 模 | 模 | 模 | 无 | 模 | 模 |
| WorkBuddy，codebuddy 2.191.6 | 12/20–24 | 模 | 模 | 模 | 模 | 模 | 无 | 模 | 模 |
| WorkBuddy AI，codebuddy-pro | 12/20–22 | 模 | 模 | 无 | 待 | 待 | 无 | 待 | 模 |
| Windsurf，mcp_config.json | 12/20–22 | 模 | 模 | 无 | 待 | 待 | 无 | 待 | 模 |
| Cline，扩展存储 | 12/20–22 | 模 | 模 | 无 | 待 | 待 | 无 | 待 | 模 |
| Roo Code，扩展存储 | 12/20–22 | 模 | 模 | 无 | 待 | 待 | 无 | 待 | 模 |
| Trae，用户 mcp.json | 12/20–22 | 模 | 模 | 无 | 待 | 待 | 无 | 待 | 模 |
| Zed，context_servers | 12/20–22 | 模 | 模 | 无 | 待 | 待 | 无 | 待 | 模 |
| Devin，mcp_config.json | 12/24 | 模 | 模 | 无 | 待 | 待 | 无 | 待 | 模 |

## 模型、输入与运行控制

「双向」指模型或强度可在宿主与 Mesh 两端改选并回读。「指导」指运行中补充、撤回与显式回报。「暂停」限后续领取。「取消」要求宿主真正停止该轮推理。通用 MCP 客户端由用户或客户端主动收发，未为它们启用后台自动接单。

| 客户端 | 目录 | 强度 | 双向 | 视觉 | 指导 | 暂停 | 用量 | 写入授权与实写 | 取消 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Codex | 实 | 实 | 部 | 实 | 实 | 实 | 部 | 部 | 实 |
| Antigravity | 部 | 部 | 部 | 待 | 模 | 模 | 无 | 无 | 待 |
| DSH Web / headless | 实 | 实 | 实 | 无 | 实 | 实 | 无 | 实 | 模 |
| Claude Code | 部 | 实 | 部 | 实 | 实 | 实 | 实 | 无 | 实 |
| OpenCode | 部 | 实 | 部 | 实 | 实 | 实 | 部 | 无 | 实 |
| MiniMax Code | 无 | 无 | 无 | 模 | 模 | 模 | 实 | 无 | 模 |
| DS Bot | 部 | 待 | 待 | 无 | 部 | 模 | 无 | 无 | 待 |
| Kimi Code | 模 | 模 | 模 | 无 | 模 | 模 | 无 | 无 | 模 |
| Qwen Code | 模 | 模 | 模 | 无 | 模 | 模 | 实 | 无 | 模 |
| Gemini CLI | 模 | 模 | 模 | 无 | 模 | 模 | 模 | 无 | 模 |
| Cursor / WorkBuddy (CodeBuddy CLI) | 模 | 模 | 模 | 无 | 模 | 模 | 模 | 无 | 模 |
| VS Code | 模 | 模 | 模 | 待 | 模 | 模 | 无 | 无 | 待 |
| WorkBuddy AI / Windsurf / Cline / Roo Code / Trae / Zed / Devin | 模 | 模 | 模 | 待 | 模 | 模 | 无 | 无 | 待 |

## 对照说明

- **Codex**　同一 app-server 的已提交选择通过读写回读；未提交的桌面草稿不可见。已通过原生 `turn/interrupt` 中止本轮推理并在原会话续跑。Windows 6 组隔离实写因未确认范围、`tool_cwd_mismatch` 或 MXC 隔离环境启动失败受阻，维持只读建议。WSL 2 Ubuntu 22.04 下 Linux Codex 0.179.0 通过单人隔离实写以及与 DSH Web 的三场景双人并行写入（`independent`、`conflict`、`exit`）。用量仅提供 `last_request` Token，单列展示不并入总量。
- **反重力**　桌面 2.42.0.0 菜单（直接 21 档 / 编排 10 档 / 执行 15 档）与官方 CLI 1.6.1 目录（23 个 ID / 21 档）已同账号对照；实测 CLI 与桌面两轮同会话续聊及 Claude/Gemini 切换，transcript 核对一致。1.8.3 修复桌面回执回读与端内指导元数据过滤；桌面全局默认写回无宿主接口。
- **DSH**　Web 0.3.0-rc.2 通过暂停、同会话互评、与 Codex 联合指导/混合附件、隔离实写、双人三场景、人工采纳和回退；**headless 0.3.0-rc.2** 已通过隔离配置档挂载、两轮同会话续聊、上下文回传与卸载互保。Desktop 仍需真机测试。**DS Bot** 0.4.13 通过两轮文字回复、重连、附件拦截与 HTTP 400 异常恢复。
- **Claude Code 与 OpenCode**　四套客户端均通过同会话两轮、强度切换、原生传图、混合附件、运行中暂停/撤回/恢复去重、用量回报（Claude Code 回报 Token 与费用，OpenCode 回报费用）、HTTP 400 异常恢复、原生子进程中止本轮推理及卸载。Claude Code 2.1.352 在未受信任目录跳过独立 MCP 检查。
- **MiniMax Code（`mcode` 0.9.2）与 Devin**　MiniMax Code 自动接单默认关闭（与 OpenCode 一致），通过官方 `@minimax-ai/code@0.9.2`（`mcode exec --input - --output-format stream-json`）+ 自带 DeepSeek 模型商配置完成隔离环境真实双轮流式续聊、真实 Token 用量入库、`~/.minimax/mcp.json`（及 `MINIMAX_DATA_DIR`）与 Skill 外科手术挂载/卸载及 25 工具 stdio 握手，并通过仿真验证只读拦截与子进程级中止本轮；Devin 官方不支持 BYOK 自定义密钥，完成隔离 `%APPDATA%\devin\mcp_config.json` / `~/.config/devin/mcp_config.json` 外科手术挂载/卸载与 25 工具真实 stdio MCP 握手（表中标 **模**）。
- **Kimi Code（2.11.0）、Qwen Code（0.31.0）、Gemini CLI（0.74.1）、CodeBuddy（2.191.6）、Cursor 及纯被动 MCP 客户端**　上述 5 类 CLI 均已升级为默认关闭、按需开启的只读 `cli_stream` 适配器（支持实时流式、同会话续接与进程树级中途取消）。其中 **Qwen Code 0.31.0**（`--approval-mode plan --output-format stream-json --include-partial-messages`）与 **Kimi Code 2.11.0**（`-p --stdin --output-format stream-json`）已通过 DeepSeek BYOK 跑通真实双轮流式续聊（Qwen 同时完成真实 Token 用量入库）；**Gemini CLI 0.74.1**（`--approval-mode plan`）与 **CodeBuddy 2.191.6**（`--permission-mode plan --tools Read,Glob,Grep --strict-mcp-config`）已核验官方二进制参数并连同 **Cursor**（`--mode=ask`）完成双轮流式/用量/中途取消仿真闭环；其余纯被动 MCP 客户端（VS Code、Windsurf、Cline、Roo Code、Trae、Zed、WorkBuddy AI、Devin）完成隔离配置挂载、25 工具 stdio 握手、卸载及安全护栏回归（表中标 **模**）。
- **输入与权限**　发送前与消息内均按接收方区分图片直传、正文内联、ZIP 选读目录路径和纯路径。路径不代表宿主已读；暂停接单、撤回和取消编排均不保证停止已经启动的宿主推理。
