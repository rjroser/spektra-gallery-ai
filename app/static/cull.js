'use strict';
/* Cull screen: look through a card or folder without importing it, with eye and focus checks, then import the
   keepers. Uses the helpers in app.js ($, api, toast, modal, esc_, clamp, setView, loadCatalog). */

const C = {
  id: null, root: null, seq: 0, polling: false,
  items: new Map(), list: [], groups: new Map(),      // list: ids on screen, groups: group id -> ids
  active: null, sel: new Set(), anchor: null,
  mode: 'grid',                                       // grid, loupe (one photo) or compare (a group side by side)
  filter: 'all', dir: '', progress: null, imp: null, undo: [],
  zoom: null,                                         // {u, v}: the point of the photo in the middle, at 100%
  cells: new Map(), visible: new Set(), wantTimer: null, rebuildTimer: null, preload: new Map(), observer: null,
};
const cItem = (id = C.active) => C.items.get(id);
const cUrl = (kind, id) => `/api/cull/image/${kind}/${id}`;
const plural = (n, w) => `${n.toLocaleString()} ${w}${n === 1 ? '' : 's'}`;

const CULL_FILTERS = {
  all: ['All photos', () => true],
  todo: ['Not marked yet', (i) => !i.flag && !i.rating],
  picked: ['Picked', (i) => i.flag > 0],
  rejected: ['Rejected', (i) => i.flag < 0],
  rated: ['Rated ★ or more', (i) => i.rating > 0],
  best: ['Best of each group', (i) => i.best || (i.checked && cGroup(i.id).length === 1)],
  eyes: ['Eyes closed', (i) => i.eyes === 'closed' || i.eyes === 'partly'],
  blurry: ['Soft or blurry', (i) => i.focus === 'soft' || i.focus === 'blurry'],
};

// ------------------------------------------------------------------ opening
async function enterCull() {
  $('#cull').classList.remove('hidden');
  if (C.id) { cullRender(); cullPoll(); } else cullStart();
}
function leaveCull() { $('#cull').classList.add('hidden'); C.polling = false; }

async function cullStart() {
  C.mode = 'start'; cullLayout();
  const box = $('#c-start');
  let s; try { s = await api.get('/api/cull/sources'); } catch (e) { toast(e.message); return; }
  C.last = s.last || {}; C.home = s.home;
  const row = (p, name, sub) => `<button class="c-src" data-p="${esc_(p)}"><b>${esc_(name)}</b><small>${esc_(sub)}</small></button>`;
  const recent = s.recent.filter((p) => !s.cards.some((c) => c.path === p));
  box.innerHTML = `<div class="c-start-in"><h2>Choose your keepers first</h2>
    <p>Look through a memory card or folder right away, without waiting for it to import. Eyes and focus are checked for you, similar shots are grouped, and only the photos you choose are imported.</p>
    ${s.cards.length ? '<h3>Memory cards</h3>' + s.cards.map((c) => row(c.path, c.name, 'Connected now')).join('') : ''}
    <h3>${s.cards.length ? 'Or a folder' : 'Card or folder'}</h3><button class="primary" id="c-choose">Choose a card or folder…</button>
    <button id="c-again" class="ghost">Look for cards again</button>
    ${recent.length ? '<h3>Recent</h3>' + recent.map((p) => row(p, p.split('/').pop(), p)).join('') : ''}</div>`;
  $$('.c-src', box).forEach((b) => (b.onclick = () => cullOpen(b.dataset.p)));
  $('#c-choose', box).onclick = () => cullOpen(); $('#c-again', box).onclick = cullStart;
}
async function cullOpen(path) {
  if (!path) { const r = await api.postJSON('/api/pick-folder'); path = r.path; if (!path) return; }
  try {
    const r = await api.postJSON('/api/cull/open', { path });
    if (S.view !== 'cull') setView('cull');
    cullReset(r.id, r.root);
    cullRender(); cullPoll();
  } catch (e) { toast(e.message, 4000); }
}
function cullReset(id, root) {
  C.polling = false; C.pollRun = null;      // answers still on their way belong to the previous card
  clearTimeout(C.rebuildTimer); C.rebuildTimer = null; C.wantKey = null;
  C.id = id; C.root = root; C.seq = 0; C.items.clear(); C.list = []; C.groups.clear(); C.cells.clear(); C.visible.clear(); C.preload.clear();
  C.active = C.anchor = null; C.sel.clear(); C.zoom = null; C.undo = []; C.mode = 'grid'; C.filter = 'all'; C.dir = ''; C.progress = null;
  $('#c-grid').replaceChildren(); $('#c-filter').value = 'all';
}

