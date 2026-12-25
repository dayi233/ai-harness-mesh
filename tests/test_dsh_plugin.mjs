/**
 * Behavioral tests for `dsh-plugin-harness-bridge/lib/index.js` (Protocol v2.0).
 * Runs offline using a local loopback mock Mesh HTTP server with zero external calls.
 */
import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { mkdtemp, rm, writeFile, readdir } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { createHash } from "node:crypto";
import { apply } from "../dsh-plugin-harness-bridge/lib/index.js";

function startMockMesh(handler) {
  return new Promise((resolve) => {
    const server = http.createServer(async (req, res) => {
      let body = "";
      for await (const chunk of req) body += chunk;
      const parsed = body ? JSON.parse(body) : null;
      const out = await handler(req, parsed);
      res.writeHead(out.status || 200, { "Content-Type": "application/json" });
      res.end(JSON.stringify(out.body ?? { ok: true }));
    });
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      resolve({ server, url: `http://127.0.0.1:${addr.port}` });
    });
  });
}

function createFakeCordisCtx(agentMap, services = {}) {
  const listeners = new Map();
  const cleanups = [];
  const ctx = {
    agents: {
      get: (sid) => agentMap.get(sid) || null,
      create: async ({ sessionId, meta }) => {
        const session = { id: sessionId, cwd: meta?.cwd };
        const agent = {
          id: sessionId,
          session,
          status: "idle",
          aborted: false,
          followup: () => {},
          abort: async () => { agent.aborted = true; },
        };
        agentMap.set(sessionId, agent);
        return { agent };
      },
      resume: async ({ resumeSessionId }) => {
        const agent = agentMap.get(resumeSessionId);
        if (!agent) throw new Error("missing");
        return { agent };
      },
    },
    get: (name) => services[name] || null,
    on: (evt, fn) => {
      listeners.set(evt, fn);
      return () => listeners.delete(evt);
    },
    effect: (fn) => {
      const teardown = fn();
      if (typeof teardown === "function") cleanups.push(teardown);
    },
  };
  return {
    ctx,
    dispose: () => { for (const c of cleanups) c(); },
  };
}

