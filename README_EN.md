# AI Harness Mesh

**v2.0.1 · Cross-Platform Multi-Agent Collaboration Console**

[中文](README.md) · [MIT](LICENSE) · [Release Notes](RELEASE-2.0.1.md) · [Test Record](TEST-REPORT-2.0.1.md) · [Client Matrix](CLIENT-MATRIX.md) · [Test Guide](TESTING.md) · [Security](SECURITY.md)

Give one brief to multiple local AI coding assistants so they can analyze independently, cross-review, or develop in isolated Git worktrees using their own native accounts, tools, and sessions—while you verify evidence, approve write scopes, and accept deliverables from one local console. Mesh stores orchestration state locally in SQLite WAL; connected clients may send prompts or attachments to their respective model providers and incur charges.

![AI Harness Mesh Core Collaboration Console](docs/screenshots/console-mission.png)

> **Quick Navigation**
> - [1. Interface Preview](#1-interface-preview) ([Console & Quick Switcher](#11-collaboration-console--quick-model-switcher) · [20-Client Hub](#12-20-client-discovery--one-click-onboarding) · [Workflows & Arbitration](#13-v20-workflows-per-claim-review--arbitration) · [Settings & Diagnostics](#14-settings-drawer-protocol-v2--diagnostic-bundles))
> - [2. Quick Start](#2-quick-start) ([Launch Options](#21-launch-options) · [Four-Step Walkthrough](#22-four-step-first-mission) · [Language Switch](#23-bilingual-ui-switch))
> - [3. Client Support & Model Controls](#3-client-support--model-controls) ([20-Client Support Tiers](#31-20-client-support-overview) · [Model & Effort Scopes](#32-model--effort-control-scopes))
> - [4. Core Features (Categorized)](#4-core-features-categorized) ([6 Workflow Modes](#41-six-workflow-modes--background-orchestrator) · [Readiness & Mid-Turn Control](#42-unified-readiness-native-cancel--in-flight-guidance) · [Evidence & Cost Comparison](#43-evidence-arbitration--cost-comparison) · [Mounts, Attachments & Worktrees](#44-folder-mounts-attachments--git-worktree-isolation) · [Protocol v2 & MCP](#45-protocol-v2--25-tool-mcp))
> - [5. Upgrades, Validation Scope & Roadmap](#5-upgrades-validation-scope--roadmap) ([Upgrades, Update Alerts & Rollback](#51-upgrades-optional-update-alerts--database-recovery) · [Validation Scope & Roadmap](#52-validation-scope--roadmap) · [Feedback & License](#53-feedback-acknowledgements--license))

---

## 1. Interface Preview

### 1.1 Collaboration Console & Quick Model Switcher

Inspect threaded replies, phase progress, and pre-dispatch readiness checks in one workspace. Selecting a recipient exposes its model/effort controls directly under the composer—including Antigravity's official public tier aliases (`pro` / `flash` / `flash_lite`) and pinned favorite model IDs—without opening the settings drawer.

*(Shown in hero screenshot above)*

### 1.2 20-Client Discovery & One-Click Onboarding

Automatically scans 20 local AI coding clients and performs surgical MCP/plugin/skill mounting and clean uninstall without overwriting unrelated user settings.

![Local Agent Hub](docs/screenshots/agent-hub.png)

### 1.3 v2.0 Workflows, Per-Claim Review & Arbitration

The **Evidence & Claims** tab brings together honest run metrics, cross-mission comparison, **v2.0 customizable pipeline stages / master-slave read-only subtasks**, and **side-by-side dispute comparison with independent read-only arbitration** (majority vote never replaces verification).

![Metrics and v2.0 Pipeline Stages & Subtasks](docs/screenshots/evidence-workflows.png)

![Per-Claim Verification and Dispute Arbitration](docs/screenshots/dispute-arbitration.png)

### 1.4 Settings Drawer, Protocol v2 & Diagnostic Bundles

Daily controls stay compact; expanding **Advanced settings & diagnostics** reveals probe paths, live heartbeats, **Protocol v2 capability badges**, runtime plugin version drift alerts, and one-click redacted JSON or `.zip` diagnostic bundle export.

![Settings Drawer and Protocol v2 Capabilities](docs/screenshots/settings-diagnostics.png)

---

## 2. Quick Start

### 2.1 Launch Options

| Mode | Steps | Optional Dependencies |
|---|---|---|
| **Windows Standalone Package** | Verify `SHA256SUMS.txt` & `SHA256SUMS.txt.sig`, extract `ai-harness-mesh-2.0.1-windows-x64.zip` keeping `dsh-plugin-harness-bridge/` beside the exe, and double-click `AI-Harness-Mesh.exe` | No Python required (no Authenticode binary signature; verified via Ed25519 manifest signature) |
| **Cross-Platform Source** | Run `python app_launcher.py` (or `--browser`) with Python 3.10+ from the repo root; default URL `http://127.0.0.1:8765` | For PDF text preview, accelerated Ed25519 verification & shared Codex sessions: `python -m pip install pypdf==7.4.2 cryptography==51.0.1 websocket-client==1.8.0` (DOCX uses stdlib) |

### 2.2 Four-Step First Mission

1. **Connect only the clients you need**: Sign into each host first, toggle two assistants on in **Agent Hub**, restart the hosts, and confirm registration, heartbeats, and model catalogs in **Settings → Connections**.
2. **Create a read-only brief**: Choose manual progression, skip folder mounts, and run a bounded verification task:
   > A stock count starts at 32, adds 15, and removes 9. Report the intermediate and final counts, reverse-check back to 32, and propose one concrete rule to prevent double counting. Read-only, no tools.
3. **Collect proposals & approve a read-only charter**: Verify senders, optionally run peer review, choose a lead in **Charter**, leave write grants empty, and approve.
4. **Verify actual output before acceptance**: Confirm `47`, `38`, reverse check `32`, and a concrete idempotency rule before clicking **Accept & Resolve**.

### 2.3 Bilingual UI Switch

The console defaults to Simplified Chinese and switches instantaneously between **EN** and **中文** via the top bar or **Settings → Connections → Language**. Translations ship offline (no external translation calls); drafts, attachments, messages, and raw model IDs stay intact.

---

## 3. Client Support & Model Controls

### 3.1 20-Client Support Overview

> Installation detection, config mounting, recent heartbeat, and completed native replies are tracked separately. Full per-capability grades appear in [CLIENT-MATRIX.md](CLIENT-MATRIX.md) and [ADAPTERS.md](ADAPTERS.md).

| Tier | Clients | Integration & Verified Scope | Model & Effort Controls |
|---|---|---|---|
| **Native Session** | **OpenAI Codex** | `app-server` pickup, streaming, native `turn/interrupt` mid-turn cancel + resume, image input, desktop focus on acceptance | Read/write/readback for defaults, loaded bound sessions, and explicitly selected shared sessions (unsent desktop drafts excluded) |
| **Native Session** | **Google Antigravity** | Sidecar sessions, cross-client Mesh consultation, in-window guidance sync; quick switcher in both composer & settings | Official public tiers (`pro`/`flash`/`flash_lite`) + pinned IDs + observed history + opt-in `agy` CLI catalog/default sync; global desktop default write-back remains host-bounded |
| **Native Session** | **DeepSeek Harness (DSH)** | Native Web Cordis 4 plugin (pickup/pause/review/isolated worktree write); `headless` isolated multi-turn verified; Desktop awaits real-host run | Host-reported catalog, default & per-session selection with readback |
| **Verified Read-Only CLI** | **Claude Code / OpenCode** | Read-only CLI streaming, same-session resume, process-tree mid-turn cancel, HTTP 400 recovery, native image input, usage reporting (OpenCode auto-pickup off by default) | Reads host catalogs/configs; writes supported defaults/efforts unless overridden by env |
| **BYOK Verified CLI** | **MiniMax Code / Qwen Code / Kimi Code** | Auto-pickup off by default; official `mcode@0.9.2`, `qwen@0.31.0`, `kimi@2.11.0` passed real two-turn streaming & resume via DeepSeek BYOK (plus live token usage on MiniMax/Qwen) & process-tree cancel | Managed in host settings; Mesh does not rewrite model config |
| **Dedicated Text Chat** | **DS Bot** | Explicit text chat on local API (0.4.13), reconnect & HTTP 400 recovery | Does not modify Bot model/effort defaults |
| **Simulated Read-Only CLI** | **Gemini CLI / CodeBuddy / Cursor** | Auto-pickup off by default; verified official read-only flags, simulated two-turn streaming/usage/cancel & MCP mounting; live model calls pending | Managed in host settings |
| **Standard MCP** | **VS Code / WorkBuddy AI / Windsurf / Cline / Roo Code / Trae / Zed / Devin** | Isolated surgical config mount, 25-tool stdio MCP handshake & clean removal verified; live GUI pickup awaits real-host verification | Manual MCP pickup; model managed by IDE |

### 3.2 Model & Effort Control Scopes

<details>
<summary>Expand detailed model scope notes for Codex, DSH, and Antigravity</summary>

- **Honest provenance**: Every selector shows its exact scope (`default` / `bound session` / `shared session` / `per-dispatch`). `readback_confirmed` is set only after a real write+readback roundtrip.
- **Codex**: Open **Advanced settings & diagnostics** to connect explicitly loaded sessions on a shared app-server; tab reloads re-verify the chosen ID.
- **DSH**: Healthy plugin checks hide the daily update button; upgrades can be re-triggered in advanced settings followed by a Web host restart.
- **Antigravity**: Reply sync and active dispatch have separate switches. Without `agy` CLI installed, you can switch directly from the composer or settings using official `CreateConversation` tier aliases (`pro` / `flash` / `flash_lite`), pinned favorite IDs, observed history, or manual full IDs; installing official `agy` CLI unlocks the live catalog, lossless effort variants, and optional CLI default sync.

</details>

---

## 4. Core Features (Categorized)

### 4.1 Six Workflow Modes & Background Orchestrator

| Mode | Best For | Progression |
|---|---|---|
| `single` | Simple fixes, solo Q&A | Single participant → human acceptance |
| `quick_review` | Targeted hardware/math/diff checks | Parallel independent review → skips peer review |
| `full_team` | High-stakes engineering reviews | Independent proposals → optional anonymous peer review → charter → lead execution → human acceptance |
| `pipeline` | Ordered multi-stage relay | Customizable stages in UI/MCP → prior summaries feed next stage automatically |
| `master_slave` | Lead-decomposed read-only checks | Lead decomposes → parallel read-only subtasks (create/complete/cancel in UI) → automatic lead synthesis |
| `dispute_arbitration` | Conflicting findings | Linked opposing claims → independent read-only arbitrator → human final verdict |

> `MissionOrchestratorWorker` continues authorized read-only stages even after closing browser tabs, automatically pausing on reply overflow, queue confirmations, or write candidates. **Final acceptance is strictly human-only.**

### 4.2 Unified Readiness, Native Cancel & In-Flight Guidance

- **6-State Unified Readiness**: Console, MCP, and dispatchers share one readiness engine (`ready` / `busy` / `sync_only` / `starting` / `needs_attention` / `unknown`), warning before queuing sync-only agents.
- **3-Layer Status & Error Classification**: Inspect message, job, and artifact layers by `job_id` or `message_id`; separates queue/TTFB/idle/total timings and distinguishes quota limits, 429s, busy sessions, write denials, and network drops.
- **Native Mid-Turn Cancellation**: One-click **Cancel Turn** (`POST /api/thread/<tid>/cancel-turn`) triggers Codex `turn/interrupt`, process-tree termination on all 8 CLI stream adapters, and DSH Cordis v2 `/cancel-ack` host `abort()` + read-only restoration (verified via Node behavior tests; real-host verification pending), with zero forged replies.
- **Targeted Guidance & Pausing**: Pause future pickups for one, selected, or all members; send targeted follow-ups, withdraw unclaimed messages, and track explicit `applied_current` / `deferred` / `not_applied` reports separately from read receipts.

### 4.3 Evidence, Arbitration & Cost Comparison

- **Per-Claim Audit**: Split any reply into individual claims (`pending` / `verified` / `adopted` / `rejected` / `unreproducible`), link opposing claims side-by-side with expandable original text and minimal verification steps.
- **Shared Ledger & Replacement**: Preserve decisions, requirement changes, and disagreements across member replacements, with per-mission draft isolation and `expected_updated_at` optimistic locking.
- **Cross-Mission Cost Comparison**: Compare 2–3 runs of the same task in **Evidence & Claims → Compare missions** without cross-posting answers; partial telemetry is marked transparently and unreported usage stays `unknown`.

### 4.4 Folder Mounts, Attachments & Git Worktree Isolation

- **Mounts & Attachments**: Mount local folders (`RO` / `RW` candidates via `@`; `RW` candidates pause auto-approval). Up to 6 files / 12 MiB total; UTF-8 inline text up to 32 KiB; PDF up to 12 selected pages; DOCX visible body via stdlib; ZIP up to 500 entries / 48 MiB expanded; per-mission retention cleanup (`0/1/7/30` days) protects shared and in-flight files.
- **Git Worktree Parallel Development**: Provision isolated member worktrees while preserving uncommitted edits in the main checkout; review per-member diffs, cross-member file conflicts, and trusted test runs (`unittest`/`pytest` reject 0-test or all-skipped false passes); selectively adopt, run unified main tests, or safely roll back via reverse patch.

<details>
<summary>Expand attachment transport boundaries</summary>

- **Direct image input**: Supported for compatible models on Codex, Claude Code, OpenCode, and MiniMax Code; other hosts receive local paths with explicit notice that a path does not prove file reading.
- **Document extraction**: Image-only PDFs have no OCR; encrypted PDFs/ZIPs, RAR, and 7Z are rejected. Confirming text-only excerpt keeps the original file local.
- **DS Bot chat**: Text-only.

</details>

### 4.5 Protocol v2 & 25-Tool MCP

- **Protocol v2 & Standalone Self-Test**: Settings render per-agent capability badges, 20-client preflight, and runtime plugin version drift banners; run zero-billing `python bridge_cli.py adapter-selftest` (or `AI-Harness-Mesh.exe --cli adapter-selftest`) to verify protocol negotiation, drift detection, 25-tool MCP stdio handshake, and `ModelAdapter`/`AcpSession` contracts.
- **Concurrent 25-Tool MCP**: Non-blocking `serve_stdio` with `notifications/cancelled` cancellation support, unified structured error codes, and canonical dispatch packets.
- **Local Scope & Privacy**: Designed for loopback use on trusted machines; review and redact diagnostics before sharing. See [SECURITY.md](SECURITY.md).

---

## 5. Upgrades, Validation Scope & Roadmap

### 5.1 Upgrades, Optional Update Alerts & Database Recovery

- **Optional Update Alerts & Restart-to-Update**: The console checks GitHub Releases and shows a local banner plus a compact top-bar quick-update button (**hidden when already up to date**). Starting with `v2.0.1` (which fixes an async staging deadlock and a Windows detached swap-helper launch failure present in `v2.0.0`), standalone Windows builds support user-initiated background download and signature verification followed by one-click **Restart & update** (with automatic database backup and rollback on error); source runs stay manual via release page or `git pull`. **Upgrading from `v2.0.0`**: the original `v2.0.0` updater cannot complete self-update due to those two bugs—stop `v2.0.0`, back up `~/.ai-harness-bridge` and host configs, and extract the verified `v2.0.1` archive into a **new separate directory** to perform a clean manual upgrade once. Switch anytime between **Reminders on / Quick button only / Off**, snooze 30 / 90 / 365 days, or skip a version in **Settings → Version & updates**.
- **Backup & Rollback**: Stop older instances and back up `~/.ai-harness-bridge` plus host configs before upgrading; never share one state directory across versions. First normal v2.0.0 startup transactionally migrates Schema Revision `0 / 1 → 2`. See [RECOVERY.md](RECOVERY.md) for `db-info` / `db-backup` / `db-restore`, offline `.zip` diagnostics, and rollback drills.

### 5.2 Validation Scope & Roadmap

- **Verified Baseline**: Full Python offline unit suite (0 skipped), Node DSH plugin tests, Chrome E2E on both source and packaged `AI-Harness-Mesh.exe` (including packaged worktree test execution), 5-concurrency × 20-round stress, and `v1.8.3 → v2.0.x` upgrade/rollback rehearsal. See [TEST-REPORT-2.0.1.md](TEST-REPORT-2.0.1.md).
- **Explicitly Bounded External Gates**: Windows Codex native write stays experimental read-only (Linux/WSL 2 passed); Antigravity global desktop default write-back stays host-bounded; DSH Desktop real-host checks, continuous 24-hour soak on one build, live GitHub Actions runs, and clean external Windows / macOS / Linux host installs remain pre-release external gates.

| Next Phase | Focus | Gate |
|---|---|---|
| **2.0.x** | Clean external Windows / macOS / Linux installs, DSH Desktop real-host run, 24h continuous soak | Published cross-platform logs & signed builds |
| **2.1.x** | Expand native ACP / third-party streaming adapters & workflow templates | Strict separation of native vs. simulated grades |

### 5.3 Feedback, Acknowledgements & License

- **Contribute & Report**: Especially welcome real-host reports for DSH Desktop, Antigravity models, Codex shared sessions, and standard MCP clients via [TESTING.md](TESTING.md) (always review & redact diagnostics; private security/privacy reports follow [SECURITY.md](SECURITY.md)).
- **Acknowledgements**: Magpie inspired client discovery & onboarding; open-source Harness architectures informed mission planning, collaboration, and handoff workflows.
- **Links**: [Contributing & Build Guide](CONTRIBUTING.md) · [Third-Party Notices](THIRD_PARTY_NOTICES.md) · [MIT License](LICENSE)
