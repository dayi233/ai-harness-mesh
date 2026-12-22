# AI Harness Mesh

**v1.8.3 · Windows x64 Release**　[中文](README.md) · [MITNC-1.0](LICENSE) · [Release notes](RELEASE-1.8.3.md) · [Test record](TEST-REPORT-1.8.3.md)

Give one brief to several local coding assistants. They submit proposals, review each other’s work and receive a charter that you approve. Check the lead’s reply and the actual result before accepting a mission. Mesh stores collaboration history locally. Each client may send the brief, attachments or context to its provider and incur charges.

**Validation scope.** This release passed both live real-client checks and isolated multi-environment suites: live **Codex** completed read-only replies, native mid-turn cancellation (`turn/interrupt`, zero forged replies), same-session continuation, and multi-round live **Antigravity ↔ Codex** Mesh consultation; **DSH Web** wrote, adopted and rolled back a file, while **DSH headless** passed 3-turn isolated resume with model/effort switching; **Cursor** passed live GUI MCP (23 tools) and a 2-turn `bridge_status`/`bridge_inbox` chat, and **VS Code** passed native `MCP: List Servers` startup (`Running`, 23 tools) alongside existing MCP servers; **WSL 2 Ubuntu 22.04** validated real Linux Codex + DSH Web across all three parallel-write scenarios (independent files, conflict block, and mid-turn exit blocking partial adoption). Windows Codex native writes and Antigravity global desktop default write-back remain host-bounded. See the [client matrix](CLIENT-MATRIX.md) and [test record](TEST-REPORT-1.8.3.md).

**Connection checks.** Start DSH Web or Desktop once to initialize a profile. Mesh can then detect the saved configuration while the client is closed. Automatic pickup requires a running client. If it is already open, compare the home directory, profile, console address and heartbeat in Settings. Antigravity checks the local service separately from MCP and pauses pickup on disconnection.

## Try it

**Switch languages.** The console opens in Simplified Chinese the first time. Select **EN** in the top bar for English or **中文** to switch back. The same control appears in **Settings → Connections → Language**. The browser remembers your preference at the same console address. Changing languages keeps drafts and attachments intact. Task content, responses, model IDs and some host diagnostics stay in their original language.

1. Extract the entire Windows package to a stable directory. Keep the plugin folder beside `AI-Harness-Mesh.exe` and double-click the executable. The binary is unsigned. Verify its SHA-256 before running it. For the source distribution, use Python 3.10+ and run `python app_launcher.py` from the project root. Add `--browser` for browser mode. The default URL is `http://127.0.0.1:8765`.
   For PDF previews and shared Codex sessions in the source build, run `python -m pip install pypdf==6.21.4 websocket-client==1.8.0` in the same Python environment. DOCX previews use the standard library.
2. Install and sign into the clients you want to use. Connect only those clients in the agent hub. Registration changes host configuration. Restart the relevant clients and check the registration, heartbeat and model catalog in Settings.
3. Choose manual progression and a disposable project. Ask two clients to verify a stock count starting at 32, adding 15 and removing 9, with a reverse calculation and a way to prevent double counting. Specify read-only work with no tools. Review both proposals, start peer review, choose a lead, leave write grants empty and approve.
4. Expect 47 then 38, a check back to 32 and a concrete rule such as unique transaction IDs. A reply can describe a failure. Verify the outcome before clicking acceptance.

## Client support

Native conversation support means actual proposals and follow-up reviews were returned from bound client sessions. Model controls have separate scopes. Discovery covers 18 client types. Registration, recent listener activity and a completed task are different checks.