// ------------------------------------------------------------------ live updates
async function cullPoll() {
  if (C.polling) return;
  C.polling = true;
  const mine = (C.pollRun = {});
  while (C.polling && C.pollRun === mine && S.view === 'cull' && C.id) {
    let r;
    try { r = await api.get(`/api/cull/poll?since=${C.seq}`); }
    catch (e) {
      if (/No card or folder/.test(e.message)) { C.id = null; C.polling = false; cullStart(); return; }
      await new Promise((ok) => setTimeout(ok, 1500)); continue;
    }
    if (C.pollRun !== mine) return;
    if (r.id !== C.id) { cullReset(r.id, r.root); cullPoll(); return; }
    C.seq = r.seq;
    let order = false;
    for (const it of r.items) {
      const old = C.items.get(it.id);
      if (!old || old.t !== it.t || old.g !== it.g || old.best !== it.best) order = true;
      if (old && old.saving) { it.flag = old.flag; it.rating = old.rating; it.saving = old.saving; }   // our own mark is on its way
      C.items.set(it.id, it);
      if (C.cells.has(it.id)) cullCell(it.id);
    }
    C.progress = r.progress;
    cullImportStatus(r.import);
    if (order) { if (!C.list.length) cullRebuild(); else if (!C.rebuildTimer) C.rebuildTimer = setTimeout(() => { C.rebuildTimer = null; cullRebuild(); }, 250); }
    else if (r.items.length) { cullBar(); if (r.items.some((i) => i.id === C.active || (C.mode === 'compare' && cGroup(C.active).includes(i.id)))) cullStage(); cullStrip(); }
    else cullBar();
    cullWant();
  }
}
/** Tell the app which photos to do first: the ones on screen, or the next few in the big view. */
function cullWant() {
  clearTimeout(C.wantTimer);
  C.wantTimer = setTimeout(() => {
    if (S.view !== 'cull' || !C.id) return;
    let ids;
    if (C.mode === 'grid') ids = C.list.filter((id) => C.visible.has(id));
    else { const i = C.list.indexOf(C.active); ids = [C.active, ...C.list.slice(i + 1, i + 14), ...C.list.slice(Math.max(0, i - 4), i)]; }
    ids = ids.filter((id) => { const it = cItem(id); return it && it.status !== 'error' && !it.checked; });
    const key = ids.join();
    if (key && key !== C.wantKey) { C.wantKey = key; api.post('/api/cull/want', { ids }).catch(() => {}); }
  }, 80);
}

// ------------------------------------------------------------------ list and groups
function cGroup(id) { const it = C.items.get(id); return (it && C.groups.get(it.g)) || [id]; }
function cullRebuild() {
  const all = [...C.items.values()];
  const first = new Map();
  for (const it of all) first.set(it.g, Math.min(first.get(it.g) ?? Infinity, it.t));
  all.sort((a, b) => first.get(a.g) - first.get(b.g) || (a.g < b.g ? -1 : a.g > b.g ? 1 : 0) || a.t - b.t || (a.rel < b.rel ? -1 : 1));
  C.groups.clear();
  for (const it of all) { if (!C.groups.has(it.g)) C.groups.set(it.g, []); C.groups.get(it.g).push(it.id); }
  const test = CULL_FILTERS[C.filter][1];
  C.list = all.filter((it) => test(it) && (!C.dir || it.rel.startsWith(C.dir + '/'))).map((it) => it.id);
  if (!C.list.includes(C.active)) { C.active = C.list[0] || null; C.sel = new Set(C.active ? [C.active] : []); }
  for (const id of [...C.sel]) if (!C.items.has(id)) C.sel.delete(id);
  cullDirs(); cullRender();
}
function cullDirs() {
  const dirs = [...new Set([...C.items.values()].map((i) => i.rel.split('/').slice(0, -1).join('/')))].filter(Boolean).sort();
  const sel = $('#c-dir'), key = dirs.join('|');
  sel.classList.toggle('hidden', dirs.length < 2);
  if (sel._key === key) return; sel._key = key;
  sel.replaceChildren(new Option('All subfolders', ''), ...dirs.map((d) => new Option(d, d))); sel.value = C.dir;
}

// ------------------------------------------------------------------ drawing
function cullLayout() {
  for (const m of ['start', 'grid', 'loupe', 'compare']) $('#cull').classList.toggle('m-' + m, C.mode === m);
  $$('#c-mode button').forEach((b) => b.classList.toggle('on', b.dataset.m === C.mode));
}
function cullRender() {
  if (C.mode === 'start') return cullLayout();
  cullLayout(); cullBar();
  if (C.mode === 'grid') cullGrid(); else { cullStage(); cullStrip(); }
  cullWant();
}
function cullBar() {
  const p = C.progress, all = [...C.items.values()];
  const n = { picked: 0, rejected: 0 };
  for (const i of all) { if (i.flag > 0) n.picked++; else if (i.flag < 0) n.rejected++; }
  $('#c-source').textContent = (C.root || '').split('/').filter(Boolean).pop() || 'Card or folder'; $('#c-source').title = C.root || '';
  let t = '';
  if (p) {
    if (p.gone) t = 'Card or drive disconnected. Your marks are saved. Plug it back in and open it again.';
    else if (!p.total) t = p.scanning ? 'Looking for photos…' : 'No photos here';
    else if (p.shown < p.total) t = `Loading ${p.shown.toLocaleString()} of ${p.total.toLocaleString()}`;
    else if (p.checked < p.total) t = `Checking eyes and focus: ${p.checked.toLocaleString()} of ${p.total.toLocaleString()}`;
    else t = 'All checked';
    $('#c-progress').classList.toggle('warn', !!p.gone);
    $('#c-meter').style.width = p.total && p.checked < p.total ? `${(50 * (p.shown + p.checked)) / p.total}%` : '0';
  }
  $('#c-progress').textContent = t;
  $('#c-counts').innerHTML = `${plural(C.list.length, 'photo')} · <span class="pick">${n.picked} picked</span> · <span class="rej">${n.rejected} rejected</span>`;
  const b = $('#c-import'), busy = C.imp && !C.imp.finished;
  b.textContent = busy ? `Copying ${C.imp.done} of ${C.imp.total}…` : n.picked ? `Import ${n.picked} picked…` : 'Import…';
  b.disabled = !all.length;
}
function cPills(it) {
  const out = [];
  if (it.best) out.push(['best', '★ Best', `Suggested best of ${cGroup(it.id).length} similar photos`]);
  if (it.eyes === 'closed') out.push(['bad', 'Eyes closed']); else if (it.eyes === 'partly') out.push(['warn', 'Eyes partly closed']);
  if (it.focus === 'blurry') out.push(['bad', 'Blurry']); else if (it.focus === 'soft') out.push(['warn', 'Soft focus']);
  if (it.imported) out.push(['done', 'Imported']);
  return out.map(([c, t, tip]) => `<span class="pill ${c}"${tip ? ` title="${tip}"` : ''}>${t}</span>`).join('');
}
const cFlag = (it) => (it.flag > 0 ? '<span class="flag p">Pick</span>' : it.flag < 0 ? '<span class="flag x">Reject</span>' : '');
function cMark(el, it) {
  el.classList.toggle('picked', it.flag > 0); el.classList.toggle('rejected', it.flag < 0);
  el.classList.toggle('active', it.id === C.active); el.classList.toggle('sel', C.sel.has(it.id));
}

