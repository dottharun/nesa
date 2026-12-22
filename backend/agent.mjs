// nesa backend: one pi SDK session, driven by JSONL on stdin, events as JSONL on stdout.
//
// in:  {"type":"prompt","text":"..."} | {"type":"abort"}
//      {"type":"capture","id","windows":[{"rect":[x,y,w,h],"probes":[[x,y],...]},...]}  visible nesa windows
// out: {"type":"capture","id","step":"probe"|"show"} | {"type":"capture","id","step":"hide","windows":[i,...]}
//      the screenshot tool keeping nesa out of the shot (screenshot.mjs)
// out: {"type":"ready","model","sessionId","sessionFile"} | {"type":"busy","busy":bool}
//      {"type":"items","items":[...]}     new session entries, projected by transcript.mjs (append-only)
//      {"type":"live","items":[...]|null}  the assistant message being streamed, replaced on each update
//      {"type":"status","text"|null}        what pi is doing now, from any *_start event
//      {"type":"error","title","message"}  failures outside the transcript (prompt rejected, mapping bug)

import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync } from "node:fs";
import { writeFile } from "node:fs/promises";
import { homedir } from "node:os";
import { dirname, join, relative } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { captureScreen } from "./screenshot.mjs";
import { clip, itemsOfEntry, itemsOfMessage, textOf } from "./transcript.mjs";

// --- environment -----------------------------------------------------------------------
// i3 starts nesa without running .zshrc, so what pi needs from there is set here, before the SDK loads.
process.env.PI_WEB_TOOLS_SEARCH_PROVIDER ??= "keenable"; // websearch has no default provider
process.env.PI_TELEMETRY ??= "0";
process.env.PATH = shellPath() ?? process.env.PATH;

/** PATH as a new terminal has it (about 0.1 s). setsid: an interactive zsh would grab the tty of `just run`. */
function shellPath() {
	const mark = "--nesa-path--"; // rc files may print things before it
	const r = spawnSync("setsid", ["-w", "zsh", "-ic", `print -rn -- "${mark}$PATH"`], {
		encoding: "utf8",
		stdio: ["ignore", "pipe", "ignore"],
		timeout: 3000,
	});
	const path = r.stdout?.split(mark)[1];
	if (!path) process.stderr.write(`shell PATH off: ${r.error?.message ?? `zsh exit ${r.status}`}\n`);
	return path || undefined;
}

// Use the pi the user already runs, so extensions, skills, auth and settings match the CLI.
const agentDir = join(homedir(), ".pi", "agent");
const version = readFileSync(join(agentDir, "install", "current-version"), "utf8").trim();
const sdkPath =
	process.env.NESA_PI_SDK ??
	join(agentDir, "install", "releases", version, "node_modules", "@earendil-works", "pi-coding-agent", "dist", "index.js");
const { createAgentSession, defineTool, DefaultResourceLoader, SettingsManager } = await import(
	pathToFileURL(sdkPath).href
);
// TypeBox from the same release: dist/index.js -> pi-coding-agent -> @earendil-works -> node_modules
const { Type } = await import(
	pathToFileURL(join(dirname(sdkPath), "..", "..", "..", "typebox", "build", "index.mjs")).href
);

// stdout is the protocol; anything else goes to stderr.
const send = (msg) => process.stdout.write(`${JSON.stringify(msg)}\n`);
console.log = console.info = console.warn = (...a) => process.stderr.write(`${a.join(" ")}\n`);

const cwd = process.env.NESA_CWD ?? join(homedir(), "personal", "nesa-works");
mkdirSync(cwd, { recursive: true });
// --- screenshot tool -----------------------------------------------------------------

const SHOTS = join(cwd, "screenshots");
const UI_REPLY_MS = 1000;
let captureSeq = 0;
const captureWaits = new Map(); // id -> resolve(windows)

/** Ask the UI where its windows are; null if it does not answer (then nesa may show in the shot). */
function prepareUi() {
	const id = ++captureSeq;
	return new Promise((resolve) => {
		const timer = setTimeout(() => {
			captureWaits.delete(id);
			resolve(null);
		}, UI_REPLY_MS);
		captureWaits.set(id, (windows) => {
			clearTimeout(timer);
			captureWaits.delete(id);
			resolve({
				windows: Array.isArray(windows) ? windows : [],
				hide: (idx) => send({ type: "capture", id, step: "hide", windows: idx }),
				show: () => send({ type: "capture", id, step: "show" }),
			});
		});
		send({ type: "capture", id, step: "probe" });
	});
}

