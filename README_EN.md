# AI Harness Mesh

**v1.8.0 · Windows x64 public beta**　[中文](README.md) · [MIT](LICENSE) · [Release notes](RELEASE-1.8.0.md) · [Test record](TEST-REPORT-1.8.0.md)

Give one brief to several local coding assistants. They submit proposals, review each other’s work and receive a charter that you approve. Check the lead’s reply and the actual result before accepting a mission. Mesh stores collaboration history locally. Each client may send the brief, attachments or context to its provider and incur charges.

## Try it

**Switch languages.** The console opens in Simplified Chinese the first time. Select **EN** in the top bar for English or **中文** to switch back. The same control appears in **Settings → Connections → Language**. The browser remembers your preference at the same console address. Changing languages keeps drafts and attachments intact. Task content, responses, model IDs and some host diagnostics stay in their original language.

1. Extract the entire Windows package to a stable directory. Keep the plugin folder beside `AI-Harness-Mesh.exe` and double-click the executable. The binary is unsigned. Verify its SHA-256 before running it. For the source distribution, use Python 3.10+ and run `python app_launcher.py` from the project root. Add `--browser` for browser mode. The default URL is `http://127.0.0.1:8765`.
2. Install and sign into the clients you want to use. Connect only those clients in the agent hub. Registration changes host configuration. Restart the relevant clients and check the registration, heartbeat and model catalog in Settings.
3. Choose manual progression and a disposable project. Ask two clients to verify a stock count starting at 32, adding 15 and removing 9, with a reverse calculation and a way to prevent double counting. Specify read-only work with no tools. Review both proposals, start peer review, choose a lead, leave write grants empty and approve.
4. Expect 47 then 38, a check back to 32 and a concrete rule such as unique transaction IDs. A reply can describe a failure. Verify the outcome before clicking acceptance.

## Client support

Native conversation support means actual proposals and follow-up reviews were returned from bound client sessions. Model controls have separate scopes. Discovery covers 18 client types. Registration, recent listener activity and a completed task are different checks.

| Client | Conversation support | Model and effort controls |
|---|---|---|
| OpenAI Codex | Native app-server sessions, streaming and image input. The console retains the mission session through acceptance | Client defaults, loaded bound sessions and explicitly selected shared sessions. Independent unsent desktop choices remain outside this scope |
| Google Antigravity | Native sidecar. A Claude model completed a real three-client mission | Explicit dispatch model ID with actual model readback. No complete catalog, independent effort selector or desktop-default writeback |
| DeepSeek Harness | Native Web Cordis integration. Desktop and headless require separate checks | Host-reported defaults and session settings. Installed and development Web clients switched models against a local test provider. A separate live task used a real provider |
| Claude Code | Partial read-only CLI integration, awaiting live multi-turn validation | CLI catalog and user settings, subject to environment overrides |
| OpenCode | Partial integration, awaiting native chat validation | Explicit provider models in user JSON and the global default. No JSONC, session or effort control |
| DS Bot | Requires a compatible Cordis host. Live acceptance pending | Depends on host reports and acknowledgements |
| Cursor, VS Code, CodeBuddy, CodeBuddy Pro, Gemini CLI, Windsurf, Cline, Roo Code, Trae, Zed, Kimi Code, Qwen Code | Discovery and simulated protocol tests. MCP-only clients require in-client handling | Real-time controls require host adapters and per-client validation |

Select a client under Settings to see the scope below its controls. Set up Codex shared sessions on the same running service and the same loaded thread. Install `websocket-client==1.8.0` for this optional source feature. For DSH, refresh older plugins and restart the host. For Antigravity enable both sync and dispatch, then select a previously observed ID or enter one your account supports. The live test used `claude-opus-5-5-medium`. The host determines availability. See [adapter notes](ADAPTERS.md).

**Known Windows limitation** — Codex acknowledged the approved directory and workspace write mode in the live check, but the host denied file creation. Start with a read-only mission. Directory writes remain experimental. Check the actual files before accepting a result or retrying a failed handoff.

## Available in 1.8.0

- **Controlled parallel development via isolated Git worktrees (`mesh_worktree.py` & `mesh_worktree_ui.py`):** Provisions per-member Git worktrees strictly from the intersection of user-approved charter write grants, RW mounts, and the mission's Git repository while keeping the user's original uncommitted edits untouched. Automatically falls back to `single_writer_fallback` when a directory is not a Git repository or has no initial commit.
- **Real Git conflict matrix, selective adoption, safe rollback & unified testing:** Detects file-level and line-level merge conflicts with zero disk mutation (`git apply --check`), blocks out-of-scope edits, credential files, and overlaps with dirty main-repo files, supports selective adopt / reject / abandon / reversible rollback, and runs human-triggered bounded tests (`shell=False`) inside member worktrees or the merged main repository.
- **22 MCP tools & Codex execution trace:** Added read-only `bridge_worktree_status` (keeping all worktree mutations strictly human-only in the Console UI) and wired host-reported `actual_model` / `actual_effort` recording in `codex_appserver_bridge.py`.