function cullGrid() {
  const g = $('#c-grid');
  if (!C.observer) {
    C.observer = new IntersectionObserver((es) => {
      for (const e of es) { const id = e.target.dataset.id; if (e.isIntersecting) { C.visible.add(id); cullCell(id); } else C.visible.delete(id); }
      cullWant();
    }, { root: g, rootMargin: '300px' });
  }
  const els = C.list.map((id) => {
    let c = C.cells.get(id);
    if (!c) {
      c = document.createElement('div'); c.className = 'ccell'; c.dataset.id = id;
      c.innerHTML = '<div class="frame"></div><div class="top"></div><div class="pills"></div><div class="info"><span class="name"></span><span class="st"></span></div>';
      c.addEventListener('mousedown', (e) => cullClick(e, id));
      c.addEventListener('dblclick', () => { C.active = id; cullMode('loupe'); });
      C.cells.set(id, c); C.observer.observe(c);
    }
    return c;
  });
  const same = g.children.length === els.length && els.every((e, i) => g.children[i] === e);
  if (!same) { const top = g.scrollTop; g.replaceChildren(...els); g.scrollTop = top; }
  for (const id of C.list) cullCell(id);
  $('#c-none').classList.toggle('hidden', !!C.list.length || !C.progress || C.progress.scanning);
  $('#c-none').textContent = C.items.size ? 'No photos match this filter.' : 'No photos found here.';
}
function cullCell(id) {
  const c = C.cells.get(id), it = cItem(id); if (!c || !it) return;
  cMark(c, it);
  const grp = cGroup(id), i = grp.indexOf(id);
  c.classList.toggle('grouped', grp.length > 1); c.classList.toggle('g-first', i === 0); c.classList.toggle('g-last', i === grp.length - 1);
  if (!C.visible.has(id)) return;
  const fr = $('.frame', c);
  if (it.status === 'ok') {
    if (!$('img', fr)) { const im = document.createElement('img'); im.draggable = false; im.decoding = 'async'; im.src = cUrl('thumb', id); fr.replaceChildren(im); }
  } else fr.innerHTML = `<div class="status${it.status === 'error' ? ' err' : ''}">${it.status === 'error' ? esc_(it.error || "Can't be read") : ''}</div>`;
  $('.top', c).innerHTML = cFlag(it) + (grp.length > 1 ? `<span class="gnum" title="Similar photos, taken together">${i + 1} of ${grp.length}</span>` : '');
  $('.pills', c).innerHTML = cPills(it);
  $('.name', c).textContent = it.name; $('.st', c).innerHTML = it.rating ? starsHtml(it.rating) : '';
}
function cullClick(e, id) {
  if (e.button !== 0) return;
  const meta = e.metaKey || e.ctrlKey;
  if (e.shiftKey && C.anchor && C.list.includes(C.anchor)) {
    const a = C.list.indexOf(C.anchor), b = C.list.indexOf(id);
    if (!meta) C.sel.clear();
    for (let i = Math.min(a, b); i <= Math.max(a, b); i++) C.sel.add(C.list[i]);
  } else if (meta) { if (C.sel.has(id) && C.sel.size > 1) C.sel.delete(id); else C.sel.add(id); C.anchor = id; }
  else { C.sel = new Set([id]); C.anchor = id; }
  C.active = id; cullRefresh();
}
function cullRefresh() {
  if (C.mode === 'grid') { for (const id of C.cells.keys()) { const it = cItem(id); if (it) cMark(C.cells.get(id), it); } for (const id of C.visible) cullCell(id); cullBar(); }
  else cullRender();
}
function cullGo(id, { keepSel = false } = {}) {
  if (!id) return;
  C.active = id; if (!keepSel) { C.sel = new Set([id]); C.anchor = id; }
  if (C.mode === 'grid') { cullRefresh(); const c = C.cells.get(id); if (c) c.scrollIntoView({ block: 'nearest' }); } else cullRender();
  cullWant();
}
function cullMode(m) {
  if (m !== 'grid' && !C.active) return;
  if (m === 'compare' && cGroup(C.active).length < 2) { toast('This photo has no similar shots to compare'); if (C.mode !== 'grid') return; m = 'loupe'; }
  C.mode = m; if (m !== 'loupe') C.zoom = null;
  if (m === 'compare') C.zoomAll = false;
  if (C.active) C.sel = new Set([C.active]);
  cullRender();
  if (m === 'grid') { const c = C.cells.get(C.active); if (c) c.scrollIntoView({ block: 'center' }); }
}

