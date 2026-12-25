# 客户端适配说明

## 判断是否接通

按顺序检查「已识别 → 已挂载 → 近期监听在线 → 测试消息收到真实回复」。安装痕迹只用于发现。配置检查核对文件和启动参数，无法证明模型有额度。测试请使用已登录的临时会话，记录客户端版本与模式。

分项结论、实测版本和未验证能力见[20 个客户端的验收矩阵](CLIENT-MATRIX.md)。发现安装、识别注册、MCP 初始化、读取工具列表、领取任务和拿到最终回执分别有独立证据。确认接入前请核对目标路径，尤其是多个配置档并存的情况。

### Codex

- Mesh 通过 app-server 请求模型列表、当前值和支持的推理档位。用户默认设置与会话设置分开处理。默认值影响新会话。配置档、环境变量和宿主规则可能改变有效值。
- 在「设置与运行态 → 连接与监听 → Codex → 高级设置与诊断」连接共享会话。两端需要连接同一运行中的服务。当前标签页只记住手动选择的会话 ID，刷新后重新核验。状态失效时，手动选择其他会话或切回默认值。源码模式安装 `python -m pip install websocket-client==1.8.0`。
- 共享模式可以核对宿主已提交的选择。独立桌面未提交的草稿、自动判断当前前台会话和未公开的选择器不在同步范围内。
- 任务期间保留原会话。桌面或另一个客户端占用写入权时，Mesh 有限重试并保留绑定。请勿在原会话仍工作时重复派单。
- Windows 实写为实验功能。签发工作树时同时核对工作目录、获准路径和宿主补充的可写根目录。若客户端没有确认范围、拒绝访问、隔离环境启动失败或未产生本轮可审阅改动，控制台保留原因并阻止成功验收。本机测试仍建议只读。不要为了通过样例提升权限或关闭隔离。
- 挂载任务中，若本轮工具明确报告访问被拒，或模型按约定报告未完成写入，Mesh 会记录执行失败。检查原会话和已写入文件后再手动重试。其他自然语言回复仍需人工核实。

### DSH

1. 先初始化 Web 或 Desktop 配置档。在 Mesh 中接入，旧用户选择「更新 DSH 插件」，然后重启相应宿主。headless 只检查 MCP 注册。
2. 流式插件读取宿主提供的模型和强度。冷启动可能超过半分钟。已连接后 25 秒未收到有效目录时，界面将其视为过期。默认值和当前会话分开回读。
3. 旧配置经 YAML 编辑器改写时，Mesh 只在能定位原有结束标记和完整托管结构时恢复缺失的起始标记。无法判断归属时请人工核对。保留原来的禁用开关。
4. 常规派单默认只读。Git 任务签发授权后，用户从「代码变更审阅」单独派发到工作树。插件核对宿主提供的目录和权限预设。若原会话的目录不同，将新建执行会话。任务完成后先恢复只读，随后报告结果。缺少对应能力的旧插件会提示升级。
5. 本轮只验证了 DSH Web 0.3.0-rc.2 的单目录写入，模型服务由本地模拟。多个配置档同时运行时，先用一个 Web 实例验收。核对端口、当前配置档、宿主权限和文件。

### Antigravity

进入「连接与监听」，按需开启自动同步，在「高级设置与诊断」选择是否主动派发。仅同步时可留言或明确同意等待人工领取。可选独立命令行客户端报告的模型、历史条目或手动填写完整 ID。模型 ID 可以包含档位。选择「宿主默认」恢复跟随本次派发的宿主行为。历史 ID 可能已失效，请核对每轮回执中的实际 ID。

桌面侧栏使用 `agentapi`。可选独立客户端 `agy` 提供单独的目录和偏好来源。若不在常规安装路径，可在 Mesh 配置 `~/.ai-harness-bridge/config.json` 的已有对象中设置 `agy_cli_exe`，值为可信客户端的绝对路径。也可给相关进程设置 `ANTIGRAVITY_CLI_EXE`。修改前请保留原配置，重启需读取该路径的程序。不要在配置里放密码、验证码或 API 密钥。