test("DSH plugin loads agentTokenFile, recovers corrupted outbox, sends v2 handshake, and executes mid-turn cancel", async () => {
  const tmpDir = await mkdtemp(path.join(os.tmpdir(), "mesh-dsh-test-"));
  const token = "mesh_test_token_value_1234567890";
  const tokenFile = path.join(tmpDir, "dsh.token");
  await writeFile(tokenFile, token + "\n", "utf8");

  const calls = [];
  let cancelServed = false;
  const mock = await startMockMesh((req, body) => {
    calls.push({ method: req.method, url: req.url, auth: req.headers.authorization, proto: req.headers["x-mesh-protocol"], body });
    if (req.url === "/api/mesh/dsh/handshake") {
      return { body: { ok: true, protocol_version: "2.0" } };
    }
    if (req.url === "/api/mesh/dsh/poll") {
      const cancel_requests = !cancelServed ? [{ cancel_id: "cnl_test1", thread_id: "thr_live" }] : [];
      cancelServed = true;
      return {
        body: {
          ok: true,
          messages: [],
          cancel_requests,
          peer_sessions: {},
          bindings: { "sess-live": "thr_live" },
        },
      };
    }
    if (req.url === "/api/mesh/dsh/cancel-ack") {
      return { body: { ok: true } };
    }
    return { body: { ok: true } };
  });

  // Seed a corrupted outbox file matching the plugin's exact outbox hash
  const outboxKey = createHash("sha256").update(`dsh\n${mock.url}\n${token}`).digest("hex");
  const outboxFile = path.join(tmpDir, `dsh-${outboxKey}-outbox.json`);
  await writeFile(outboxFile, "{corrupted-json", "utf8");

  const agentMap = new Map();
  let currentPerm = "workspace-write";
  const liveAgent = {
    id: "sess-live",
    session: { id: "sess-live" },
    status: "running",
    aborted: false,
    abort: async () => { liveAgent.aborted = true; },
  };
  agentMap.set("sess-live", liveAgent);

  const perms = {
    current: () => currentPerm,
    set: (_s, mode) => { currentPerm = mode; },
    resolve: (mode) => ({ sandbox: mode === "read-only" ? "read-only" : "workspace-write", approval: "ask" }),
  };

  const fake = createFakeCordisCtx(agentMap, { permissionPresets: perms });
  try {
    apply(fake.ctx, {
      agentId: "dsh",
      consoleUrl: mock.url,
      agentTokenFile: tokenFile,
      stateDir: tmpDir,
      pollIntervalMs: 800,
      permissionMode: "read-only",
    });

    // Wait for first poll + handshake + cancel-ack to complete
    for (let i = 0; i < 30; i++) {
      if (calls.some((c) => c.url === "/api/mesh/dsh/cancel-ack")) break;
      await new Promise((r) => setTimeout(r, 100));
    }

    const hs = calls.find((c) => c.url === "/api/mesh/dsh/handshake");
    assert.ok(hs, "expected Protocol v2 handshake call");
    assert.equal(hs.auth, `Bearer ${token}`);
    assert.equal(hs.proto, "2.0");
    assert.equal(hs.body.protocol_version, "2.0");
    assert.equal(hs.body.capabilities.mid_turn_cancel, true);

    const cack = calls.find((c) => c.url === "/api/mesh/dsh/cancel-ack");
    assert.ok(cack, "expected cancel-ack after receiving cancel_requests");
    assert.equal(cack.body.cancel_id, "cnl_test1");
    assert.equal(cack.body.status, "confirmed");
    assert.equal(liveAgent.aborted, true);

    const dirEntries = await readdir(tmpDir);
    assert.ok(dirEntries.some((f) => f.includes(".corrupt.")), "corrupted outbox should be quarantined");
  } finally {
    fake.dispose();
    await new Promise((r) => mock.server.close(r));
    await rm(tmpDir, { recursive: true, force: true });
  }
});

