// Projects pi's session model (SessionEntry list + streaming partial message) into flat UI items.
//
// One generic shape for everything:
//   { role, kind, name?, text, failed?, error?, note?, display?, id?, omits? }
//     role: message role ("user", "assistant", "toolResult", "custom", ...) or "entry" for non-message entries
//     kind: content block type ("text", "thinking", "toolCall", "image", ...), or the entry type
//     text: bounded human text pulled generically from the block or entry
//     id:   session entry id; omits: id of an entry pi dropped from context (e.g. a retried failure)
//
// No per-tool or per-event code: the UI decides placement from (role, kind) and the flags alone.
// Every string is bounded here, so nothing large ever reaches the UI.

const TEXT_MAX = 200_000; // visible assistant/user text
const DETAIL_MAX = 2_000; // anything that lands in a collapsed group
const DEPTH_MAX = 4;

// Fields that carry the human-readable part of a block or entry, in preference order.
const TEXT_FIELDS = ["text", "thinking", "summary", "errorMessage", "command", "content", "arguments", "output", "message"];
// Envelope fields with no human value.
const SKIP_FIELDS = new Set(["id", "parentId", "timestamp", "type", "usage", "details", "systemMessage", "firstKeptEntryId"]);
// Why an assistant message stopped, when that is worth a line. "error" is handled as an error item.
const STOP_NOTES = { aborted: "stopped", length: "reply cut off at the model's output limit" };

/** Cut `s` to `max` chars, saying how much was dropped. */
export function clip(s, max) {
	return s.length <= max ? s : `${s.slice(0, max)}\n… (${s.length - max} more chars)`;
}

/** Bounded JSON that survives cycles, BigInt and huge values. */
export function safeJson(x, max = DETAIL_MAX) {
	const seen = new WeakSet();
	try {
		const s = JSON.stringify(x, (_k, v) => {
			if (typeof v === "bigint") return `${v}n`;
			if (typeof v === "string" && v.length > max) return clip(v, max);
			if (v && typeof v === "object") {
				if (seen.has(v)) return "[cycle]";
				seen.add(v);
			}
			return v;
		});
		return clip(s ?? "", max);
	} catch {
		return "(unprintable)";
	}
}

/** Human text of any value: strings as-is, known text fields first, images as a marker, else JSON. */
export function textOf(x, max = DETAIL_MAX, depth = 0) {
	if (x == null) return "";
	if (typeof x === "string") return clip(x, max);
	if (typeof x !== "object") return String(x);
	if (depth >= DEPTH_MAX) return safeJson(x, max);
	if (Array.isArray(x)) return clip(x.map((v) => textOf(v, max, depth + 1)).filter(Boolean).join("\n"), max);
	if (x.type === "image") return "[image]";
	for (const f of TEXT_FIELDS) {
		if (x[f] != null) {
			const t = textOf(x[f], max, depth + 1);
			if (t) return t;
		}
	}
	// Single string field (e.g. tool args {path}) reads better bare than as JSON.
	const keys = Object.keys(x).filter((k) => !SKIP_FIELDS.has(k));
	if (keys.length === 1 && typeof x[keys[0]] === "string") return clip(x[keys[0]], max);
	return safeJson(Object.fromEntries(keys.map((k) => [k, x[k]])), max);
}

/** Items of one message (final or partial). */
export function itemsOfMessage(m) {
	if (!m || typeof m !== "object") return [];
	const role = m.role ?? "unknown";
	const blocks = typeof m.content === "string" ? [{ type: "text", text: m.content }] : Array.isArray(m.content) ? m.content : null;
	const items = [];
	if (blocks && (role === "user" || role === "assistant")) {
		for (const b of blocks) {
			const kind = b?.type ?? "unknown";
			const text = kind === "text" ? clip(String(b.text ?? ""), TEXT_MAX) : textOf(b);
			if (kind === "text" && !text.trim()) continue;
			items.push({ role, kind, ...(b?.name ? { name: b.name } : {}), text });
		}
	} else {
		// toolResult, bashExecution, custom, branchSummary, compactionSummary, system, and any future role.
		items.push({
			role,
			kind: role,
			...(m.toolName || m.customType ? { name: m.toolName ?? m.customType } : {}),
			text: textOf(blocks ?? m),
			...(m.isError ? { failed: true } : {}),
			...(m.display ? { display: true } : {}),
		});
	}
	if (m.stopReason === "error") items.push({ role, kind: "error", name: "Model error", text: textOf(m.errorMessage || "The model request failed."), error: true });
	else if (STOP_NOTES[m.stopReason]) items.push({ role, kind: "stop", text: STOP_NOTES[m.stopReason], note: true });
	return items;
}

/** Items of one session entry. */
export function itemsOfEntry(e) {
	if (!e || typeof e !== "object") return [];
	let items;
	if (e.type === "message") items = itemsOfMessage(e.message);
	else if (e.type === "custom_message") {
		items = [{ role: "custom", kind: e.type, name: e.customType, text: textOf(e.content), ...(e.display ? { display: true } : {}) }];
	} else {
		const name = e.customType ?? (e.tokensBefore != null ? `${Math.round(e.tokensBefore / 1000)}k tokens before` : undefined);
		items = [{ role: "entry", kind: e.type ?? "unknown", ...(name ? { name } : {}), text: textOf(e) }];
		if (e.targetId && e.replacement === null) items[0].omits = e.targetId;
	}
	return e.id ? items.map((it) => ({ ...it, id: e.id })) : items;
}
