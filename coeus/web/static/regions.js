/* The region editor: the camera's picture fills the screen, and regions are drawn on it.
   Drag for a box, or tap point by point. Corners can be moved, added and removed at any time,
   and everything on screen is what gets saved.

   Regions.open(cameraId, {onSave(regions), onClose()}) puts it over the current page.
   Points are fractions of the picture as the camera sends it; the editor turns them for
   cameras that are shown turned, so what you see is what the detectors use. */
window.Regions = (() => {
'use strict';
const icon = {
  close: '<path d="m6 6 12 12M18 6 6 18"/>', undo: '<path d="M8 5 4 9l4 4"/><path d="M4.500 9H14a5.500 5.500 0 0 1 0 11h-3"/>',
  plus: '<path d="M12 5v14M5 12h14"/>', minus: '<path d="M5 12h14"/>', bin: '<path d="M4.500 7h15M9.500 7V4.500h5V7M6.500 7l.8 12.500h9.400L17.500 7M10 10.500v5.500M14 10.500v5.500"/>',
  fit: '<path d="M4 9V5.500A1.500 1.500 0 0 1 5.500 4H9M15 4h3.500A1.500 1.500 0 0 1 20 5.500V9M20 15v3.500a1.500 1.500 0 0 1-1.500 1.500H15M9 20H5.500A1.500 1.500 0 0 1 4 18.500V15"/>',
  turn: '<rect x="8" y="3.500" width="8" height="14" rx="1.500"/><path d="M20 13.500a8 8 0 0 1-13 6.500M7 16.500V20h3.500"/>',
  list: '<path d="M8.500 6.500H20M8.500 12H20M8.500 17.500H20M4.500 6.500h.01M4.500 12h.01M4.500 17.500h.01"/>'};
const svg = n => `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true">${icon[n]}</svg>`;
const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));