test("DSH plugin suppresses bogus /reply when abort() emits synchronous turn/end and rejects idle cancel", async () => {
  const tmpDir = await mkdtemp(path.join(os.tmpdir(), "mesh-dsh-cancel-race-"));
  const token = "mesh_test_token_race_9999";
  const calls = [];
  let pollCount = 0;
  let emittedTurnEnd = false;

  const mock = await startMockMesh((req, body) => {
    calls.push({ method: req.method, url: req.url, body });
    if (req.url === "/api/mesh/dsh/handshake") return { body: { ok: true, protocol_version: "2.0" } };
    if (req.url === "/api/mesh/dsh/claim") return { body: { ok: true, claim_id: "clm_race_1" } };
    if (req.url === "/api/mesh/dsh/bind" || req.url === "/api/mesh/dsh/ack" || req.url === "/api/mesh/dsh/stream") {
      return { body: { ok: true } };
    }
    if (req.url === "/api/mesh/dsh/cancel-ack") return { body: { ok: true } };
    if (req.url === "/api/mesh/dsh/reply") return { body: { ok: true } };
    if (req.url === "/api/mesh/dsh/poll") {
      pollCount += 1;
      if (pollCount === 1) {
        return {
          body: {
            ok: true,
            messages: [{ message_id: "msg_race_1", thread_id: "thr_race", sender: "user", kind: "question", body: "long task" }],
            cancel_requests: [],
            peer_sessions: {},
            bindings: {},
          },
        };
      }
      if (pollCount === 2) {
        return {
          body: {
            ok: true,
            messages: [],
            cancel_requests: [{ cancel_id: "cnl_race_1", thread_id: "thr_race", in_reply_to: "msg_race_1" }],
            peer_sessions: {},
            bindings: {},
          },
        };
      }
      if (pollCount === 3) {
        return {
          body: {
            ok: true,
            messages: [],
            cancel_requests: [{ cancel_id: "cnl_idle_2", thread_id: "thr_race" }],
            peer_sessions: {},
            bindings: {},
          },
        };
      }
      return { body: { ok: true, messages: [], cancel_requests: [], peer_sessions: {}, bindings: {} } };
    }
    return { body: { ok: true } };
  });

  const agentMap = new Map();
  const listeners = new Map();
  const cleanups = [];
  let currentPerm = "read-only";
  const perms = {
    current: () => currentPerm,
    set: (_s, mode) => { currentPerm = mode; },
    resolve: (mode) => ({ sandbox: mode === "read-only" ? "read-only" : "workspace-write", approval: "ask" }),
  };

  const ctx = {
    agents: {
      get: (sid) => agentMap.get(sid) || null,
      create: async ({ sessionId, meta }) => {
        const session = { id: sessionId, cwd: meta?.cwd };
        const agent = {
          id: sessionId,
          session,
          status: "idle",
          followup: () => { agent.status = "running"; },
          abort: async () => {
            agent.status = "idle";
            emittedTurnEnd = true;
            const onEvt = listeners.get("session/event");
            if (onEvt) onEvt(session, { type: "turn/end", data: { reason: { kind: "error", error: { message: "aborted" } } } });
          },
        };
        agentMap.set(sessionId, agent);
        return { agent };
      },
      resume: async ({ resumeSessionId }) => ({ agent: agentMap.get(resumeSessionId) }),
    },
    get: (name) => (name === "permissionPresets" ? perms : null),
    on: (evt, fn) => {
      listeners.set(evt, fn);
      return () => listeners.delete(evt);
    },
    effect: (fn) => {
      const teardown = fn();
      if (typeof teardown === "function") cleanups.push(teardown);
    },
  };

  try {
    apply(ctx, {
      agentId: "dsh",
      consoleUrl: mock.url,
      agentToken: token,
      stateDir: tmpDir,
      pollIntervalMs: 800,
      permissionMode: "read-only",
    });

    for (let i = 0; i < 45; i++) {
      const acks = calls.filter((c) => c.url === "/api/mesh/dsh/cancel-ack");
      if (acks.length >= 2) break;
      await new Promise((r) => setTimeout(r, 100));
    }

    assert.equal(emittedTurnEnd, true, "abort() should have emitted synchronous turn/end");
    const acks = calls.filter((c) => c.url === "/api/mesh/dsh/cancel-ack");
    assert.equal(acks.length >= 2, true, "expected both active and idle cancel-acks");
    assert.equal(acks[0].body.cancel_id, "cnl_race_1");
    assert.equal(acks[0].body.status, "confirmed");
    assert.equal(acks[1].body.cancel_id, "cnl_idle_2");
    assert.equal(acks[1].body.status, "failed", "idle session cancel must return failed, not confirmed");

    const replies = calls.filter((c) => c.url === "/api/mesh/dsh/reply");
    assert.equal(replies.length, 0, "cancelled turn must emit zero /reply POSTs even when abort emits turn/end");
  } finally {
    for (const c of cleanups) c();
    await new Promise((r) => mock.server.close(r));
    await rm(tmpDir, { recursive: true, force: true });
  }
});