| Client | Conversation support | Model and effort controls |
|---|---|---|
| OpenAI Codex | Native app-server sessions, streaming, native mid-turn cancellation (`turn/interrupt`) with same-session continuation, and image input. The console retains the mission session through acceptance | Client defaults, loaded bound sessions and explicitly selected shared sessions. Independent unsent desktop choices remain outside this scope |
| Google Antigravity | Sidecar with live Antigravity ↔ Codex Mesh consultation and in-window guidance sync. The CLI directory and local history are separate | Dispatch an ID or opt in to CLI default synchronization. Effort requires matching model variants. Global desktop default write-back remains host-bounded |
| DeepSeek Harness | Native Web Cordis integration plus isolated 3-turn `headless` resume with model/effort switching. Desktop requires separate checks | Host-reported defaults and session settings. Installed and development Web clients switched models against a local test provider |
| Claude Code | Read-only CLI, two-turn sessions, streaming, native mid-turn cancellation (subprocess termination + resume), HTTP 400 recovery, and image delivery tested on two versions with a local provider | User defaults and version-specific per-model effort. Environment overrides block edits. Active desktop selections stay separate |
| OpenCode | Read-only CLI. Automatic pickup is off by default. Two versions resumed a conversation, passed native mid-turn cancellation, HTTP 400 recovery, and sent native images | Explicit, enabled models in user JSON or JSONC. Mesh saves a variant per model for its own requests. Client defaults only store the model |
| DS Bot | Explicit text chat with a chosen Bot on the local API. Reconnect and HTTP 400 recovery tested on 0.4.13. Check existing host tool grants first | Does not modify model or effort. Cordis registration and dedicated chat are independent |
| Cursor and VS Code | Live GUI MCP verified: Cursor loaded 23 tools green and completed a 2-turn `bridge_status`/`bridge_inbox` chat; VS Code started `harness_bridge` natively (`Running`, 23 tools) alongside existing MCP servers | Manual MCP pickup; model selection remains managed by each IDE |
| Kimi Code and Qwen Code | Native CLI sessions retained context across two local model turns. Both requested MCP initialization and tools/list | Manual pickup in Mesh. Automatic delivery and live model settings remain unverified |
| Gemini CLI | Listed the registration but disabled the server in an untrusted folder | No model call |
| WorkBuddy, WorkBuddy AI, Windsurf, Cline, Roo Code, Trae and Zed | Tested profile edits, generated server commands and removal with temporary profiles | Host sessions remain unverified |

## Model settings

- The scope below the model and effort controls identifies which setting you are editing. A session acknowledgement, a selected option and an execution report carry different information. Missing values remain unconfirmed.
- Open the Codex advanced settings to choose an explicitly loaded session on the same service. Reloading the same tab rechecks that ID. If it is no longer available, choose another session or explicitly return to defaults. The optional source integration uses `websocket-client==1.8.0`.
- Check the DSH plugin in advanced settings and restart the Web host after updating. The normal card offers an update when the plugin check reports a problem.
- Antigravity has separate switches for reply sync and active dispatch. You can specify a model ID or link the standalone CLI preference. Mesh refreshes the catalog before writing the default and verifies the saved value. Refresh after account or configuration changes. When dispatch is unavailable, confirm whether to queue a request. Verify the independent desktop selection in the host. See [adapter notes](ADAPTERS.md).

## Review code changes

1. Use a trusted Git repository with an initial commit. Mount it as a write candidate and add a separate read-only reference directory. Keep an unrelated uncommitted file to check preservation.
2. Approve an existing directory for each writer in the charter. Open the changes tab and create a worktree for each member. Confirm the exact directory and dispatch separately. Creating a worktree does not invoke a model. Each DSH session supports one approved directory. Other hosts without controlled dispatch require manual edits in the worktree.
3. Review file lists, conflicts and diffs before applying a change. A change since preview requires a fresh review. Test results are linked to the reviewed content. Tests run project code locally. Run only trusted commands and projects.
4. Apply one member’s changes at a time and test the main checkout. File verification checks for a nonempty file and compares read-only folder snapshots. Review contents yourself. Finish pending work and decide how to handle outstanding changes before accepting the mission. Rollback checks that the reverse patch can be applied. Discard removes the member checkout and temporary branch.
   Standard `unittest` and `pytest` runs must show a real pass. Help, collection only, zero tests, a fully skipped run or a missing summary cannot satisfy this check. Inspect the host report when a sandbox fails or a writing turn produces no reviewable change.
