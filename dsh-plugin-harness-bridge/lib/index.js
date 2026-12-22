/**
 * Native DSH Cordis 4 Plugin: `dsh-plugin-harness-bridge`
 *
 * Compatible with BOTH DSH Desktop App (`profiles/desktop`) and DSH Web (`profiles/web`):
 * - Uses Cordis 4 `ctx.effect(() => () => cleanup)` lifecycle teardown (never `ctx.on("dispose")`),
 *   so hot-reloads cleanly stop previous pollers with zero zombie timers or inactive-Fiber errors.
 * - Captures injected `ctx.agents` synchronously during `apply(ctx)` so sessions/agents always bind
 *   to the active plugin Fiber context.
 * - Continuously polls the AI Harness Command Center (`http://127.0.0.1:8765`) at 0 LLM token cost,
 *   auto-creating/resuming sessions and mirroring both replies and in-window human guidance.
 */
import { createHash, randomUUID } from "node:crypto";
import { mkdir, readFile, rename, unlink, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

export const name = "dsh-harness-bridge-stream";
export const inject = ["agents", "sessions"];

function extractTextBlocks(content) {
  if (typeof content === "string") return content.trim();
  if (!Array.isArray(content)) return "";
  return content
    .filter((b) => b && b.type === "text" && typeof b.text === "string")
    .map((b) => b.text)
    .join("")
    .trim();
}

function buildUserMessage(text) {
  return {
    id: randomUUID(),
    role: "user",
    content: [{ type: "text", text }],
    timestamp: Date.now(),
    source: { kind: "user" },
  };
}

export function apply(ctx, rawConfig = {}) {
  const agentId = String(rawConfig.agentId || "dsh").trim().toLowerCase() || "dsh";
  const meshBase = `/api/mesh/${encodeURIComponent(agentId)}`;
  const consoleUrl = String(rawConfig.consoleUrl || "http://127.0.0.1:8765").replace(/\/+$/, "");
  const agentToken = String(rawConfig.agentToken || "");
  const pollIntervalMs = Math.max(800, Number(rawConfig.pollIntervalMs || 1500));
  const defaultCwd =
    rawConfig.defaultCwd ||
    path.join(os.homedir(), "Documents", "deepseek-harness-default-workspace");
  const configuredProvider = rawConfig.provider || "";
  const configuredModel = rawConfig.model || "";
  const defaultPermissionMode = rawConfig.permissionMode || "read-only";
  const pendingReports = new Map();
  const outboxKey = createHash("sha256").update(`${agentId}\n${consoleUrl}\n${agentToken}`).digest("hex");
  const outboxPath = path.join(rawConfig.stateDir || path.join(os.homedir(), ".ai-harness-bridge"), `dsh-${outboxKey}-outbox.json`);
  let loadedOutbox = false;
  let persistOutbox = Promise.resolve();

  // Capture injected Cordis service proxy synchronously inside `apply()` so async timer callbacks
  // always invoke `agents` within this plugin's active Fiber context rather than root/disposed scope.
  const agents = ctx.agents;

  let disposed = false;
  let pollBusy = false, modelSyncBusy = false;

  const isContextActive = () => !disposed && Boolean(agents);

  // Map<sessionId, { threadId, pendingMessageId, lastAssistantText, pendingGuidanceText, bridgeInjectedCount }>
  const boundSessions = new Map();
  const threadToSession = new Map();

  let installModelSelectionFn = null;
  import("@deepseek-ai/dsh-agent")
    .then((m) => {
      if (typeof m.installModelSelection === "function") {
        installModelSelectionFn = m.installModelSelection;
      }
    })
    .catch(() => {});

  async function apiJson(endpoint, method = "GET", bodyObj = undefined) {
    const opts = {
      method,
      headers: { "Content-Type": "application/json", "X-Mesh-Worktree": "1", "Authorization": `Bearer ${agentToken}` },
      signal: AbortSignal.timeout(10000),
    };
    if (bodyObj !== undefined) opts.body = JSON.stringify(bodyObj);
    const resp = await fetch(`${consoleUrl}${endpoint}`, opts);
    if (!resp.ok) throw Object.assign(new Error(`HTTP ${resp.status} on ${endpoint}`), { status: resp.status });
    return await resp.json();
  }

  function saveOutbox() {
    const snapshot = JSON.stringify([...pendingReports]);
    persistOutbox = persistOutbox.catch(() => {}).then(async () => {
      await mkdir(path.dirname(outboxPath), { recursive: true });
      const temp = `${outboxPath}.${randomUUID()}.tmp`;
      await writeFile(temp, snapshot, { encoding: "utf8", mode: 0o600 });
      await rename(temp, outboxPath);
    });
    return persistOutbox;
  }

  function queueReport(key, action, payload) {
    pendingReports.set(key, [action, payload]);
    saveOutbox().catch((err) => console.error("Mesh could not persist DSH report", err));
  }

  function resolveAgentOptions() {
    const defaults = ctx.get("agentDefaultModel");
    const cur = defaults && typeof defaults.currentSelection === "function" ? defaults.currentSelection() : null;
    if (cur && cur.provider && cur.model) {
      return { ...cur };
    }
    if (configuredProvider && configuredModel) {
      return { provider: configuredProvider, model: configuredModel };
    }
    return undefined;
  }

  async function resolveWritableCwd(preferred) {
    const candidates = [
      preferred || defaultCwd,
      path.join(os.homedir(), ".ai-harness-bridge", "workspaces", "dsh"),
    ];
    for (const dir of candidates) {
      try {
        await mkdir(dir, { recursive: true });
        const probe = path.join(dir, `.dsh_probe_${process.pid}`);
        await writeFile(probe, "ok", "utf8");
        await unlink(probe).catch(() => {});
        return dir;
      } catch {}
    }
    return os.homedir();
  }

  function verifyIsolatedPolicy(session, assignment, applying) {
    const sandbox = ctx.get("sandboxPolicy");
    const perms = ctx.get("permissionPresets");
    const preset = perms?.resolve?.("workspace-write");
    if (preset?.sandbox !== "workspace-write" || preset.approval !== "ask" ||
        typeof sandbox?.resolve !== "function" || typeof perms?.current !== "function") {
      throw new Error("DSH 无法核对隔离写入权限，请升级宿主或改为只读");
    }
    const policy = sandbox.resolve(applying ? {session} : {session, mode: "workspace-write"});
    const matches = p => typeof p === "string" && path.isAbsolute(p) &&
      path.relative(path.resolve(assignment.cwd), path.resolve(p)) === "";
    if (policy?.mode !== "workspace-write" || !matches(policy.workspaceRoot) ||
        (policy.additionalWritableRoots || []).some(p => !matches(p)) ||
        (applying && perms.current(session) !== "workspace-write")) {
      throw new Error("DSH 未确认指定工作树目录与写入范围，派发已停止");
    }
    return policy.workspaceRoot;
  }

  function restoreReadOnly(state) {
    if (!state?.writeSession) return;
    const session = state.writeSession;
    const perms = ctx.get("permissionPresets");
    perms.set(session, defaultPermissionMode);
    if (perms.resolve(perms.current(session))?.sandbox !== "read-only") {
      throw new Error("DSH 未确认恢复只读，请检查该会话权限");
    }
    state.writeSession = null;
  }

  async function ensureLiveAgent(threadId, existingSessionId, workdir, isolated = false) {
    if (!isContextActive()) {
      throw new Error("DSH bridge plugin context is no longer active");
    }
    // No probing, implicit directory creation, or fallback to HOME for a signed worktree.
    const targetCwd = isolated ? workdir : await resolveWritableCwd(workdir);
    if (!isContextActive()) {
      throw new Error("DSH bridge plugin context is no longer active");
    }
    const sid = existingSessionId || (!isolated && threadToSession.get(threadId)) || `session-${randomUUID()}`;

    let agent = agents.get(sid);
    if (!agent) {
      const agentOptions = resolveAgentOptions();
      const optSpread = agentOptions ? { agentOptions } : {};
      // Web 0.3 composes native tools per agent. Creating a session with only
      // model selection leaves it with MCP tools but no filesystem tools.
      const presets = ctx.get("agentPresets");
      const presetId = typeof presets?.resolve === "function" && typeof presets?.mount === "function"
        ? (await presets.resolve())?.id : undefined;
      const setup = async (agentCtx) => {
        if (installModelSelectionFn) {
          if (installModelSelectionFn.length >= 2) {
            installModelSelectionFn(agentCtx, { current: agentOptions, assembled: undefined });
          } else {
            installModelSelectionFn(agentCtx);
          }
        }
        if (presetId) await presets.mount(agentCtx, presetId);
      };
      if (existingSessionId) {
        try {
          const resumed = await agents.resume({ resumeSessionId: sid, ...optSpread, setup });
          agent = resumed.agent;
        } catch (error) {
          throw new Error("DSH 无法恢复已绑定的会话", { cause: error });
        }
      } else {
        const created = await agents.create({
          sessionId: sid,
          meta: { cwd: targetCwd, ...(presetId ? {agentPreset:presetId} : {}) },
          ...optSpread,
          setup,
        });
        agent = created.agent;
      }
    }

    if (!isContextActive()) {
      throw new Error("DSH bridge plugin context is no longer active");
    }

    const actualSid = agent.id || agent.session?.id || sid;
    threadToSession.set(threadId, actualSid);
    if (!boundSessions.has(actualSid)) {
      boundSessions.set(actualSid, {
        threadId,
        pendingMessageId: null,
        lastAssistantText: "",
        pendingGuidanceText: null,
        bridgeInjectedCount: 0,
      });
    } else {
      boundSessions.get(actualSid).threadId = threadId;
    }

    if (agent.status === "running") return null;
    const perms = ctx.get("permissionPresets");
    const policy = typeof perms?.resolve === "function" ? perms.resolve(defaultPermissionMode) : null;
    if (policy?.sandbox !== "read-only" || !["ask", "never"].includes(policy.approval) || typeof perms.set !== "function") {
      throw new Error("DSH 缺少受沙箱约束的只读权限预设");
    }
    perms.set(agent.session, defaultPermissionMode);

    return { agent, sessionId: actualSid };
  }

  async function dispatchIncomingMessage(msg, peerSession) {
    const currentId = threadToSession.get(msg.thread_id) || peerSession?.native_session_id;
    if (boundSessions.get(currentId)?.pendingMessageId) return;
    const assignment = msg.worktree_assignment;
    const reuse = !assignment || peerSession?.workdir === assignment.cwd;
    const bind = await ensureLiveAgent(
      msg.thread_id,
      reuse ? peerSession?.native_session_id || null : null,
      assignment?.cwd || peerSession?.workdir || null,
      Boolean(assignment)
    );
    if (!bind || !isContextActive()) return;
    const { agent, sessionId } = bind;
    const claimPayload = { thread_id: msg.thread_id, message_id: msg.message_id };
    const claimed = await apiJson(`${meshBase}/claim`, "POST", claimPayload);
    if (!claimed.claim_id || !isContextActive()) return;
    claimPayload.claim_id = claimed.claim_id;
    try {
      const verified = assignment ? {
        worktree_id: assignment.worktree_id,
        verified_cwd: verifyIsolatedPolicy(agent.session, assignment, false),
      } : {};
      await apiJson(`${meshBase}/bind`, "POST", { ...claimPayload, native_session_id: sessionId, ...verified });
    } catch (error) {
      queueReport(`failure:${msg.message_id}`, "fail", { ...claimPayload, error: String(error) });
      return;
    }
    if (!isContextActive()) return;
    const state = boundSessions.get(sessionId);
    const inflightKey = `inflight:${msg.message_id}`;
    pendingReports.set(inflightKey, ["inflight", { ...claimPayload, session_id: sessionId }]);
    try {
      await saveOutbox();
    } catch (error) {
      pendingReports.delete(inflightKey);
      queueReport(`failure:${msg.message_id}`, "fail", { ...claimPayload, error: "DSH 无法保存任务投递记录" });
      return;
    }
    if (!isContextActive()) return;
    state.pendingMessageId = msg.message_id;
    state.lastAssistantText = "";
    state.lastStreamPushAt = 0;
    state.bridgeInjectedCount += 1;

    apiJson(`${meshBase}/stream`, "POST", {
      thread_id: msg.thread_id,
      session_id: sessionId,
      in_reply_to: msg.message_id,
      body: "",
      mode: "status",
      phase: "thinking",
      status_note: `${agentId} 已在端内接收指令，正在推演思考…`,
    }).catch(() => {});

    const header =
      `[来自总控制台 / ${msg.sender} → ${agentId} | thread=${msg.thread_id} | msg=${msg.message_id} | kind=${msg.kind}]\n` +
      (msg.subject ? `主题：${msg.subject}\n` : "") +
      `（本消息由 Cordis 流式桥接插件自动投递，你的最终回复将自动回传总控制台；默认只读，勿泄露凭据。）\n\n`;
    const fullText = header + (msg.body || "");

    try {
      if (assignment) {
        state.writeSession = agent.session;
        ctx.get("permissionPresets").set(agent.session, "workspace-write");
        verifyIsolatedPolicy(agent.session, assignment, true);
      }
      agent.followup(buildUserMessage(fullText));
    } catch (error) {
      try { restoreReadOnly(state); } catch (restoreError) { error = restoreError; }
      state.pendingMessageId = null;
      state.bridgeInjectedCount = Math.max(0, state.bridgeInjectedCount - 1);
      pendingReports.delete(inflightKey);
      queueReport(`failure:${msg.message_id}`, "fail", { ...claimPayload, error: String(error) });
      return;
    }
    queueReport(`ack:${msg.message_id}`, "ack", claimPayload);
  }

  function publishStream(sid, state) {
    const nowMs = Date.now();
    if (!state.lastAssistantText || (state.lastStreamPushAt && nowMs - state.lastStreamPushAt < 200)) return;
    state.lastStreamPushAt = nowMs;
    apiJson(`${meshBase}/stream`, "POST", {
      thread_id: state.threadId,
      session_id: sid,
      in_reply_to: state.pendingMessageId,
      body: state.lastAssistantText,
      mode: "replace",
      phase: "streaming",
      status_note: `${agentId} 端内正在实时流式输出 (${state.lastAssistantText.length} 字)…`,
    }).catch(() => {});
  }

  const stopAssistantStream = ctx.on("agent/assistant-stream", ({ agent, frame }) => {
    const sid = agent.session.id;
    const state = boundSessions.get(sid);
    if (!isContextActive() || !state || (!state.pendingMessageId && !state.pendingGuidanceText)) return;
    if (frame.type === "start") {
      state.lastAssistantText = "";
      state.lastStreamPushAt = 0;
    } else if (frame.type === "chunk" && frame.chunk.type === "text-delta") {
      state.lastAssistantText += frame.chunk.text;
      publishStream(sid, state);
    }
  }, { global: true });

  const stopSessionListener = ctx.on("session/event", (session, event) => {
    if (!isContextActive() || !session || !event) return;
    const sid = session.id || session.header?.id;
    if (!sid || !boundSessions.has(sid)) return;
    const state = boundSessions.get(sid);

    if (event.type === "user/message") {
      const srcKind = event.data?.source?.kind;
      if (srcKind && srcKind !== "user") return;
      if (state.bridgeInjectedCount > 0) {
        state.bridgeInjectedCount -= 1;
        return;
      }
      const userText = extractTextBlocks(event.data?.content ?? event.data?.message?.content);
      if (userText && !userText.startsWith("[来自总控制台 / ")) {
        state.pendingGuidanceText = userText;
        state.lastAssistantText = "";
        apiJson(`${meshBase}/guidance`, "POST", {
          thread_id: state.threadId,
          user_instruction: userText,
          session_id: sid,
        }).catch(() => {});
      }
      return;
    }

    if (event.type === "assistant/message" || event.type === "assistant/delta" || event.type === "message/delta") {
      const deltaTxt = typeof event.data?.delta === "string" ? event.data.delta : "";
      const fullTxt = extractTextBlocks(event.data?.message?.content ?? event.data?.content);
      if (deltaTxt) {
        state.lastAssistantText = (state.lastAssistantText || "") + deltaTxt;
      } else if (fullTxt) {
        state.lastAssistantText = fullTxt;
      }
      publishStream(sid, state);
      return;
    }

    if (event.type === "turn/end") {
      const replyText = (state.lastAssistantText || "").trim();
      const reason = event.data?.reason;
      let failure = reason?.kind === "error" ? reason.error?.message : null;
      const inReplyTo = state.pendingMessageId;
      const wasGuidance = !inReplyTo && Boolean(state.pendingGuidanceText);
      state.pendingMessageId = null;
      state.pendingGuidanceText = null;
      state.lastAssistantText = "";

      if (!inReplyTo && (!wasGuidance || !replyText)) return;
      const key = inReplyTo || `guidance:${sid}:${randomUUID()}`;
      if (inReplyTo) pendingReports.delete(`inflight:${inReplyTo}`);
      let actualSelection = null;
      try {
        actualSelection = project(agents.get(sid)?.model?.current());
      } catch {}
      // DSH forbids nested session appends during turn/end publication.
      // Restore and verify read-only access before publishing completion.
      const finish = () => {
        try { restoreReadOnly(state); } catch (error) { failure = String(error); }
        queueReport(key, "reply", {
        thread_id: state.threadId,
        in_reply_to: inReplyTo,
        body: failure || replyText || "DSH 轮次结束，但没有可回传的回复",
        session_id: sid,
        is_guidance_reply: wasGuidance,
        failed: Boolean(failure) || !replyText,
        ...(actualSelection ? { actual_model: actualSelection.model, actual_effort: actualSelection.effort } : {}),
        });
      };
      if (state.writeSession) queueMicrotask(finish);
      else finish();
    }
  });

  let modelCatalog = [], catalogStamp = 0, reportStamp = 0, previousReport = "";
  const modelKey = s => JSON.stringify([s.provider,s.model]);
  const project = s => s && s.model ? {model:modelKey(s),effort:String(s.reasoningEffort ?? "")} : null;
  async function syncModels(command) {
    const llm = ctx.get("llm"), defaults = ctx.get("agentDefaultModel");
    if (!llm?.listProviders || !defaults?.currentSelection) return;
    if (Date.now()-catalogStamp > 60000) {
      const rows = [];
      for (const provider of llm.listProviders()) {
        try {
          for (const m of await llm.listModels(provider.id)) {
            let meta;
            try { meta = await llm.resolveModelInfo(provider.id,m.id); } catch { continue; }
            rows.push({model:modelKey({provider:provider.id,model:m.id}),
              name:(provider.name || provider.id)+" / "+(m.name || m.id),
              levels:(meta.reasoning?.efforts || []).map(e=>String(e.id)),
              defaultEffort:String(meta.reasoning?.defaultEffort ?? "")});
          }
        } catch {}
      }
      modelCatalog = rows;
      catalogStamp = rows.length ? Date.now() : Date.now()-55000;
    }
    if (command) {
      try {
        const active = command.sid ? agents.get(command.sid)?.model : null;
        const old = project(command.sid ? active?.current() : defaults.currentSelection());
        const row = modelCatalog.find(r=>r.model===command.target.model);
        if (old && old.model===command.previous.model && old.effort===command.previous.effort &&
            row && (!command.target.effort || row.levels.includes(command.target.effort))) {
          const [provider,model]=JSON.parse(row.model);
          const next={provider,model,...(command.target.effort?{reasoningEffort:command.target.effort}:{})};
          await llm.resolveCallConfig(next);
          if (command.sid) await active.select(next);
          else await defaults.saveSelection(next);
        }
      } catch {}
    }
    const sessions={};
    for (const sid of boundSessions.keys()) {
      try {
        const selected=project(agents.get(sid)?.model?.current());
        if(selected) sessions[sid]=selected;
      } catch {}
    }
    const report={current:project(defaults.currentSelection()),sessions,models:modelCatalog};
    const key=JSON.stringify(report);
    if(command || key!==previousReport || Date.now()-reportStamp>10000) {
      await apiJson(meshBase+"/models","POST",{...report,ack:command?.id});
      previousReport=key;reportStamp=Date.now();
    }
  }

  async function pollOnce() {
    if (!isContextActive() || pollBusy) return;
    pollBusy = true;
    try {
      if (!loadedOutbox) {
        try {
          for (const [key, report] of JSON.parse(await readFile(outboxPath, "utf8"))) {
            if (report[0] !== "inflight") {
              pendingReports.set(key, report);
              continue;
            }
            const payload = report[1];
            pendingReports.set(`ack:${payload.message_id}`, ["ack", payload]);
            pendingReports.set(payload.message_id, ["reply", {
              thread_id: payload.thread_id, session_id: payload.session_id, in_reply_to: payload.message_id,
              body: "DSH 在任务结束前重启，原任务结果待核对，请先查看原生会话。", failed: true,
            }]);
          }
        } catch (error) {
          if (error.code !== "ENOENT") throw error;
        }
        loadedOutbox = true;
      }
      const reports = [...pendingReports].sort((first, second) => Number(first[1][0] === "reply") - Number(second[1][0] === "reply"));
      for (const [key, [action, payload]] of reports) {
        if (action === "inflight") continue;
        try {
          await apiJson(`${meshBase}/${action}`, "POST", payload);
        } catch (error) {
          if (error.status !== 409 || action === "reply") throw error;
          console.error("Mesh DSH delivery claim expired", payload.message_id);
        }
        pendingReports.delete(key);
        await saveOutbox();
      }
      const data = await apiJson(`${meshBase}/poll`, "GET");
      if (!isContextActive()) return;

      if (!modelSyncBusy) {
        modelSyncBusy=true;
        syncModels(data.model_change).catch(()=>{}).finally(()=>{modelSyncBusy=false;});
      } else if (data.model_change) {
        // A catalog refresh must never discard a delivered change.
        syncModels(data.model_change).catch(()=>{});
      }
      const bindings = data.bindings || {};
      for (const [sid, tid] of Object.entries(bindings)) {
        if (!boundSessions.has(sid)) {
          boundSessions.set(sid, {
            threadId: tid,
            pendingMessageId: null,
            lastAssistantText: "",
            pendingGuidanceText: null,
            bridgeInjectedCount: 0,
          });
        }
        if (!threadToSession.has(tid)) threadToSession.set(tid, sid);
      }

      const items = Array.isArray(data.messages) ? data.messages : [];
      const sessions = data.peer_sessions || {};
      for (const msg of items) {
        if (!isContextActive()) break;
        try {
          await dispatchIncomingMessage(msg, sessions[msg.thread_id] || null);
        } catch (err) {
          if (!isContextActive()) return;
          const payload = { thread_id: msg.thread_id, message_id: msg.message_id };
          const claim = await apiJson(`${meshBase}/claim`, "POST", payload);
          if (claim.claim_id) queueReport(`failure:${msg.message_id}`, "fail", {
            ...payload, claim_id: claim.claim_id, error: String(err).slice(0, 1000),
          });
        }
      }
    } catch {
      // Command Center may be temporarily offline; retry quietly next tick
    } finally {
      pollBusy = false;
    }
  }

  // Register lifecycle teardown via Cordis 4 `ctx.effect` so hot-reloads or plugin disable
  // immediately clear `timer` and never leave zombie pollers on inactive Fibers.
  ctx.effect(() => {
    const timer = setInterval(() => {
      void pollOnce();
    }, pollIntervalMs);
    void pollOnce();
    return () => {
      disposed = true;
      clearInterval(timer);
      for (const state of boundSessions.values()) {
        try { restoreReadOnly(state); } catch (error) { console.warn(String(error)); }
      }
      if (typeof stopAssistantStream === "function") stopAssistantStream();
      if (typeof stopSessionListener === "function") {
        stopSessionListener();
      }
    };
  }, "dsh-harness-bridge-stream.poller");
}
