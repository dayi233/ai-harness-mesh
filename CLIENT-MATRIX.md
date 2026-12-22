# 1.8.3 客户端验收矩阵 · Client validation matrix

2026-12-18 至 22 日，Windows x64 本地开发验证版（另含 WSL 2 Ubuntu 22.04 Linux 实写对照）。推理试验使用本机模拟模型；反重力另在用户授权的专用测试会话核对真实模型目录、桌面菜单、换模回执与监听连接。未提交真实项目或向其他宿主发起付费请求。测试对象和可复跑入口见 [验收记录](TEST-REPORT-1.8.3.md) 和 [贡献指南](CONTRIBUTING.md)。

**实** 表示通过该项的真实客户端测试。**模** 表示只验证临时配置、模拟传输或 Mesh 侧契约。**部** 表示部分条件可用，限制见表后。**待** 表示没有足够证据。**无** 表示本版本未提供该接入方式。

Windows x64 (plus WSL 2 Ubuntu 22.04 cross-platform write checks), December 18–22, 2026. **实** means an actual client passed that check, using a local model fixture where applicable. **模** means a profile, simulator or Mesh-side protocol check only. **部** means partial support, **待** unverified and **无** unavailable in this integration. A registration alone does not demonstrate pickup or a live provider response.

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
| DS Bot 0.4.13，指定文字对话 | 12/19–22 | 实 | 实 | 部 | 实 | 部 | 待 | 实 | 部 |
| Kimi Code 2.10.1，Node CLI | 12/20–22 | 实 | 实 | 无 | 实 | 部 | 无 | 待 | 实 |
| Qwen Code 0.30.8，Node CLI | 12/20–22 | 实 | 实 | 无 | 实 | 部 | 无 | 待 | 实 |
| Gemini CLI 0.74.1 | 12/20–22 | 实 | 部 | 无 | 待 | 待 | 无 | 待 | 实 |
| VS Code 1.151.0，用户 mcp.json | 12/20–22 | 部 | 部 | 无 | 待 | 待 | 无 | 待 | 部 |
| Cursor，用户 mcp.json | 12/20–22 | 模 | 模 | 无 | 待 | 待 | 无 | 待 | 模 |
| WorkBuddy，codebuddy | 12/20–22 | 模 | 模 | 无 | 待 | 待 | 无 | 待 | 模 |
| WorkBuddy AI，codebuddy-pro | 12/20–22 | 模 | 模 | 无 | 待 | 待 | 无 | 待 | 模 |
| Windsurf，mcp_config.json | 12/20–22 | 模 | 模 | 无 | 待 | 待 | 无 | 待 | 模 |
| Cline，扩展存储 | 12/20–22 | 模 | 模 | 无 | 待 | 待 | 无 | 待 | 模 |
| Roo Code，扩展存储 | 12/20–22 | 模 | 模 | 无 | 待 | 待 | 无 | 待 | 模 |
| Trae，用户 mcp.json | 12/20–22 | 模 | 模 | 无 | 待 | 待 | 无 | 待 | 模 |
| Zed，context_servers | 12/20–22 | 模 | 模 | 无 | 待 | 待 | 无 | 待 | 模 |

## 模型、输入与运行控制

「双向」指模型或强度可在宿主与 Mesh 两端改选并回读。「指导」指运行中补充、撤回与显式回报。「暂停」限后续领取。「取消」要求宿主真正停止该轮推理。通用 MCP 客户端由用户或客户端主动收发，未为它们启用后台自动接单。

| 客户端 | 目录 | 强度 | 双向 | 视觉 | 指导 | 暂停 | 用量 | 写入授权与实写 | 取消 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Codex | 实 | 实 | 部 | 实 | 实 | 实 | 部 | 部 | 实 |
| Antigravity | 部 | 部 | 部 | 待 | 模 | 模 | 无 | 无 | 待 |
| DSH Web / headless | 实 | 实 | 实 | 无 | 实 | 实 | 无 | 实 | 待 |
| Claude Code | 部 | 实 | 部 | 实 | 实 | 实 | 实 | 无 | 实 |
| OpenCode | 部 | 实 | 部 | 实 | 实 | 实 | 部 | 无 | 实 |
| DS Bot | 部 | 待 | 待 | 无 | 部 | 模 | 无 | 无 | 待 |
| Kimi Code | 模 | 模 | 模 | 待 | 模 | 模 | 无 | 无 | 待 |
| Qwen Code | 模 | 模 | 模 | 待 | 模 | 模 | 无 | 无 | 待 |
| Gemini CLI | 模 | 模 | 模 | 待 | 模 | 模 | 无 | 无 | 待 |
| VS Code | 模 | 模 | 模 | 待 | 模 | 模 | 无 | 无 | 待 |
| Cursor / WorkBuddy / Windsurf / Cline / Roo Code / Trae / Zed | 模 | 模 | 模 | 待 | 模 | 模 | 无 | 无 | 待 |

## 对照说明

- **Codex**　同一 app-server 的已提交选择通过读写回读；未提交的桌面草稿不可见。已通过原生 `turn/interrupt` 中止本轮推理并在原会话续跑。Windows 6 组隔离实写因未确认范围、`tool_cwd_mismatch` 或 MXC 隔离环境启动失败受阻，维持只读建议。WSL 2 Ubuntu 22.04 下 Linux Codex 0.179.0 通过单人隔离实写以及与 DSH Web 的三场景双人并行写入（`independent`、`conflict`、`exit`）。用量仅提供 `last_request` Token，单列展示不并入总量。
- **反重力**　桌面 2.42.0.0 菜单（直接 21 档 / 编排 10 档 / 执行 15 档）与官方 CLI 1.6.1 目录（23 个 ID / 21 档）已同账号对照；实测 CLI 与桌面两轮同会话续聊及 Claude/Gemini 切换，transcript 核对一致。1.8.3 修复桌面回执回读与端内指导元数据过滤；桌面全局默认写回无宿主接口。
- **DSH**　Web 0.3.0-rc.2 通过暂停、同会话互评、与 Codex 联合指导/混合附件、隔离实写、双人三场景、人工采纳和回退；**headless 0.3.0-rc.2** 已通过隔离配置档挂载、两轮同会话续聊、上下文回传与卸载互保。Desktop 仍需真机测试。**DS Bot** 0.4.13 通过两轮文字回复、重连、附件拦截与 HTTP 400 异常恢复。
- **Claude Code 与 OpenCode**　四套客户端均通过同会话两轮、强度切换、原生传图、混合附件、运行中暂停/撤回/恢复去重、用量回报（Claude Code 回报 Token 与费用，OpenCode 回报费用）、HTTP 400 异常恢复、原生子进程中止本轮推理及卸载。Claude Code 2.1.352 在未受信任目录跳过独立 MCP 检查。
- **Kimi Code、Qwen Code、Gemini CLI、VS Code 及其他 8 类客户端**　Kimi 与 Qwen 完成两轮 CLI 续聊与 MCP 握手；Gemini CLI 受目录信任限制；VS Code 1.151.0 验证官方 CLI 互保；12 类配置均通过解包 1.8.3 EXE 的重复接入、stdio 握手与卸载复测。
- **输入与权限**　发送前与消息内均按接收方区分图片直传、正文内联、ZIP 选读目录路径和纯路径。路径不代表宿主已读；暂停接单、撤回和取消编排均不保证停止已经启动的宿主推理。