// ------------------------------------------------------------------ big view
/** Where a photo goes inside a box: fitted, or at 100% with point (u, v) in the middle. */
function cPlace(it, W, H, zoom) {
  const ar = it.w / it.h || 1.5, pad = 8;
  const fw = Math.min(W - 2 * pad, (H - 2 * pad) * ar);
  if (!zoom) return { w: fw, h: fw / ar, x: (W - fw) / 2, y: (H - fw / ar) / 2 };
  const w = Math.max(Math.max(it.w, 2400 * Math.min(1, ar)) / (window.devicePixelRatio || 1), fw * 1.6), h = w / ar;
  const at = (c, size, box) => (size <= box ? (box - size) / 2 : clamp(box / 2 - c * size, box - size, 0));
  return { w, h, x: at(zoom.u, w, W), y: at(zoom.v, h, H) };
}
function cTile(el, it, zoom) {
  if (el.dataset.id !== it.id) {
    el.dataset.id = it.id;
    el.innerHTML = '<div class="pic"><img class="lo" draggable="false"><img class="mid" draggable="false"></div><div class="cap"></div>';
    if (it.status === 'ok') $('.lo', el).src = cUrl('thumb', it.id);
  }
  const lo = $('.lo', el), mid = $('.mid', el);
  if (it.status === 'ok' && !lo.getAttribute('src')) lo.src = cUrl('thumb', it.id);
  if (it.status !== 'error' && !mid.getAttribute('src')) mid.src = cUrl('view', it.id);
  let hi = $('.hi', el);
  if (zoom && !hi && it.status === 'ok') { hi = document.createElement('img'); hi.className = 'hi'; hi.draggable = false; hi.onerror = () => hi.remove(); hi.src = cUrl('full', it.id); $('.pic', el).appendChild(hi); }
  const r = el.getBoundingClientRect(), p = cPlace(it, r.width, r.height, zoom);
  Object.assign($('.pic', el).style, { left: p.x + 'px', top: p.y + 'px', width: p.w + 'px', height: p.h + 'px' });
  $('.cap', el).innerHTML = it.status === 'error' ? `<span class="pill bad">${esc_(it.error || "Can't be read")}</span>` : cFlag(it) + (it.rating ? starsHtml(it.rating) : '') + cPills(it);
  cMark(el, it);
}
const cEyes = (f) => (f.at && f.at.length ? { u: f.at.reduce((a, p) => a + p[0], 0) / f.at.length, v: f.at.reduce((a, p) => a + p[1], 0) / f.at.length }
  : { u: f.box[0] + f.box[2] / 2, v: f.box[1] + f.box[3] * 0.4 });