## Previously in 1.7.0

- **Backend mission orchestrator & workflow depth (1.6.x):** Mission policies (`single`, `quick_review`, `full_team`), presets (`quick_review`, `deep_review`, `cost_saving`), and a background `MissionOrchestratorWorker` advance authorized read-only phases even when no console tab is open, while pausing on write candidates/RW mounts or reply-length overflow and never auto-resolving missions.
- **Evidence-first collaboration & per-claim review (1.7.x):** Optional anonymous peer review (`方案 A/B/C` in prompts while preserving real authors on the bus), per-claim review board (`pending`, `verified`, `adopted`, `rejected`, `unreproducible`; majority vote never counts as verification), mission-scoped shared ledger automatically injected into replacement handoffs with zero cross-mission leakage, follow-up directive stage indicators (`queued` vs `next_turn`), honest local metrics (`token_usage="unknown"` when unreported), pre-send recipient/data-scope disclosure, and per-mission local attachment cleanup.
- **Expanded MCP mission tools (21 total):** Added `bridge_create_mission`, `bridge_dispatch_mission`, `bridge_mission_progress`, `bridge_cancel_mission`, `bridge_request_acceptance`, and `bridge_manage_claims` with strict read-only creation and human-only final acceptance invariants.
- **Modularized console frontend:** Extracted `mesh_ui_styles.py` and `mesh_collab_ui.py` from `bridge_gui.py`.

## Previously in 1.6.0

- **Unified readiness & three-layer tracking (1.5.1):** The console UI and MCP server share one 6-state readiness evaluator (Ready / Busy / Sync only / Starting / Needs attention / Unconfirmed) and surface pre-dispatch reasons (such as Antigravity sync-only mode). Query separated Message, Job, and Artifact layers by `job_id` or `message_id` via `/api/track` or `bridge_query_status`.
- **Error taxonomy, timing breakdown & safe recovery (1.5.2):** Categorizes quota exhaustion, rate limits, busy sessions, host write denials, network interruptions, cold starts, and stalls; separates queue, first-response, stall, and total duration; blocks duplicate dispatch while claims or streams are active; distinguishes stopped dispatch from host stop confirmation; adds isolated RO/RW disk delivery verification with redacted evidence export.
- **Simplified settings cards & 4-layer model verification (1.6.0):** Daily cards focus on connection, readiness, model/effort, and auto-sync while folding paths, heartbeats, and raw IDs into an expandable Advanced section. Hides the DSH plugin update button when healthy. Adds optional `agy models` discovery, lossless effort handling, scope/readback labels, and mismatch notices.
- **DSH 0.3+ Cordis compatibility:** Populates `id` on user messages and adapts to `installModelSelectionFn` arity.

- Switch between English and Simplified Chinese in the agent hub, mission editor, chat, charter, settings and audit views. The translations ship with the application. Switching languages makes no calls to a model or translation service.
- Parallel proposals, optional reviews, per-member roles and grants, human acceptance, replacement, retry, cancellation and local diagnostics. Automatic progression needs an open console page.
- Send follow-ups to one member or the confirmed team. Withdraw an unclaimed directive. Work already running in a client may continue after cancellation.
- Add existing directories as RO references or RW candidates. RW requires manual authorization for each member. Mounting shares local paths. Effective permissions depend on the host and its runtime policy.
- Paste or drop up to six files totaling 12 MiB. Compatible Codex models receive image input. Other attachments use local paths. Preview ZIP archives and select entries, up to 500 entries and 48 MiB expanded. Leaving the selection empty sends the archive path.

## Upgrades and feedback

Close older instances and back up host settings and `~/.ai-harness-bridge`. Update registrations after moving files. Keep local databases, original logs, private screenshots, host backups and attachments out of issues and commits.

Help test DSH Desktop, other Antigravity models, Codex shared sessions and clients awaiting native validation. File a compatibility report or bug in GitHub Issues with versions, steps, expected and observed results, and reproducibility. Share only reviewed and redacted diagnostics. [Test guide](TESTING.md) · [Privacy](SECURITY.md)

## Roadmap

- **1.5.x** — Compatibility fixes, recovery after restarts and interrupted model responses.
- **1.6.x** — Live validation of Claude Code, OpenCode and DS Bot, including model readback and session continuity.
- **1.7.x** — Additional host adapters, ACP, multimodal input and workspace permissions.
- **2.0** — Stability review covering longer runs, upgrades and additional operating systems.

These are plans. The client table above describes the current release.

## Acknowledgements

Magpie informed the design of client discovery and onboarding. Open-source Harness architectures helped shape the requirements for task planning, collaboration and handoff.

[Contributing](CONTRIBUTING.md) · [Third-party notices](THIRD_PARTY_NOTICES.md) · [License](LICENSE)
