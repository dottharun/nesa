// Minimal X11 client over the unix socket: no deps, no child processes.
// Just enough protocol for screenshots: setup + auth, atoms, selection owner, GetImage, DAMAGE.
// Spec: https://www.x.org/releases/X11R7.7/doc/xproto/x11protocol.html

import { readFileSync } from "node:fs";
import { hostname, homedir } from "node:os";
import { connect as netConnect } from "node:net";
import { join } from "node:path";

const pad4 = (n) => (4 - (n % 4)) % 4;

/** ":1", ":1.0", "unix:1", "host:1" -> { host, display, screen } */
export function parseDisplay(name = process.env.DISPLAY) {
	const m = /^([^:]*):(\d+)(?:\.(\d+))?$/.exec(name ?? "");
	if (!m) throw new Error(`bad or missing DISPLAY: ${JSON.stringify(name)}`);
	return { host: m[1], display: m[2], screen: Number(m[3] ?? 0) };
}

/** MIT-MAGIC-COOKIE-1 for this display from ~/.Xauthority, or null. */
function readCookie(display, host) {
	let buf;
	try {
		buf = readFileSync(process.env.XAUTHORITY ?? join(homedir(), ".Xauthority"));
	} catch {
		return null;
	}
	const local = host === "" || host === "unix" ? hostname() : host;
	let o = 0;
	const str = () => {
		const n = buf.readUInt16BE(o);
		const s = buf.subarray(o + 2, o + 2 + n);
		o += 2 + n;
		return s;
	};
	while (o + 2 <= buf.length) {
		const family = buf.readUInt16BE(o);
		o += 2;
		const addr = str().toString("latin1");
		const num = str().toString("latin1");
		const name = str().toString("latin1");
		const data = str();
		// 256 = FamilyLocal, 65535 = FamilyWild
		const hostOk = family === 65535 || (family === 256 && addr === local);
		if (hostOk && (num === "" || num === display) && name === "MIT-MAGIC-COOKIE-1") return { name, data };
	}
	return null;
}