function cullStage() {
  const st = $('#c-stage'), it = cItem();
  if (!it) { st.replaceChildren(); $('#c-side').replaceChildren(); return; }
  if (C.mode === 'compare') {
    const g = cGroup(it.id), i = g.indexOf(it.id);
    const from = clamp(Math.floor(i / 9) * 9, 0, g.length), ids = g.slice(from, from + 9);
    const r = st.getBoundingClientRect(); let cols = 1, top = 0;
    for (let c = 1; c <= ids.length; c++) {       // the number of columns that shows the photos largest
      const w = r.width / c, h = r.height / Math.ceil(ids.length / c), ar = it.w / it.h || 1.5, size = Math.min(w, h * ar);
      if (size > top) { top = size; cols = c; }
    }
    st.style.gridTemplateColumns = `repeat(${cols}, 1fr)`;
    st.style.gridTemplateRows = `repeat(${Math.ceil(ids.length / cols)}, 1fr)`;
    const old = new Map([...st.children].map((e) => [e.dataset.id, e]));
    const els = ids.map((id) => old.get(id) || Object.assign(document.createElement('div'), { className: 'ctile' }));
    if (els.length !== st.children.length || els.some((e, k) => st.children[k] !== e)) st.replaceChildren(...els);
    // zoomed: the same person in every photo, found by where they stand in the current one
    const ref = it.faces && it.faces[0] ? cEyes(it.faces[0]) : { u: 0.5, v: 0.5 };
    const near = (x) => (x.faces || []).map(cEyes).sort((a, b) => Math.hypot(a.u - ref.u, a.v - ref.v) - Math.hypot(b.u - ref.u, b.v - ref.v))[0] || ref;
    els.forEach((e, k) => { const x = cItem(ids[k]); cTile(e, x, C.zoomAll ? near(x) : null); });
  } else {
    st.style.gridTemplateColumns = st.style.gridTemplateRows = '1fr';
    let el = st.children[0];
    if (st.children.length !== 1) { el = Object.assign(document.createElement('div'), { className: 'ctile' }); st.replaceChildren(el); }
    cTile(el, it, C.zoom);
    const i = C.list.indexOf(it.id);          // have the next photos ready before they're asked for
    for (const id of [C.list[i + 1], C.list[i + 2], C.list[i - 1], C.list[i + 3]]) {
      const n = id && cItem(id); if (!n || n.status !== 'ok' || C.preload.has(id)) continue;
      const im = new Image(); im.src = cUrl('view', id); C.preload.set(id, im);
      if (C.preload.size > 12) C.preload.delete(C.preload.keys().next().value);
    }
  }
  st.classList.toggle('zoomed', !!(C.zoom || (C.mode === 'compare' && C.zoomAll)));
  cullSide(it);
}
function cullSide(it) {
  const s = $('#c-side'), faces = it.faces || [];
  const key = JSON.stringify([it.id, it.checked, it.status, it.best, it.imported, cGroup(it.id).length]);
  if (s._key === key) return; s._key = key;
  const eyes = { open: ['ok', 'Open'], partly: ['warn', 'Partly closed'], closed: ['bad', 'Closed'] };
  const focus = { sharp: ['ok', 'Sharp'], soft: ['warn', 'Soft'], blurry: ['bad', 'Blurry'] };
  const worst = faces.map((f, i) => [f, i]).sort((a, b) => (b[0].eyes === 'closed') - (a[0].eyes === 'closed') || a[1] - b[1]);
  const pill = (x, what) => (x ? `<span class="pill ${x[0]}">${what ? what + ' ' : ''}${what ? x[1].toLowerCase() : x[1]}</span>` : '');
  s.innerHTML = `<h3>${esc_(it.name)}</h3><div class="hint">${esc_(it.exp || '')}</div>
    <div class="hint">${it.t ? esc_(new Date(it.t * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'medium' })) : ''}</div>
    <h3 class="gap">${!it.checked ? (it.status === 'error' ? '' : 'Checking eyes and focus…') : faces.length ? `Faces (${faces.length})` : 'No faces found'}</h3>
    ${it.checked && !faces.length && it.focus ? `<div>${pill(focus[it.focus], 'Focus')}</div>` : ''}
    <div class="c-faces${faces.length > 2 ? ' many' : ''}">${worst.map(([f, i]) => `<div class="c-face" data-i="${i}" title="Click to zoom in on this face"><img src="${cUrl(i, it.id)}" draggable="false">
      <div>${f.eyes ? pill(eyes[f.eyes], 'Eyes') : '<span class="pill">Eyes hard to see</span>'}${pill(focus[f.focus])}</div></div>`).join('')}</div>`;
  $$('.c-face', s).forEach((b) => (b.onclick = () => { if (C.mode !== 'loupe') C.mode = 'loupe'; C.zoom = cEyes(faces[+b.dataset.i]); cullRender(); }));
}
function cullStrip() {
  const f = $('#c-strip'), i = C.list.indexOf(C.active);
  const from = Math.max(0, i - 30), ids = C.list.slice(from, i + 31);
  const old = new Map([...f.children].map((e) => [e.dataset.id, e]));
  const els = ids.map((id) => {
    let e = old.get(id); const it = cItem(id);
    if (!e) { e = document.createElement('div'); e.className = 'cs'; e.dataset.id = id; e.innerHTML = '<img draggable="false"><i></i>'; e.onmousedown = () => cullGo(id); }
    if (it.status === 'ok' && !$('img', e).getAttribute('src')) $('img', e).src = cUrl('thumb', id);
    const g = cGroup(id), k = g.indexOf(id);
    cMark(e, it); e.classList.toggle('grouped', g.length > 1); e.classList.toggle('g-first', k === 0); e.classList.toggle('g-last', k === g.length - 1);
    e.classList.toggle('bad', it.eyes === 'closed' || it.focus === 'blurry'); e.classList.toggle('best', !!it.best);
    return e;
  });
  if (els.length !== f.children.length || els.some((e, k) => f.children[k] !== e)) f.replaceChildren(...els);
  const a = old.get(C.active) || els[i - from];
  if (a) f.scrollLeft = a.offsetLeft - (f.clientWidth - a.offsetWidth) / 2;
}
function setupCullStage() {
  const st = $('#c-stage'); let drag = null;
  st.addEventListener('mousedown', (e) => {
    const el = e.target.closest('.ctile'); if (!el || e.button !== 0) return;
    if (C.mode === 'compare') { if (el.dataset.id !== C.active) cullGo(el.dataset.id); return; }
    const p = $('.pic', el).getBoundingClientRect();
    drag = { x: e.clientX, y: e.clientY, w: p.width, h: p.height, u: (e.clientX - p.left) / p.width, v: (e.clientY - p.top) / p.height, from: C.zoom && { ...C.zoom }, moved: false };
  });
  st.addEventListener('dblclick', (e) => { const el = e.target.closest('.ctile'); if (C.mode === 'compare' && el) { C.active = el.dataset.id; cullMode('loupe'); } });
  window.addEventListener('mousemove', (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 4) drag.moved = true;
    if (drag.moved && drag.from) { C.zoom = { u: clamp(drag.from.u - dx / drag.w, 0, 1), v: clamp(drag.from.v - dy / drag.h, 0, 1) }; cullStage(); }
  });
  window.addEventListener('mouseup', () => {
    if (!drag) return; const d = drag; drag = null;
    if (!d.moved) { C.zoom = d.from ? null : { u: clamp(d.u, 0, 1), v: clamp(d.v, 0, 1) }; cullStage(); }
  });
  window.addEventListener('resize', () => { if (S.view === 'cull' && C.mode !== 'grid' && C.mode !== 'start') cullStage(); });
}

