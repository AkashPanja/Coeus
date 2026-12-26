/* What to call when something is recognised or noticed. Edits the list of actions that is
   sent as JSON in the hidden field "actions". */
(() => {
'use strict';
const box = document.querySelector('[data-actions]'), out = document.querySelector('input[name=actions]');
if (!box) return;
const max = +box.dataset.max || 10, withAI = 'ai' in box.dataset;
const list = JSON.parse(document.getElementById('data').textContent).actions;
const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
const text = v => v == null ? '' : typeof v === 'string' ? v : JSON.stringify(v, null, 2);
const value = s => { if (!s.trim()) return undefined; try { return JSON.parse(s); } catch { return s; } };
const kindOf = a => a.type === 'homeassistant' ? (a.mode === 'event' ? 'event' : 'service') : a.type === 'llm_describe' ? 'describe' : 'webhook';
const kinds = [['webhook', 'Call a webhook'], ['service', 'Run a Home Assistant action'], ['event', 'Fire a Home Assistant event']].concat(withAI ? [['describe', 'Describe the picture with AI']] : []);
const save = () => { out.value = JSON.stringify(list); };
let n = 0;
function field(label, a, get, set, props = {}, tag = 'input') {
  const id = 'act' + ++n, e = el(tag, {id, value: get(), ...(tag === 'input' ? {type: 'text'} : {rows: 4, spellcheck: false}), ...props}); if (tag === 'textarea') e.value = get();
  e.addEventListener('input', () => { set(e.value); save(); }); return el('div', {}, el('label', {htmlFor: id, textContent: label}), e);
}
function put(a, k, v) { if (v === undefined || v === '') delete a[k]; else a[k] = v; }
function draw() {
  box.replaceChildren(...list.map((a, i) => {
    const kind = kindOf(a), sel = el('select', {ariaLabel: 'What to do'}, ...kinds.map(([v, t]) => el('option', {value: v, textContent: t, selected: v === kind})));
    sel.onchange = () => { list[i] = {webhook: {type: 'webhook', method: 'POST', url: ''}, service: {type: 'homeassistant', mode: 'service', service: '', data: {}}, event: {type: 'homeassistant', mode: 'event', event_type: 'coeus_event'}, describe: {type: 'llm_describe'}}[sel.value]; draw(); save(); };
    const head = el('div', {className: 'head'}, sel), card = el('div', {className: 'act'}, head);
    if (max > 1) { const x = el('button', {type: 'button', className: 'small danger', textContent: 'Remove'}); x.onclick = () => { list.splice(i, 1); draw(); save(); }; head.append(x); }
    if (kind === 'webhook') {
      card.append(field('Address', a, () => a.url || '', v => a.url = v.trim(), {placeholder: 'http://192.168.1.10:8123/api/webhook/open-gate', inputMode: 'url', autocapitalize: 'none'}));
      const m = el('select', {id: 'act' + ++n}, ...['POST', 'GET', 'PUT'].map(t => el('option', {textContent: t, selected: t === (a.method || 'POST')}))); m.onchange = () => { a.method = m.value; save(); };
      card.append(el('details', {open: false}, el('summary', {textContent: 'Method, headers and body'}), el('div', {}, el('label', {htmlFor: m.id, textContent: 'Method'}), m),
        field('Headers (JSON)', a, () => text(a.headers), v => put(a, 'headers', value(v)), {placeholder: '{"Authorization": "Bearer …"}'}, 'textarea'), field('Body', a, () => text(a.body), v => put(a, 'body', value(v)), {placeholder: '{"person": "{person}", "camera": "{camera}"}'}, 'textarea'), el('p', {className: 'hint', textContent: box.dataset.vars})));
    } else if (kind === 'service') {
      const data = a.data = typeof a.data === 'object' && a.data ? a.data : value(text(a.data)) || {};
      card.append(el('div', {className: 'row'}, field('Action', a, () => a.service || '', v => a.service = v.trim(), {placeholder: 'switch.turn_on', autocapitalize: 'none'}), field('Entity', a, () => data.entity_id || '', v => put(data, 'entity_id', v.trim()), {placeholder: 'switch.front_gate', autocapitalize: 'none'})));
      const rest = () => { const {entity_id, ...o} = a.data; return Object.keys(o).length ? text(o) : ''; };
      card.append(el('details', {open: false}, el('summary', {textContent: 'More data'}), field('Data (JSON)', a, rest, v => { const o = value(v); if (o === undefined || typeof o === 'object') a.data = {...(a.data.entity_id ? {entity_id: a.data.entity_id} : {}), ...(o || {})}; }, {placeholder: '{"message": "{person} is here"}'}, 'textarea'), el('p', {className: 'hint', textContent: box.dataset.vars})));
      if (!('ha' in box.dataset)) card.append(el('p', {className: 'hint', innerHTML: 'Home Assistant isn’t connected yet. Add its address and token in <a href="/settings#ha">Settings</a>, or call one of its webhooks instead.'}));
    } else if (kind === 'event') card.append(field('Event name', a, () => a.event_type || '', v => a.event_type = v.trim(), {placeholder: 'coeus_event', autocapitalize: 'none'}));
    else card.append(el('p', {className: 'hint', textContent: 'Fills {description} for the actions after it. Uses the AI provider chosen in Settings.'}));
    return card;
  }));
  if (list.length < max) { const b = el('button', {type: 'button', className: 'secondary small', textContent: list.length ? 'Add another' : 'Add an action'}); b.onclick = () => { list.push({type: 'webhook', method: 'POST', url: ''}); draw(); save(); }; box.append(b); }
}
draw(); save();
})();