export class X11 {
	/** Connect and finish the setup handshake. */
	static async open(displayName) {
		const { host, display, screen } = parseDisplay(displayName);
		const x = new X11();
		const unix = host === "" || host === "unix";
		x.sock = unix
			? netConnect(`/tmp/.X11-unix/X${display}`)
			: netConnect(6000 + Number(display), host);
		await new Promise((res, rej) => {
			x.sock.once("connect", res);
			x.sock.once("error", rej);
		});
		x.sock.on("data", (c) => x.#onData(c));
		x.sock.on("error", (e) => x.#fail(e));
		x.sock.on("close", () => x.#fail(new Error("X connection closed")));
		await x.#setup(readCookie(display, host), screen);
		return x;
	}

	sock;
	seq = 0;
	#chunks = [];
	#have = 0;
	#setupWait = null;
	#pending = new Map(); // seq -> {resolve, reject}
	#voidErrors = [];
	#events = new Set();
	#dead = null;

	// --- wire -----------------------------------------------------------------------

	#onData(chunk) {
		this.#chunks.push(chunk);
		this.#have += chunk.length;
		this.#pump();
	}

	/** First n bytes as one Buffer (concatenates at most once per message). */
	#peek(n) {
		if (this.#chunks[0].length < n) this.#chunks = [Buffer.concat(this.#chunks)];
		return this.#chunks[0];
	}

	#take(n) {
		const b = this.#peek(n);
		const out = b.subarray(0, n);
		if (b.length === n) this.#chunks.shift();
		else this.#chunks[0] = b.subarray(n);
		this.#have -= n;
		return out;
	}

	#pump() {
		while (this.#have > 0) {
			if (this.#setupWait) {
				if (this.#have < 8) return;
				const n = 8 + 4 * this.#peek(8).readUInt16LE(6);
				if (this.#have < n) return;
				const w = this.#setupWait;
				this.#setupWait = null;
				w(this.#take(n));
				continue;
			}
			if (this.#have < 32) return;
			const head = this.#peek(32);
			const kind = head[0];
			if (kind === 1) {
				const n = 32 + 4 * head.readUInt32LE(4);
				if (this.#have < n) return;
				const msg = this.#take(n);
				const p = this.#pending.get(msg.readUInt16LE(2));
				this.#pending.delete(msg.readUInt16LE(2));
				p?.resolve(msg);
			} else if (kind === 0) {
				const msg = this.#take(32);
				const err = new Error(`X error ${msg[1]} (request ${msg[10]}.${msg.readUInt16LE(8)}, value 0x${msg.readUInt32LE(4).toString(16)})`);
				const s = msg.readUInt16LE(2);
				const p = this.#pending.get(s);
				if (p) {
					this.#pending.delete(s);
					p.reject(err);
				} else this.#voidErrors.push(err);
			} else {
				const ev = this.#take(32);
				for (const fn of this.#events) fn(ev);
			}
		}
	}

	#fail(err) {
		if (this.#dead) return;
		this.#dead = err;
		for (const p of this.#pending.values()) p.reject(err);
		this.#pending.clear();
	}

	/** Send a request. With reply=true resolves with the raw reply buffer. */
	#req(buf, reply = false) {
		if (this.#dead) return Promise.reject(this.#dead);
		buf.writeUInt16LE(buf.length / 4, 2);
		this.seq = (this.seq + 1) & 0xffff;
		this.sock.write(buf);
		if (!reply) return Promise.resolve();
		return new Promise((resolve, reject) => this.#pending.set(this.seq, { resolve, reject }));
	}

	/** Round trip; throws the first error caused by an earlier request without a reply. */
	async sync() {
		await this.#req(Buffer.alloc(4, 0).fill(43, 0, 1), true); // GetInputFocus
		if (this.#voidErrors.length) throw this.#voidErrors.shift();
	}

	onEvent(fn) {
		this.#events.add(fn);
		return () => this.#events.delete(fn);
	}

	close() {
		this.#fail(new Error("closed"));
		this.sock.destroy();
	}

	// --- setup ----------------------------------------------------------------------

	async #setup(cookie, screenNo) {
		const name = cookie ? Buffer.from(cookie.name, "latin1") : Buffer.alloc(0);
		const data = cookie ? cookie.data : Buffer.alloc(0);
		const head = Buffer.alloc(12);
		head[0] = 0x6c; // 'l': little endian
		head.writeUInt16LE(11, 2);
		head.writeUInt16LE(0, 4);
		head.writeUInt16LE(name.length, 6);
		head.writeUInt16LE(data.length, 8);
		const reply = new Promise((res) => (this.#setupWait = res));
		this.sock.write(Buffer.concat([head, name, Buffer.alloc(pad4(name.length)), data, Buffer.alloc(pad4(data.length))]));
		const r = await reply;
		if (r[0] !== 1) {
			const reason = r.subarray(8, 8 + r[1]).toString("latin1");
			throw new Error(`X setup refused: ${reason || "authentication needed"}`);
		}
		this.idBase = r.readUInt32LE(12);
		this.idMask = r.readUInt32LE(16);
		this.nextId = 0;
		const vendorLen = r.readUInt16LE(24);
		const nScreens = r[28];
		const nFormats = r[29];
		this.imageByteOrder = r[30]; // 0 = LSBFirst
		let o = 40 + vendorLen + pad4(vendorLen);
		const formats = new Map();
		for (let i = 0; i < nFormats; i++, o += 8) formats.set(r[o], { bpp: r[o + 1], pad: r[o + 2] });
		if (screenNo >= nScreens) throw new Error(`X screen ${screenNo} does not exist`);
		for (let s = 0; s < nScreens; s++) {
			const scr = {
				root: r.readUInt32LE(o),
				width: r.readUInt16LE(o + 20),
				height: r.readUInt16LE(o + 22),
				rootVisual: r.readUInt32LE(o + 32),
				rootDepth: r[o + 38],
			};
			const nDepths = r[o + 39];
			o += 40;
			for (let d = 0; d < nDepths; d++) {
				const depth = r[o];
				const nVisuals = r.readUInt16LE(o + 2);
				o += 8;
				for (let v = 0; v < nVisuals; v++, o += 24) {
					if (r.readUInt32LE(o) === scr.rootVisual) {
						scr.visual = {
							cls: r[o + 4], // 4 = TrueColor, 5 = DirectColor
							red: r.readUInt32LE(o + 8),
							green: r.readUInt32LE(o + 12),
							blue: r.readUInt32LE(o + 16),
							depth,
						};
					}
				}
			}
			if (s === screenNo) this.screen = scr;
		}
		this.screen.format = formats.get(this.screen.rootDepth);
		this.screenNo = screenNo;
	}

	newId() {
		return this.idBase | (this.nextId++ & this.idMask);
	}

	// --- core requests ----------------------------------------------------------------

	async internAtom(name, onlyIfExists = true) {
		const n = Buffer.from(name, "latin1");
		const b = Buffer.alloc(8 + n.length + pad4(n.length));
		b[0] = 16;
		b[1] = onlyIfExists ? 1 : 0;
		b.writeUInt16LE(n.length, 4);
		n.copy(b, 8);
		return (await this.#req(b, true)).readUInt32LE(8);
	}

	async getSelectionOwner(atom) {
		const b = Buffer.alloc(8);
		b[0] = 23;
		b.writeUInt32LE(atom, 4);
		return (await this.#req(b, true)).readUInt32LE(8);
	}

	/** ZPixmap GetImage. Resolves { depth, data } with data = raw scanlines. */
	async getImage(drawable, x, y, w, h) {
		const b = Buffer.alloc(20);
		b[0] = 73;
		b[1] = 2; // ZPixmap
		b.writeUInt32LE(drawable, 4);
		b.writeInt16LE(x, 8);
		b.writeInt16LE(y, 10);
		b.writeUInt16LE(w, 12);
		b.writeUInt16LE(h, 14);
		b.writeUInt32LE(0xffffffff, 16);
		const r = await this.#req(b, true);
		return { depth: r[1], data: r.subarray(32) };
	}

	async queryExtension(name) {
		const n = Buffer.from(name, "latin1");
		const b = Buffer.alloc(8 + n.length + pad4(n.length));
		b[0] = 98;
		b.writeUInt16LE(n.length, 4);
		n.copy(b, 8);
		const r = await this.#req(b, true);
		return r[8] ? { opcode: r[9], firstEvent: r[10], firstError: r[11] } : null;
	}

	// --- DAMAGE -----------------------------------------------------------------------
	// https://gitlab.freedesktop.org/xorg/proto/xorgproto/-/blob/master/damageproto.txt

	async initDamage() {
		const ext = await this.queryExtension("DAMAGE");
		if (!ext) return null;
		const b = Buffer.alloc(12);
		b[0] = ext.opcode;
		b[1] = 0; // QueryVersion, required before any other DAMAGE request
		b.writeUInt32LE(1, 4);
		b.writeUInt32LE(1, 8);
		await this.#req(b, true);
		this.damage = ext;
		return ext;
	}

	/** level 3 = NonEmpty: one event per empty -> non-empty transition, re-armed by damageSubtract. */
	damageCreate(drawable, level = 3) {
		const id = this.newId();
		const b = Buffer.alloc(16);
		b[0] = this.damage.opcode;
		b[1] = 1;
		b.writeUInt32LE(id, 4);
		b.writeUInt32LE(drawable, 8);
		b[12] = level;
		this.#req(b);
		return id;
	}

	damageSubtract(id) {
		const b = Buffer.alloc(16);
		b[0] = this.damage.opcode;
		b[1] = 3;
		b.writeUInt32LE(id, 4); // repair = parts = None: clear everything
		this.#req(b);
	}

	damageDestroy(id) {
		const b = Buffer.alloc(8);
		b[0] = this.damage.opcode;
		b[1] = 2;
		b.writeUInt32LE(id, 4);
		this.#req(b);
	}

	isDamageNotify(ev) {
		return this.damage && (ev[0] & 0x7f) === this.damage.firstEvent;
	}
}
