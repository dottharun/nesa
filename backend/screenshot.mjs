// Whole-screen screenshot as PNG, in-process: raw X11 (x11.mjs) + node:zlib. No child processes.
//
// Keeping nesa's own windows out of the shot without sleeps:
//   1. the UI names a few probe pixels per window: static, opaque parts of nesa (no spinner, no text)
//   2. read them, start DAMAGE on the root, ask the UI to go transparent (opacity 0: no unmap,
//      so the WM sees nothing and focus/stacking/pointer stay as they are)
//   3. on every root damage event, re-read the probes. A window is gone once any of its probes
//      changed: the compositor applies a window's opacity in one frame, so a stale frame (nesa
//      still drawn) leaves all of them as they were
//   4. GetImage of the root, then the UI shows itself again
// Damage alone is not enough: a frame rendered before the compositor saw the change can land after it.
//
// Overlapping nesa windows are hidden one at a time (UI order: chat, then bubble). The WM forwards
// each window's opacity on its own, so the compositor may drop the chat a frame before the bubble;
// a bubble probe under the chat would then "change" to the bubble itself and pass too early.

import { crc32, deflate } from "node:zlib";
import { promisify } from "node:util";
import { X11 } from "./x11.mjs";

const deflateAsync = promisify(deflate);
const HIDE_TIMEOUT_MS = 1000; // failsafe only: normally done within 1-2 frames

/**
 * @param {object} [o]
 * @param {() => Promise<null | {windows: {rect: number[], probes: number[][]}[], hide(idx: number[]): void, show(): void}>} [o.prepare]
 *        asks the UI for rect + probe pixels (root coords, physical px) of each visible nesa window, in hide order
 * @returns {Promise<{png: Buffer, width: number, height: number, hidden: boolean, note?: string, ms: object}>}
 */
export async function captureScreen({ prepare } = {}) {
	const t0 = performance.now();
	const x = await X11.open();
	const ms = {};
	let ui = null;
	let note;
	let hidden = false;
	try {
		const s = x.screen;
		checkFormat(x);
		const compositor = await hasCompositor(x);
		if (prepare && compositor) ui = await prepare();
		else if (prepare) note = "no compositor running, so nesa could not be made transparent and may be in the shot";

		if (ui) {
			hidden = await hideAll(x, ui);
			if (!hidden) note = "nesa did not disappear within 1 s, so it may be in the shot";
		}
		ms.hide = Math.round(performance.now() - t0);

		const img = await x.getImage(s.root, 0, 0, s.width, s.height);
		ms.grab = Math.round(performance.now() - t0);
		ui?.show();
		ui = null;

		const png = await encodePng(img.data, s.width, s.height, x);
		ms.total = Math.round(performance.now() - t0);
		return { png, width: s.width, height: s.height, hidden, note, ms };
	} finally {
		ui?.show();
		x.close();
	}
}

async function hasCompositor(x) {
	const atom = await x.internAtom(`_NET_WM_CM_S${x.screenNo ?? 0}`);
	return atom !== 0 && (await x.getSelectionOwner(atom)) !== 0;
}

function checkFormat(x) {
	const { visual, format } = x.screen;
	if (!visual || (visual.cls !== 4 && visual.cls !== 5)) throw new Error("root visual is not TrueColor/DirectColor");
	if (format.bpp !== 32 && format.bpp !== 24) throw new Error(`unsupported ${format.bpp} bits per pixel`);
	for (const m of [visual.red, visual.green, visual.blue]) {
		if (m.toString(2).replace(/0/g, "").length !== 8 || ctz(m) % 8) throw new Error("unsupported color masks");
	}
}

const ctz = (m) => 31 - Math.clz32(m & -m);

/** Byte offset of each channel inside one pixel. */
function channelBytes(x) {
	const { visual, format } = x.screen;
	const bytes = format.bpp / 8;
	const at = (mask) => (x.imageByteOrder === 0 ? ctz(mask) / 8 : bytes - 1 - ctz(mask) / 8);
	return { bytes, r: at(visual.red), g: at(visual.green), b: at(visual.blue) };
}

async function readProbes(x, windows) {
	const { r, g, b } = channelBytes(x);
	const reqs = windows.map((probes) => probes.map(([px, py]) => x.getImage(x.screen.root, px, py, 1, 1)));
	const out = [];
	for (const w of reqs) {
		const vals = [];
		for (const p of w) {
			const d = (await p).data;
			vals.push((d[r] << 16) | (d[g] << 8) | d[b]);
		}
		out.push(vals);
	}
	return out;
}

