// The milestone episodes' renderer. An episode page loads three scripts:
//
//   out/data.js   window.M, everything taken from the tag (data.py)
//   engine.js     this file: how each kind of shot is drawn
//   episode.js    window.EPISODE: the diagram, the shots, the captions
//
// Every frame is a pure function of (shot, t), so a render is repeatable.
// The contract with lib/render.py is the film's: window.READY, window.SHOTS(),
// window.frame(id, t, opts) -> a PNG data URL. Colours are Catppuccin Mocha,
// the terminal demos' theme, so canvas shots and recordings meet cleanly.
'use strict';
window.LOAD_ERRORS = [];
window.addEventListener('error', e => window.LOAD_ERRORS.push(`${(e.filename || '').split('/').pop()}:${e.lineno} ${e.message}`));
const W = 1600, H = 1000, BY = 880;           // canvas; the caption band starts at BY
const cv = document.getElementById('c'), x = cv.getContext('2d');
const C = {crust:'#11111b', mantle:'#181825', base:'#1e1e2e', s0:'#313244', s1:'#45475a', s2:'#585b70',
  ov:'#6c7086', ov2:'#9399b2', sub:'#a6adc8', text:'#cdd6f4', mauve:'#cba6f7', blue:'#89b4fa',
  sky:'#89dceb', teal:'#94e2d5', green:'#a6e3a1', peach:'#fab387', pink:'#f5c2e7', red:'#f38ba8',
  yellow:'#f9e2af', lav:'#b4befe', flamingo:'#f2cdcd'};
const SANS = '"Avenir Next", "Helvetica Neue", Helvetica, Arial, sans-serif';
const MONO = 'Menlo, "SF Mono", monospace';

// ---------- small helpers ----------
const clamp = (v, a = 0, b = 1) => Math.max(a, Math.min(b, v));
const P = (t, s, d) => d <= 0 ? (t >= s ? 1 : 0) : clamp((t - s) / d);
const eo = p => 1 - Math.pow(1 - p, 3);
const eio = p => p < .5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2;
const lerp = (a, b, p) => a + (b - a) * p;
const lerpA = (a, b, p) => a.map((v, i) => lerp(v, b[i], p));
function hexA(h, a) { const n = parseInt(h.slice(1), 16); return `rgba(${n >> 16},${n >> 8 & 255},${n & 255},${a})`; }
function rrect(X, Y, w, h, r) { x.beginPath(); x.roundRect(X, Y, w, h, r); }
function font(size, weight = 500, mono = false) { return `${weight} ${size}px ${mono ? MONO : SANS}`; }
function text(s, X, Y, o = {}) {
  x.save(); x.globalAlpha *= (o.alpha ?? 1); x.font = o.font || font(30, 600);
  x.fillStyle = o.color || C.text; x.textAlign = o.align || 'left'; x.textBaseline = o.base || 'alphabetic';
  x.letterSpacing = (o.ls || 0) + 'px'; x.fillText(s, X, Y); const w = x.measureText(s).width; x.restore(); return w;
}
function measure(s, f) { x.save(); x.font = f; x.letterSpacing = '0px'; const w = x.measureText(s).width; x.restore(); return w; }
function ellipsis(s, f, maxW) {
  if (measure(s, f) <= maxW) return s;
  let lo = 0, hi = s.length;
  while (lo < hi) { const m = (lo + hi + 1) >> 1; if (measure(s.slice(0, m) + '…', f) <= maxW) lo = m; else hi = m - 1; }
  return s.slice(0, lo) + '…';
}
// Inline `code` spans render in mono teal on a pill.
function tokens(s) {
  const out = [];
  String(s).split('`').forEach((part, i) => {
    if (!part) return;
    if (i % 2) out.push({t: part, code: true});
    else part.split(/(\s+)/).forEach(w => { if (w) out.push({t: w, code: false, sp: /^\s+$/.test(w)}); });
  });
  return out;
}
function tfont(tk, size, weight) { return tk.code ? font(Math.round(size * .84), 500, true) : font(size, weight); }
function tw(tk, size, weight) { return measure(tk.t, tfont(tk, size, weight)) + (tk.code ? 14 : 0); }
function wrap(s, maxW, size, weight = 500) {
  const lines = [[]]; let w = 0;
  for (const tk of tokens(s)) {
    const k = tw(tk, size, weight);
    if (tk.sp) { if (w > 0) { lines.at(-1).push(tk); w += k; } continue; }
    if (w + k > maxW && w > 0) { while (lines.at(-1).length && lines.at(-1).at(-1).sp) lines.at(-1).pop(); lines.push([]); w = 0; }
    lines.at(-1).push(tk); w += k;
  }
  return lines;
}
function lineWidth(line, size, weight) { return line.reduce((a, tk) => a + tw(tk, size, weight), 0); }
function drawLine(line, X, Y, size, o = {}) {
  let cx = X; const weight = o.weight || 500;
  for (const tk of line) {
    const k = tw(tk, size, weight);
    x.save(); x.globalAlpha *= (o.alpha ?? 1);
    if (tk.code) {
      x.fillStyle = hexA(C.s0, .95); rrect(cx + 2, Y - size * .8, k - 4, size * 1.06, 7); x.fill();
      x.font = tfont(tk, size, weight); x.fillStyle = o.code || C.teal; x.fillText(tk.t, cx + 7, Y - size * .02);
    } else { x.font = tfont(tk, size, weight); x.fillStyle = o.color || C.text; x.fillText(tk.t, cx, Y); }
    x.restore(); cx += k;
  }
  return cx - X;
}
// A wrapped paragraph; returns the height used.
function para(s, X, Y, maxW, size, o = {}) {
  const lh = size * (o.lh || 1.38); const lines = wrap(s, maxW, size, o.weight);
  lines.forEach((ln, i) => {
    const w = lineWidth(ln, size, o.weight);
    const lx = o.align === 'center' ? X - w / 2 : X;
    drawLine(ln, lx, Y + i * lh, size, o);
  });
  return lines.length * lh;
}
function bullets(items, X, Y, maxW, size, o = {}) {
  let y = Y;
  for (const it of items) {
    const [s, badge] = Array.isArray(it) ? it : [it, null];
    x.save(); x.globalAlpha *= (o.alpha ?? 1); x.fillStyle = o.dot || C.mauve;
    x.beginPath(); x.arc(X + 6, y - size * .33, 4.5, 0, 6.283); x.fill(); x.restore();
    const bw = badge ? measure(badge, font(size * .72, 700)) + 20 : 0;
    const h = para(s, X + 24, y, maxW - 24 - (badge ? bw + 12 : 0), size, o);
    if (badge) pill(badge, X + maxW - bw, y - size * .78, size * .72, o.badge || C.peach, o.alpha ?? 1);
    y += h + size * .55;
  }
  return y - Y;
}
function pill(s, X, Y, size, color, alpha = 1, mono = false) {
  const f = font(size, 700, mono), w = measure(s, f) + 20, h = size * 1.45;
  x.save(); x.globalAlpha *= alpha; x.fillStyle = hexA(color, .16); x.strokeStyle = hexA(color, .55); x.lineWidth = 1.5;
  rrect(X, Y, w, h, h / 2); x.fill(); x.stroke();
  x.font = f; x.fillStyle = color; x.textBaseline = 'middle'; x.fillText(s, X + 10, Y + h / 2 + 1); x.restore();
  return w;
}
function eyebrow(s, X, Y, color = C.mauve, alpha = 1, align = 'left') {
  return text(s.toUpperCase(), X, Y, {font: font(17, 700), color, ls: 3, alpha, align});
}
function veil(a, h = BY, color = C.base) { if (a <= 0) return; x.save(); x.globalAlpha = clamp(a); x.fillStyle = color; x.fillRect(0, 0, W, h); x.restore(); }
function check(cx, cy, s, color, p = 1) {           // a tick mark drawn by p in 0..1
  x.save(); x.strokeStyle = color; x.lineWidth = s * .16; x.lineCap = 'round'; x.lineJoin = 'round';
  const a = [cx - s * .32, cy + s * .02], b = [cx - s * .08, cy + s * .26], c = [cx + s * .36, cy - s * .26];
  x.beginPath(); x.moveTo(...a);
  const p1 = clamp(p * 2), p2 = clamp(p * 2 - 1);
  x.lineTo(lerp(a[0], b[0], p1), lerp(a[1], b[1], p1));
  if (p2 > 0) x.lineTo(lerp(b[0], c[0], p2), lerp(b[1], c[1], p2));
  x.stroke(); x.restore();
}