function open(cam, opts = {}) {
  const root = document.createElement('div');
  root.className = 'regions'; root.setAttribute('role', 'dialog'); root.setAttribute('aria-label', 'Regions');
  root.innerHTML = `<canvas tabindex="0" aria-label="Camera picture. Drag to draw a region."></canvas>
    <div class="rg-top"><button class="icon-btn" data-do="close" aria-label="Close">${svg('close')}</button><strong></strong>
      <button class="rg-save" data-do="save">Save</button></div>
    <div class="rg-note" role="status" hidden></div>
    <div class="rg-tools"><button class="icon-btn" data-do="in" aria-label="Zoom in" title="Zoom in">${svg('plus')}</button><button class="icon-btn" data-do="out" aria-label="Zoom out" title="Zoom out">${svg('minus')}</button>
      <button class="icon-btn" data-do="fit" aria-label="Whole picture" title="Whole picture">${svg('fit')}</button><button class="icon-btn" data-do="undo" aria-label="Undo" title="Undo">${svg('undo')}</button></div>
    <button class="rg-turn" data-do="turn" hidden>${svg('turn')}<span></span></button>
    <div class="rg-hint"><span></span></div>
    <button class="rg-toggle" data-do="list" aria-label="Regions">${svg('list')}<b></b></button>
    <div class="rg-panel"><div class="rg-list"></div><form class="rg-edit" hidden>
      <label>Name<input type="text" maxlength="64" name="name" autocomplete="off"></label>
      <div class="rg-kind" role="group" aria-label="What to do here"><button type="button" data-kind="include">Watch</button><button type="button" data-kind="exclude">Ignore</button></div>
      <label class="rg-sense">Reacts to<select name="sense"><option value="0.004">small movement</option><option value="0.01">normal movement</option><option value="0.04">large movement only</option></select></label>
      <p class="rg-used" hidden></p>
      <div class="rg-row"><button type="button" class="secondary small" data-do="corner" hidden>Remove corner</button><button type="button" class="danger small" data-do="delete">${svg('bin')}Delete region</button></div></form></div>`;
  document.body.append(root); document.documentElement.classList.add('regions-open');
  const $ = s => root.querySelector(s), cv = $('canvas'), ctx = cv.getContext('2d');
  const S = {list: [], sel: -1, corner: -1, draft: null, turn: 0, tilt: 0, img: null, w: 1280, h: 720, z: 1, x: 0, y: 0, dirty: false, undo: [], loading: true};
  let W, H, D, lift = 0, unsure = false, dead = false;
  const back = document.activeElement;

  /* picture fractions as sent <-> as shown */
  // S.turn is how the camera hangs; S.tilt lays the picture on its side to fill an upright phone.
  const turned = () => (S.turn + S.tilt) % 360;
  const toView = ([x, y]) => ({0: [x, y], 90: [1 - y, x], 180: [1 - x, 1 - y], 270: [y, 1 - x]})[turned()];
  const toRaw = ([x, y]) => ({0: [x, y], 90: [y, 1 - x], 180: [1 - x, 1 - y], 270: [1 - y, x]})[turned()];
  const side = () => turned() % 180 !== 0, pw = () => side() ? S.h : S.w, ph = () => side() ? S.w : S.h;
  const base = () => Math.min(W / pw(), H / ph()), scale = () => base() * S.z;
  const left = () => W / 2 - pw() * scale() / 2 + S.x, top = () => (H - lift) / 2 - ph() * scale() / 2 + S.y;
  const px = p => { const [x, y] = toView(p); return [left() + x * pw() * scale(), top() + y * ph() * scale()]; };
  const at = (x, y) => toRaw([clamp((x - left()) / (pw() * scale())), clamp((y - top()) / (ph() * scale()))]);

  function size() { D = devicePixelRatio || 1; W = root.clientWidth; H = root.clientHeight; cv.width = W * D; cv.height = H * D; if (W > H) S.tilt = 0; keep(); bigger(); draw(); }
  function bigger() {                                 // offer it when it makes the picture a good deal larger
    const side = Math.min(W / ph(), H / pw()) / base(), b = $('.rg-turn'); b.hidden = !(S.tilt || (W < 820 && W < H && side > 1.25)); b.lastChild.textContent = S.tilt ? 'Turn back' : 'Fill the screen';
  }
  function keep() {                                   // don't let the picture be pushed off screen
    const mx = Math.max(0, (pw() * scale() - W) / 2), my = Math.max(0, (ph() * scale() - H) / 2); const pad = S.z > 1 ? 60 : 0;
    S.x = clamp(S.x, -mx - pad, mx + pad); S.y = clamp(S.y, -my - pad, my + pad);
  }
  function zoom(f, cx = W / 2, cy = H / 2) {
    const p = [(cx - left()) / scale(), (cy - top()) / scale()]; S.z = clamp(S.z * f, 1, 12);
    S.x += cx - (left() + p[0] * scale()); S.y += cy - (top() + p[1] * scale()); if (S.z === 1) S.x = S.y = 0; keep(); draw();
  }

  /* ---- drawing ---- */
  const hue = r => r.kind === 'exclude' ? '#ff7a68' : '#ffd23f';
  function path(pts, close) { ctx.beginPath(); pts.forEach((p, i) => { const [x, y] = px(p); i ? ctx.lineTo(x, y) : ctx.moveTo(x, y); }); if (close) ctx.closePath(); }
  function dot([x, y], r, fill, ring) { ctx.beginPath(); ctx.arc(x, y, r, 0, 7); ctx.fillStyle = fill; ctx.fill(); if (ring) { ctx.lineWidth = 2; ctx.strokeStyle = ring; ctx.stroke(); } }
  function draw() {
    if (dead || !W) return;
    ctx.setTransform(D, 0, 0, D, 0, 0); ctx.fillStyle = '#000'; ctx.fillRect(0, 0, W, H);
    const w = pw() * scale(), h = ph() * scale();
    if (S.img) {
      ctx.save(); ctx.translate(left() + w / 2, top() + h / 2); ctx.rotate(turned() * Math.PI / 180); ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(S.img, -S.w * scale() / 2, -S.h * scale() / 2, S.w * scale(), S.h * scale()); ctx.restore();
    } else {                                          // no picture: a plain frame to draw on
      ctx.fillStyle = '#17171a'; ctx.fillRect(left(), top(), w, h); ctx.strokeStyle = '#2a2a2e'; ctx.lineWidth = 1; ctx.beginPath();
      for (let i = 1; i < 8; i++) { ctx.moveTo(left() + w * i / 8, top()); ctx.lineTo(left() + w * i / 8, top() + h); } for (let i = 1; i < 6; i++) { ctx.moveTo(left(), top() + h * i / 6); ctx.lineTo(left() + w, top() + h * i / 6); } ctx.stroke();
    }
    S.list.forEach((r, i) => {
      const on = i === S.sel; path(r.points, true); ctx.fillStyle = hue(r) + (on ? '3a' : '1c'); ctx.fill();
      ctx.lineWidth = on ? 3 : 2; ctx.setLineDash(r.kind === 'exclude' ? [9, 6] : []); ctx.strokeStyle = '#000a'; ctx.lineWidth += 2; ctx.stroke(); ctx.lineWidth -= 2; ctx.strokeStyle = hue(r); ctx.stroke(); ctx.setLineDash([]);
      const c = r.points.map(px), hi = c.reduce((a, b) => b[1] < a[1] ? b : a); ctx.font = `600 13px ${getComputedStyle(root).fontFamily}`;
      const tw = ctx.measureText(r.name).width + 16, tx = clamp(hi[0] - tw / 2, 6, W - tw - 6), ty = clamp(hi[1] - 32, 6, H - 30);
      ctx.fillStyle = on ? hue(r) : '#000b'; ctx.beginPath(); ctx.roundRect(tx, ty, tw, 23, 7); ctx.fill(); ctx.fillStyle = on ? '#1a1500' : '#fff'; ctx.textBaseline = 'middle'; ctx.textAlign = 'left'; ctx.fillText(r.name, tx + 8, ty + 12);
      if (on) { c.forEach((p, k) => { const q = c[(k + 1) % c.length]; if (Math.hypot(p[0] - q[0], p[1] - q[1]) > 54) dot([(p[0] + q[0]) / 2, (p[1] + q[1]) / 2], 4.5, '#000b', hue(r)); }); c.forEach((p, k) => dot(p, k === S.corner ? 10 : 8, k === S.corner ? '#fff' : hue(r), '#000c')); }
    });
    if (S.draft) { path(S.draft, false); ctx.lineWidth = 3; ctx.strokeStyle = '#ffd23f'; ctx.stroke(); S.draft.forEach((p, i) => dot(px(p), i ? 7 : 10, i ? '#ffd23f' : '#fff', '#000c')); }
    if (S.lens) lens(...S.lens);
  }
  function lens(x, y) {                               // under a finger: a magnified view beside it
    const r = 58, cx = x < W / 2 ? W - r - 16 : r + 16, cy = r + 74, m = 2.4; ctx.save(); ctx.beginPath(); ctx.arc(cx, cy, r, 0, 7); ctx.clip();
    const g = document.createElement('canvas'); g.width = g.height = 2 * r / m * D; g.getContext('2d').drawImage(cv, (x - r / m) * D, (y - r / m) * D, 2 * r / m * D, 2 * r / m * D, 0, 0, g.width, g.height);
    ctx.fillStyle = '#000'; ctx.fillRect(cx - r, cy - r, 2 * r, 2 * r); ctx.drawImage(g, cx - r, cy - r, 2 * r, 2 * r); ctx.restore(); ctx.lineWidth = 3; ctx.strokeStyle = '#fff'; ctx.beginPath(); ctx.arc(cx, cy, r, 0, 7); ctx.stroke(); dot([cx, cy], 3, '#fff', '#000');
  }

  /* ---- editing ---- */
  const snap = () => { S.undo.push(JSON.stringify([S.list, S.sel])); if (S.undo.length > 60) S.undo.shift(); S.dirty = true; };
  function undo() { if (S.draft) { S.draft.pop(); if (!S.draft.length) S.draft = null; } else if (S.undo.length) { [S.list, S.sel] = JSON.parse(S.undo.pop()); S.corner = -1; } ui(); }
  function freeName() { for (let n = 1; ; n++) { const s = n === 1 && !S.list.length ? 'Region 1' : `Region ${n}`; if (!S.list.some(r => r.name === s)) return s; } }
  function add(points) { snap(); S.list.push({id: null, name: freeName(), kind: 'include', points, min_motion_ratio: .01, used_by: []}); S.sel = S.list.length - 1; S.corner = -1; S.draft = null; panel(true); ui(); }
  function finish() { if (!S.draft) return true; if (S.draft.length < 3) return false; add(S.draft); return true; }
  function select(i) { S.sel = i; S.corner = -1; ui(); }
  const inside = (p, pts) => { let c = false; for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) if ((pts[i][1] > p[1]) !== (pts[j][1] > p[1]) && p[0] < (pts[j][0] - pts[i][0]) * (p[1] - pts[i][1]) / (pts[j][1] - pts[i][1]) + pts[i][0]) c = !c; return c; };

  /* ---- pointer ---- */
  const fingers = new Map(); let drag = null, pinch = null, lastTap = 0;
  const pos = e => { const r = cv.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  function grab(x, y, coarse) {                       // what is under the pointer
    const reach = coarse ? 26 : 13, r = S.list[S.sel], near = (p, d = reach) => Math.hypot(p[0] - x, p[1] - y) <= d;
    if (r && !S.draft) {
      const c = r.points.map(px); let k = -1, best = reach; c.forEach((p, i) => { const d = Math.hypot(p[0] - x, p[1] - y); if (d <= best) { best = d; k = i; } }); if (k >= 0) return {kind: 'corner', k};
      for (let i = 0; i < c.length; i++) { const q = c[(i + 1) % c.length]; if (Math.hypot(c[i][0] - q[0], c[i][1] - q[1]) > 54 && near([(c[i][0] + q[0]) / 2, (c[i][1] + q[1]) / 2], reach * .8)) return {kind: 'edge', k: i}; }
      if (inside([x, y], c)) return {kind: 'move'};
    }
    return {kind: 'new'};
  }
  cv.addEventListener('pointerdown', e => {
    cv.setPointerCapture(e.pointerId); const [x, y] = pos(e); fingers.set(e.pointerId, [x, y]); cv.focus({preventScroll: true});
    if (fingers.size === 2) { drag = null; S.box = null; S.lens = null; const [a, b] = [...fingers.values()]; pinch = [Math.hypot(a[0] - b[0], a[1] - b[1]), (a[0] + b[0]) / 2, (a[1] + b[1]) / 2]; return; }
    if (fingers.size > 2) return;
    const pan = e.button === 1 || e.button === 2 || held; drag = {...(pan ? {kind: 'pan'} : grab(x, y, e.pointerType !== 'mouse')), x, y, sx: S.x, sy: S.y, moved: false, touch: e.pointerType !== 'mouse', start: at(x, y), from: S.sel >= 0 ? S.list[S.sel].points.map(p => [...p]) : null};
  });
  cv.addEventListener('pointermove', e => {
    const [x, y] = pos(e); if (!fingers.has(e.pointerId)) { cv.style.cursor = {corner: 'grab', edge: 'copy', move: 'move', new: 'crosshair'}[grab(x, y).kind]; return; }
    fingers.set(e.pointerId, [x, y]);
    if (pinch && fingers.size === 2) { const [a, b] = [...fingers.values()], d = Math.hypot(a[0] - b[0], a[1] - b[1]), mx = (a[0] + b[0]) / 2, my = (a[1] + b[1]) / 2; S.x += mx - pinch[1]; S.y += my - pinch[2]; zoom(d / pinch[0], mx, my); pinch = [d, mx, my]; return; }
    if (!drag) return;
    if (!drag.moved) { if (Math.hypot(x - drag.x, y - drag.y) < (drag.touch ? 9 : 4)) return; drag.moved = true; if (drag.kind !== 'pan' && !S.draft) { snap(); if (drag.kind === 'edge') { S.list[S.sel].points.splice(drag.k + 1, 0, at(x, y)); drag.kind = 'corner'; drag.k++; } } root.classList.add('busy'); }
    if (drag.kind === 'pan') { S.x = drag.sx + x - drag.x; S.y = drag.sy + y - drag.y; keep(); }
    else if (drag.kind === 'corner') { S.corner = drag.k; S.list[S.sel].points[drag.k] = at(x, y); if (drag.touch) S.lens = [x, y]; }
    else if (drag.kind === 'move') { const a = at(x, y), v = drag.from; let dx = a[0] - drag.start[0], dy = a[1] - drag.start[1]; dx = clamp(dx, -Math.min(...v.map(p => p[0])), 1 - Math.max(...v.map(p => p[0]))); dy = clamp(dy, -Math.min(...v.map(p => p[1])), 1 - Math.max(...v.map(p => p[1]))); S.list[S.sel].points = v.map(p => [p[0] + dx, p[1] + dy]); }
    else if (drag.kind === 'new' && !S.draft) { const a = toView(drag.start), b = toView(at(x, y)); S.box = [[a[0], a[1]], [b[0], a[1]], [b[0], b[1]], [a[0], b[1]]].map(toRaw); draw(); path(S.box, true); ctx.fillStyle = '#ffd23f33'; ctx.fill(); ctx.strokeStyle = '#ffd23f'; ctx.lineWidth = 3; ctx.stroke(); return; }
    draw();
  });
  function up(e) {
    const [x, y] = pos(e); fingers.delete(e.pointerId); S.lens = null; root.classList.remove('busy'); if (pinch) { if (!fingers.size) pinch = null; drag = null; draw(); return; }
    const d = drag; drag = null; if (!d) return;
    if (e.type === 'pointercancel') { if (d.moved && d.kind !== 'pan' && !S.draft && S.undo.length) undo(); S.box = null; draw(); return; }
    if (d.moved) { if (d.kind === 'new' && !S.draft) { S.undo.pop(); const b = S.box; S.box = null; if (b) { const [p, q] = [px(b[0]), px(b[2])]; if (Math.abs(p[0] - q[0]) > 14 && Math.abs(p[1] - q[1]) > 14) return add(b); } } ui(); return; }
    if (d.kind === 'pan') return;
    // a tap
    if (S.draft) { const f = px(S.draft[0]); if (S.draft.length > 2 && Math.hypot(f[0] - x, f[1] - y) < 26 || (e.timeStamp - lastTap < 320 && S.draft.length > 2)) finish(); else { S.draft.push(at(x, y)); S.dirty = true; } lastTap = e.timeStamp; ui(); return; }
    if (d.kind === 'corner') { S.corner = d.k; ui(); return; }
    const hit = S.list.map((r, i) => [i, r]).reverse().find(([, r]) => inside([x, y], r.points.map(px)));
    if (hit && hit[0] !== S.sel) return select(hit[0]); if (hit) { S.corner = -1; ui(); return; }
    if (S.sel >= 0) return select(-1);
    S.draft = [at(x, y)]; S.dirty = true; lastTap = e.timeStamp; ui();
  }
  cv.addEventListener('pointerup', up); cv.addEventListener('pointercancel', up); cv.addEventListener('contextmenu', e => e.preventDefault());
  cv.addEventListener('wheel', e => { e.preventDefault(); const [x, y] = pos(e); if (e.ctrlKey || Math.abs(e.deltaY) >= Math.abs(e.deltaX)) zoom(Math.exp(-e.deltaY * (e.ctrlKey ? .01 : .0018)), x, y); else { S.x -= e.deltaX; keep(); draw(); } }, {passive: false});
  let held = false;
  function key(e) {
    if (e.type === 'keyup') { if (e.key === ' ') held = false; return; }
    if (e.target.matches('input,select')) { if (e.key === 'Enter') { e.preventDefault(); cv.focus(); } return; }
    if (e.key === ' ' && e.target === cv) { held = true; e.preventDefault(); }
    if (e.key === 'z' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); undo(); }
    if (e.key === 'Enter' && S.draft) { finish(); ui(); } if (e.key === 'Escape') S.draft ? (S.draft = null, ui()) : S.sel >= 0 ? select(-1) : close();
    if ((e.key === 'Delete' || e.key === 'Backspace') && S.sel >= 0) { e.preventDefault(); S.corner >= 0 && S.list[S.sel].points.length > 3 ? act.corner() : act.delete(); }
    const a = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]}[e.key];
    if (a && S.sel >= 0 && S.corner >= 0) { e.preventDefault(); snap(); const p = px(S.list[S.sel].points[S.corner]), n = e.shiftKey ? 10 : 1; S.list[S.sel].points[S.corner] = at(p[0] + a[0] * n, p[1] + a[1] * n); draw(); }
  }
  addEventListener('keydown', key); addEventListener('keyup', key); addEventListener('resize', size);

  /* ---- panel and buttons ---- */
  const small = matchMedia('(max-width:820px),(max-height:520px)');
  const panel = on => { root.classList.toggle('open', on); rise(); draw(); };
  function rise() {                                   // an open panel covers the bottom of an upright phone: move the picture up
    const covers = root.classList.contains('open') && small.matches && H > W; const box = $('.rg-panel').getBoundingClientRect();
    const spare = H - ph() * base() - 60; lift = covers && spare > 120 ? Math.max(0, Math.min(H - box.top - 60, spare)) : 0;
  }
  function ui() {
    const r = S.list[S.sel], list = $('.rg-list');
    list.replaceChildren(...S.list.map((x, i) => { const b = document.createElement('button'); b.type = 'button'; b.className = 'rg-item' + (i === S.sel ? ' on' : '') + (x.kind === 'exclude' ? ' ignore' : ''); b.innerHTML = '<i></i><span></span><small></small>'; b.children[1].textContent = x.name; b.children[2].textContent = x.kind === 'exclude' ? 'ignored' : ''; b.onclick = () => select(i === S.sel ? -1 : i); return b; }));
    if (!S.list.length) list.innerHTML = '<p>No regions yet. Until you draw one, the whole picture is watched.</p>';
    $('.rg-toggle b').textContent = S.list.length; const f = $('.rg-edit'); f.hidden = !r; root.classList.toggle('editing', !!r);
    if (r) {
      if (document.activeElement !== f.name) f.elements.name.value = r.name; f.querySelectorAll('[data-kind]').forEach(b => b.classList.toggle('on', b.dataset.kind === r.kind));
      const s = f.elements.sense, v = [...s.options].map(o => +o.value); s.value = String(v.reduce((a, b) => Math.abs(b - r.min_motion_ratio) < Math.abs(a - r.min_motion_ratio) ? b : a)); $('.rg-sense').hidden = r.kind === 'exclude';
      const u = $('.rg-used'); u.hidden = !(r.used_by || []).length; u.textContent = u.hidden ? '' : `Used by ${r.used_by.join(', ')}.`; f.querySelector('[data-do=corner]').hidden = !(S.corner >= 0 && r.points.length > 3);
    }
    $('.rg-hint span').textContent = S.loading ? 'Getting a picture from the camera…' : S.draft ? (S.draft.length < 3 ? 'Tap the next corner' : 'Tap the first corner to finish') : r ? 'Drag a corner to move it. Drag a small dot to add one.' : 'Drag a box, or tap corner by corner';
    $('[data-do=undo]').disabled = !S.draft && !S.undo.length; rise(); draw();
  }
  const form = $('.rg-edit'); form.onsubmit = e => e.preventDefault();
  form.elements.name.addEventListener('focus', () => { const d = S.dirty; snap(); S.dirty = d; }); form.elements.name.addEventListener('input', e => { const r = S.list[S.sel]; if (r) { r.name = e.target.value; S.dirty = true; ui(); } });
  form.elements.name.addEventListener('blur', e => { const r = S.list[S.sel]; if (r) { let n = r.name.trim() || freeName(); while (S.list.some(x => x !== r && x.name.toLowerCase() === n.toLowerCase())) n = n.replace(/ (\d+)$|$/, (m, d) => ' ' + ((+d || 1) + 1)); r.name = n; } ui(); });
  form.elements.sense.onchange = e => { snap(); S.list[S.sel].min_motion_ratio = +e.target.value; };
  form.querySelectorAll('[data-kind]').forEach(b => b.onclick = () => { snap(); S.list[S.sel].kind = b.dataset.kind; ui(); });
  function note(text, buttons = [], bad) { const n = $('.rg-note'); n.hidden = !text; n.className = 'rg-note' + (bad ? ' bad' : ''); n.replaceChildren(Object.assign(document.createElement('span'), {textContent: text || ''}), ...buttons.map(([t, fn, cls]) => Object.assign(document.createElement('button'), {textContent: t, className: 'small ' + (cls || 'secondary'), onclick: fn}))); }
  const act = {
    in: () => zoom(1.5), out: () => zoom(1 / 1.5), fit: () => { S.z = 1; S.x = S.y = 0; draw(); }, undo,
    turn() { S.tilt = S.tilt ? 0 : 90; S.z = 1; S.x = S.y = 0; bigger(); draw(); }, list: () => panel(!root.classList.contains('open')),
    corner() { const r = S.list[S.sel]; if (r && S.corner >= 0 && r.points.length > 3) { snap(); r.points.splice(S.corner, 1); S.corner = -1; ui(); } },
    delete() { const r = S.list[S.sel]; if (!r) return; snap(); S.list.splice(S.sel, 1); S.sel = S.corner = -1; if ((r.used_by || []).length) note(`${r.used_by.join(', ')} will stop until you choose another region.`, [['Undo', () => { undo(); note(''); }]]); ui(); },
    close, save
  };
  root.addEventListener('click', e => { const b = e.target.closest('[data-do]'); if (b && !b.disabled) act[b.dataset.do](); });
  function gone() { dead = true; removeEventListener('keydown', key); removeEventListener('keyup', key); removeEventListener('resize', size); document.documentElement.classList.remove('regions-open'); root.remove(); back?.focus?.(); }
  function close() { if (S.dirty && !unsure) { unsure = true; return note('Leave without saving?', [['Keep editing', () => { unsure = false; note(''); }], ['Discard', () => { gone(); opts.onClose?.(); }, 'danger'], ['Save', save, '']]); } gone(); opts.onClose?.(); }
  async function save() {
    form.elements.name.blur?.(); if (!finish()) return note('This region needs at least 3 corners. Tap one more, or undo.', [['Undo', () => { S.draft = null; note(''); ui(); }]]);
    const b = $('.rg-save'); b.disabled = true; b.textContent = 'Saving…'; unsure = false;
    try {
      const r = await fetch(`/api/cameras/${cam}/regions`, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': document.querySelector('meta[name=csrf-token]').content}, body: JSON.stringify({regions: S.list})});
      const j = r.headers.get('content-type')?.includes('json') ? await r.json() : null; if (!r.ok || !j?.regions) throw new Error(r.status === 401 || r.redirected ? 'You were logged out. Log in again in another tab, then press Save.' : typeof j?.detail === 'string' ? j.detail : `The server answered ${r.status}.`);
      const fresh = j.regions.filter(x => !S.list.some(o => o.id === x.id)).pop(); const pick = fresh || j.regions.find(x => x.name === S.list[S.sel]?.name); gone(); opts.onSave?.(j.regions, pick);
    } catch (err) { b.disabled = false; b.textContent = 'Save'; note(`Not saved. ${err instanceof TypeError ? 'Coeus can’t be reached.' : err.message}`, [['Try again', save]], true); }
  }
  function picture() {
    S.loading = true; note(''); ui(); const im = new Image();
    im.onload = () => { if (dead) return; S.img = im; S.w = im.naturalWidth; S.h = im.naturalHeight; S.loading = false; size(); ui(); };
    im.onerror = () => { if (dead) return; S.loading = false; note('No picture from this camera right now. You can still draw on the empty frame.', [['Try again', picture]]); ui(); };
    im.src = `/api/cameras/${cam}/picture.jpg?t=${Date.now()}`;
  }
  fetch(`/api/cameras/${cam}/regions`).then(r => r.ok ? r.json() : Promise.reject()).then(j => { if (dead) return; S.list = j.regions; S.turn = j.rotate; $('.rg-top strong').textContent = j.name; if (opts.region) S.sel = S.list.findIndex(r => r.id === opts.region); if (opts.fresh) S.sel = -1; size(); picture(); }, () => note('This camera’s regions could not be loaded.', [['Close', () => { gone(); opts.onClose?.(); }]], true));
  if (!small.matches) panel(true); size(); ui(); cv.focus();
  return {root, state: S, close, save, at, px, toRaw, toView};
}

