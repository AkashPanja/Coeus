/* Small things every page shares. */
document.addEventListener('DOMContentLoaded', () => {
  // Tables turn into cards on a phone: each cell needs to know its column's name.
  labelCells();
  // <form data-confirm="Question" data-yes="Delete"> asks before it is sent.
  document.addEventListener('submit', e => {
    const f = e.target; if (!f.dataset.confirm || f.dataset.sure) return;
    e.preventDefault(); const d = document.createElement('dialog'); d.className = 'ask';
    const p = document.createElement('p'), row = document.createElement('div'), no = document.createElement('button'), yes = document.createElement('button');
    p.textContent = f.dataset.confirm; row.className = 'actions'; no.textContent = 'Cancel'; no.className = 'secondary'; yes.textContent = f.dataset.yes || 'Delete'; if (!f.dataset.plain) yes.className = 'danger';
    no.onclick = () => d.close(); yes.onclick = () => { f.dataset.sure = 1; f.requestSubmit(e.submitter || undefined); }; d.onclose = () => d.remove();
    row.append(no, yes); d.append(p, row); document.body.append(d); d.showModal();
  });
  // A panel with its own button elsewhere stays out of sight until it is opened.
  for (const d of document.querySelectorAll('details[data-quiet]')) { d.hidden = !d.open; d.addEventListener('toggle', () => { d.hidden = !d.open; if (d.open) { d.scrollIntoView({block: 'nearest'}); d.querySelector('input:not([type=hidden])')?.focus(); } }); }
  // One press is enough for things that take a while.
  document.addEventListener('submit', e => { if (e.defaultPrevented) return; const b = e.submitter; if (b && b.dataset.busy) setTimeout(() => { b.disabled = true; b.textContent = b.dataset.busy; }); });
});
window.labelCells = () => {
  for (const table of document.querySelectorAll('.table-wrap table')) {
    const heads = [...table.querySelectorAll('tr:first-child th')].map(h => h.textContent.trim());
    if (heads.length) for (const row of table.rows) [...row.cells].forEach((c, i) => { if (c.tagName === 'TD' && !c.dataset.label && c.colSpan === 1) c.dataset.label = heads[i] || ''; });
  }
};
window.csrf = () => document.querySelector('meta[name=csrf-token]').content;
window.postForm = async (url, data = {}) => {
  const body = data instanceof FormData ? data : Object.entries(data).reduce((f, [k, v]) => (f.append(k, v), f), new FormData());
  try { const r = await fetch(url, {method: 'POST', body, headers: {'X-CSRF-Token': csrf(), Accept: 'application/json'}}); const j = await r.json(), why = typeof j.detail === 'string' ? j.detail : 'Something in the form isn’t filled in right.'; return r.ok ? j : {ok: false, error: why, detail: why}; }
  catch { return {ok: false, error: 'Coeus didn’t answer. Try again.', detail: 'Coeus didn’t answer. Try again.'}; }
};