// ------------------------------------------------------------------ marks
/** marks: {photo id: {flag, rating}}. Saved at once, and undone with ⌘Z. */
function cullApply(marks, { undoable = true } = {}) {
  const before = {}, sending = {};
  for (const [id, m] of Object.entries(marks)) {
    const it = cItem(id); if (!it) continue;
    before[id] = { flag: it.flag, rating: it.rating };
    Object.assign(it, m); it.saving = sending[id] = {};
  }
  if (undoable) { C.undo.push({ marks: before, active: C.active }); if (C.undo.length > 200) C.undo.shift(); }
  api.post('/api/cull/mark', { marks }).catch((e) => toast("Couldn't save: " + e.message, 4000))
    .finally(() => { for (const id in sending) { const it = cItem(id); if (it && it.saving === sending[id]) delete it.saving; } });
}
function cullMark(m) {
  const ids = C.sel.size > 1 && C.mode === 'grid' ? C.list.filter((id) => C.sel.has(id)) : C.active ? [C.active] : [];
  if (!ids.length) return;
  const scope = C.mode === 'compare' ? cGroup(C.active) : C.list;
  const i = scope.indexOf(C.active);
  const next = ids.length === 1 && C.advance && !(m.flag === 0 || m.rating === 0) ? scope[i + 1] : null;
  cullApply(Object.fromEntries(ids.map((id) => [id, m])));
  if (ids.length > 1) toast(`${m.flag > 0 ? 'Picked' : m.flag < 0 ? 'Rejected' : m.rating ? '★'.repeat(m.rating) : 'Cleared'}: ${plural(ids.length, 'photo')}`);
  if (C.filter !== 'all') {     // the photo may have left the list
    const at = C.list.indexOf(C.active);
    const stay = next || C.active; C.active = stay; cullRebuild();
    if (!C.list.includes(stay)) cullGo(C.list[Math.min(at, C.list.length - 1)]); else cullGo(stay);
  } else if (next) cullGo(next); else cullRefresh();
}
function cullUndo() {
  const u = C.undo.pop(); if (!u) return toast('Nothing to undo');
  cullApply(u.marks, { undoable: false });
  C.active = u.active; C.sel = new Set([u.active]); cullRebuild(); toast('Undone');
}
function cullSuggest() {
  const open = [...C.items.values()].filter((i) => i.status === 'ok' && i.checked && !i.flag);
  const bad = (i) => i.eyes === 'closed' || i.focus === 'blurry';
  const n = {
    best: open.filter((i) => i.best && !cGroup(i.id).some((id) => cItem(id).flag > 0)), single: open.filter((i) => cGroup(i.id).length === 1 && !bad(i)),
    eyes: open.filter((i) => i.eyes === 'closed' && !i.best), blur: open.filter((i) => i.focus === 'blurry'),
  };
  const left = C.progress ? C.progress.total - C.progress.checked : 0;
  const row = (k, on, text, small) => `<label class="check c-opt"><input type="checkbox" data-k="${k}" ${on && n[k].length ? 'checked' : ''} ${n[k].length ? '' : 'disabled'}><span>${text} <b>(${n[k].length})</b><small>${small}</small></span></label>`;
  modal(`<h2>Suggest picks</h2><p class="hint">Marks photos you haven't marked yet. Nothing is deleted, and ⌘Z undoes it all.</p>
    ${row('best', true, 'Pick the best of each group', 'From similar shots: everyone\'s eyes open, then the sharpest')}
    ${row('single', false, 'Pick photos with no similar shots', 'Leaves out blurry ones and closed eyes')}
    ${row('eyes', false, 'Reject photos with closed eyes', 'Unless it is the best of its group')}
    ${row('blur', false, 'Reject blurry photos', 'Skip this if you like some blur on purpose')}
    ${left ? `<div class="note">${plural(left, 'photo')} still being checked. You can run this again later.</div>` : ''}
    <div class="actions"><button data-a="cancel">Cancel</button><button class="primary" data-a="ok">Mark photos</button></div>`, (root, close) => {
    $('[data-a=cancel]', root).onclick = close;
    $('[data-a=ok]', root).onclick = () => {
      const on = (k) => $(`[data-k=${k}]`, root).checked, marks = {};
      if (on('eyes')) for (const i of n.eyes) marks[i.id] = { flag: -1 };
      if (on('blur')) for (const i of n.blur) marks[i.id] = { flag: -1 };
      if (on('single')) for (const i of n.single) marks[i.id] = { flag: 1 };
      if (on('best')) for (const i of n.best) marks[i.id] = { flag: 1 };
      close(); const k = Object.keys(marks).length; if (!k) return;
      cullApply(marks); cullRebuild(); toast(`Marked ${plural(k, 'photo')}. ⌘Z undoes it.`, 3500);
    };
  });
}

