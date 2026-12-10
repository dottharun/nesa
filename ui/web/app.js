// nesa transcript renderer. Python calls window.nesa.<method>(...) with items from backend/transcript.mjs:
//   { role, kind, name?, text, failed?, error?, note?, display?, id?, omits? }
//
// One placement table decides where every item goes (no per-tool code):
//   (user|assistant, text)       -> chat bubble (user: plain, assistant: markdown)
//   error / note flags           -> red card / small centered line
//   custom + display             -> dim markdown bubble (display:false is hidden, as in pi)
//   compaction / branch_summary  -> divider, summary collapsed inside
//   bookkeeping entries, system  -> hidden (same set pi's HTML export hides; system prompt snapshots)
//   anything else                -> collapsed activity group (thinking, tool calls, results, ...)
// omits (a context_edit dropping an entry, e.g. a retried failure) moves that entry's cards into the log.
//
// Rendering runs in WebKit's web process, so a slow render can never freeze the GTK window.

"use strict";

(() => {
	const VISIBLE = { "user/text": "user", "assistant/text": "assistant" };
	const DIVIDER_KINDS = new Set(["compaction", "branch_summary"]);
	const HIDDEN_ROLES = new Set(["system"]); // system prompt snapshots: pi's TUI does not show them either
	const HIDDEN_KINDS = new Set(["label", "custom", "context_edit", "model_change", "thinking_level_change", "usage", "session_info"]);
	const GROUP_SHOWN = 300; // steps listed in an expanded group (newest)
	const HL_MAX = 50_000; // code blocks larger than this are not highlighted
	const BOTTOM_SLACK = 40; // px
	const MERMAID_SCALE = [0.5, 0.8]; // 0.8 maps mermaid's 16px text to the chat's ~13px
	const LONG_LINE = 10_000; // chars; marked's inline parser goes quadratic on giant paragraphs

	const log = document.getElementById("log");
	const liveEl = document.getElementById("live");
	const post = (msg) => window.webkit?.messageHandlers?.nesa?.postMessage(JSON.stringify(msg));

	// --- helpers -----------------------------------------------------------------------

	const esc = (s) =>
		String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
	const textOf = (it) => (typeof it?.text === "string" ? it.text : it?.text == null ? "" : String(it.text));

	function el(tag, cls, text) {
		const e = document.createElement(tag);
		if (cls) e.className = cls;
		if (text != null) e.textContent = text;
		return e;
	}

	function placement(it) {
		if (!it || typeof it !== "object") return null;
		if (it.error) return "error";
		if (it.note) return "note";
		if (HIDDEN_ROLES.has(it.role) || (it.role === "entry" && HIDDEN_KINDS.has(it.kind))) return null;
		if (it.role === "custom") return it.display ? "custom" : null;
		return VISIBLE[`${it.role}/${it.kind}`] ?? (DIVIDER_KINDS.has(it.kind) ? "divider" : "activity");
	}

	// --- markdown ------------------------------------------------------------------------

	marked.use({
		gfm: true,
		renderer: {
			// Raw HTML from the model is shown as text, never parsed.
			html: (t) => esc(t.text ?? t.raw),
			code(t) {
				const lang = (t.lang || "").trim().split(/\s+/)[0].toLowerCase();
				const src = t.text ?? "";
				if (lang === "mermaid") {
					return `<div class="mermaid-src" data-src="${esc(src)}">${codeBlock(src, "mermaid")}</div>`;
				}
				return codeBlock(src, lang);
			},
		},
	});

	function codeBlock(src, lang) {
		let body = esc(src);
		if (src.length <= HL_MAX && lang && hljs.getLanguage(lang)) {
			try {
				body = hljs.highlight(src, { language: lang, ignoreIllegals: true }).value;
			} catch {}
		}
		return `<div class="code"><div class="code-head"><span>${esc(lang)}</span><button class="copy" type="button">copy</button></div><pre><code class="hljs">${body}</code></pre></div>`;
	}

	function md(text) {
		try {
			const lines = text.split("\n");
			if (!lines.some((l) => l.length > LONG_LINE)) return marked.parse(text);
			// Rare: giant lines are shown as plain text, the runs between them as markdown.
			const out = [];
			let run = [];
			const flush = () => run.length && out.push(marked.parse(run.join("\n")));
			for (const l of lines) {
				if (l.length <= LONG_LINE) run.push(l);
				else {
					flush();
					run = [];
					out.push(`<pre class="plain">${esc(l)}</pre>`);
				}
			}
			flush();
			return out.join("");
		} catch (e) {
			return `<pre class="plain">${esc(text)}</pre>`;
		}
	}

	// --- mermaid (loaded on first diagram) -----------------------------------------------

	let mermaidLoad;
	let mermaidSeq = 0;
	function loadMermaid() {
		mermaidLoad ??= new Promise((resolve, reject) => {
			const s = document.createElement("script");
			s.src = "vendor/mermaid.min.js";
			s.onload = () => {
				window.mermaid.initialize({ startOnLoad: false, theme: "dark", securityLevel: "strict" });
				resolve(window.mermaid);
			};
			s.onerror = () => reject(new Error("could not load mermaid"));
			document.head.append(s);
		});
		return mermaidLoad;
	}

	async function renderDiagrams(root) {
		for (const box of root.querySelectorAll(".mermaid-src:not([data-done])")) {
			box.dataset.done = "1";
			const id = `mmd${++mermaidSeq}`;
			try {
				const mermaid = await loadMermaid();
				const { svg } = await mermaid.render(id, box.dataset.src);
				const fig = el("div", "mermaid");
				fig.innerHTML = svg;
				const src = el("details", "mermaid-code");
				src.append(el("summary", null, "source"), box.querySelector(".code"));
				box.replaceChildren(fig, src);
				// Mermaid's shrink-to-fit makes labels unreadable in a narrow chat. Scale to fit but
				// no smaller than MERMAID_SCALE[0] (wider diagrams scroll), no larger than [1].
				const svgEl = fig.querySelector("svg");
				const vb = svgEl?.viewBox?.baseVal;
				if (vb?.width && vb?.height) {
					const [lo, hi] = MERMAID_SCALE;
					const k = Math.min(hi, Math.max(lo, (fig.clientWidth - 16) / vb.width));
					svgEl.style.maxWidth = "none";
					svgEl.style.width = `${vb.width * k}px`;
					svgEl.style.height = `${vb.height * k}px`;
				}
			} catch (e) {
				document.getElementById(`d${id}`)?.remove(); // mermaid's error svg
				box.prepend(el("div", "mermaid-err", `diagram error: ${String(e?.message ?? e).split("\n")[0]}`));
			}
		}
	}

	// --- widgets ---------------------------------------------------------------------------

	function bubble(text, cls) {
		const b = el("div", `msg ${cls}`);
		setBubble(b, text, cls);
		return b;
	}

	function setBubble(b, text, cls) {
		if (cls === "user") b.textContent = text;
		else b.innerHTML = md(text);
	}

	function errorCard(title, text) {
		const c = el("div", "errorcard");
		c.append(el("div", "errtitle", title), el("pre", "errtext", text));
		return c;
	}

	/** <details> whose body is built on open and dropped on close. */
	function lazy(cls, summary, build) {
		const d = el("details", cls);
		const s = el("summary");
		if (typeof summary === "string") s.textContent = summary;
		else s.append(summary);
		d.append(s);
		d.addEventListener("toggle", () => {
			d.querySelector(":scope > .body")?.remove();
			if (d.open) {
				const body = build();
				body.classList.add("body");
				d.append(body);
			}
		});
		return d;
	}

	function divider(it) {
		const title = [String(it.kind ?? "").replaceAll("_", " "), it.name].filter(Boolean).join(" · ");
		return lazy("divider", title, () => {
			const b = el("div", "divider-body");
			b.innerHTML = md(textOf(it));
			return b;
		});
	}

	function step(it) {
		const text = textOf(it);
		const head = el("span", "step-head");
		head.append(
			el("b", null, [it.kind, it.name].filter(Boolean).join(" · ")),
			...(it.failed ? [el("span", "failed", " failed")] : []),
			el("span", "step-first", ` ${text.trim().split("\n", 1)[0].slice(0, 200)}`),
		);
		return lazy(`step${it.failed ? " is-failed" : ""}`, head, () => el("pre", "step-body", text));
	}

	class Group {
		constructor(live = false) {
			this.items = [];
			this.counts = new Map(); // step name -> count, first-seen order
			this.failed = 0;
			this.live = live;
			this.title = el("span", "group-title");
			this.node = lazy("group", this.title, () => {
				const body = el("div", "group-body");
				const hidden = this.items.length - GROUP_SHOWN;
				if (hidden > 0) body.append(el("div", "step-more", `${hidden} earlier steps not shown`));
				for (const it of this.items.slice(-GROUP_SHOWN)) body.append(step(it));
				return body;
			});
			this.retitle();
		}
		push(it) {
			this.items.push(it);
			this.count(it);
			this.retitle();
			this.node.querySelector(":scope > .body")?.append(step(it));
		}
		set(items) {
			this.items = [...items];
			this.counts.clear();
			this.failed = 0;
			for (const it of this.items) this.count(it);
			this.retitle();
			if (this.node.open) this.node.dispatchEvent(new Event("toggle"));
		}
		count(it) {
			if (it.failed) this.failed++;
			if (it.role === "toolResult") return; // pairs with its toolCall
			const k = it.name || it.kind || "step";
			this.counts.set(k, (this.counts.get(k) ?? 0) + 1);
		}
		retitle() {
			const parts = [...this.counts].map(([k, n]) => (n === 1 ? k : `${k} ×${n}`));
			if (!parts.length) parts.push("working");
			if (this.failed) parts.push(`${this.failed} failed`);
			this.title.textContent = parts.join(" · ") + (this.live ? " …" : "");
			this.node.classList.toggle("has-failed", this.failed > 0);
		}
	}

	// --- scrolling: follow new content only while at the bottom ---------------------------

	const scroller = document.scrollingElement;
	let stick = true;
	addEventListener("scroll", () => {
		stick = scroller.scrollTop + innerHeight >= scroller.scrollHeight - BOTTOM_SLACK;
	});
	function follow() {
		if (stick) scroller.scrollTop = scroller.scrollHeight;
	}
	new ResizeObserver(follow).observe(document.body);

	// --- transcript ---------------------------------------------------------------------

	let group = null; // open activity group; a visible item closes it
	const pendingEcho = []; // user bubbles shown on send, confirmed by their entry
	const visible = new Map(); // entry id -> [[node, item]] shown outside groups

	function append(node) {
		log.querySelector(":scope > .hint")?.remove();
		log.append(node); // the ResizeObserver scrolls, once per frame
	}

	function activity(it) {
		if (!group) {
			group = new Group();
			append(group.node);
		}
		group.push(it);
	}

	function demote(entryId) {
		for (const [node, it] of visible.get(entryId) ?? []) {
			node.remove();
			const { error, note, ...flat } = it;
			activity({ ...flat, failed: Boolean(error), name: "retried" });
		}
		visible.delete(entryId);
	}

	function add(it) {
		if (it?.omits) demote(it.omits);
		const where = placement(it);
		if (!where) return;
		if (where === "activity") return activity(it);
		group = null;
		const text = textOf(it);
		let node;
		if (where === "user" && pendingEcho.length) {
			node = pendingEcho.shift();
			node.textContent = text; // what pi actually got (extensions may rewrite it)
		} else if (where === "user" || where === "assistant" || where === "custom") node = bubble(text, where);
		else if (where === "error") node = errorCard(it.name || "Error", text);
		else if (where === "note") node = el("div", "note", text);
		else node = divider(it);
		if (!node.isConnected) append(node);
		if (where !== "user") renderDiagrams(node);
		if (it.id) {
			if (!visible.has(it.id)) visible.set(it.id, []);
			visible.get(it.id).push([node, it]);
		}
	}

	// --- live (streaming) message ---------------------------------------------------------

	let liveItems = null;
	let liveFrame = 0;
	let liveNext = 0; // earliest next render: 2x the last render's cost, so huge replies throttle themselves
	let liveGroup = null;
	let liveBubble = null;
	let liveText = "";

	function renderLive() {
		liveFrame = 0;
		const t0 = performance.now();
		if (!liveItems) {
			liveEl.replaceChildren();
			liveGroup = liveBubble = null;
			liveText = "";
			return;
		}
		const acts = liveItems.filter((i) => placement(i) === "activity");
		const text = liveItems
			.filter((i) => placement(i) === "assistant")
			.map(textOf)
			.join("\n\n");
		if (acts.length) {
			if (!liveGroup) {
				liveGroup = new Group(true);
				liveEl.prepend(liveGroup.node);
			}
			liveGroup.set(acts);
		}
		if (text && text !== liveText) {
			liveText = text;
			if (!liveBubble) {
				liveBubble = bubble("", "assistant");
				liveEl.append(liveBubble);
			}
			setBubble(liveBubble, text, "assistant"); // diagrams render once the message is final
		}
		liveNext = performance.now() + 2 * (performance.now() - t0);
	}

	// --- events from the page ------------------------------------------------------------

	document.addEventListener("click", (ev) => {
		const copy = ev.target.closest?.("button.copy");
		if (copy) {
			post({ copy: copy.closest(".code").querySelector("code").textContent });
			copy.textContent = "copied";
			setTimeout(() => (copy.textContent = "copy"), 1000);
			return;
		}
		const a = ev.target.closest?.("a[href]");
		if (a) {
			ev.preventDefault();
			post({ open: a.href });
		}
	});

	// --- api for python --------------------------------------------------------------------

	function guard(fn) {
		return (...args) => {
			try {
				fn(...args);
			} catch (e) {
				try {
					append(errorCard("nesa: could not render", String(e?.stack ?? e).slice(0, 2000)));
				} catch {}
			}
		};
	}

	window.nesa = {
		items: guard((items) => {
			for (const it of items ?? []) {
				try {
					add(it);
				} catch (e) {
					append(errorCard("nesa: could not render an item", String(e?.stack ?? e).slice(0, 2000)));
				}
			}
		}),
		live: guard((items) => {
			liveItems = items;
			if (!items) renderLive();
			else liveFrame ||= setTimeout(() => requestAnimationFrame(renderLive), Math.max(0, liveNext - performance.now()));
		}),
		echo: guard((text) => {
			const b = bubble(text, "user");
			append(b);
			pendingEcho.push(b);
			group = null;
			stick = true;
		}),
		settle: guard(() => {
			pendingEcho.length = 0;
		}),
		error: guard((title, text) => {
			group = null;
			append(errorCard(title, text));
		}),
	};
	post({ ready: true });
})();