test("DSH plugin drops HTTP 400 poison-pill /reply without deadlocking /poll and catches async followup rejection", async () => {
  const tmpDir = await mkdtemp(path.join(os.tmpdir(), "mesh-dsh-poison-"));
  const token = "mesh_test_token_poison_7777";
  const calls = [];
  let pollCount = 0;

  const mock = await startMockMesh((req, body) => {
    calls.push({ method: req.method, url: req.url, body });
    if (req.url === "/api/mesh/dsh/handshake") return { body: { ok: true, protocol_version: "2.0" } };
    if (req.url === "/api/mesh/dsh/claim") return { body: { ok: true, claim_id: "clm_p1" } };
    if (req.url === "/api/mesh/dsh/bind" || req.url === "/api/mesh/dsh/ack" || req.url === "/api/mesh/dsh/fail" || req.url === "/api/mesh/dsh/stream") {
      return { body: { ok: true } };
    }
    if (req.url === "/api/mesh/dsh/reply") {
      if (body && !body.failed && String(body.body || "").includes("POISON_SECRET")) {
        return { status: 400, body: { ok: false, error: "Compliance guard blocked payload" } };
      }
      return { body: { ok: true } };
    }
    if (req.url === "/api/mesh/dsh/poll") {
      pollCount += 1;
      if (pollCount === 1) {
        return {
          body: {
            ok: true,
            messages: [{ message_id: "msg_async_fail", thread_id: "thr_async", sender: "user", kind: "question", body: "trigger async reject" }],
            cancel_requests: [],
            peer_sessions: {},
            bindings: {},
          },
        };
      }
      return { body: { ok: true, messages: [], cancel_requests: [], peer_sessions: {}, bindings: {} } };
    }
    return { body: { ok: true } };
  });

  // Pre-seed a poison reply in outbox that triggers HTTP 400 from Mesh
  const outboxKey = createHash("sha256").update(`dsh\n${mock.url}\n${token}`).digest("hex");
  const outboxFile = path.join(tmpDir, `dsh-${outboxKey}-outbox.json`);
  await writeFile(outboxFile, JSON.stringify([
    ["msg_old_poison", ["reply", { thread_id: "thr_old", session_id: "sess_old", in_reply_to: "msg_old_poison", body: "POISON_SECRET" }]],
  ]), "utf8");

  const agentMap = new Map();
  const cleanups = [];
  let currentPerm = "read-only";
  const perms = {
    current: () => currentPerm,
    set: (_s, mode) => { currentPerm = mode; },
    resolve: (mode) => ({ sandbox: mode === "read-only" ? "read-only" : "workspace-write", approval: "ask" }),
  };
  const ctx = {
    agents: {
      get: (sid) => agentMap.get(sid) || null,
      create: async ({ sessionId, meta }) => {
        const session = { id: sessionId, cwd: meta?.cwd };
        const agent = {
          id: sessionId,
          session,
          status: "idle",
          followup: () => Promise.reject(new Error("async followup boom")),
        };
        agentMap.set(sessionId, agent);
        return { agent };
      },
      resume: async ({ resumeSessionId }) => ({ agent: agentMap.get(resumeSessionId) }),
    },
    get: (name) => (name === "permissionPresets" ? perms : null),
    on: () => () => {},
    effect: (fn) => {
      const teardown = fn();
      if (typeof teardown === "function") cleanups.push(teardown);
    },
  };

  try {
    apply(ctx, {
      agentId: "dsh",
      consoleUrl: mock.url,
      agentToken: token,
      stateDir: tmpDir,
      pollIntervalMs: 800,
      permissionMode: "read-only",
    });

    for (let i = 0; i < 40; i++) {
      if (pollCount >= 2 && calls.some((c) => c.url === "/api/mesh/dsh/reply" && c.body?.in_reply_to === "msg_async_fail" && c.body?.failed === true)) break;
      await new Promise((r) => setTimeout(r, 100));
    }

    assert.ok(pollCount >= 2, `expected /poll to continue after HTTP 400 poison reply (pollCount=${pollCount})`);
    assert.ok(calls.some((c) => c.url === "/api/mesh/dsh/reply" && c.body?.in_reply_to === "msg_old_poison" && c.body?.failed === true), "expected redacted fallback reply");
    assert.ok(calls.some((c) => c.url === "/api/mesh/dsh/reply" && c.body?.in_reply_to === "msg_async_fail" && c.body?.failed === true), "expected async followup rejection to emit failed /reply");
  } finally {
    for (const c of cleanups) c();
    await new Promise((r) => mock.server.close(r));
    await rm(tmpDir, { recursive: true, force: true });
  }
});

test("DSH plugin rejects non-loopback consoleUrl to prevent Bearer token exfiltration", async () => {
  const fake = createFakeCordisCtx(new Map());
  assert.throws(
    () => apply(fake.ctx, { agentId: "dsh", consoleUrl: "https://evil.example.com", agentToken: "tok" }),
    /loopback/i
  );
  assert.throws(
    () => apply(fake.ctx, { agentId: "dsh", consoleUrl: "http://192.168.1.50:8765", agentToken: "tok" }),
    /loopback/i
  );
});