// ------------------------------------------------------------------ import
async function cullImportDialog() {
  if (C.imp && !C.imp.finished) {
    return modal(`<h2>Copying photos</h2><p>${C.imp.done} of ${C.imp.total} copied to ${esc_(C.imp.dest)}.</p><div class="actions"><button data-a="stop">Stop copying</button><button class="primary" data-a="ok">Keep going</button></div>`,
      (root, close) => { $('[data-a=ok]', root).onclick = close; $('[data-a=stop]', root).onclick = () => { api.postJSON('/api/cull/import/cancel'); close(); }; });
  }
  let src = { cards: [], last: {}, home: '' }; try { src = await api.get('/api/cull/sources'); } catch { /* use the defaults */ }
  const all = [...C.items.values()].filter((i) => i.status === 'ok' || i.status === 'pending');
  const sets = {
    picked: ['Picked', all.filter((i) => i.flag > 0)],
    rated: ['Rated ★ or more', all.filter((i) => i.rating > 0)],
    keep: ['Everything except rejected', all.filter((i) => i.flag >= 0)],
    sel: ['Selected in the grid', all.filter((i) => C.sel.has(i.id))],
  };
  const start = sets.picked[1].length ? 'picked' : sets.rated[1].length ? 'rated' : C.sel.size > 1 ? 'sel' : 'keep';
  const isCard = src.cards.some((c) => C.root === c.path || C.root.startsWith(c.path + '/'));
  const t = all.length ? Math.min(...sets[start][1].map((i) => i.t)) : Date.now() / 1000, d = new Date((isFinite(t) ? t : Date.now() / 1000) * 1000);
  const name = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const parent = src.last.parent || `${src.home}/Pictures/Foxden`;
  const jpegs = all.some((i) => i.jpg);
  modal(`<h2>Import</h2>
    <div class="mrow"><span>Photos</span><select id="i-set">${Object.entries(sets).map(([k, [l, v]]) => `<option value="${k}" ${v.length ? '' : 'disabled'} ${k === start ? 'selected' : ''}>${l} (${v.length})</option>`).join('')}</select></div>
    <div class="mrow"><span>Where</span><div class="radio">
      <label><input type="radio" name="i-mode" value="copy" ${isCard ? 'checked' : ''}><span>Copy to a folder on this Mac<small>${isCard ? 'So you can take the card out and reuse it.' : 'Makes a second copy of the chosen photos.'}</small></span></label>
      <label><input type="radio" name="i-mode" value="place" ${isCard ? '' : 'checked'}><span>Leave them where they are<small>${isCard ? 'Only while the card stays connected.' : 'Opens just the chosen photos in the Library. Nothing is copied or moved.'}</small></span></label></div></div>
    <div id="i-copy"><div class="mrow"><span>Save in</span><div style="display:flex;gap:6px"><input type="text" id="i-parent"><button id="i-choose">Choose…</button></div></div>
    <div class="mrow"><span>New folder</span><input type="text" id="i-name" placeholder="Leave empty to use the folder above"></div>
    ${jpegs ? `<label class="check"><input type="checkbox" id="i-jpeg" ${src.last.jpeg ? 'checked' : ''}> Also copy the camera's JPEG files</label>` : ''}</div>
    <div class="note" id="i-note"></div>
    <div class="actions"><button data-a="cancel">Cancel</button><button class="primary" data-a="ok">Import</button></div>`, (root, close) => {
    $('#i-parent', root).value = parent; $('#i-name', root).value = name;
    const mode = () => $('input[name=i-mode]:checked', root).value;
    const chosen = () => { const k = $('#i-set', root).value, v = sets[k][1]; return mode() === 'copy' && k !== 'sel' ? v.filter((i) => !i.imported) : v; };
    const ok = $('[data-a=ok]', root);
    const sync = () => {
      const v = chosen(), skip = sets[$('#i-set', root).value][1].length - v.length;
      $('#i-copy', root).classList.toggle('hidden', mode() !== 'copy');
      ok.textContent = `Import ${plural(v.length, 'photo')}`; ok.disabled = !v.length;
      $('#i-note', root).textContent = (skip ? `${plural(skip, 'photo')} already imported, so left out. To import again, select them in the grid. ` : '') + 'Your stars and picks come along. The originals are never changed.';
    };
    $$('select,input[type=radio]', root).forEach((e) => (e.onchange = sync)); sync();
    $('[data-a=cancel]', root).onclick = close;
    $('#i-choose', root).onclick = async () => { const r = await api.postJSON('/api/pick-folder'); if (r.path) $('#i-parent', root).value = r.path; };
    ok.onclick = async () => {
      const sub = $('#i-name', root).value.trim().replace(/[/:]/g, '-').replace(/^\.+/, ''), par = $('#i-parent', root).value.trim().replace(/\/+$/, '');
      ok.disabled = true;
      try {
        const r = await api.postJSON('/api/cull/import', { ids: chosen().map((i) => i.id), mode: mode(), dest: par && sub ? `${par}/${sub}` : par, jpeg: !!($('#i-jpeg', root) || {}).checked });
        close();
        if (mode() === 'place') return cullOpened(chosen().length);
        C.imp = r; C.impWatch = true; cullBar();
      } catch (e) { $('#i-note', root).textContent = e.message; ok.disabled = false; }
    };
  });
}
async function cullOpened(n) {
  await leaveFolder();
  const r = await api.postJSON('/api/catalog');
  S.init.recent = r.recent; S.seq = 0; loadCatalog(r.catalog); setView('library');
  toast(`Imported ${plural(n, 'photo')}`, 3500);
}
function cullImportStatus(st) {
  C.imp = st;
  if (!st || !st.finished || !C.impWatch) return;
  C.impWatch = false;
  const ok = st.done - st.failed;
  if (st.failed || st.error) {
    modal(`<h2>Some photos weren't copied</h2><p>${esc_(st.error || '')} ${plural(Math.max(0, ok), 'photo')} copied. The rest are still on the card.</p>
      <div class="note">${st.errors.map(esc_).join('<br>')}</div><div class="actions"><button class="primary" data-a="ok">OK</button></div>`, (root, close) => { $('[data-a=ok]', root).onclick = close; });
  }
  if (st.opened) cullOpened(ok).catch((e) => toast(e.message, 4000));
}

// ------------------------------------------------------------------ keyboard and buttons
function cullKey(e) {
  const m = e.metaKey || e.ctrlKey, k = e.key, l = k.toLowerCase();
  if (m && l === 'z') { cullUndo(); return true; }
  if (m && l === 'o') { cullOpen(); return true; }
  if (m && l === 'a' && C.mode === 'grid') { C.sel = new Set(C.list); cullRefresh(); return true; }
  if (m) return false;
  if (l === 'g' && (C.mode === 'grid' || C.mode === 'start')) { setView('library'); return true; }
  if (l === 'd') { setView('develop'); return true; }
  if (k === '?') { helpDialog(); return true; }
  if (C.mode === 'start') return false;
  const i = C.list.indexOf(C.active), big = C.mode !== 'grid';
  if (k === 'ArrowRight' || k === 'ArrowLeft') {
    const list = C.mode === 'compare' ? cGroup(C.active) : C.list;
    const n = list[clamp(list.indexOf(C.active) + (k === 'ArrowRight' ? 1 : -1), 0, list.length - 1)];
    if (e.shiftKey && !big && n) { C.sel.add(n); cullGo(n, { keepSel: true }); } else cullGo(n);
    return true;
  }
  if (k === 'ArrowDown' || k === 'ArrowUp') {
    const d = k === 'ArrowDown' ? 1 : -1;
    if (!big) {
      const els = $('#c-grid').children; let cols = 1; while (cols < els.length && els[cols].offsetTop === els[0].offsetTop) cols++;
      const n = C.list[clamp(i + d * cols, 0, C.list.length - 1)];
      if (e.shiftKey && n) { C.sel.add(n); cullGo(n, { keepSel: true }); } else cullGo(n);
    } else {        // next or previous group
      if (!cItem()) return true;      // the filter hides every photo
      let j = i; const g = cItem().g;
      while (C.list[j] && cItem(C.list[j]).g === g) j += d;
      if (d < 0 && C.list[j]) { const pg = cItem(C.list[j]).g; while (C.list[j - 1] && cItem(C.list[j - 1]).g === pg) j--; }
      if (C.list[j]) { C.active = C.list[j]; if (C.mode === 'compare' && cGroup(C.active).length < 2) C.mode = 'loupe'; cullGo(C.active); }
    }
    return true;
  }
  if (k >= '0' && k <= '5') { cullMark({ rating: +k }); return true; }
  switch (l) {
    case 'p': cullMark({ flag: 1 }); return true;
    case 'x': cullMark({ flag: -1 }); return true;
    case 'u': cullMark({ flag: 0 }); return true;
    case 'g': cullMode('grid'); return true;
    case 'e': case 'enter': cullMode('loupe'); return true;
    case 'c': cullMode(C.mode === 'compare' ? 'loupe' : 'compare'); return true;
    case 'z': case ' ':
      if (C.mode === 'compare') { C.zoomAll = !C.zoomAll; cullStage(); }
      else if (C.mode === 'grid') cullMode('loupe');
      else { const f = cItem() && (cItem().faces || [])[0]; C.zoom = C.zoom ? null : f ? cEyes(f) : { u: 0.5, v: 0.5 }; C.faceAt = 0; cullStage(); }
      return true;
    case 'f': {
      const fs = (cItem() && cItem().faces) || []; if (!fs.length) { toast('No faces found in this photo'); return true; }
      if (C.mode !== 'loupe') cullMode('loupe');
      C.faceAt = C.zoom && C.faceOf === C.active ? (C.faceAt + 1) % fs.length : 0; C.faceOf = C.active; C.zoom = cEyes(fs[C.faceAt]); cullStage(); return true;
    }
    case 'escape': if (C.zoom) { C.zoom = null; cullStage(); } else if (big) cullMode('grid'); return true;
    default: return false;
  }
}
function setupCull() {
  $('#c-filter').replaceChildren(...Object.entries(CULL_FILTERS).map(([k, [l]]) => new Option(l, k)));
  $('#c-filter').onchange = (e) => { C.filter = e.target.value; e.target.blur(); cullRebuild(); };
  $('#c-dir').onchange = (e) => { C.dir = e.target.value; e.target.blur(); cullRebuild(); };
  $('#c-source').onclick = () => { if (C.mode !== 'start') cullStart(); else if (C.id) cullMode('grid'); };
  $$('#c-mode button').forEach((b) => (b.onclick = () => cullMode(b.dataset.m)));
  $('#c-suggest').onclick = cullSuggest; $('#c-import').onclick = cullImportDialog;
  C.advance = localStorage.getItem('sg.advance') !== '0'; $('#c-advance').checked = C.advance;
  $('#c-advance').onchange = (e) => { C.advance = e.target.checked; localStorage.setItem('sg.advance', C.advance ? '1' : '0'); e.target.blur(); };
  const size = localStorage.getItem('sg.cs') || '220'; $('#c-size').value = size; $('#c-grid').style.setProperty('--ts', size + 'px');
  $('#c-size').oninput = (e) => { $('#c-grid').style.setProperty('--ts', e.target.value + 'px'); localStorage.setItem('sg.cs', e.target.value); };
  $$('[data-mark]').forEach((b) => (b.onclick = () => cullMark({ flag: +b.dataset.mark })));
  setupCullStage();
}
/** Opening a big folder that was never opened before: offer to cull it instead of waiting for every preview. */
function cullAsk(path, ask) {
  const n = ask.count;
  modal(`<h2>${n ? `${n.toLocaleString()} photos in this folder` : 'This is a memory card'}</h2>
    <p>${n ? 'Choose your keepers first and only those are imported, or prepare every photo now, which can take a while.' : 'Look through it right away, and import only the photos you choose.'}</p>
    <div class="actions"><button data-a="cancel">Cancel</button>${n ? '<button data-a="all">Prepare all</button>' : ''}<button class="primary" data-a="cull">Choose keepers first</button></div>`, (root, close) => {
    $('[data-a=cancel]', root).onclick = close;
    if (n) $('[data-a=all]', root).onclick = () => { close(); openFolder(path, { ask: false }); };
    $('[data-a=cull]', root).onclick = () => { close(); cullOpen(path); };
  });
}