const inside = ([px, py], [x, y, w, h]) => px >= x && py >= y && px < x + w && py < y + h;
const overlaps = (a, b) => a[0] < b[0] + b[2] && b[0] < a[0] + a[2] && a[1] < b[1] + b[3] && b[1] < a[1] + a[3];

/** Hide every nesa window the UI reported; true once all are verified gone. */
async function hideAll(x, ui) {
	const { width, height } = x.screen;
	const wins = (ui.windows ?? []).map((w, i) => ({
		i,
		rect: w.rect,
		probes: (w.probes ?? []).filter(([px, py]) => px >= 0 && py >= 0 && px < width && py < height),
	}));
	const overlap = wins.some((a, i) => wins.some((b, j) => j > i && overlaps(a.rect, b.rect)));
	const stages = overlap ? wins.map((w) => [w]) : [wins];
	let ok = true;
	for (let s = 0; s < stages.length; s++) {
		const still = stages.slice(s + 1).flat(); // visible during this stage, may cover probes
		const group = stages[s]
			.map((w) => ({ ...w, probes: w.probes.filter((p) => !still.some((o) => inside(p, o.rect))) }))
			.filter((w) => w.probes.length); // none left: off screen, nothing to wait for
		const hide = () => ui.hide(stages[s].map((w) => w.i));
		if (group.length) ok = (await hideAndWait(x, group, hide)) && ok;
		else hide();
	}
	return ok;
}

/** Resolves true once every window shows a changed probe, false on timeout. */
async function hideAndWait(x, group, hide) {
	const windows = group.map((w) => w.probes);
	if (!x.damage && !(await x.initDamage())) {
		hide();
		return false; // no DAMAGE extension: no way to know when the screen changed
	}
	const before = await readProbes(x, windows);
	// Listen before DamageCreate: the server may report damage right away, and with level NonEmpty
	// a missed event (never subtracted) means no further events at all.
	let hideSent = false;
	let onDamage = () => {};
	let dmg = 0;
	const off = x.onEvent((ev) => {
		if (!x.isDamageNotify(ev)) return;
		x.damageSubtract(dmg); // re-arm before reading, so no repaint slips between
		if (hideSent) onDamage();
	});
	dmg = x.damageCreate(x.screen.root);
	await x.sync();
	try {
		return await new Promise((resolve, reject) => {
			let checking = false;
			let again = false;
			const timer = setTimeout(() => resolve(false), HIDE_TIMEOUT_MS);
			const check = async () => {
				if (checking) return void (again = true);
				checking = true;
				try {
					do {
						again = false;
						const now = await readProbes(x, windows);
						if (now.every((vals, i) => vals.some((v, j) => v !== before[i][j]))) {
							clearTimeout(timer);
							return resolve(true);
						}
					} while (again);
				} catch (err) {
					clearTimeout(timer);
					reject(err);
				} finally {
					checking = false;
				}
			};
			onDamage = () => void check();
			hideSent = true;
			hide();
		});
	} finally {
		off();
		x.damageDestroy(dmg);
	}
}

// --- PNG ---------------------------------------------------------------------------------

function chunk(type, data) {
	const out = Buffer.alloc(12 + data.length);
	out.writeUInt32BE(data.length, 0);
	out.write(type, 4, "latin1");
	data.copy(out, 8);
	out.writeUInt32BE(crc32(out.subarray(4, 8 + data.length)), 8 + data.length);
	return out;
}

/** X ZPixmap scanlines -> 8-bit RGB PNG (filter 0 rows). */
async function encodePng(src, w, h, x) {
	const { bytes, r, g, b } = channelBytes(x);
	const pad = x.screen.format.pad;
	const stride = Math.ceil((w * bytes * 8) / pad) * (pad / 8);
	const raw = Buffer.allocUnsafe(h * (1 + 3 * w));
	let o = 0;
	for (let y = 0; y < h; y++) {
		raw[o++] = 0;
		let i = y * stride;
		for (let xx = 0; xx < w; xx++, i += bytes) {
			raw[o++] = src[i + r];
			raw[o++] = src[i + g];
			raw[o++] = src[i + b];
		}
	}
	const ihdr = Buffer.alloc(13);
	ihdr.writeUInt32BE(w, 0);
	ihdr.writeUInt32BE(h, 4);
	ihdr[8] = 8; // bit depth
	ihdr[9] = 2; // RGB
	return Buffer.concat([
		Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
		chunk("IHDR", ihdr),
		chunk("IDAT", await deflateAsync(raw, { level: 6 })),
		chunk("IEND", Buffer.alloc(0)),
	]);
}