// ---------- the backdrop: quiet, so diagrams and code stay readable ----------
function backdrop(t) {
  x.fillStyle = C.base; x.fillRect(0, 0, W, H);
  for (const [c, a, gx, gy, r] of [[C.mauve, .10, 260 + 90 * Math.sin(t * .07), 180, 620],
                                    [C.blue, .08, 1350 + 80 * Math.cos(t * .06), 760, 680]]) {
    const g = x.createRadialGradient(gx, gy, 0, gx, gy, r);
    g.addColorStop(0, hexA(c, a)); g.addColorStop(1, hexA(c, 0)); x.fillStyle = g; x.fillRect(0, 0, W, BY);
  }
  x.fillStyle = hexA(C.text, .035);
  for (let gy = 20; gy < BY; gy += 40) for (let gx = 20; gx < W; gx += 40) x.fillRect(gx, gy, 2, 2);
}

// ---------- captions: the band under every shot ----------
function captionAt(shot, t) {
  const say = shot.say || [];
  for (let i = say.length - 1; i >= 0; i--) if (t >= say[i][0]) {
    const end = i + 1 < say.length ? say[i + 1][0] : shot.dur;
    return {s: say[i][1], a: Math.min(P(t, say[i][0], .3), 1 - P(t, end - .3, .3))};
  }
  return null;
}
function band(shot, t, solid = false) {
  x.save(); x.fillStyle = C.crust; x.fillRect(0, BY, W, H - BY);
  x.fillStyle = hexA(C.s0, .9); x.fillRect(0, BY, W, 1.5); x.restore();
  text(crumb(shot), 40, BY + 30, {font: font(14, 700, true), color: C.ov, ls: 1.5});
  const c = captionAt(shot, t);
  if (!c) return;
  const lines = wrap(c.s, 1380, 27);
  const y0 = lines.length > 1 ? BY + 66 : BY + 80;
  lines.slice(0, 2).forEach((ln, i) => {
    const w = lineWidth(ln, 27);
    drawLine(ln, W / 2 - w / 2, y0 + i * 36, 27, {alpha: solid ? 1 : c.a, color: C.text});
  });
}
function crumb(shot) {
  const e = window.EPISODE, part = shot.part && e.parts[shot.part - 1];
  let s = `${e.code} · ${e.title}`.toUpperCase();
  if (part && shot.kind !== 'diagram') s += `   ·   PART ${shot.part} OF ${e.parts.length} · ${part.toUpperCase()}`;
  return s;
}

// ---------- the architecture diagram ----------
const DG = {};          // lookups, built once
function dgInit() {
  if (DG.ready) return;
  const D = window.EPISODE.diagram;
  DG.nodes = Object.fromEntries(D.nodes.map(n => [n.id, n]));
  DG.edges = D.edges;
  DG.ready = true;
}
function nodeRect(n) { return [n.x, n.y, n.w, n.h]; }
const SCREEN = {full: [0, 0, W, BY], left: [10, 10, 1070, BY - 20], mini: [1120, 44, 440, 250]};
function camRect(target, screen) {
  const D = window.EPISODE.diagram;
  const sr = SCREEN[screen] || screen;
  if (Array.isArray(target)) return target;
  if (target === 'all') { const [bx, by, bw, bh] = D.bounds; return [bx, by, bw, bh]; }
  const n = DG.nodes[target];
  const k = n.zoom || 2.9, cx = n.x + n.w / 2, cy = n.y + n.h / 2;
  let w = n.w * k, h = w * sr[3] / sr[2];
  if (h < n.h * k * .9) { h = n.h * k * .9; w = h * sr[2] / sr[3]; }
  return [cx - w / 2, cy - h / 2, w, h];
}
function evs(shot, type) { return (shot.ev || []).filter(e => e[1] === type).sort((a, b) => a[0] - b[0]); }
function track(v0, changes, t, ease = eio) {
  let v = v0;
  for (const [te, val, dur] of changes) { if (t < te) break; v = lerp(v, val, ease(P(t, te, dur))); }
  return v;
}
// Everything the diagram shows at time t of a shot. Nodes of earlier parts
// start built; this shot's `build` events build the rest.
function dstate(shot, t) {
  dgInit();
  const D = window.EPISODE.diagram, part = shot.part ?? 0, st = {t, part};
  const built0 = new Set(shot.built || []);
  st.solid = {}; st.vis = {}; st.focus = {};
  const builds = evs(shot, 'build'), shows = evs(shot, 'show'), hides = evs(shot, 'hide'), focuses = evs(shot, 'focus');
  const f0 = shot.focus ?? null;
  for (const n of D.nodes) {
    const s0 = n.kind === 'ext' || (n.part && n.part < part) || built0.has(n.id) ? 1 : 0;
    st.solid[n.id] = track(s0, builds.filter(e => [].concat(e[2]).includes(n.id)).map(e => [e[0], 1, 1.1]), t, eo);
    const v0 = n.hideUntil && part < n.hideUntil ? 0 : 1;
    const vc = [...shows.filter(e => [].concat(e[2]).includes(n.id)).map(e => [e[0], 1, .7]),
                ...hides.filter(e => [].concat(e[2]).includes(n.id)).map(e => [e[0], 0, .7])].sort((a, b) => a[0] - b[0]);
    st.vis[n.id] = track(v0, vc, t);
    st.focus[n.id] = track(f0 === n.id ? 1 : 0, focuses.map(e => [e[0], e[2] === n.id ? 1 : 0, .8]), t);
  }
  st.anyFocus = track(f0 ? 1 : 0, focuses.map(e => [e[0], e[2] ? 1 : 0, .8]), t);
  st.ctx = track(shot.ctx ?? 0, evs(shot, 'ctx').map(e => [e[0], e[2], 1.8]), t);
  st.badges = track(shot.badges ?? 0, evs(shot, 'badges').map(e => [e[0], e[2], .6]), t);
  st.noedge = track(shot.noedge ?? 0, evs(shot, 'noedge').map(e => [e[0], e[2], .8]), t);
  st.markers = track(shot.markers ?? 0, evs(shot, 'markers').map(e => [e[0], e[2], 3]), t, x => x);
  st.next = track(shot.next ?? 0, evs(shot, 'next').map(e => [e[0], e[2], 1.4]), t);
  // camera: a world rect fitted into a screen rect, both eased between keys
  let cam = camRect(shot.cam ?? 'all', shot.screen ?? 'full'), scr = SCREEN[shot.screen ?? 'full'];
  for (const [te, , target, o = {}] of evs(shot, 'cam')) {
    if (t < te) break;
    const p = eio(P(t, te, o.dur ?? 1.8)), sn = o.screen ?? 'full';
    cam = lerpA(cam, camRect(target, sn), p); scr = lerpA(scr, SCREEN[sn], p);
  }
  st.cam = cam; st.scr = scr;
  // the right-hand panel: what it shows, and how much of it
  const panels = evs(shot, 'panel');
  st.panel = shot.panel ?? null;
  for (const e of panels) if (t >= e[0] && e[2]) st.panel = e[2];
  st.panelA = track(shot.panel ? 1 : 0, panels.map(e => [e[0], e[2] ? 1 : 0, .7]), t);
  st.cap = shot.cap ?? null; st.capT = -9;
  for (const e of evs(shot, 'cap')) if (t >= e[0]) { st.cap = e[2]; st.capT = e[0]; }
  st.dod = window.EPISODE.dod.map((d, i) => {
    const tick = evs(shot, 'dod').find(e => e[2] === i);
    return d.part < part ? 1 : tick ? P(t, tick[0], .7) : 0;
  });
  st.labels = {};
  for (const e of evs(shot, 'label')) if (t >= e[0]) st.labels[e[2]] = e[3];
  st.pulses = evs(shot, 'pulse').filter(e => t >= e[0] && t < e[0] + 1.6).map(e => [e[2], (t - e[0]) / 1.6]);
  st.flows = [];
  for (const e of evs(shot, 'flow')) if (t >= e[0]) st.flows.push(...flowSteps(e[2], e[0]));
  return st;
}

