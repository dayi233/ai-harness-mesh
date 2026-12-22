# AI Harness Mesh 1.8.3

Windows x64 正式发布版 · 2026-12-22 · MITNC-1.0 · 未签名（请核对 `SHA256SUMS.txt`）

[使用说明](README.md) · [English](README_EN.md) · [验收记录](TEST-REPORT-1.8.3.md) · [测试清单](TESTING.md) · [客户端矩阵](CLIENT-MATRIX.md) · [恢复指南](RECOVERY.md)

## 1.8.3 新增与修订（相对 1.8.2）

- **反重力实际模型回读与端内指导清洗**　新增 `mesh_agy_turns.py`，按端内会话实际回执区分桌面会话最近执行与 Mesh 派发最近执行，展示桌面回执与 CLI 目录的同名对照；过滤端内手动指导携带的 `<ADDITIONAL_METADATA>` / `<USER_SETTINGS_CHANGE>` 宿主元数据，避免重复写回或污染对话。桌面全局默认值写回仍受宿主接口边界限制。
- **宿主用量与费用归集**　新增 `mesh_usage.py` 与 `usage_reports` 表，记录 Claude Code、OpenCode 按轮回报的 Token 与费用，以及 Codex 仅末次调用的 `last_request` Token（单列，不并入整轮总量）。部分上报时显式标注已上报请求数，未上报保留未知，不估算价格。任务详情与「对比任务」同步展示。
- **分阶段强度建议与分工预览一致化**　新增 `mesh_advice.py`，控制台与 MCP `bridge_suggest_team` 均基于近期核实的宿主可用档位给出提案、互评、主责汇总的可编辑强度建议，仅写入任务草稿，不修改宿主默认设置；额度受限或目录过期时自动回退沿用宿主设置。
- **争议双方原文核验与并发防覆盖**　新增 `mission_disputes` 表，支持在控制台与 MCP `bridge_manage_claims` 将同一任务内两条不同结论关联为争议双方，并排展示双方结论、核验理由、可展开原文与最小验证步骤；切换任务时隔离未提交的结论与账本草稿，控制台与 MCP 更新分结论均支持 `expected_updated_at` 乐观锁防覆盖。
- **按成员细分附件传递方式**　在发送草稿与消息记录中逐成员标注直传图片（区分适配器支持与当前模型声明支持）、正文内联、ZIP 选读目录路径或仅传本机路径，并明确提示路径不代表宿主已读以及需要手动领取的成员。
- **运行中原生中止本轮推理**　新增 `POST /api/thread/<tid>/cancel-turn` 与流式回复卡片「中止本轮」按钮：Codex 通过原生 `turn/interrupt` 请求宿主中断并核对 `interrupted` 回执；Claude Code 与 OpenCode 终止本机 CLI 子进程并清理 `live_streams`，保留原会话供后续续跑；暂不支持从 Mesh 中止的宿主（反重力、DSH、DS Bot 等）明确提示在原客户端核对，并始终提示上游已产生计费以服务商为准。
- **工作树失败派单防半成品采纳与 Codex 诊断细分**　修复工作树上次派单处于 `failed` 状态时仍可能允许采纳半成品的问题（`can_adopt` 置假且 `adopt_worktree` 拒绝采纳，要求重新派发或放弃清理）；Codex 隔离写入新增 `tool_cwd_mismatch` 诊断分类，并收窄 `thread/start` 的 `projectId` 重试条件、禁止对断线未确认的写 RPC 自动重放。

## 延续的 1.8.2 核心能力

- **本机连接与配置档**　反重力侧栏直连回环 HTTP，宿主失联自动暂停接单；DSH 分开识别 Web、Desktop、headless 与自定义配置档。
- **运行中指导与控制**　支持单人、指定多人与整组补充，按成员暂停/恢复后续接单，撤回未认领消息；区分已读、已回复与通过 `bridge_reply` 明确回报的本轮已采用 / 延后 / 未采用。暂停后续接单不会停止宿主正在进行的推理。
- **附件与文档提取**　支持图片、ZIP 选读、UTF-8 文本/日志内联、PDF 按页预览（最多 12 页）与 DOCX 可见正文提取；选择只发提取文字时原文档不传给成员。
- **测试门禁、迁移与重复启动**　`unittest` / `pytest` 拒绝帮助、仅收集、零用例与全跳过伪成功；支持 `db-info` / `db-backup` / `db-restore` 及 1.5.0 / 1.8.0 / 1.8.1 / 1.8.2 到 1.8.3 的迁移与还原；同目录重复启动直连已有服务。

## 试用与升级

先将用户资料、宿主配置与 `~/.ai-harness-bridge` 备份到本机私有位置。退出旧控制台后完整解压 Windows 包，核对 `SHA256SUMS.txt`，保留插件和许可文件。不同版本不要同时使用同一状态目录。首次试用建议从 [README](README.md) 的只读样例开始；涉及写入时先审阅目录授权与测试命令。