/* A still picture of the camera with one region lit: used where a region is chosen. */
async function preview(canvas, cam, regions, id, turn) {
  const im = new Image(); const stamp = canvas.dataset.job = String(Math.random());
  const paint = pic => {
    if (canvas.dataset.job !== stamp) return; const sw = pic ? im.naturalWidth : 1280, sh = pic ? im.naturalHeight : 720, side = turn % 180 !== 0, D = devicePixelRatio || 1;
    const W = canvas.clientWidth, H = Math.min(W * (side ? sw / sh : sh / sw), 420); canvas.style.height = H + 'px'; canvas.width = W * D; canvas.height = H * D;
    const c = canvas.getContext('2d'); c.scale(D, D); c.fillStyle = '#17171a'; c.fillRect(0, 0, W, H); const vw = side ? sh : sw, vh = side ? sw : sh, k = Math.min(W / vw, H / vh), ox = (W - vw * k) / 2, oy = (H - vh * k) / 2;
    if (pic) { c.save(); c.translate(W / 2, H / 2); c.rotate(turn * Math.PI / 180); c.drawImage(im, -sw * k / 2, -sh * k / 2, sw * k, sh * k); c.restore(); }
    const V = ([x, y]) => turn === 90 ? [1 - y, x] : turn === 180 ? [1 - x, 1 - y] : turn === 270 ? [y, 1 - x] : [x, y];
    const r = regions.find(x => x.id === id); if (!r) return; const pts = r.points.map(V).map(([x, y]) => [ox + x * vw * k, oy + y * vh * k]);
    c.fillStyle = '#000a'; c.beginPath(); c.rect(ox, oy, vw * k, vh * k); pts.forEach((p, i) => i ? c.lineTo(...p) : c.moveTo(...p)); c.closePath(); c.fill('evenodd');
    c.beginPath(); pts.forEach((p, i) => i ? c.lineTo(...p) : c.moveTo(...p)); c.closePath(); c.lineWidth = 2.5; c.strokeStyle = '#ffd23f'; c.stroke();
  };
  paint(false); im.onload = () => paint(true); im.src = `/api/cameras/${cam}/picture.jpg`;
}
return {open, preview};
})();