// A flow is a list of steps: a packet along a path of nodes, or a pulse on a node.
function flowSteps(name, t0) {
  if (name === 'replay') return replaySteps(t0);
  return (window.EPISODE.flows[name] || []).map(s => ({...s, at: s.at + t0}));
}
function edgeBetween(a, b) {
  for (const e of DG.edges) {
    if (e.from === a && e.to === b) return e.pts.map(p => [...p]);
    if (e.from === b && e.to === a) return e.pts.map(p => [...p]).reverse();
  }
  throw new Error(`no edge between ${a} and ${b}`);
}
function pathPts(path) {
  dgInit();
  const pts = [];
  for (let i = 0; i + 1 < path.length; i++) {
    const seg = edgeBetween(path[i], path[i + 1]);
    if (pts.length) seg.shift();
    pts.push(...seg);
  }
  return pts;
}
function polyLen(pts) { let L = 0; for (let i = 1; i < pts.length; i++) L += Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]); return L; }
function polyAt(pts, d) {
  for (let i = 1; i < pts.length; i++) {
    const L = Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
    if (d <= L) return [lerp(pts[i - 1][0], pts[i][0], d / L), lerp(pts[i - 1][1], pts[i][1], d / L)];
    d -= L;
  }
  return pts.at(-1);
}
function stepDur(s) { return s.dur ?? Math.max(.7, polyLen(pathPts(s.path)) / 430); }

// The free run, paced from M0's own trace: one packet per event.
function replaySteps(t0) {
  const ev = window.M.replay.events, out = [];
  let t = t0;
  const short = s => s.replace(/\s+/g, ' ').trim();
  for (const e of ev) {
    out.push({at: t + .15, path: ['loop', 'trace', 'tracesdir'], small: true, label: e.type, color: C.ov2, trace: e, dur: 1.1});
    if (e.type === 'session_start') { out.push({at: t, path: ['developer', 'main', 'loop'], label: 'the G1 task', color: C.peach}); t += 2.1; }
    else if (e.type === 'context_assembled') { out.push({at: t, pulse: 'loop', label: `turn ${e.turn}`, color: C.lav}); t += .55; }
    else if (e.type === 'model_response') {
      const calls = ev.filter(f => f.type === 'tool_call_start' && f.turn === e.turn).length;
      out.push({at: t, path: ['loop', 'fake'], label: 'history', color: C.yellow, dur: .75}); t += .8;
      out.push({at: t, path: ['fake', 'loop'], label: calls ? `${calls} tool call` : 'no tool calls: done', color: C.yellow, dur: .75}); t += .95;
    } else if (e.type === 'tool_call_start') {
      out.push({at: t, path: ['loop', 'tools', 'workspace'], label: short(e.args?.cmd || '').slice(0, 34), color: C.teal}); t += 1.15;
    } else if (e.type === 'tool_call_end') {
      const code = /^exit=(\d+)/.exec(e.output || '')?.[1] ?? '?';
      out.push({at: t, path: ['workspace', 'tools', 'loop'], label: `exit=${code} · ${e.output_chars} chars`, color: code === '0' ? C.green : C.red}); t += 1.15;
    } else if (e.type === 'session_end') { out.push({at: t, pulse: 'loop', label: `session_end · ${e.stop_reason}`, color: C.green}); t += 1.2; }
  }
  return out;
}
function replayLength() { const s = replaySteps(0); return Math.max(...s.map(v => v.at + (v.pulse ? 1.6 : stepDur(v)))); }