const stamp = (d = new Date()) => {
	const p = (n, w = 2) => String(n).padStart(w, "0");
	return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}_${p(d.getHours())}-${p(d.getMinutes())}-${p(d.getSeconds())}-${p(d.getMilliseconds(), 3)}`;
};

const screenshotTool = defineTool({
	name: "screenshot",
	label: "Screenshot",
	description:
		"Capture the user's entire current screen (all monitors) as a PNG image you can see. " +
		"nesa's own bubble and chat are left out. The file is also saved under screenshots/ in the working directory.",
	promptSnippet: "screenshot: see the user's whole screen right now",
	parameters: Type.Object({}),
	async execute() {
		const { shot, file } = await takeScreenshot();
		const text = [
			`Screenshot ${shot.width}x${shot.height}, saved to ${relative(cwd, file)}`,
			shot.note && `Note: ${shot.note}.`,
		]
			.filter(Boolean)
			.join("\n");
		return {
			content: [
				{ type: "text", text },
				{ type: "image", data: shot.png.toString("base64"), mimeType: "image/png" },
			],
			details: { file, width: shot.width, height: shot.height, hidden: shot.hidden, ms: shot.ms },
		};
	},
});

async function takeScreenshot() {
	const shot = await captureScreen({ prepare: prepareUi });
	mkdirSync(SHOTS, { recursive: true });
	const file = join(SHOTS, `${stamp()}.png`);
	await writeFile(file, shot.png);
	const flag = shot.hidden ? "nesa-hidden" : "nesa-visible";
	process.stderr.write(`screenshot ${file} ${shot.width}x${shot.height} ${flag} ${JSON.stringify(shot.ms)}\n`);
	return { shot, file };
}

// `kill -USR1 <backend pid>`: same capture as the tool, without a model call (tests, debugging).
process.on("SIGUSR1", () =>
	takeScreenshot().catch((err) => process.stderr.write(`screenshot failed: ${err?.stack ?? err}\n`)),
);

// --- computer use ----------------------------------------------------------------------

// computer-use-linux, installed in vendor/ (`just cu-install`), loaded by nesa only: CLI pi never sees it.
// The extension file itself, not the package dir, so the package's skill stays out of the prompt.
// Idle cost: one loader tool. Real tools are enabled per session when the model asks for them.
const CU_EXT = join(
	dirname(fileURLToPath(import.meta.url)),
	"..",
	"vendor",
	"node_modules",
	"@avifen",
	"computer-use-linux",
	"pi",
	"extension",
	"index.ts",
);
const cuEnabled = process.env.NESA_CU !== "0" && existsSync(CU_EXT);
if (!cuEnabled) {
	const why = process.env.NESA_CU === "0" ? "NESA_CU=0" : `not installed (${CU_EXT}), run: just cu-install`;
	process.stderr.write(`computer use off: ${why}\n`);
}

// Who nesa is. Appended after pi's base prompt (and any APPEND_SYSTEM.md), so pi's tool docs stay.
const NESA_PROMPT = `# You are nesa
nesa is an always-on AI assistant living on the user's desktop (Linux, X11, i3). Help the user with any request they bring.

## Seeing the screen
Use the \`screenshot\` tool whenever the user wants you to see their screen: "look at this", "what's this error", "this page", "here", or anything else that points at what they are looking at. Don't take one when the request doesn't need it.`;

const CU_PROMPT = `## Using the computer
To click, type, scroll or otherwise operate apps, use the computer_use_linux tools. Enable them with \`computer_use_linux_tools\` first, only the ones the task needs; they stay enabled for this session.
Cheapest first:
1. bash, when a command does the job (xdg-open, i3-msg, an app's CLI).
2. computer_use_linux_get_app_state scoped to the target app or window, with include_screenshot:false, interactive_only:true, tree_detail:"minimal".
3. computer_use_linux_get_tree_page with snapshot_id and query, to find things in the cached tree without reading the desktop again.
4. Act by element_index; add include_tree:true to verify in the same call.
5. computer_use_linux_run_batch for several actions in a row.
6. screenshot_after:"window" with max_width around 1280, only when the tree is not enough (canvas, terminals, apps without accessibility).
7. A full screenshot last.
Target windows explicitly (window_id or title) when typing or pressing keys: the user may be using the machine at the same time.
Work through long tasks on your own without asking at each step. Ask first only before something irreversible the user did not ask for (sending, deleting, buying, submitting).`;

// Same as createAgentSession's defaults, plus the nesa prompt.
const settingsManager = SettingsManager.create(cwd, agentDir);
const resourceLoader = new DefaultResourceLoader({
	cwd,
	agentDir,
	settingsManager,
	additionalExtensionPaths: cuEnabled ? [CU_EXT] : [],
	appendSystemPromptOverride: (base) => [...base, NESA_PROMPT, ...(cuEnabled ? [CU_PROMPT] : [])],
});
await resourceLoader.reload();

const { session } = await createAgentSession({
	cwd,
	agentDir,
	settingsManager,
	resourceLoader,
	customTools: [screenshotTool],
});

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
		else if (msg.type === "capture") captureWaits.get(msg.id)?.(msg.windows);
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