Mesh 读取 `agy login --status` 和 `agy models`，对账号、配置和可执行文件的变化使缓存失效。未登录、目录过期、账号无法确认和读取失败分别提示。仅在确认身份并有实时目录时才允许写回联动选项。历史或过期条目不能当作当前可用性的保证。保存前刷新并比对原值，保存后回读 `~/.gemini/antigravity-cli/settings.json`。CLI 默认值、桌面默认值和宿主这一轮的报告分别核对。联动读取失败时先保留待派消息，不自动换模型。参考 [CLI 无界面运行说明](https://antigravity.google/docs/cli/headless/) 与 [设置格式](https://antigravity.google/schemas/v1/settings.json)。

侧栏监听器优先处理在途请求。宿主仍在运行时，即使出现错误记录也等待最终结果，不将失败尝试的半截文本作为最终回复。宿主明确报告失败、取消、额度受限或长时间空闲无结果时，请核对原会话后决定是否重试。反重力未提供本集成可用的逐轮沙箱控制，使用前请核实客户端的真实权限。

### Claude Code、OpenCode、MiniMax Code 与 DS Bot

- Claude Code 通过只读 CLI 接单。其命令只开放读取、目录匹配和检索工具，使用独立的 MCP 配置范围。请在实际项目下运行 `claude mcp list`。若出现 `Not checked` 和目录信任提示，先确认项目来源。不要为了验证接入而信任未知目录。
- OpenCode 自动领取默认关闭。1.x 和 2.x 使用不同的配置结构，模型及档位来自已启用的配置。更新时保留 JSONC 注释，模型只读派发与 MCP 状态分开验证。
- MiniMax Code（`mcode`，官方包 `@minimax-ai/code`）自动领取默认关闭，支持通过 `mcode exec --input - --output-format stream-json` 执行只读实时流式接单、`--session` 同会话续聊、子进程级中止本轮推理、`--file` 原生传图及按轮 Token 用量采集；MCP 与 Skill 挂载至 `~/.minimax/mcp.json`（或绝对路径 `MINIMAX_DATA_DIR/mcp.json`）与 `~/.minimax/skills/harness-bridge/SKILL.md`，可通过 `mcode provider add` 接入自定义模型商（BYOK）。
- DS Bot 只向用户指定的原生对话投递文字。重连后核对绑定。全局窗口、其他对话和模型默认值没有随这次验证一起覆盖。

### 通用 MCP 接入

- Devin（CLI / Desktop）在 Windows 读取 `%APPDATA%\devin\mcp_config.json`，在 macOS / Linux 读取 `~/.config/devin/mcp_config.json` 下的 `mcpServers`，采用通用只读/手动 MCP 接入。

- Kimi Code 2.x 默认读取 `~/.kimi-code/mcp.json`，`KIMI_CODE_HOME` 可指定用户目录。旧版 `.kimi` 不自动迁移或清空。保留旧注册时，请先在原客户端核对再决定是否移除。见 [Kimi MCP 配置](https://github.com/MoonshotAI/kimi-code/blob/main/docs/en/customization/mcp.md)。
- Gemini CLI 读取 `~/.gemini/settings.json`。指定 `GEMINI_CLI_HOME` 时，配置在该根目录的 `.gemini` 下。执行 `gemini mcp list` 核对目录信任和挂载。见 [Gemini CLI 配置](https://geminicli.com/docs/get-started/configuration-v1/)。
- Qwen Code 读取 `~/.qwen/settings.json` 的 `mcpServers`，可用 `qwen mcp list` 核对。见 [Qwen Code MCP 说明](https://qwenlm.github.io/qwen-code-docs/en/users/features/mcp/)。
- Zed 兼容已有嵌套命令，重新接入时会写为 `context_servers` 下的 `command`、`args` 和 `env`。见 [Zed 设置](https://zed.dev/docs/reference/all-settings)。Cline 首次接入不自动授予工具审批权限。
- 断开通用接入时只移除本安装目录的注册。对随附的 `SKILL.md`，仅清理可确认由本安装生成且没有编辑过的文件。旧版无标记、手动编辑、链接或其他安装的技能保留，界面给出提示，同目录的其他文件不会随同删除。

## 新增客户端

源码中的 `agent_discovery.py` 管理发现与接入，`mesh_native.py` 负责目录和回读，`mesh_host_adapter.py` 提供宿主适配器，`mesh_acp.py` 封装已有的 ACP 会话。宿主自行提供已授权连接、会话和变更通知。同一 agent ID 避免启动多个接单程序。

```python
from mesh_acp import AcpSession
from mesh_host_adapter import ModelAdapter

session = AcpSession(rpc, session_id, config_options)
adapter = ModelAdapter.from_acp(agent_id, port, agent_token, session)
```

这是宿主侧接线片段。使用已有连接的参数，勿在代码里写入实际授权值。宿主接到 `session/update` 时调用 `session.notify(params)`。在独立工作线程定期调用 `adapter.tick()`，离开当前会话时销毁对应适配器。

如需收发消息，宿主实现 `open_session(message)` 和 `respond(sid, message, emit)`，先调用 `adapter.handshake()` 声明 Protocol v2.0 能力与版本，再串行调用 `adapter.deliver(open_session, respond, on_cancel=...)`。支持传入 `outbox_path` 将待重传回复原子持久化到磁盘。用 `emit` 更新当前全文，返回最终文本。端内指导可用 `adapter.guidance(thread, sid, text)` 回传；ACP 会话另提供 `negotiate_version()` 与 `session.cancel()`。宿主仍需处理自身断线恢复、授权和工作目录。

适配器自测命令：在源码或打包环境执行 `python bridge_cli.py adapter-selftest --agent <id>`（或省略 `--agent` 检验全部 20 端），零计费验证 Protocol v2 协商、插件版本漂移检测、25 工具 MCP stdio 握手及 `ModelAdapter` / `AcpSession` 回环契约。

测试示例见源码中的 `tests/test_hosts.py`、`tests/test_acp.py` 和 `tests/test_compat_matrix.py`。提交适配器时附上真实宿主验证范围。仅模拟通过的接口归类为协议测试。

[返回首页](README.md) · [测试清单](TESTING.md)
