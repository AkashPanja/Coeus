/* The camera wall. One clock (T, in epoch seconds) drives every camera: each tile finds the
   recorded file that covers T and keeps its video on it. Live view swaps the files for the
   cameras' own streams. */
(() => {
'use strict';
const cfg = JSON.parse(document.getElementById('config').textContent);
const $ = (s, el = document) => el.querySelector(s);
const icon = n => $(`[data-icon=${n}]`, $('#icons').content).innerHTML;
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const skew = cfg.now - Date.now() / 1000;             // this device's clock vs the server's
const now = () => Date.now() / 1000 + skew;
const phone = matchMedia('(max-width:820px)');
const params = new URLSearchParams(location.search);

/* ---- time ---- */
const parts = new Intl.DateTimeFormat('en-CA', {timeZone: cfg.tz, hourCycle: 'h23', year: 'numeric',
  month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit'});
const longDay = new Intl.DateTimeFormat('en-GB', {timeZone: cfg.tz, weekday: 'long', day: 'numeric', month: 'long'});
function local(t) {
  const p = {};
  for (const {type, value} of parts.formatToParts(new Date(t * 1000))) p[type] = value;
  return {day: `${p.year}-${p.month}-${p.day}`, hm: `${p.hour}:${p.minute}`, hms: `${p.hour}:${p.minute}:${p.second}`};
}
function offset(t) {                                  // seconds the wall clock is ahead of UTC
  const l = local(t), [y, m, d] = l.day.split('-').map(Number), [h, mi, s] = l.hms.split(':').map(Number);
  return Math.round(Date.UTC(y, m - 1, d, h, mi, s) / 1000 - Math.floor(t));
}
const shiftDay = (day, n) => new Date(Date.parse(day + 'T12:00:00Z') + n * 864e5).toISOString().slice(0, 10);

/* ---- state ---- */
const S = {T: +params.get('t') || now(), playing: false, live: false, rate: 1, span: phone.matches ? 3600 : 3 * 3600,
  focus: +params.get('cam') || 0, sound: 0, drag: false};
const days = new Map();                               // day -> loaded data, or a promise
let recorded = new Set(), month = '';

async function loadDay(day, again) {
  if (days.has(day) && !again) return days.get(day);
  const job = fetch(`/api/timeline?day=${day}`).then(r => r.ok ? r.json() : Promise.reject(r.status)).then(d => {
    d.at = now(); days.set(day, d); index(); return d;
  }).catch(e => { days.delete(day); if (e === 401) location.reload(); });
  if (!days.has(day)) days.set(day, job);
  return job;
}
let lanes = new Map(), events = [];                   // merged over the loaded days
function index() {
  lanes = new Map(cfg.cameras.map(c => [c.id, new Map()])); const ev = new Map();
  for (const d of days.values()) if (d.cameras) {
    for (const c of d.cameras) for (const k of c.clips) lanes.get(c.id)?.set(k[0], k);
    for (const e of d.events) ev.set(e.id, e);
  }
  for (const [id, m] of lanes) lanes.set(id, [...m.values()].sort((a, b) => a[1] - b[1]));
  events = [...ev.values()].sort((a, b) => a.t - b.t);
  drawMoments(); dirty = true; tick(true);
}
function clipAt(id, t) {                              // [clip that covers t, next clip after t]
  const a = lanes.get(id) || []; let lo = 0, hi = a.length;
  while (lo < hi) { const m = (lo + hi) >> 1; a[m][1] <= t ? lo = m + 1 : hi = m; }
  const c = a[lo - 1];
  return [c && t < c[1] + c[2] ? c : null, a[lo] || null];
}

/* ---- tiles ---- */
const stage = $('#stage');
const tiles = cfg.cameras.map(cam => {
  const el = document.createElement('article');
  el.className = 'tile';
  el.innerHTML = `<div class="pic" tabindex="0" role="button"><video muted playsinline preload="auto"></video><div class="none" hidden></div></div>
    <div class="bar"><span class="dot"></span><span class="name"></span><span class="tools">
    <button class="icon-btn" data-t="photo" title="Save this picture" aria-label="Save this picture">${icon('photo')}</button>
    <button class="icon-btn" data-t="sound" title="Sound" aria-label="Sound">${icon('mute')}</button>
    <button class="icon-btn" data-t="full" title="Full screen" aria-label="Full screen">${icon('focus')}</button></span></div>`;
  $('.name', el).textContent = cam.name;
  const pic = $('.pic', el), video = $('video', el);
  pic.setAttribute('aria-label', `Show ${cam.name} large`);
  video.style.setProperty('--turn', cam.rotate + 'deg');
  stage.append(el);
  const t = {cam, el, video, none: $('.none', el), clip: null, hls: null, mode: '', bad: new Set(), since: 0};
  pic.addEventListener('click', e => { if (!e.target.closest('button')) focus(S.focus === cam.id && !phone.matches ? 0 : cam.id); });
  pic.addEventListener('keydown', e => { if (e.key === 'Enter') pic.click(); });
  $('.tools', el).addEventListener('click', e => { const b = e.target.closest('button'); if (b) tool(t, b.dataset.t); });
  video.addEventListener('error', () => { if (t.mode === 'clip' && t.clip) { t.bad.add(t.clip[0]); sync(t); } });
  video.addEventListener('loadedmetadata', () => { size(t); if (t.mode === 'clip') place(t); });
  return t;
});
function size(t) {                                    // sideways cameras swap width and height
  const b = t.el.querySelector('.pic').getBoundingClientRect(), side = t.cam.rotate % 180 !== 0;
  t.video.style.width = side ? b.height + 'px' : ''; t.video.style.height = side ? b.width + 'px' : '';
}
function say(t, text, action) {
  const key = text + (action ? action[0] : '');
  if (t.none.dataset.key === key && !t.none.hidden) return;
  t.none.dataset.key = key; t.none.hidden = !text; t.none.replaceChildren();
  if (!text) return;
  t.none.append(Object.assign(document.createElement('span'), {textContent: text}));
  if (action && !t.el.classList.contains('small'))
    t.none.append(Object.assign(document.createElement('button'), {textContent: action[0], onclick: action[1]}));
}
function stopLive(t) { t.hls?.destroy(); t.hls = null; }
function clear(t) { stopLive(t); if (t.mode) { t.video.removeAttribute('src'); t.video.load(); } t.mode = ''; t.clip = null; }
// Where in the open file the clock is now. A file can be a little shorter than its listing
// says, and then its last picture stays up until the next one starts.
const spot = t => Math.max(0, Math.min(S.T - t.clip[1], t.clip[2] - .05, (t.video.duration || Infinity) - .05));
const place = t => { const at = spot(t); if (Math.abs(t.video.currentTime - at) > .04) t.video.currentTime = at; };

function sync(t) {                                    // put one tile on the clock
  const v = t.video;
  t.el.classList.toggle('is-live', S.live && S.playing && t.mode === 'live' && v.readyState > 2);
  if (S.live) return syncLive(t);
  if (t.mode === 'live') clear(t);
  const [clip, next] = clipAt(t.cam.id, S.T);
  if (!clip || t.bad.has(clip[0])) {
    if (t.mode) clear(t);
    t.el.classList.remove('wait');
    const loaded = days.get(local(S.T).day)?.cameras;
    if (!loaded) return say(t, 'Loading…');
    if (clip) return say(t, 'This browser can’t play this recording');
    if (!t.cam.recorded) return say(t, 'Not recorded');
    if (t.cam.passing && S.T < now() - 900) return say(t, 'No longer kept here', next && !S.drag ? [`Go to ${local(next[1]).hm}`, () => seek(next[1])] : null);
    return say(t, S.T > now() - 900 ? 'Not ready yet' : 'No recording', next && !S.drag ? [`Go to ${local(next[1]).hm}`, () => seek(next[1])] : null);
  }
  say(t, '');
  if (t.clip?.[0] !== clip[0]) { t.mode = 'clip'; t.clip = clip; v.src = `/media/clips/${clip[0]}`; t.since = performance.now(); }
  const waiting = v.readyState < 2 && performance.now() - t.since > 350;
  t.el.classList.toggle('wait', waiting);
  if (v.readyState < 1 || v.seeking) return;
  const at = spot(t), drift = v.currentTime - at, over = at < S.T - clip[1] - .3;
  if (!S.playing || S.drag || over) { if (!v.paused) v.pause(); if (Math.abs(drift) > .08) place(t); return; }
  if (Math.abs(drift) > Math.max(.6, .5 * S.rate)) { place(t); t.since = performance.now(); }
  v.playbackRate = Math.min(16, Math.max(.25, S.rate * (Math.abs(drift) > .08 ? (drift > 0 ? .94 : 1.06) : 1)));
  if (v.paused) v.play().catch(() => {});
}
let hlsLib;
function syncLive(t) {
  if (t.mode === 'live') { if (!S.playing) return; if (t.video.readyState > 2) { say(t, ''); t.el.classList.remove('wait'); if (t.video.paused) t.video.play().catch(() => {}); } return; }
  clear(t); t.mode = 'live';
  if (!t.cam.live) return say(t, 'No live stream set up');
  say(t, ''); t.el.classList.add('wait');
  const url = `/media/live/${t.cam.id}/live.m3u8`, v = t.video;
  const fail = () => { if (t.mode !== 'live') return; stopLive(t); t.el.classList.remove('wait'); say(t, 'Camera isn’t answering', ['Try again', () => { t.mode = ''; sync(t); }]); };
  hlsLib ||= new Promise((ok, no) => { const s = document.createElement('script'); s.src = '/static/vendor/hls.light.min.js'; s.onload = ok; s.onerror = no; document.head.append(s); });
  hlsLib.then(() => {
    if (t.mode !== 'live') return;
    if (window.Hls && Hls.isSupported()) {
      const h = t.hls = new Hls({liveSyncDurationCount: 2, liveMaxLatencyDurationCount: 6, manifestLoadingTimeOut: 15000});
      h.on(Hls.Events.ERROR, (_, d) => { if (d.fatal) fail(); }); h.loadSource(url); h.attachMedia(v);
    } else { v.src = url; v.onerror = fail; }
    v.playbackRate = 1; v.play().catch(() => {});
  }, fail);
}
function tool(t, what) {
  if (what === 'full') { const p = $('.pic', t.el); document.fullscreenElement ? document.exitFullscreen() : p.requestFullscreen ? p.requestFullscreen() : t.video.webkitEnterFullscreen?.(); }
  if (what === 'sound') { S.sound = S.sound === t.cam.id ? 0 : t.cam.id; for (const x of tiles) { x.video.muted = x.cam.id !== S.sound; $('[data-t=sound]', x.el).innerHTML = icon(x.video.muted ? 'mute' : 'sound'); } }
  if (what === 'photo' && t.video.videoWidth) {
    const side = t.cam.rotate % 180 !== 0, w = t.video.videoWidth, h = t.video.videoHeight, c = document.createElement('canvas');
    c.width = side ? h : w; c.height = side ? w : h;
    const x = c.getContext('2d'); x.translate(c.width / 2, c.height / 2); x.rotate(t.cam.rotate * Math.PI / 180); x.drawImage(t.video, -w / 2, -h / 2);
    const a = document.createElement('a'), l = local(S.T); a.download = `${t.cam.name} ${l.day} ${l.hms.replaceAll(':', '-')}.jpg`; a.href = c.toDataURL('image/jpeg', .92); a.click();
  }
}

/* ---- layout: the biggest 16:9 tiles that fit, or one large and the rest in a strip ---- */
function layout() {
  const W = stage.clientWidth, H = stage.clientHeight, n = tiles.length, G = 10, small = 28, bar = 34;
  if (!W || !H) return;
  const put = (t, x, y, w, h, tiny) => { Object.assign(t.el.style, {left: x + 'px', top: y + 'px', width: w + 'px', height: h + 'px'}); t.el.classList.toggle('small', tiny); };
  const grid = (list, X, Y, W, H, tiny) => {
    let best = null; const b = tiny ? small : bar, m = list.length;
    for (let c = 1; c <= m; c++) { const r = Math.ceil(m / c), w = Math.min((W - G * (c - 1)) / c, ((H - G * (r - 1)) / r - b) * 16 / 9); if (!best || w > best.w) best = {c, r, w}; }
    const {c, r} = best, w = Math.floor(best.w), h = Math.floor(w * 9 / 16) + b, top = Y + Math.max(0, (H - r * h - (r - 1) * G) / 2);
    list.forEach((t, i) => { const row = Math.floor(i / c), inRow = row === r - 1 ? m - row * c : c, left = X + (W - inRow * w - (inRow - 1) * G) / 2; put(t, Math.round(left + (i % c) * (w + G)), Math.round(top + row * (h + G)), w, h, tiny); });
  };
  const main = tiles.find(t => t.cam.id === S.focus) || (phone.matches && n > 1 ? tiles[0] : null);
  if (!main || n === 1) grid(tiles, 0, 0, W, H, false);
  else {
    const rest = tiles.filter(t => t !== main);
    if (W > H * 1.25) {                                // strip on the right
      let w = Math.min(W - 180 - G, (H - bar) * 16 / 9); w = Math.min(w, W - Math.min(300, W * .24) - G);
      const h = w * 9 / 16 + bar; put(main, 0, Math.round((H - h) / 2), Math.round(w), Math.round(h), false); grid(rest, w + G, 0, W - w - G, H, true);
    } else {                                           // strip underneath
      const h = Math.min(W * 9 / 16 + bar, H * .7), left = H - h - G;
      const cols = rest.length <= 2 ? 2 : rest.length === 4 ? 2 : 3, w = Math.floor((W - G * (cols - 1)) / cols), th = Math.floor(w * 9 / 16) + small;
      const need = Math.ceil(rest.length / cols) * (th + G) - G;
      if (need <= left) { const pad = (left - need) / 2; put(main, 0, pad, W, h, false); rest.forEach((t, i) => put(t, (i % cols) * (w + G), pad + h + G + Math.floor(i / cols) * (th + G), w, th, true)); }
      else { put(main, 0, 0, W, h, false); grid(rest, 0, h + G, W, left, true); }
    }
  }
  setTimeout(() => tiles.forEach(size), 240); dirty = true;
}
function focus(id) { S.focus = id; layout(); tiles.forEach(sync); }

/* ---- the deck ---- */
const track = $('#track'), canvas = $('canvas', track), ctx = canvas.getContext('2d');
const color = Object.fromEntries(['ink', 'muted', 'faint', 'signal', 'surface', 'surface-2', 'raised', 'ok', 'bad'].map(k => [k, css('--' + k)]));
let dirty = true, W = 0, gutter = 0, laneH = 14, laneGap = 4, axis = 24, hover = null;
const X = t => gutter + (W - gutter) / 2 + (t - S.T) / S.span * (W - gutter);
const timeAt = x => S.T + (x - gutter - (W - gutter) / 2) / (W - gutter) * S.span;
function measure() {
  W = track.clientWidth; const small = phone.matches, n = cfg.cameras.length, D = devicePixelRatio || 1;
  gutter = small ? 0 : 128; laneH = small ? Math.max(6, Math.min(12, 48 / n)) : Math.max(8, Math.min(16, 96 / n)); laneGap = small ? 3 : 4;
  const h = axis + n * (laneH + laneGap) + 2; canvas.style.height = h + 'px'; canvas.width = W * D; canvas.height = h * D; ctx.setTransform(D, 0, 0, D, 0, 0); dirty = true;
}
let hatch;
function draw() {
  dirty = false; const h = canvas.clientHeight, L = gutter, t0 = timeAt(L), t1 = timeAt(W), nowX = X(now());
  ctx.clearRect(0, 0, W, h); ctx.font = `500 12px ${css('--font')}`; ctx.textBaseline = 'middle';
  // hours and minutes
  const step = [10, 30, 60, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200].find(s => s / S.span * (W - L) >= 74) || 86400, off = offset(S.T);
  const cx = X(S.T);
  for (let t = Math.ceil((t0 + off) / step) * step - off; t < t1; t += step) {
    const x = X(t), l = local(t), midnight = l.hms === '00:00:00';
    ctx.fillStyle = color.raised; ctx.fillRect(Math.round(x), axis - 6, 1, 5);
    ctx.fillStyle = midnight ? color.ink : color.muted; ctx.textAlign = 'center';
    ctx.globalAlpha = Math.min(1, Math.max(0, (Math.abs(x - cx) - 16) / 22)); if (x > L + 18 && x < W - 18) ctx.fillText(step < 60 ? l.hms : l.hm, x, 9); ctx.globalAlpha = 1;
  }
  hatch ||= (() => { const p = document.createElement('canvas'); p.width = p.height = 8; const c = p.getContext('2d'); c.strokeStyle = '#232326'; c.lineWidth = 1.5; c.beginPath(); c.moveTo(-2, 10); c.lineTo(10, -2); c.moveTo(-2, 2); c.lineTo(2, -2); c.moveTo(6, 10); c.lineTo(10, 6); c.stroke(); return ctx.createPattern(p, 'repeat'); })();
  cfg.cameras.forEach((cam, i) => {
    const y = axis + i * (laneH + laneGap), strong = !S.focus || S.focus === cam.id;
    ctx.save(); ctx.beginPath(); ctx.roundRect(L, y, W - L, laneH, 4); ctx.clip();
    ctx.fillStyle = color['surface-2']; ctx.fillRect(L, y, W - L, laneH);
    if (nowX < W) { ctx.fillStyle = color.surface; ctx.fillRect(Math.max(L, nowX), y, W, laneH); ctx.fillStyle = hatch; ctx.fillRect(Math.max(L, nowX), y, W, laneH); }
    for (const [, s, d] of lanes.get(cam.id) || []) {
      if (s + d < t0 || s > t1) continue;
      const a = X(s), b = X(s + d); ctx.fillStyle = strong ? '#8d8c88' : '#4b4b4d';
      ctx.fillRect(a, y, Math.max(1.2, b - a - (b - a > 5 ? .8 : 0)), laneH);      // a hairline between files
      if (S.T >= s && S.T < s + d) { ctx.fillStyle = strong ? color.ink : '#6f6e6b'; ctx.fillRect(a, y, Math.max(1.2, b - a - .8), laneH); }
    }
    for (const e of events) if (e.camera === cam.id && e.t > t0 && e.t < t1) {
      const x = X(e.t); ctx.fillStyle = '#151517'; ctx.fillRect(x - 2.5, y, 5, laneH);
      ctx.fillStyle = e.type === 'face_known' ? color.ok : e.type === 'face_unknown' ? color.bad : color.ink; ctx.fillRect(x - 1.25, y, 2.5, laneH);
    }
    ctx.restore();
    if (L) { ctx.fillStyle = S.focus === cam.id ? color.ink : color.muted; ctx.textAlign = 'left'; let s = cam.name; while (ctx.measureText(s).width > L - 18 && s.length > 3) s = s.slice(0, -2).trimEnd() + '…'; ctx.fillText(s, 0, y + laneH / 2 + .5); }
  });
  if (hover != null && !S.drag) { const x = X(hover); ctx.fillStyle = color.muted; ctx.fillRect(x, axis - 4, 1, h); const s = local(hover).hms; const w = ctx.measureText(s).width + 14; ctx.fillStyle = color.raised; ctx.beginPath(); const bx = Math.max(L, Math.min(W - w, x - w / 2)); ctx.roundRect(bx, 0, w, 19, 6); ctx.fill(); ctx.fillStyle = color.ink; ctx.textAlign = 'left'; ctx.fillText(s, bx + 7, 10); }
  ctx.fillStyle = color.signal; ctx.beginPath(); ctx.roundRect(cx - 1.25, 3, 2.5, h - 3, 1.25); ctx.fill(); ctx.beginPath(); ctx.moveTo(cx - 6, 0); ctx.lineTo(cx + 6, 0); ctx.lineTo(cx, 8); ctx.fill();
}

/* pointer: drag moves time, a click jumps, two fingers or the wheel zoom */
const fingers = new Map(); let moved = 0, pinch = 0, resume = false;
track.addEventListener('pointerdown', e => {
  track.setPointerCapture(e.pointerId); fingers.set(e.pointerId, e.offsetX); moved = 0; hover = null;
  if (fingers.size === 1) { resume = S.playing || S.live; } else { const [a, b] = [...fingers.values()]; pinch = Math.abs(a - b) / S.span; pinch = S.span * Math.abs(a - b); }
});
track.addEventListener('pointermove', e => {
  if (!fingers.has(e.pointerId)) { if (e.pointerType === 'mouse' && e.offsetX > gutter) { hover = timeAt(e.offsetX); dirty = true; } return; }
  const dx = e.offsetX - fingers.get(e.pointerId); fingers.set(e.pointerId, e.offsetX);
  if (fingers.size > 1) { const [a, b] = [...fingers.values()]; zoom(pinch / Math.max(20, Math.abs(a - b)) / S.span); moved = 99; return; }
  moved += Math.abs(dx); if (moved < 4) return;
  if (!S.drag) { S.drag = true; track.classList.add('drag'); setLive(false); }
  setT(S.T - dx / (W - gutter) * S.span);
});
function up(e) {
  if (!fingers.delete(e.pointerId) || fingers.size) return;
  track.classList.remove('drag');
  if (S.drag) { S.drag = false; S.playing = resume; ui(); }
  else if (moved < 4 && e.type === 'pointerup' && e.offsetX > gutter) seek(timeAt(e.offsetX));
}
track.addEventListener('pointerup', up); track.addEventListener('pointercancel', up);
track.addEventListener('pointerleave', () => { hover = null; dirty = true; });
track.addEventListener('wheel', e => { e.preventDefault(); if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) { setLive(false); setT(S.T + e.deltaX / (W - gutter) * S.span); } else zoom(Math.exp(e.deltaY * .0016)); }, {passive: false});
function zoom(f) { S.span = Math.min(36 * 3600, Math.max(120, S.span * f)); want(); dirty = true; }

/* ---- transport ---- */
function setT(t) { S.T = Math.min(t, now()); want(); tick(true); }
function seek(t) { setLive(false); S.playing = true; setT(t); ui(); }
function setLive(on) { if (S.live === on) return; S.live = on; if (on) { S.playing = true; S.rate = 1; S.T = now(); } tiles.forEach(t => { if (!on && t.mode === 'live') clear(t); sync(t); }); ui(); }
function toEvent(dir) {
  const near = dir < 0 ? events.filter(e => e.t < S.T - 3).pop() : events.find(e => e.t > S.T + 1);
  if (near) return seek(near.t - 2);
  if (dir < 0) { const d = [...recorded].sort().filter(x => x < local(S.T).day).pop(); if (d) loadDay(d).then(x => { const e = events.filter(e => e.t < S.T - 3).pop(); if (e) seek(e.t - 2); }); }
}
// Recordings trail the live picture by a file, so going back from live starts at the newest one.
const newest = () => Math.max(0, ...tiles.map(t => { const c = (lanes.get(t.cam.id) || []).at(-1); return c ? c[1] + c[2] : 0; })) || S.T;
const act = {
  play() { S.playing = !S.playing; if (S.live) tiles.forEach(t => { if (!S.playing) t.video.pause(); }); ui(); tick(true); },
  back() { const t = S.live ? Math.min(S.T, newest()) : S.T; setLive(false); setT(t - 10); }, fwd() { setLive(false); setT(S.T + 10); },
  prev() { toEvent(-1); }, next() { toEvent(1); }, live() { if (S.live && !S.playing) act.play(); else setLive(true); }
};
$('#deck').addEventListener('click', e => { const b = e.target.closest('[data-do]'); if (b) act[b.dataset.do](); });
const rates = [.5, 1, 2, 4, 8];
$('#speeds').append(...rates.map(r => Object.assign(document.createElement('button'), {textContent: r + '×', onclick() {
  S.rate = phone.matches ? rates[(rates.indexOf(S.rate) + 1) % rates.length] : r; ui(); }})));
document.addEventListener('keydown', e => {
  if (e.target.matches('input,textarea,select') || e.metaKey || e.ctrlKey || e.altKey) return;
  const k = {' ': 'play', k: 'play', ArrowLeft: 'back', ArrowRight: 'fwd', p: 'prev', n: 'next', l: 'live'}[e.key];
  if (k && !(e.key === ' ' && e.target.matches('button'))) { e.preventDefault(); act[k](); }
  if (e.key === 'Escape') { $('#day-sheet').hidden = true; focus(0); }
  if (e.key === '+' || e.key === '=') zoom(.6); if (e.key === '-') zoom(1.6);
  if (/^[1-9]$/.test(e.key) && tiles[e.key - 1]) focus(tiles[e.key - 1].cam.id);
});
function ui() {
  const b = $('[data-do=play]'); b.innerHTML = icon(S.playing ? 'pause' : 'play'); b.setAttribute('aria-label', S.playing ? 'Pause' : 'Play');
  const l = $('[data-do=live]'); const on = S.live && S.playing; l.classList.toggle('on', on); l.setAttribute('aria-pressed', on);
  [...$('#speeds').children].forEach((x, i) => { x.classList.toggle('on', rates[i] === S.rate); x.disabled = S.live; });
}

/* ---- calendar and events ---- */
function drawCalendar() {
  const cur = local(S.T).day, today = local(now()).day; month ||= cur.slice(0, 7);
  const [y, m] = month.split('-').map(Number), first = (new Date(Date.UTC(y, m - 1, 1)).getUTCDay() + 6) % 7, n = new Date(Date.UTC(y, m, 0)).getUTCDate();
  for (const box of [$('#calendar'), $('#calendar-sheet')]) {
    box.innerHTML = `<div class="cal-head"><strong>${new Date(Date.UTC(y, m - 1, 1)).toLocaleDateString('en-GB', {month: 'long', year: 'numeric', timeZone: 'UTC'})}</strong><span><button class="icon-btn" aria-label="Month before">${icon('left')}</button><button class="icon-btn" aria-label="Month after">${icon('right')}</button></span></div><div class="cal"></div>`;
    const [a, b] = box.querySelectorAll('.icon-btn'); a.style.display = b.style.display = 'inline-grid';
    const go = d => { month = new Date(Date.UTC(y, m - 1 + d, 1)).toISOString().slice(0, 7); drawCalendar(); }; a.onclick = () => go(-1); b.onclick = () => go(1); b.disabled = month >= today.slice(0, 7);
    const cal = $('.cal', box); for (const d of 'MTWTFSS') cal.append(Object.assign(document.createElement('span'), {textContent: d}));
    for (let i = 0; i < first; i++) cal.append(document.createElement('i'));
    for (let d = 1; d <= n; d++) { const day = `${month}-${String(d).padStart(2, '0')}`, x = document.createElement('button'); x.textContent = d; x.className = (recorded.has(day) ? 'has ' : '') + (day === cur ? 'on' : ''); x.disabled = !recorded.has(day) && day !== today; x.onclick = () => pickDay(day); cal.append(x); }
  }
}
async function pickDay(day) {
  $('#day-sheet').hidden = true; const t = local(S.T).hms; await loadDay(day); const d = days.get(day); if (!d) return;
  const [h, m, s] = t.split(':').map(Number); let at = d.start + h * 3600 + m * 60 + s;
  const all = d.cameras.flatMap(c => c.clips);          // same time of day, or the nearest footage
  if (all.length && !all.some(([, a, n]) => at >= a && at < a + n)) at = all.map(c => c[1]).reduce((a, b) => Math.abs(b - at) < Math.abs(a - at) ? b : a);
  seek(at); drawCalendar();
}
$('#clock').onclick = () => { if (getComputedStyle($('.side')).display === 'none') { month = local(S.T).day.slice(0, 7); drawCalendar(); $('#day-sheet').hidden = false; } };
$('#day-sheet').onclick = e => { if (e.target.id === 'day-sheet') e.target.hidden = true; };
const what = e => e.type === 'face_known' ? e.person || 'Known face' : e.type === 'face_unknown' ? 'Unknown face' : 'Motion';
let shownDay = '';
function drawMoments() {
  const day = shownDay = local(S.T).day, list = $('#moments'), mine = events.filter(e => local(e.t).day === day);
  list.replaceChildren(...mine.slice(-300).map(e => {
    const li = document.createElement('li'), b = document.createElement('button'); li.dataset.t = e.t;
    b.append(e.picture ? Object.assign(new Image(), {src: `/media/events/${e.id}/snapshot`, loading: 'lazy', alt: ''}) : Object.assign(document.createElement('span'), {className: 'ph'}));
    const s = document.createElement('span'); s.append(Object.assign(document.createElement('b'), {textContent: what(e)}), Object.assign(document.createElement('small'), {textContent: `${local(e.t).hm}, ${cfg.cameras.find(c => c.id === e.camera)?.name || ''}`}));
    b.append(s); b.onclick = () => { if (S.focus) focus(e.camera); seek(e.t - 2); }; li.append(b); return li; }));
  if (!mine.length) list.innerHTML = '<p class="muted">Nothing noticed on this day.</p>';
}
function markNear() {
  let best = null; for (const li of $('#moments').children) { li.classList.remove('near'); if (li.dataset.t && +li.dataset.t <= S.T + 3 && S.T - li.dataset.t < 120) best = li; }
  if (best) { best.classList.add('near'); if (!best.matches(':hover')) best.scrollIntoView({block: 'nearest'}); }
}

/* ---- the clock ---- */
function want() { for (const t of new Set([local(S.T).day, local(S.T - S.span * .7).day, local(Math.min(now(), S.T + S.span * .7)).day])) if (!days.has(t)) loadDay(t); }
let last = performance.now(), shown = '', held = 0;
function tick(force) {
  if (S.live && S.playing) S.T = now();
  const l = local(S.T);
  if (l.hms + l.day !== shown || force) {
    shown = l.hms + l.day; $('#clock b').textContent = l.hms; $('#clock small').textContent = longDay.format(new Date(S.T * 1000)); dirty = true;
    track.setAttribute('aria-valuetext', `${l.hms}, ${l.day}`); track.setAttribute('aria-valuenow', Math.round(S.T)); markNear();
    if (l.day !== shownDay) { drawMoments(); month = l.day.slice(0, 7); drawCalendar(); }
  }
  tiles.forEach(sync);
}
function frame(n) {
  const dt = Math.min(.25, (n - last) / 1000); last = n;
  if (S.playing && !S.live && !S.drag) {
    // Hold the clock for a moment while a camera is still loading, so they start together.
    const wait = tiles.some(t => t.mode === 'clip' && (t.video.readyState < 2 || t.video.seeking) && !t.video.ended);
    held = wait ? held + dt : 0;
    if (!wait || held > 2.5) S.T += dt * S.rate;
    if (S.T >= now()) setLive(true);
    else if (days.get(local(S.T).day)?.cameras && !tiles.some(t => clipAt(t.cam.id, S.T)[0])) {
      const next = Math.min(...tiles.map(t => clipAt(t.cam.id, S.T)[1]?.[1] ?? Infinity));   // skip where nobody recorded
      if (next < Infinity) S.T = next; else if (local(S.T).day === local(now()).day) { cfg.cameras.some(c => c.live) ? setLive(true) : (S.playing = false, ui()); }
      else { const d = days.get(local(S.T).day); S.T = d.end + .01; }
    }
    want();
  }
  tick(false); if (dirty || S.live) draw(); requestAnimationFrame(frame);
}
setInterval(() => { const d = local(now()).day; if (days.get(d)?.at < now() - 60) loadDay(d, true); if (S.live) dirty = true; }, 30000);

addEventListener('resize', () => { measure(); layout(); }); phone.addEventListener('change', () => { measure(); layout(); });
document.fonts?.ready.then(() => dirty = true);
measure(); layout(); ui(); drawCalendar();
fetch('/api/days').then(r => r.json()).then(async d => {
  recorded = new Set(d.days); drawCalendar();
  if (params.get('t')) { S.playing = true; ui(); want(); }
  else if (cfg.cameras.some(c => c.live)) setLive(true);
  else if (d.days.length) {                            // no live streams: open on the newest footage
    const day = d.days.at(-1), x = await loadDay(day), ends = x ? x.cameras.flatMap(c => c.clips).map(c => c[1] + c[2]) : [];
    if (ends.length) setT(Math.max(...ends) - Math.min(600, S.span / 6));
  }
  want(); requestAnimationFrame(frame);
});
})();
