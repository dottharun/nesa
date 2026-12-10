// nesa backend: one pi SDK session, driven by JSONL on stdin, events as JSONL on stdout.
//
// in:  {"type":"prompt","text":"..."} | {"type":"abort"}
// out: {"type":"ready","model","sessionId","sessionFile"} | {"type":"busy","busy":bool}
//      {"type":"items","items":[...]}     new session entries, projected by transcript.mjs (append-only)
//      {"type":"live","items":[...]|null}  the assistant message being streamed, replaced on each update
//      {"type":"status","text"|null}        what pi is doing now, from any *_start event
//      {"type":"error","title","message"}  failures outside the transcript (prompt rejected, mapping bug)

import { mkdirSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { clip, itemsOfEntry, itemsOfMessage, textOf } from "./transcript.mjs";

// Use the pi the user already runs, so extensions, skills, auth and settings match the CLI.
const agentDir = join(homedir(), ".pi", "agent");
const version = readFileSync(join(agentDir, "install", "current-version"), "utf8").trim();
const sdkPath =
	process.env.NESA_PI_SDK ??
	join(agentDir, "install", "releases", version, "node_modules", "@earendil-works", "pi-coding-agent", "dist", "index.js");
const { createAgentSession } = await import(pathToFileURL(sdkPath).href);

// stdout is the protocol; anything else goes to stderr.
const send = (msg) => process.stdout.write(`${JSON.stringify(msg)}\n`);
console.log = console.info = console.warn = (...a) => process.stderr.write(`${a.join(" ")}\n`);

const cwd = process.env.NESA_CWD ?? join(homedir(), "personal", "nesa-works");
mkdirSync(cwd, { recursive: true });
const { session } = await createAgentSession({ cwd, agentDir });

await session.bindExtensions({
	onError: (err) => process.stderr.write(`extension error (${err.extensionPath}): ${err.error}\n`),
});

// Providers registered by extensions (e.g. claude-bridge) only exist after binding, so the
// settings default could not be picked at creation. Re-apply it now (session-only, not persisted).
const wantProvider = session.settingsManager.getDefaultProvider();
const wantModel = session.settingsManager.getDefaultModel();
if (wantProvider && wantModel && (session.model?.provider !== wantProvider || session.model?.id !== wantModel)) {
	const m = session.modelRuntime.getModel(wantProvider, wantModel);
	if (m) await session.setModel(m);
	else process.stderr.write(`default model ${wantProvider}/${wantModel} not found, using ${session.model?.id}\n`);
}

// --- transcript out ------------------------------------------------------------------

const LIVE_MS = 50; // at most 20 partial-message snapshots per second
const QUIET_STATUS = new Set(["agent", "turn", "message"]); // too frequent to be worth a status line

let sent = session.sessionManager.getEntries().length; // setup entries (model, thinking level) stay hidden
let live = null;
let liveTimer = null;

function flushEntries() {
	const all = session.sessionManager.getEntries();
	if (all.length <= sent) return;
	const fresh = all.slice(sent);
	sent = all.length;
	// The final assistant message replaces its streamed preview.
	if (fresh.some((e) => e.type === "message" && e.message?.role === "assistant")) {
		live = null;
		send({ type: "live", items: null });
	}
	const items = fresh.flatMap(itemsOfEntry);
	if (items.length) send({ type: "items", items });
}

function sendLive() {
	liveTimer = null;
	if (live) send({ type: "live", items: itemsOfMessage(live) });
}

/** Generic status from event names: foo_bar_start -> "foo bar · <tool> · <n/max> · <reason>". */
function status(ev) {
	if (ev.type === "agent_settled") return send({ type: "status", text: null });
	if (!ev.type.endsWith("_start")) return;
	const label = ev.type.slice(0, -"_start".length).replaceAll("_", " ");
	if (QUIET_STATUS.has(label)) return;
	const text = [label, ev.toolName, ev.attempt && `${ev.attempt}/${ev.maxAttempts}`, ev.reason].filter(Boolean).join(" · ");
	send({ type: "status", text, ...(ev.errorMessage ? { detail: textOf(ev.errorMessage, 500) } : {}) });
}

session.subscribe((ev) => {
	try {
		if (ev.type === "message_update") {
			live = ev.message;
			liveTimer ??= setTimeout(sendLive, LIVE_MS);
			return;
		}
		status(ev);
		flushEntries();
	} catch (err) {
		// A projection bug must not break pi's event loop; surface it instead.
		send({ type: "error", title: "nesa: could not show an event", message: textOf(String(err?.stack ?? err)) });
	}
});

send({
	type: "ready",
	model: session.model ? `${session.model.provider}/${session.model.id}` : "none",
	sessionId: session.sessionId,
	sessionFile: session.sessionFile,
});

let busy = 0;
async function prompt(text) {
	busy++;
	if (busy === 1) send({ type: "busy", busy: true });
	try {
		await session.prompt(text, session.isStreaming ? { streamingBehavior: "followUp" } : undefined);
	} catch (err) {
		send({ type: "error", title: "Could not send", message: clip(err instanceof Error ? err.message : String(err), 2000) });
	} finally {
		flushEntries();
		busy--;
		if (busy === 0) send({ type: "busy", busy: false });
	}
}

// Split on LF only: JSON strings may hold U+2028/2029, which readline would split on.
let buf = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => {
	buf += chunk;
	let i;
	while ((i = buf.indexOf("\n")) >= 0) {
		const line = buf.slice(0, i).replace(/\r$/, "");
		buf = buf.slice(i + 1);
		if (!line) continue;
		let msg;
		try {
			msg = JSON.parse(line);
		} catch {
			send({ type: "error", title: "nesa", message: "bad json from ui" });
			continue;
		}
		if (msg.type === "prompt" && typeof msg.text === "string") void prompt(msg.text);
		else if (msg.type === "abort") void session.abort();
	}
});

// UI closed its end: shut down cleanly.
process.stdin.on("end", async () => {
	try {
		session.dispose();
	} finally {
		process.exit(0);
	}
});