5. Without Git or an initial commit, only one member keeps a write grant, with preference for the lead. Windows Codex writes remain experimental. Start with read-only tasks and verify the actual files before any retry.

## Collaboration features

- Choose a single member, quick review or full team. Server-side progression continues while the local service runs, even if you close the browser tab. Write grants and final acceptance require a person. Review can pause for long replies or unavailable participants.
- Compare independent proposals and optional anonymous reviews. Track evidence, separate findings and decisions, link two opposing claims with expandable source text and verification steps, isolate unsent drafts per mission, and guard concurrent claim updates with `expected_updated_at`. Failed or interrupted worktree dispatches cannot be adopted directly. A replacement receives the current mission’s handoff. Retries check for active work and late replies.
- The 23 MCP tools include read-only team/effort suggestions and worktree status. The console handles creation, write dispatch, applying changes, rollback and tests.
- Pause future pickups for one, several or all mission members, or natively cancel an in-flight turn from the live stream card (`POST /api/thread/<tid>/cancel-turn`: Codex `turn/interrupt`, Claude Code / OpenCode subprocess stop, zero forged replies, same-session continuation; upstream charges remain governed by providers). You can quote a message or brief, preview the excerpt, send to selected members and withdraw an unclaimed follow-up. Acknowledgment, a reply and explicit reports of application are separate events. Members can report application now, deferral or non-application.
- Open **Evidence & claims → Compare missions** and choose up to two other runs of the same task. The table reads their metrics without sending answers to participants. Refresh active runs manually. Closing the dialog clears your selections.
- Elapsed time includes waiting. Per-job durations are cumulative. A group follow-up counts as one submission and several messages. A dash indicates missing grouping information in an old record. Reported turn tokens/costs from Claude Code and OpenCode are aggregated transparently (marking partial coverage when some requests lack reports), Codex last-request tokens are listed separately, and missing telemetry stays unknown. Check for duplicate claims before interpreting counts of verified or adopted findings.
- Up to six nonempty files may total 12 MiB. Compatible Codex, Claude Code and OpenCode models can receive images. Preview UTF-8 text, code or logs up to 32 KiB in total. Select up to 12 PDF pages or extract visible DOCX body text. When sending the confirmed text excerpt, the original document stays local. Image-only PDFs need manual transcription. Encrypted files and unsupported structures are rejected for extraction. DS Bot chat accepts text only. ZIP selection supports 500 entries and 48 MiB expanded. Pending and shared files survive cleanup. Conversation text remains in history.
- Preview a team suggestion based on selected members, readiness and task needs. Apply it to an editable draft. Request counts cover proposals, peer review and lead handoff. Token usage and cost remain unknown without host reports.

## Upgrades and feedback

Close older instances and back up host settings and `~/.ai-harness-bridge`. Update registrations after moving files. Keep local databases, original logs, private screenshots, host backups and attachments out of issues and commits.

Use `db-info` for a read-only check, `db-backup` to save committed data including WAL and `db-restore` to verify a snapshot into a new inactive file. Keep attachments, worktrees, native sessions and client settings separately. See the [recovery guide](RECOVERY.md).

Help test DSH Desktop, other Antigravity models, Codex shared sessions and clients awaiting native validation. File a compatibility report or bug in GitHub Issues with versions, steps, expected and observed results, and reproducibility. Share only reviewed and redacted diagnostics. [Test guide](TESTING.md) · [Privacy](SECURITY.md)

## Roadmap

- **1.8.x** — Verify Windows Codex writes and limits. Check DSH Desktop and Antigravity catalog accuracy across profiles.
- **1.9.x** — Collect longer runs, upgrade and rollback evidence, and more native client results.
- **2.0** — Evaluate stability, migrations and support on other platforms.

## Acknowledgements

Magpie informed the design of client discovery and onboarding. Open-source Harness architectures helped shape the requirements for task planning, collaboration and handoff.

[Contributing](CONTRIBUTING.md) · [Third-party notices](THIRD_PARTY_NOTICES.md) · [MITNC-1.0 License](LICENSE)