function nodeAlpha(st, id) {
  const n = DG.nodes[id];
  const inner = n.kind === 'ext' ? 1 : 1 - st.ctx;
  return st.vis[id] * inner * (1 - .72 * st.anyFocus * (1 - st.focus[id]));
}
function drawFrame(st) {
  const D = window.EPISODE.diagram, [fx, fy, fw, fh] = D.frame, k = st.ctx;
  x.save();
  x.fillStyle = hexA(C.s0, .55 * k); rrect(fx, fy, fw, fh, 28); x.fill();
  x.strokeStyle = hexA(C.mauve, .28 + .25 * k); x.lineWidth = 2; x.setLineDash(k > .5 ? [] : [10, 8]);
  rrect(fx, fy, fw, fh, 28); x.stroke(); x.setLineDash([]);
  // the legend on the border: "hx", which grows into the centred title in context view
  const s = lerp(30, 150, k), cx = lerp(fx + 52, fx + fw / 2, k), cy = lerp(fy, fy + fh / 2 - 30, k);
  x.fillStyle = C.base; x.globalAlpha = 1 - k; x.fillRect(fx + 24, fy - 18, 58, 36); x.globalAlpha = 1;
  x.font = font(s, 700); x.textAlign = 'center'; x.textBaseline = 'middle';
  const g = x.createLinearGradient(cx - s, cy, cx + s, cy);
  g.addColorStop(0, C.mauve); g.addColorStop(.5, C.blue); g.addColorStop(1, C.teal);
  x.fillStyle = g; x.fillText('hx', cx, cy);
  x.restore();
  if (k > .01) {
    text('a coding-agent harness: everything between the model and the world', fx + fw / 2, fy + fh / 2 + 70,
         {font: font(26, 500), color: C.sub, align: 'center', alpha: k});
  }
}
function arrowHead(a, b, size, color) {
  const ang = Math.atan2(b[1] - a[1], b[0] - a[0]);
  x.save(); x.fillStyle = color; x.translate(b[0], b[1]); x.rotate(ang);
  x.beginPath(); x.moveTo(0, 0); x.lineTo(-size, -size * .55); x.lineTo(-size, size * .55); x.closePath(); x.fill(); x.restore();
}
function edgeLabelPos(e) {
  if (e.lp) return e.lp;
  let best = 0, bi = 1;
  for (let i = 1; i < e.pts.length; i++) {
    const L = Math.hypot(e.pts[i][0] - e.pts[i - 1][0], e.pts[i][1] - e.pts[i - 1][1]);
    if (L > best) { best = L; bi = i; }
  }
  const a = e.pts[bi - 1], b = e.pts[bi];
  return [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
}
function drawEdge(e, st) {
  const ctxEdge = !!e.ctx;
  const a = ctxEdge ? st.ctx * (DG.nodes[e.from] ? st.vis[e.from] : 1) : (1 - st.ctx) * Math.min(st.vis[e.from], st.vis[e.to]);
  if (a <= .01) return;
  const solid = ctxEdge ? 1 : Math.min(st.solid[e.from], st.solid[e.to]);
  const dim = ctxEdge ? 1 : Math.min(nodeAlpha(st, e.from) / Math.max(st.vis[e.from], .001), nodeAlpha(st, e.to) / Math.max(st.vis[e.to], .001));
  const col = e.kind === 'test' ? C.yellow : e.kind === 'ext' ? C.ov2 : C.lav;
  x.save(); x.globalAlpha = a * Math.max(dim, .35);
  for (const [layer, la] of [['ghost', 1 - solid], ['solid', solid]]) {
    if (la <= .01) continue;
    x.save(); x.globalAlpha *= la;
    x.strokeStyle = layer === 'ghost' ? hexA(C.ov, .6) : hexA(col, .85); x.lineWidth = layer === 'ghost' ? 2 : 2.6;
    x.setLineDash(layer === 'ghost' || e.kind === 'test' ? [7, 7] : []); x.lineJoin = 'round';
    x.beginPath(); x.moveTo(...e.pts[0]); for (const p of e.pts.slice(1)) x.lineTo(...p); x.stroke(); x.setLineDash([]);
    arrowHead(e.pts.at(-2), e.pts.at(-1), 13, layer === 'ghost' ? hexA(C.ov, .6) : col);
    x.restore();
  }
  if (e.label) {
    const [lx, ly] = edgeLabelPos(e), f = font(15, 500, true), w = measure(e.label, f) + 14;
    x.fillStyle = C.base; rrect(lx - w / 2, ly - 12, w, 24, 6); x.fill();
    x.font = f; x.fillStyle = solid > .5 ? (e.kind === 'ext' ? C.sub : col) : C.ov; x.textAlign = 'center'; x.textBaseline = 'middle';
    x.fillText(e.label, lx, ly + 1);
  }
  x.restore();
}
function drawNode(n, st, t) {
  const a = nodeAlpha(st, n.id); if (a <= .01) return;
  const s = st.solid[n.id], f = st.focus[n.id], lab = {...n, ...(st.labels[n.id] || {})};
  const ext = n.kind === 'ext', col = n.color || C.lav;
  const [X, Y, w, h] = nodeRect(n);
  x.save(); x.globalAlpha = a;
  // the moment of being built: a short bloom
  const bloom = Math.sin(Math.PI * clamp(s)) * (n.kind === 'ext' ? 0 : 1);
  if (bloom > .02 || f > .02) { x.shadowColor = hexA(col, .55 * Math.max(bloom, f * .8)); x.shadowBlur = 46 * Math.max(bloom, f); }
  if (s > .01) {
    x.save(); x.globalAlpha *= s;
    const g = x.createLinearGradient(X, Y, X, Y + h);
    g.addColorStop(0, ext ? C.mantle : hexA(C.s0, .98)); g.addColorStop(1, ext ? C.crust : C.mantle);
    x.fillStyle = g; rrect(X, Y, w, h, 14); x.fill(); x.shadowBlur = 0;
    x.strokeStyle = ext ? C.s1 : hexA(col, .85); x.lineWidth = ext ? 2 : 2.4;
    if (n.kind === 'test') x.setLineDash([8, 6]);
    rrect(X, Y, w, h, 14); x.stroke(); x.setLineDash([]);
    if (!ext) { x.fillStyle = col; rrect(X, Y + 14, 5, h - 28, 2.5); x.fill(); }
    x.restore();
  }
  x.shadowBlur = 0;
  if (s < .99) {
    x.save(); x.globalAlpha *= 1 - s; x.strokeStyle = hexA(C.ov, .7); x.lineWidth = 2; x.setLineDash([8, 7]);
    rrect(X, Y, w, h, 14); x.stroke(); x.restore();
  }
  if (f > .01) { x.save(); x.globalAlpha *= f; x.strokeStyle = col; x.lineWidth = 3.2; rrect(X - 5, Y - 5, w + 10, h + 10, 18); x.stroke(); x.restore(); }
  // text
  const tc = s > .5 ? (ext ? C.sub : C.text) : C.ov2;
  const hasChips = lab.chips && lab.chips.length;
  const fileZone = n.files && !ext ? 24 : 0, block = 27 + (lab.sub ? 28 : 0);
  const ty = hasChips ? Y + 38 : Y + (h - fileZone - block) / 2 + 25;
  text(lab.label, X + 22, ty, {font: font(ext ? 24 : 27, 700), color: tc});
  if (lab.sub) text(lab.sub, X + 22, ty + 28, {font: font(17, 500), color: s > .5 ? C.sub : C.ov, alpha: .95});
  if (hasChips) {
    let cx = X + 20; const cy = Y + 58;
    for (const c of lab.chips) { cx += pill(c, cx, cy, 13, s > .5 ? col : C.ov, 1, true) + 6; }
  }
  if (n.files && s > .05 && !ext) {
    const lines = n.files.reduce((a2, p) => a2 + (window.M.lines[p] || 0), 0);
    const lw = lines ? measure(`${lines} lines`, font(13, 600, true)) + 14 : 0;
    const ftxt = ellipsis(n.fileLabel || n.files[0], font(13, 500, true), w - 30 - lw);
    text(ftxt, X + 22, Y + h - 14, {font: font(13, 500, true), color: C.ov, alpha: s});
    if (lines) text(`${lines} lines`, X + w - 14, Y + h - 14, {font: font(13, 600, true), color: hexA(col, .9), align: 'right', alpha: s});
  }
  if (st.badges > .01 && n.part) {
    x.save(); x.globalAlpha *= st.badges; x.fillStyle = s > .5 ? col : C.s1;
    x.beginPath(); x.arc(X + w - 4, Y + 4, 17, 0, 6.283); x.fill();
    text(String(n.part), X + w - 4, Y + 11, {font: font(19, 800), color: C.crust, align: 'center'}); x.restore();
  }
  x.restore();
}
function drawPulse(id, p, color, label) {
  const n = DG.nodes[id], [X, Y, w, h] = nodeRect(n);
  x.save(); x.globalAlpha = (1 - p) * .9; x.strokeStyle = color || C.lav; x.lineWidth = 3;
  const g = 6 + 26 * eo(p); rrect(X - g, Y - g, w + 2 * g, h + 2 * g, 14 + g); x.stroke(); x.restore();
  if (label) packetLabel(label, X + w / 2, Y - 18, color || C.lav, Math.min(1, (1 - p) * 3));
}
function packetLabel(s, px, py, color, a = 1, small = false) {
  const f = font(small ? 12 : 15, 600, true), w = measure(s, f) + 16, h = small ? 20 : 26;
  x.save(); x.globalAlpha *= a; x.fillStyle = hexA(C.crust, .92); x.strokeStyle = hexA(color, .7); x.lineWidth = 1.5;
  rrect(px - w / 2, py - h / 2, w, h, h / 2); x.fill(); x.stroke();
  x.font = f; x.fillStyle = color; x.textAlign = 'center'; x.textBaseline = 'middle'; x.fillText(s, px, py + 1); x.restore();
}
function drawFlows(st) {
  const t = st.t;
  for (const s of st.flows) {
    if (s.pulse) { if (t >= s.at && t < s.at + 1.6) drawPulse(s.pulse, (t - s.at) / 1.6, s.color, s.label); continue; }
    const d = stepDur(s); if (t < s.at || t > s.at + d + .15) continue;
    const pts = pathPts(s.path), L = polyLen(pts), p = eio(clamp((t - s.at) / d));
    const [px, py] = polyAt(pts, L * p), fade = 1 - P(t, s.at + d, .15);
    x.save(); x.globalAlpha = fade; x.shadowColor = s.color; x.shadowBlur = s.small ? 10 : 22;
    x.fillStyle = s.color; x.beginPath(); x.arc(px, py, s.small ? 5 : 9, 0, 6.283); x.fill(); x.restore();
    if (s.label && !s.small) packetLabel(s.label, px, py - 26, s.color, fade);
  }
}
// The milestone's deliberate shortcuts: a numbered red badge on each part they
// belong to; the panel lists what each number means and which milestone fixes it.
function drawMarkers(st) {
  if (st.markers <= 0) return;
  const list = window.EPISODE.shortcuts, seen = {};
  list.forEach((m, i) => {
    const a = clamp(st.markers * list.length - i), n = DG.nodes[m.node];
    const k = seen[m.node] = (seen[m.node] ?? -1) + 1;
    if (a <= 0) return;
    const bx = n.x + 22 + k * 34, by = n.y - 2;
    x.save(); x.globalAlpha = eo(a); x.fillStyle = C.red; x.shadowColor = C.red; x.shadowBlur = 14;
    x.beginPath(); x.arc(bx, by, 15, 0, 6.283); x.fill(); x.shadowBlur = 0;
    text(String(i + 1), bx, by + 6, {font: font(16, 800), color: C.crust, align: 'center'}); x.restore();
  });
}
function drawNoEdge(st) {
  if (st.noedge <= .01) return;
  const spec = window.EPISODE.noedge, a = st.noedge;
  x.save(); x.globalAlpha = a; x.strokeStyle = C.red; x.lineWidth = 2.5; x.setLineDash([6, 8]);
  x.beginPath(); x.moveTo(...spec.pts[0]); for (const p of spec.pts.slice(1)) x.lineTo(...p); x.stroke(); x.setLineDash([]);
  const [cx, cy] = spec.cross;
  x.fillStyle = C.base; x.beginPath(); x.arc(cx, cy, 17, 0, 6.283); x.fill();
  x.strokeStyle = C.red; x.lineWidth = 4; x.lineCap = 'round';
  x.beginPath(); x.moveTo(cx - 8, cy - 8); x.lineTo(cx + 8, cy + 8); x.moveTo(cx + 8, cy - 8); x.lineTo(cx - 8, cy + 8); x.stroke();
  packetLabel(spec.label, spec.lp[0], spec.lp[1], C.red);
  x.restore();
}
function drawNext(st) {
  if (st.next <= .01) return;
  const spec = window.EPISODE.next, a = st.next;
  const n = DG.nodes[spec.replaces], [X, Y, w, h] = nodeRect(n);
  x.save(); x.globalAlpha = a; x.strokeStyle = C.peach; x.lineWidth = 3; x.setLineDash([10, 6]);
  rrect(X - 7, Y - 7, w + 14, h + 14, 18); x.stroke(); x.setLineDash([]);
  packetLabel(spec.replaceLabel, X + w / 2, Y + h + 26, C.peach);
  const [gx, gy, gw, gh] = spec.ghost;
  x.strokeStyle = hexA(C.peach, .8); x.lineWidth = 2; x.setLineDash([8, 7]); rrect(gx, gy, gw, gh, 14); x.stroke(); x.setLineDash([]);
  text(spec.ghostLabel, gx + 20, gy + gh / 2 - 2, {font: font(25, 700), color: C.peach});
  text(spec.ghostSub, gx + 20, gy + gh / 2 + 25, {font: font(16, 500), color: C.sub});
  x.restore();
}
function drawDiagram(st, t) {
  dgInit();
  const D = window.EPISODE.diagram, [wx, wy, ww, wh] = st.cam, [sx, sy, sw, sh] = st.scr;
  const k = Math.min(sw / ww, sh / wh), ox = sx + sw / 2 - (wx + ww / 2) * k, oy = sy + sh / 2 - (wy + wh / 2) * k;
  x.save(); x.setTransform(k, 0, 0, k, ox, oy);
  drawFrame(st);
  for (const e of D.edges) drawEdge(e, st);
  for (const e of D.ctxEdges || []) drawEdge({...e, ctx: true}, st);
  drawNoEdge(st);
  drawFlows({...st, flows: st.flows.filter(s => s.small)});
  for (const n of D.nodes) drawNode(n, st, t);
  for (const [id, p] of st.pulses) drawPulse(id, p);
  drawFlows({...st, flows: st.flows.filter(s => !s.small)});
  drawMarkers(st);
  drawNext(st);
  x.restore();
}

// ---------- the right-hand panel beside a diagram ----------
function drawPanel(st, t) {
  if (st.panelA <= .01 || !st.panel) return;
  const X = 1110, a = st.panelA;
  x.save(); x.globalAlpha = a;
  if (st.panel === 'cap' || st.panel === 'dod') {
    let y = 70;
    if (st.panel === 'cap' && st.cap) {
      const ca = P(t, st.capT, .8);
      eyebrow('What hx can do now', X, y, C.teal, ca); y += 46;
      y += para(st.cap.text, X, y, 450, 31, {weight: 700, alpha: ca, lh: 1.25}) + 6;
      if (st.cap.note) y += para(st.cap.note, X, y, 450, 20, {color: C.peach, alpha: ca});
      y += 40;
    }
    eyebrow(`${window.EPISODE.code} is done when`, X, y, C.mauve); y += 22;
    window.EPISODE.dod.forEach((d, i) => {
      const p = st.dod[i], yy = y + i * 64;
      x.save(); x.strokeStyle = p > 0 ? C.green : C.s2; x.lineWidth = 2.2; rrect(X, yy + 12, 34, 34, 8); x.stroke();
      if (p > 0) { x.fillStyle = hexA(C.green, .18 * p); rrect(X, yy + 12, 34, 34, 8); x.fill(); check(X + 17, yy + 29, 30, C.green, eo(p)); }
      x.restore();
      para(d.text, X + 50, yy + 36, 400, 21, {color: p > .5 ? C.text : C.sub});
    });
  } else if (st.panel === 'shortcuts') {
    const list = window.EPISODE.shortcuts;
    eyebrow('What M0 does wrong, on purpose', X, 70, C.red);
    let y = 112;
    list.forEach((m, i) => {
      const a = clamp(st.markers * list.length - i); if (a <= 0) return;
      x.save(); x.globalAlpha *= eo(a);
      x.fillStyle = C.red; x.beginPath(); x.arc(X + 14, y + 13, 14, 0, 6.283); x.fill();
      text(String(i + 1), X + 14, y + 19, {font: font(15, 800), color: C.crust, align: 'center'});
      const h = para(m.text, X + 40, y + 20, 330, 19, {color: C.text});
      pill(`fixed in ${m.fix}`, X + 382, y + 2, 13, C.peach);
      x.restore(); y += Math.max(h, 26) + 22;
    });
  } else if (st.panel === 'trace') {
    eyebrow('traces/<session>.jsonl', X, 70, C.teal);
    const lines = st.flows.filter(s => s.trace && t >= s.at + stepDur(s) * .95).map(s => s.trace);
    const show = lines.slice(-24);
    show.forEach((e, i) => {
      const age = t - (st.flows.find(s => s.trace === e).at + 1.05);
      const col = {session_start: C.peach, context_assembled: C.lav, model_response: C.yellow, tool_call_start: C.teal,
                   tool_call_end: C.green, session_end: C.green}[e.type] || C.sub;
      const y = 112 + i * 30;
      text(String(e.seq).padStart(2), X, y, {font: font(15, 500, true), color: C.ov, alpha: clamp(age * 4)});
      text(e.type, X + 34, y, {font: font(15, 700, true), color: col, alpha: clamp(age * 4)});
      text(ellipsis(traceDetail(e), font(14, 500, true), 230), X + 230, y, {font: font(14, 500, true), color: C.sub, alpha: clamp(age * 4)});
    });
  }
  x.restore();
}
function traceDetail(e) {
  const one = s => String(s ?? '').replace(/\s+/g, ' ').trim();
  switch (e.type) {
    case 'session_start': return one(e.task);
    case 'context_assembled': return `turn ${e.turn} · ${e.n_steps} steps`;
    case 'model_response': return `${e.input_tokens}→${e.output_tokens} tok`;
    case 'tool_call_start': return one(e.args?.cmd);
    case 'tool_call_end': return `${one(e.output).slice(0, 7)} · ${e.output_chars} ch`;
    case 'session_end': return `${e.stop_reason} · ${e.turns} turns`;
  }
  return '';
}

// ---------- syntax colouring, enough for Python, shell and plain text ----------
const KW = new Set(('False None True and as assert async await break class continue def del elif else except finally for from ' +
  'global if import in is lambda nonlocal not or pass raise return try while with yield').split(' '));
const BUILTIN = new Set('print len range str int dict list set tuple isinstance sum min max open type super float bool bytes'.split(' '));
function colourPython(lines) {
  let tri = null;                               // inside a triple-quoted string: its delimiter
  return lines.map(line => {
    const out = []; let i = 0;
    const push = (s, c, it = false) => { if (s) out.push([s, c, it]); };
    while (i < line.length) {
      if (tri) {
        const j = line.indexOf(tri, i);
        if (j < 0) { push(line.slice(i), C.green); i = line.length; break; }
        push(line.slice(i, j + 3), C.green); i = j + 3; tri = null; continue;
      }
      const rest = line.slice(i);
      let m;
      if ((m = /^#.*/.exec(rest))) { push(m[0], C.ov, true); i += m[0].length; continue; }
      if ((m = /^[rbfu]?("""|''')/.exec(rest))) {
        const d = m[1], j = rest.indexOf(d, m[0].length);
        if (j < 0) { push(rest, C.green); tri = d; i = line.length; continue; }
        push(rest.slice(0, j + 3), C.green); i += j + 3; continue;
      }
      if ((m = /^[rbfu]?("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')/.exec(rest))) { push(m[0], C.green); i += m[0].length; continue; }
      if ((m = /^@\w+/.exec(rest))) { push(m[0], C.yellow); i += m[0].length; continue; }
      if ((m = /^\d+(\.\d+)?/.exec(rest))) { push(m[0], C.peach); i += m[0].length; continue; }
      if ((m = /^[A-Za-z_]\w*/.exec(rest))) {
        const w = m[0], prev = out.length ? out.at(-1)[0].trim() : '', before = out.filter(o => o[0].trim()).at(-1)?.[0];
        let c = C.text;
        if (KW.has(w)) c = C.mauve;
        else if (before === 'def') c = C.blue;
        else if (before === 'class') c = C.yellow;
        else if (w === 'self' || w === 'cls') c = C.red;
        else if (/^[A-Z][A-Z0-9_]+$/.test(w)) c = C.peach;
        else if (/^[A-Z]/.test(w)) c = C.yellow;
        else if (BUILTIN.has(w)) c = C.teal;
        else if (rest[w.length] === '(') c = C.blue;
        push(w, c); i += w.length; continue;
      }
      push(rest[0], /[()[\]{}]/.test(rest[0]) ? C.ov2 : /[=+\-*/<>!:.,|&%]/.test(rest[0]) ? C.sky : C.text); i += 1;
    }
    return out;
  });
}
function colourShell(lines) {
  let inPy = false; const py = colourPython(lines);
  return lines.map((line, k) => {
    if (inPy) { if (line.trim() === 'PY') { inPy = false; return [[line, C.mauve]]; } return py[k]; }
    if (/<<'PY'/.test(line)) inPy = true;
    if (/^\s*#/.test(line)) return [[line, C.ov, true]];
    return line.split(/(\s+)/).map((w, j) => [w, j === 0 || /^(set|python3|bash|cd|exit)$/.test(w) ? C.mauve : /^['"]/.test(w) ? C.green : C.text]);
  });
}
function colour(file, lines) {
  if (file.endsWith('.py')) return colourPython(lines);
  if (file.endsWith('.sh')) return colourShell(lines);
  return lines.map(l => [[l, C.text]]);
}

// ---------- kinds of shot ----------
const KINDS = {};

KINDS.title = (s, t) => {
  const a = eo(P(t, .2, 1.2));
  eyebrow(s.eyebrow, W / 2, 300, C.mauve, a, 'center');
  text(s.title, W / 2, 420, {font: font(92, 700), align: 'center', alpha: eo(P(t, .5, 1.2)), ls: -1});
  text(s.sub, W / 2, 490, {font: font(32, 500), color: C.sub, align: 'center', alpha: eo(P(t, 1, 1.2))});
  let cx = W / 2 - s.chips.reduce((a2, c) => a2 + measure(c, font(18, 700)) + 34, 0) / 2;
  s.chips.forEach((c, i) => { cx += pill(c, cx, 570, 18, [C.teal, C.blue, C.lav, C.peach][i % 4], eo(P(t, 1.6 + i * .25, .8))) + 14; });
};

KINDS.coldopen = (s, t) => {
  // left: the trace streaming in; right: calc.py, before and after the fix
  const ev = window.M.replay.events, rate = s.rate || 2.4;
  eyebrow('traces/<session>.jsonl', 60, 76, C.teal, eo(P(t, .2, .8)));
  const n = Math.min(ev.length, Math.floor(Math.max(0, t - .8) * rate));
  ev.slice(Math.max(0, n - 22), n).forEach((e, i) => {
    const y = 118 + i * 31;
    const col = {session_start: C.peach, context_assembled: C.lav, model_response: C.yellow, tool_call_start: C.teal,
                 tool_call_end: C.green, session_end: C.green}[e.type] || C.sub;
    text(String(e.seq).padStart(2), 60, y, {font: font(16, 500, true), color: C.ov});
    text(e.type, 96, y, {font: font(16, 700, true), color: col});
    text(ellipsis(traceDetail(e), font(15, 500, true), 330), 300, y, {font: font(15, 500, true), color: C.sub});
  });
  const fixAt = .8 + ev.findIndex(e => e.type === 'tool_call_end' && e.turn === 4) / rate;
  const before = window.M.files['gym/g1_single/workspace/calc.py'], after = window.M.replay.calc_after;
  const pf = eo(P(t, fixAt, .9)), lines = pf < .5 ? before : after;
  const X = 720, Y = 150, a = eo(P(t, .5, 1)) * (pf < .5 ? 1 - pf * 2 : pf * 2 - 1);
  eyebrow(pf < .5 ? 'calc.py · before' : 'calc.py · after turn 4', X, 76, pf < .5 ? C.red : C.green, eo(P(t, .5, 1)));
  x.save(); x.fillStyle = hexA(C.mantle, .9); rrect(X - 20, Y - 40, 840, 420, 16); x.fill(); x.restore();
  x.save(); x.beginPath(); x.rect(X - 20, Y - 40, 840, 420); x.clip();
  colour('x.py', lines).forEach((segs, i) => {
    const y = Y + i * 34, hot = /out\.append|total \+= n/.test(lines[i]);
    if (hot) { x.save(); x.globalAlpha = a; x.fillStyle = hexA(pf < .5 ? C.red : C.green, .14); x.fillRect(X - 20, y - 24, 840, 34); x.restore(); }
    let cx = X;
    for (const [seg, c] of segs) { cx += text(seg, cx, y, {font: font(20, 500, true), color: c, alpha: a}); }
  });
  x.restore();
  const pa = eo(P(t, s.passAt, .8));
  if (pa > 0) {
    pill('test.sh: PASS', X, 560, 24, C.green, pa);
    text(s.punch, X, 660, {font: font(40, 700), alpha: eo(P(t, s.passAt + .8, 1))});
  }
};

KINDS.cards = (s, t) => {
  eyebrow(s.eyebrow, 80, 110, s.color || C.mauve, eo(P(t, .1, .8)));
  para(s.title, 80, 172, 1440, 46, {weight: 700, alpha: eo(P(t, .3, .9)), lh: 1.2});
  const n = s.items.length, gap = 36, w = (1440 - gap * (n - 1)) / n, y0 = s.top || 300;
  s.items.forEach((it, i) => {
    const a = eo(P(t, s.at[i], .9)); if (a <= 0) return;
    const X = 80 + i * (w + gap), dy = (1 - a) * 30, col = it.color || C.lav;
    x.save(); x.globalAlpha = a; x.translate(0, dy);
    x.fillStyle = hexA(C.s0, .55); rrect(X, y0, w, s.h || 400, 18); x.fill();
    x.fillStyle = col; rrect(X, y0, w, 6, 3); x.fill();
    eyebrow(it.k || '', X + 30, y0 + 52, col);
    para(it.h, X + 30, y0 + 104, w - 60, 31, {weight: 700, lh: 1.22});
    para(it.p, X + 30, y0 + 104 + 48 * Math.max(1, wrap(it.h, w - 60, 31, 700).length) + 6, w - 60, 22, {color: C.sub});
    x.restore();
  });
};

KINDS.skeleton = (s, t) => {
  // Two ways to start: every part built properly first, or one thin thread through all of them.
  const L = 80, R = 840, top = 150;
  eyebrow('Part by part', L, 110, C.red, eo(P(t, .2, .8)));
  eyebrow('A walking skeleton', R, 110, C.green, eo(P(t, s.rightAt, .8)));
  s.left.forEach((name, i) => {
    const y = top + i * 74, a = eo(P(t, .4 + i * .25, .7)), fill = clamp((t - 1 - i * 1.4) / 9);
    x.save(); x.globalAlpha = a;
    x.fillStyle = hexA(C.s0, .6); rrect(L, y, 620, 56, 12); x.fill();
    x.fillStyle = hexA(C.red, .22); rrect(L, y, 620 * fill, 56, 12); x.fill();
    text(name, L + 22, y + 36, {font: font(22, 600), color: C.text});
    text(fill >= 1 ? 'done' : `${Math.round(fill * 100)}%`, L + 600, y + 36, {font: font(18, 600, true), color: C.sub, align: 'right'});
    x.restore();
  });
  const qa = eo(P(t, s.leftQAt, .8));
  if (qa > 0) para(s.leftQ, L, top + s.left.length * 74 + 40, 620, 25, {color: C.flamingo, alpha: qa});
  // right: thin boxes, one thread, one task end to end
  const ra = eo(P(t, s.rightAt, .8));
  if (ra <= 0) return;
  const n = s.right.length, bw = 78, gap = (660 - bw * n) / (n - 1), y = 220;
  x.save(); x.globalAlpha = ra;
  s.right.forEach((name, i) => {
    const X = R + i * (bw + gap);
    x.strokeStyle = hexA(C.green, .7); x.lineWidth = 2; rrect(X, y, bw, 96, 10); x.stroke();
    x.save(); x.translate(X + bw / 2 + 6, y + 48); x.rotate(-Math.PI / 2);
    text(name, 0, 0, {font: font(15, 600, true), color: C.text, align: 'center'}); x.restore();
  });
  const p = clamp((t - s.rightAt - 1.2) / 3.2), xs = R - 36, xe = R + 660 + 36;
  x.strokeStyle = hexA(C.green, .5); x.lineWidth = 3; x.beginPath(); x.moveTo(xs, y + 48); x.lineTo(lerp(xs, xe, p), y + 48); x.stroke();
  if (p > 0 && p < 1) { x.fillStyle = C.green; x.shadowColor = C.green; x.shadowBlur = 20; x.beginPath(); x.arc(lerp(xs, xe, p), y + 48, 10, 0, 6.283); x.fill(); x.shadowBlur = 0; }
  text('task', xs - 10, y + 150, {font: font(18, 600), color: C.peach, align: 'center'});
  text('bug fixed', xe, y + 150, {font: font(18, 600), color: C.green, align: 'center', alpha: p >= 1 ? 1 : .3});
  x.restore();
  const qb = eo(P(t, s.rightQAt, .8));
  if (qb > 0) para(s.rightQ, R, 440, 660, 25, {color: C.green, alpha: qb});
};

KINDS.diagram = (s, t) => {
  const st = dstate(s, t);
  drawDiagram(st, t);
  drawPanel(st, t);
};

KINDS.part = (s, t) => {
  const e = window.EPISODE, n = DG.nodes[s.node] || (dgInit(), DG.nodes[s.node]), col = n.color || C.lav;
  const lines = (n.files || []).reduce((a, p) => a + (window.M.lines[p] || 0), 0);
  const a0 = eo(P(t, .1, .8));
  eyebrow(`Part ${s.part} of ${e.parts.length}`, 70, 92, col, a0);
  text(s.name, 70, 172, {font: font(70, 700), alpha: a0, ls: -1});
  text(`${(n.files || []).join('  ·  ')}   —   ${lines} lines`, 70, 216, {font: font(17, 500, true), color: C.ov2, alpha: a0});
  para(s.job, 70, 276, 990, 30, {weight: 600, alpha: eo(P(t, .6, .9)), color: C.text});
  // mini map: where this part sits
  const mini = {...s, kind: 'diagram', cam: 'all', screen: 'mini', focus: s.node, ev: [], built: []};
  x.save(); x.globalAlpha = eo(P(t, .3, 1));
  x.fillStyle = hexA(C.crust, .6); rrect(1110, 36, 460, 266, 16); x.fill();
  const ms = dstate(mini, 0); ms.anyFocus *= .55; drawDiagram(ms, 0); x.restore();
  // the four sections
  const cells = [['Must do in this milestone', s.must, 70, 360, C.green], ['Talks to', s.talks, 830, 360, C.blue],
                 ['Why it is built this way', s.why, 70, 620, C.mauve], ['Left out, on purpose', s.left, 830, 620, C.peach]];
  cells.forEach(([title, items, X, Y, c], i) => {
    const a = eo(P(t, s.at[i], .8)); if (a <= 0 || !items) return;
    x.save(); x.globalAlpha = a; x.translate(0, (1 - a) * 18);
    x.fillStyle = hexA(C.s0, .42); rrect(X - 18, Y - 44, 728, 240, 14); x.fill();
    eyebrow(title, X, Y - 8, c);
    if (title === 'Talks to') {
      items.forEach((it, j) => {
        const y = Y + 36 + j * 42;
        text(it[0], X, y, {font: font(20, 700, true), color: C.text});
        text(it[1], X + 140, y, {font: font(19, 500), color: C.sub});
      });
    } else bullets(items, X, Y + 36, 690, 21, {dot: c, badge: C.peach, color: C.text});
    x.restore();
  });
};

KINDS.code = (s, t) => {
  const all = window.M.files[s.file], from = s.from || 1, to = s.to || all.length;
  const lines = all.slice(from - 1, to), col = colour(s.file, all).slice(from - 1, to);
  const X = 40, Y = 30, Wp = 1010, Hp = BY - 60;
  const fs = Math.min(17, (Hp - 70) / lines.length / 1.52), lh = fs * 1.52;
  const a0 = eo(P(t, .1, .6));
  x.save(); x.globalAlpha = a0;
  x.fillStyle = hexA(C.mantle, .96); rrect(X, Y, Wp, Hp, 16); x.fill();
  x.strokeStyle = C.s0; x.lineWidth = 1.5; rrect(X, Y, Wp, Hp, 16); x.stroke();
  text(s.file, X + 24, Y + 34, {font: font(16, 700, true), color: C.text});
  text(`lines ${from}–${to} of ${all.length}  ·  ${window.M.tag}`, X + Wp - 24, Y + 34, {font: font(14, 500, true), color: C.ov, align: 'right'});
  x.fillStyle = C.s0; x.fillRect(X, Y + 52, Wp, 1.5);
  // the current step and its highlight
  const steps = s.steps || [];
  let cur = -1; steps.forEach((st, i) => { if (t >= st.t) cur = i; });
  const hl = cur >= 0 ? steps[cur].hl : null, ha = cur >= 0 ? eo(P(t, steps[cur].t, .5)) : 0;
  const y0 = Y + 52 + 14 + fs * 1.05;
  x.save(); x.beginPath(); x.rect(X, Y + 54, Wp, Hp - 54); x.clip();
  lines.forEach((ln, i) => {
    const no = from + i, y = y0 + i * lh, inHl = hl && no >= hl[0] && no <= hl[1];
    if (inHl) { x.fillStyle = hexA(C.yellow, .1 * ha); x.fillRect(X, y - fs * 1.08, Wp, lh); x.fillStyle = hexA(C.yellow, .9 * ha); x.fillRect(X, y - fs * 1.08, 4, lh); }
    const dim = hl && !inHl ? 1 - .55 * ha : 1;
    text(String(no).padStart(3), X + 14, y, {font: font(fs * .9, 500, true), color: inHl ? C.yellow : C.s2, alpha: dim});
    let cx = X + 14 + fs * 2.6;
    for (const [seg, c, it] of col[i]) cx += text(seg, cx, y, {font: `${it ? 'italic ' : ''}500 ${fs}px ${MONO}`, color: c, alpha: dim});
  });
  x.restore();
  if (hl && cur >= 0) {                               // the note's number, in the gutter
    const y = y0 + (hl[0] - from) * lh - fs * .4;
    x.fillStyle = hexA(C.yellow, ha); x.beginPath(); x.arc(X - 2, y, 14, 0, 6.283); x.fill();
    text(String(cur + 1), X - 2, y + 6, {font: font(16, 800), color: C.crust, align: 'center', alpha: ha});
  }
  x.restore();
  // notes on the right
  let ny = 70;
  if (s.heading) { ny += para(s.heading, 1090, ny + 10, 470, 30, {weight: 700, alpha: a0, lh: 1.2}) + 20; }
  steps.forEach((st, i) => {
    if (t < st.t) return;
    const a = eo(P(t, st.t, .6)) * (i === cur ? 1 : .45);
    x.save(); x.globalAlpha = a;
    x.fillStyle = i === cur ? C.yellow : C.s2; x.beginPath(); x.arc(1104, ny + 8, 14, 0, 6.283); x.fill();
    text(String(i + 1), 1104, ny + 14, {font: font(16, 800), color: C.crust, align: 'center'});
    ny += para(st.note, 1130, ny + 16, 430, 21, {color: i === cur ? C.text : C.sub}) + 22;
    x.restore();
  });
};

KINDS.table = (s, t) => {
  eyebrow(s.eyebrow, 80, 100, s.color || C.mauve, eo(P(t, .1, .8)));
  para(s.title, 80, 160, 1440, 42, {weight: 700, alpha: eo(P(t, .3, .9)), lh: 1.2});
  const cw = s.widths, X0 = 80, rh = s.rh || 62, y0 = s.top || 260;
  const hdrA = eo(P(t, .6, .7));
  let cx = X0;
  s.cols.forEach((c, j) => { text(c, cx + 16, y0, {font: font(16, 700), color: s.colColors?.[j] || C.ov2, alpha: hdrA, ls: 1.5}); cx += cw[j]; });
  x.save(); x.globalAlpha = hdrA; x.fillStyle = C.s1; x.fillRect(X0, y0 + 16, cw.reduce((a, b) => a + b), 1.5); x.restore();
  s.rows.forEach((r, i) => {
    const a = eo(P(t, s.at[i], .7)); if (a <= 0) return;
    const y = y0 + 30 + i * rh, hot = s.hot && s.hot.rows.includes(i) && t >= s.hot.t;
    x.save(); x.globalAlpha = a;
    if (hot) { x.fillStyle = hexA(C.yellow, .1 * eo(P(t, s.hot.t, .6))); rrect(X0, y, cw.reduce((a2, b) => a2 + b), rh - 8, 10); x.fill(); }
    let cx2 = X0;
    r.forEach((cell, j) => {
      const mono = s.mono?.includes(j);
      drawLine(wrap(cell, cw[j] - 32, mono ? 19 : 21)[0] || [], cx2 + 16, y + rh / 2 + 3, mono ? 19 : 21,
               {color: j === 0 ? C.sub : C.text, weight: j === 0 ? 600 : 500, code: C.teal});
      cx2 += cw[j];
    });
    x.restore();
  });
  if (s.note) para(s.note, 80, s.noteY || 780, 1440, 22, {color: C.peach, alpha: eo(P(t, s.noteAt, .8))});
};

KINDS.dialects = (s, t) => {
  // One neutral history, two wire formats: M0's own smoke-test history, rendered by both adapters.
  const D = window.M.dialects;
  eyebrow('One history, two dialects', 70, 92, C.mauve, eo(P(t, .1, .8)));
  const steps = [['user', '"fix it"', C.peach], ['assistant', 'calls c1 ls · c2 pwd', C.yellow], ['tool', 'c1 → a.py', C.teal], ['tool', 'c2 → /ws', C.teal]];
  text('the loop\'s history (core/protocol.py)', 70, 150, {font: font(18, 600), color: C.sub, alpha: eo(P(t, .3, .8))});
  steps.forEach(([k, v, c], i) => {
    const a = eo(P(t, s.at[0] + i * .35, .6)), y = 180 + i * 86;
    x.save(); x.globalAlpha = a; x.fillStyle = hexA(C.s0, .7); rrect(70, y, 380, 66, 12); x.fill();
    x.fillStyle = c; rrect(70, y + 12, 5, 42, 2); x.fill();
    text(k === 'user' ? 'UserStep' : k === 'assistant' ? 'AssistantStep' : 'ToolStep', 92, y + 28, {font: font(17, 700, true), color: c});
    text(v, 92, y + 53, {font: font(16, 500, true), color: C.sub}); x.restore();
  });
  const col = (msgs, X, title, at, sys) => {
    text(title, X, 150, {font: font(18, 600), color: C.sub, alpha: eo(P(t, at, .8))});
    msgs.forEach((m, i) => {
      const a = eo(P(t, at + .3 + i * .45, .6)); if (a <= 0) return;
      const role = m.role, parts = Array.isArray(m.content) ? m.content : null;
      const h = parts ? 62 + parts.length * 46 : 66, y = 180 + msgs.slice(0, i).reduce((acc, mm) => acc + (Array.isArray(mm.content) ? 62 + mm.content.length * 46 : 66) + 20, 0);
      const c = {system: C.ov2, user: C.peach, assistant: C.yellow, tool: C.teal}[role];
      x.save(); x.globalAlpha = a; x.fillStyle = hexA(C.s0, .7); rrect(X, y, 460, h, 12); x.fill();
      x.strokeStyle = hexA(c, .6); x.lineWidth = 1.5; rrect(X, y, 460, h, 12); x.stroke();
      text(`role: "${role}"`, X + 18, y + 28, {font: font(17, 700, true), color: c});
      const detail = role === 'tool' ? `tool_call_id: "${m.tool_call_id}"` : role === 'system' ? 'the system prompt, as a message'
        : parts ? '' : role === 'assistant' ? `tool_calls: ${(m.tool_calls || []).length}` : `content: ${JSON.stringify(m.content)}`;
      if (detail) text(detail, X + 18, y + 52, {font: font(15, 500, true), color: C.sub});
      if (parts && role === 'user') parts.forEach((p, j) => {
        const yy = y + 44 + j * 46; x.fillStyle = hexA(C.teal, .12); rrect(X + 16, yy, 428, 38, 8); x.fill();
        text(`${p.type} · ${p.tool_use_id}`, X + 30, yy + 25, {font: font(15, 600, true), color: C.teal});
      });
      if (parts && role === 'assistant') parts.forEach((p, j) => {
        const yy = y + 44 + j * 46; x.fillStyle = hexA(C.yellow, .12); rrect(X + 16, yy, 428, 38, 8); x.fill();
        text(`${p.type} · ${p.id} · ${p.name}`, X + 30, yy + 25, {font: font(15, 600, true), color: C.yellow});
      });
      x.restore();
    });
  };
  col(D.openai, 540, `OpenAI dialect: ${D.openai.length} messages`, s.at[1]);
  col(D.anthropic, 1070, `Anthropic dialect: ${D.anthropic.length} messages`, s.at[2]);
  if (s.note) para(s.note, 70, 820, 1460, 22, {color: C.peach, alpha: eo(P(t, s.noteAt, .8))});
};

KINDS.end = (s, t) => {
  eyebrow(s.eyebrow, 80, 110, C.mauve, eo(P(t, .1, .8)));
  para(s.title, 80, 176, 900, 48, {weight: 700, alpha: eo(P(t, .3, .9)), lh: 1.2});
  bullets(s.recap, 80, 330, 860, 25, {alpha: eo(P(t, s.at[0], .9)), dot: C.green});
  const a = eo(P(t, s.at[1], .9));
  x.save(); x.globalAlpha = a; x.fillStyle = hexA(C.s0, .6); rrect(1020, 150, 520, 300, 18); x.fill();
  x.fillStyle = C.peach; rrect(1020, 150, 520, 6, 3); x.fill(); x.restore();
  eyebrow('Next', 1056, 210, C.peach, a);
  para(s.next, 1056, 260, 450, 32, {weight: 700, alpha: a, lh: 1.2});
  para(s.nextWhy, 1056, 350, 450, 20, {color: C.sub, alpha: a});
  const b = eo(P(t, s.at[2], .9));
  x.save(); x.globalAlpha = b; x.fillStyle = hexA(C.s0, .6); rrect(1020, 490, 520, 190, 18); x.fill();
  x.fillStyle = C.teal; rrect(1020, 490, 520, 6, 3); x.fill(); x.restore();
  eyebrow('Try it', 1056, 550, C.teal, b);
  para(s.lab, 1056, 596, 450, 21, {alpha: b});
};

// ---------- pacing: time to read every caption ----------
// Shots are written on their own clock. A caption needs MIN_READ seconds, or one
// second per CPS characters if longer; where the next caption would come sooner,
// the shot holds still just before the hand-over until the reader has had that
// time, and everything after it plays that much later. The backdrop keeps
// drifting, so a hold reads as a pause, not a freeze. Video shots cannot hold:
// they keep their times, and render.py warns about any caption that is too fast.
const CPS = 15, MIN_READ = 1.6;
const PACE = new Map();
function pace(s) {
  if (s.kind === 'video') return {holds: [], dur: s.dur};
  if (PACE.has(s.id)) return PACE.get(s.id);
  const say = s.say || [], holds = [];
  say.forEach(([a, txt], i) => {
    const b = i + 1 < say.length ? say[i + 1][0] : s.dur;
    const need = Math.max(MIN_READ, txt.replace(/`/g, '').length / CPS);
    if (b - a < need) holds.push([Math.max(a + .31, b - (i + 1 < say.length ? .35 : .45)), need - (b - a)]);
  });
  const p = {holds, dur: s.dur + holds.reduce((n, h) => n + h[1], 0)};
  PACE.set(s.id, p);
  return p;
}
function shotClock(s, t) {                     // real time -> the shot's own time
  let off = 0;
  for (const [h, d] of pace(s).holds) {
    if (t < h + off) break;
    if (t < h + off + d) return h;
    off += d;
  }
  return t - off;
}
function realTime(s, a) {                      // the shot's own time -> real time
  return a + pace(s).holds.reduce((n, [h, d]) => n + (h < a ? d : 0), 0);
}

// ---------- the page's contract with lib/render.py ----------
function shotById(id) { const s = window.EPISODE.shots.find(v => v.id === id); if (!s) throw new Error(`no shot ${id}`); return s; }
window.SHOTS = () => window.EPISODE.shots.map(s => ({id: s.id, kind: s.kind, dur: s.kind === 'video' ? s.dur : pace(s).dur,
  src: s.src || null, say: (s.say || []).map(([a, txt]) => [+realTime(s, a).toFixed(2), txt]),
  fin: s.fin ?? true, fout: s.fout ?? true}));
window.frame = (id, t, opts = {}) => {
  const s = shotById(id);
  x.setTransform(1, 0, 0, 1, 0, 0); x.globalAlpha = 1;
  if (opts.overlay) {                         // a video shot: only the band, on transparent
    x.clearRect(0, 0, W, H); band(s, t, true); return cv.toDataURL('image/png');
  }
  const tau = shotClock(s, t), dur = pace(s).dur;
  backdrop(t);
  KINDS[s.kind](s, tau);
  x.setTransform(1, 0, 0, 1, 0, 0); x.globalAlpha = 1;
  veil(Math.max(s.fin ?? true ? 1 - P(t, 0, .4) : 0, s.fout ?? true ? P(t, dur - .4, .4) : 0));
  band(s, tau);
  return cv.toDataURL('image/png');
};
// Every arrow between hx's own files must be an import in the tag's code.
window.CHECK = () => {
  const bad = [];
  for (const e of window.EPISODE.diagram.edges) for (const [a, b] of e.imports || []) {
    if (!(window.M.imports[a] || []).includes(b)) bad.push(`${e.from} -> ${e.to}: ${a} does not import ${b}`);
  }
  return bad;
};
document.fonts.ready.then(() => { window.READY = true; });
