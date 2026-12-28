'use strict';
// Library app UI. All data comes from library://api/ (see library.py).
const BASE = location.protocol === 'library:' ? 'library://' : location.origin + '/';
const $ = s => document.querySelector(s);
const main = $('#main');
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const enc = encodeURIComponent;

async function api(name, args = {}) {
  const q = Object.entries(args).map(([k, v]) => k + '=' + enc(v)).join('&'), g = shown;
  const r = await (await fetch(BASE + 'api/' + name + (q ? '?' + q : ''))).json();
  if (g !== shown) return new Promise(() => {});  // a newer screen is open: drop this late result
  if (r && r.error) toast('Sorry: ' + r.error);
  return r;
}

function toast(text) {
  const t = $('#toast');
  t.textContent = text; t.hidden = false;
  clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 2000);
}

// ---------- small rewards: chimes (made here, no sound files) and confetti ----------
let audio = null;
function chime(notes) {
  try {
    audio = audio || new AudioContext();
    audio.resume();
    notes.forEach((hz, i) => {
      const o = audio.createOscillator(), g = audio.createGain(), t = audio.currentTime + i * 0.09;
      o.type = 'triangle'; o.frequency.value = hz;
      g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(0.16, t + 0.01); g.gain.exponentialRampToValueAtTime(0.001, t + 0.5);
      o.connect(g).connect(audio.destination); o.start(t); o.stop(t + 0.55);
    });
  } catch (e) { /* no sound device: stay silent */ }
}
const pop = () => chime([660, 990]);
function celebrate() {
  chime([523, 659, 784, 1047, 1319]);
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  for (let i = 0; i < 48; i++) {
    const c = document.createElement('i');
    c.className = 'confetti';
    c.style.background = ['#d9a441', '#2f9d86', '#d9534f', '#5b8def', '#f3e3b3'][i % 5];
    document.body.append(c);
    const x = (Math.random() - 0.5) * innerWidth * 0.9, y = -innerHeight * (0.25 + Math.random() * 0.5);
    c.animate([{transform: 'translate(0, 0)', opacity: 1},
               {transform: `translate(${x * 0.7}px, ${y}px) rotate(${x}deg)`, opacity: 1, offset: 0.4, easing: 'ease-in'},
               {transform: `translate(${x}px, 20vh) rotate(${x * 3}deg)`, opacity: 0.6}],
              {duration: 1500 + Math.random() * 900, easing: 'ease-out'}).onfinish = () => c.remove();
  }
}

function el(html) {
  const d = document.createElement('div');
  d.innerHTML = html;
  return d;
}

function button(label, onTap, cls = '') {
  const b = document.createElement('button');
  b.innerHTML = label; b.className = cls;
  b.addEventListener('click', onTap);
  return b;
}

// ---------- navigation: a stack of views ----------
const stack = [];
let shown = 0;  // counts screens; api() drops results for an old screen
function go(view, replace) {
  if (replace) stack.pop();
  stack.push(view); render();
}
function back() {
  if (!$('#viewer').hidden) return closeViewer();
  if (stack.length > 1) { stack.pop(); render(); }
}
async function render() {
  const view = stack[stack.length - 1];
  $('#back').hidden = stack.length < 2;
  shown++; main.innerHTML = ''; main.scrollTop = 0; room('wall');
  await view();
  hints();
}

// ---------- touch, pen, and mouse: drag to scroll; "↓ more" when a page goes on ----------
function hints() {
  for (const s of [main, ...document.querySelectorAll('.leaf')]) {
    let h = s.querySelector(':scope > .more');
    if (!h) h = button('↓ more', () => s.scrollBy({top: s.clientHeight * 0.8, behavior: 'smooth'}), 'more');
    if (h !== s.lastElementChild) s.append(h);
    h.classList.toggle('off', s.scrollHeight - s.scrollTop - s.clientHeight < 40);
  }
}
document.addEventListener('scroll', hints, true);
window.addEventListener('resize', hints);
const scroller = n => {
  for (; n && n !== document.body; n = n.parentElement) {
    const cs = getComputedStyle(n);
    if ((n.scrollHeight > n.clientHeight + 1 && /auto|scroll/.test(cs.overflowY)) ||
        (n.scrollWidth > n.clientWidth + 1 && /auto|scroll/.test(cs.overflowX))) return n;
  }
  return null;
};
let drag = null, dragEnd = 0;
document.addEventListener('pointerdown', e => {  // touch scrolls by itself; this is for pen and mouse
  dragEnd = 0;  // a new tap: the last drag sent no click, so nothing to drop
  if (e.pointerType === 'touch' || e.button !== 0 || e.target.closest('input, textarea, #viewer')) return;
  const s = scroller(e.target);
  if (s) drag = {s, x: e.clientX, y: e.clientY, l: s.scrollLeft, t: s.scrollTop, moved: false};
});
document.addEventListener('pointermove', e => {
  if (!drag) return;
  const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
  if (!drag.moved && Math.hypot(dx, dy) < 10) return;
  drag.moved = true;
  drag.s.scrollTop = drag.t - dy; drag.s.scrollLeft = drag.l - dx;
});
document.addEventListener('pointerup', () => { if (drag && drag.moved) dragEnd = Date.now(); drag = null; });
document.addEventListener('pointercancel', () => { drag = null; });
document.addEventListener('click', e => {  // a drag is not a tap: drop only the click that ends the drag
  if (Date.now() - dragEnd < 300) { dragEnd = 0; e.stopPropagation(); e.preventDefault(); }
}, true);
$('#back').addEventListener('click', back);
if (BASE !== 'library://') document.addEventListener('click', e => {  // desktop: other sites open in the browser, never in Art Kit
  const a = e.target.closest && e.target.closest('a[href]');
  if (a && new URL(a.href, location.href).origin !== location.origin) { e.preventDefault(); api('link', {url: a.href}); }
});
document.addEventListener('keydown', e => { if (e.key === 'Escape') back(); });
const setTitle = t => { $('#title').textContent = t; };
const room = r => { document.body.dataset.room = r; };  // wall, home, desk (lesson), gallery (pictures)

// ---------- home ----------
function home() {
  setTitle('Library'); room('home');
  const d = el(`<div class="home">
    <form><input id="q" type="search" placeholder="Search lessons, books, and pictures" autocomplete="off">
    <button class="primary">Search</button></form>
    <div class="bigrow"></div><div class="smallrow"></div></div>`);
  d.querySelector('form').addEventListener('submit', e => {
    e.preventDefault();
    const q = d.querySelector('#q').value.trim();
    if (q) go(() => search(q));
  });
  d.querySelector('.bigrow').append(
    button('<span class="row"><i></i><i></i><i></i><i></i><i></i><i></i></span><span class="ledge"><b class="brasslabel">Tutorials</b></span>', () => go(topics), 'shelfcase'),
    button('<span class="mat"><img alt=""></span><b class="brasslabel">Inspire</b>', () => go(inspire), 'gilt'));
  d.querySelector('.smallrow').append(button('From Family', () => go(family), 'leather'), button('Notes', () => go(note), 'leather note'));
  main.append(d);
  api('collections').then(c => { if (c[0] && c[0].cover) d.querySelector('.gilt img').src = c[0].cover; });
  if (BASE !== 'library://') desktop(d.firstChild);  // the kiosk has its dock, no downloads, and no update check
}

// ---------- desktop app only (desktop.py): update banner, app row, books download, update switch ----------
async function desktop(d) {
  const k = await fetch(BASE + 'api/desktop').then(r => r.ok ? r.json() : null, () => null);
  if (!k || !d.isConnected) return;
  if (k.update) {
    const b = el(`<div class="banner">Version ${esc(k.update.version)} is ready. </div>`).firstChild;
    b.append(button('Download', () => api('open')));
    d.prepend(b);
  }
  const apps = document.createElement('div');
  apps.className = 'apps';
  for (const name of Object.keys(k.apps)) {
    const b = button(name, async () => { if ((await api('app', {name})).ok) toast(`Opening ${name}…`); });
    b.disabled = !k.apps[name];
    apps.append(b);
  }
  d.append(apps);
  if (!k.library.complete) {  // the download starts by itself; the first start shows it full screen
    if (k.library.first && !introSeen) { introSeen = true; return go(getting, true); }
    const g = el('<div class="getlib"><progress max="100" value="0"></progress><span></span></div>').firstChild;
    d.append(g);
    watch(g, j => {
      if (j.complete) return g.remove();
      g.querySelector('progress').hidden = !j.running;
      g.querySelector('span').textContent = j.running ? `Getting the books and pictures: ${percent(j)}%` :
        'Some books and pictures did not download. They download at the next start.';
      if (!j.running && j.failed.length && !g.querySelector('button')) g.append(button('Try again', () => api('getlib').then(() => go(home, true))));
    });
  }
  const set = el(`<label class="setting"><input type="checkbox"${k.updates ? ' checked' : ''}> Check for updates</label>`).firstChild;
  set.querySelector('input').addEventListener('change', e =>
    api('updates', {on: e.target.checked ? 1 : 0}).then(() => e.target.checked || d.querySelector('.banner')?.remove()));
  d.append(set);
}

let introSeen = false;
const percent = j => j.complete ? 100 : Math.min(99, Math.floor(100 * j.mb / j.total_mb));
async function watch(node, show) {  // the download runs in desktop.py; this shows how far it is, each second
  const j = (await api('desktop')).library;
  if (!node.isConnected) return;
  node.querySelector('progress').value = percent(j);
  show(j);
  if (j.running) setTimeout(() => watch(node, show), 1000);
}

function getting() {  // first start: the download screen
  setTitle('Art Kit'); room('home');
  const d = el(`<div class="getting"><h2>Getting your books and pictures</h2><progress max="100" value="0"></progress>
    <p class="big"></p><p class="item"></p>
    <p>You can use Art Kit now. If you close it, the download goes on at the next start.</p></div>`).firstChild;
  d.append(button('Use lessons now ›', () => go(home, true), 'primary'));
  main.append(d);
  watch(d, j => {
    d.querySelector('.big').textContent = j.complete ? 'Done: all books and pictures are here.' :
      `${percent(j)}%  ·  ${j.mb} MB of about ${(j.total_mb / 1000).toFixed(1)} GB`;
    d.querySelector('.item').textContent = j.running ? j.text : j.failed.length ? 'Some files did not download. They download at the next start.' : '';
  });
}

// ---------- tutorials ----------
async function topics() {
  setTitle('Tutorials');
  const list = document.createElement('div');
  list.className = 'shelf';
  for (const t of await api('topics'))
    list.append(button(`<span>${esc(t.label)}</span><span class="sub">${t.done} / ${t.count} done</span>`,
      () => go(() => lessons(t.name, t.label))));
  if (!list.children.length) list.textContent = 'No tutorials yet.';
  main.append(list);
}

async function lessons(topic, label) {
  setTitle(label || topic);
  const list = document.createElement('div');
  list.className = 'list';
  for (const l of await api('lessons', {topic}))
    list.append(button(`<span>${l.num}. ${esc(l.title)}</span><span>${l.done ? '✓' : ''}</span>`,
      () => go(() => lesson(topic, l.dir))));
  main.append(list);
}

async function lesson(topic, dir) {
  const l = await api('lesson', {topic, dir});
  if (l.error) return;
  setTitle(`${l.label} · ${l.num}`); room('desk');
  const d = el(`<div class="spread"><article class="leaf lesson">${l.html}</article><aside class="leaf"></aside></div>`).firstChild;
  const [left, right] = d.children;
  // "You will make" box under the title. Book details go to a small Source line at the bottom.
  const box = el(`<div class="make">${l.make ? `<p><span>You will make</span>${l.make}</p>` : ''}
    ${l.time ? `<p><span>Time</span>${esc(l.time)}</p>` : ''}${l.builds ? `<p><span>Builds on</span>${esc(l.builds)}</p>` : ''}</div>`).firstChild;
  if (l.make_rel) {
    box.append(button(l.make_exists ? 'Continue in Krita ›' : 'Start in Krita ›', async () => {
      const r = await api('start_lesson', {rel: l.make_rel});
      if (r && r.ok) toast(`Opening ${r.name} in Krita…`);
    }, 'first'));
  }
  if (l.first) box.append(button(`Do this first: ${esc(l.first.title)}`, () => go(() => lesson(topic, l.first.dir)), 'first'));
  left.querySelector('h1') ? left.querySelector('h1').after(box) : left.prepend(box);
  // Make "Check your work" items interactive tappable checklists so kids can tick each check off.
  for (const h2 of left.querySelectorAll('h2')) {
    if (/check your work/i.test(h2.textContent) && h2.nextElementSibling && /^(UL|OL)$/.test(h2.nextElementSibling.tagName)) {
      h2.nextElementSibling.classList.add('checklist');
      for (const li of h2.nextElementSibling.querySelectorAll('li')) {
        li.tabIndex = 0;
        li.addEventListener('click', () => {
          if (!li.classList.toggle('checked')) return;
          [...li.parentElement.children].every(x => x.classList.contains('checked')) ? celebrate() : pop();
        });
      }
    }
  }
  if (l.pages.length) {
    right.append(el('<h2>Book pages</h2>').firstChild);
    const p = document.createElement('div');
    p.className = 'pages';
    for (const pg of l.pages)
      p.append(button(pg.url ? `<img src="${pg.url}" loading="lazy" decoding="async" alt=""><span>${esc(pg.source)}, page ${pg.page}</span>`
        : `<div class="missing">Page ${pg.page} is not in the library</div>`,
        () => pg.url && openPage(pg.book, pg.page)));
    right.append(p);
  }
  if (l.other.length) right.append(el(`<p class="other">Also read: ${l.other.map(esc).join('; ')}</p>`).firstChild);
  const nav = document.createElement('div');
  nav.className = 'nav';
  nav.append(button('‹ Previous', () => l.prev && go(() => lesson(topic, l.prev), true)),
    button(l.done ? '✓ Done' : 'Done', async e => {
      await api('done', {topic, dir}); e.target.textContent = '✓ Done'; toast('Well done!'); celebrate();
    }, 'primary'),
    button('Next ›', () => l.next && go(() => lesson(topic, l.next), true)));
  nav.children[0].disabled = !l.prev; nav.children[2].disabled = !l.next;
  left.append(nav);
  if (l.source) left.append(el(`<p class="source">Source: ${esc(l.source)}</p>`).firstChild);
  d.classList.toggle('single', !right.children.length);
  main.append(d);
}

let pageReq = 0;  // counts page requests; closeViewer() also counts, so a late page never shows
async function openPage(book, page) {
  const g = ++pageReq, p = await api('page', {book, page});
  if (!p.url || g !== pageReq) return;  // a newer page, or she closed the viewer while it loaded
  showViewer(p.url, `${esc(book.replace(/-/g, ' '))} · page ${p.page}`,
    [['Open in Krita', () => krita(p.rel)]],
    dir => { const n = dir > 0 ? p.next : p.prev; if (n) openPage(book, n); }, true, 'felt');
}

// ---------- inspire ----------
async function inspire() {
  setTitle('Inspire'); room('gallery');
  const g = document.createElement('div');
  g.className = 'hang';
  g.append(button("I'm Feeling Lucky<small>A surprise picture</small>", lucky, 'lucky'));
  const picks = await api('picks');
  g.append(button(`<span class="gilt"><span class="mat"><img src="${picks[0] ? picks[0].thumb || picks[0].url : ''}" alt=""></span></span><span class="card">My picks ♥<small>${picks.length} picture${picks.length === 1 ? '' : 's'}</small></span>`,
    () => go(myPicks), 'framed'));
  for (const c of await api('collections'))
    g.append(button(`<span class="gilt"><span class="mat"><img src="${c.cover}" decoding="async" alt=""></span></span><span class="card">${esc(c.name.replace(/^\d+-/, '').replace(/-/g, ' '))}<small>${c.count} picture${c.count === 1 ? "" : "s"}</small></span>`,
      () => go(() => collection(c.name)), 'framed'));
  main.append(g);
}

function imageTools(img) {
  if (img.art) return [['Open in Krita', () => krita(img.rel, 1)]];  // already in My picks
  return [['Keep ♥', async () => { if ((await api('save', {rel: img.rel})).ok) { toast('Kept! See My picks.'); pop(); } }],
          ['Open in Krita', () => krita(img.rel)]];
}

async function lucky() {
  const img = await api('lucky');
  if (!img.url) return toast('No pictures yet.');
  showViewer(img.url, esc(img.credit), [['Next ›', lucky], ...imageTools(img)], () => lucky(), false);
}

async function myPicks() {
  await collection('', await api('picks'));
  if (!main.querySelector('.grid button')) main.append(el('<p class="empty">No picks yet. Open a picture and tap <b>Keep ♥</b>.</p>').firstChild);
}

async function collection(name, list) {
  setTitle(list ? 'My picks' : name.replace(/^\d+-/, '').replace(/-/g, ' ')); room('gallery');
  const imgs = list || await api('collection', {name});
  const g = document.createElement('div');
  g.className = 'grid';
  const show = i => {
    const img = imgs[i];
    showViewer(img.url, esc(img.credit), imageTools(img), dir => show((i + dir + imgs.length) % imgs.length));
  };
  imgs.forEach((img, i) => g.append(button(`<img src="${img.thumb || img.url}" loading="lazy" decoding="async" alt="">`, () => show(i))));
  main.append(g);
}

async function krita(rel, art) {
  const r = await api('krita', art ? {rel, art} : {rel});
  if (r.ok) toast(`Opening ${r.name} in Krita…`);
}

// ---------- from family + note ----------
async function family() {
  setTitle('From Family'); room('gallery');
  const items = await api('family');
  if (!items.length) main.textContent = 'Nothing here yet.';
  const g = document.createElement('div');
  g.className = 'grid';
  for (const it of items) {
    if (it.kind === 'text') main.append(el(`<h2 class="group">${esc(it.name)}</h2><div class="family-text">${esc(it.text)}</div>`));
    else g.append(button(`<img src="${it.thumb || it.url}" loading="lazy" decoding="async" alt=""><span>${esc(it.name)}</span>`,
      () => showViewer(it.url, esc(it.name), it.rel ? [['Open in Krita', () => krita(it.rel)]] : [])));
  }
  main.prepend(g);
}

async function note() {
  setTitle('Notes');
  const d = el(`<div class="note list"><textarea placeholder="Write a new note here"></textarea></div>`).firstChild;
  const t = d.querySelector('textarea');
  const old = document.createElement('div');
  old.className = 'old-notes';
  async function showOld() {
    old.innerHTML = '';
    const ns = await api('notes');
    if (!ns.length) old.append(el('<p class="other">No notes yet.</p>').firstChild);
    for (const n of ns) {
      const o = el(`<div class="family-text old-note"><b>${esc(n.when)}</b><br>${esc(n.text)}</div>`).firstChild;
      o.prepend(button('Delete', async () => {
        if (confirm('Delete this note?') && (await api('delnote', {file: n.file})).ok) { toast('Note deleted'); showOld(); }
      }, 'delete'));
      old.append(o);
    }
    hints();
  }
  d.append(button('Save note', async () => {
    if (!t.value.trim()) return;
    const r = await api('note', {text: t.value});
    if (r.ok) { toast('Saved'); pop(); t.value = ''; showOld(); }
  }, 'primary'));
  d.append(el('<h2 class="group">Your notes</h2>').firstChild, old);
  main.append(d);
  t.value = (await api('draft')).text;  // the note she did not save last time
  t.oninput = () => api('draft', {set: 1, text: t.value});
  await showOld();
  t.focus();
}

// ---------- search ----------
async function search(q) {
  setTitle('Search: “' + q + '”');
  const r = await api('search', {q});
  const groups = [['Lessons', r.lessons, x => go(() => lesson(x.topic, x.dir))],
                  ['Book pages', r.pages, x => openPage(x.book, x.page)],
                  ['Images', r.images, x => showViewer(x.url, esc(x.credit), imageTools(x))]];
  let any = false;
  for (const [name, items, open] of groups) {
    if (!items || !items.length) continue;
    any = true;
    main.append(el(`<h2 class="group">${name}</h2>`).firstChild);
    const list = document.createElement('div');
    list.className = 'list';
    for (const x of items)
      list.append(button(`<span>${esc(x.title)}<span class="snip">${x.snippet}</span></span>`, () => open(x)));
    main.append(list);
  }
  if (!any) {
    const e = el(`<div class="empty"><p>No “${esc(q)}” here yet. Try one of these:</p></div>`).firstChild;
    for (const w of ['animal', 'face', 'tree', 'color', 'letters', 'room'])
      e.append(button(w, () => go(() => search(w), true)));
    main.append(e);
  }
}

// ---------- full-screen viewer: swipe, pinch, drag, double tap ----------
let onSwipe = null, z = {s: 1, x: 0, y: 0};
const vimg = $('#vimg'), stage = $('#stage');
const applyZoom = () => { vimg.style.transform = `translate(calc(-50% + ${z.x}px), calc(-50% + ${z.y}px)) scale(${z.s})`; };

function showViewer(url, caption, tools, swipe, arrows = true, look = 'gallery') {
  z = {s: 1, x: 0, y: 0}; applyZoom();
  vimg.src = url;
  $('#viewer').className = look;  // felt table for book pages, gilt frame for pictures
  $('#vcap').innerHTML = look === 'gallery' ? (caption || '').replace(/ · /g, '<br>') : caption || '';
  const t = $('#vtools');
  t.innerHTML = '';
  if (swipe && arrows) t.append(button('‹', () => swipe(-1)));
  for (const [label, fn] of tools) t.append(button(label, fn));
  t.append(button('−', () => zoomBy(1 / 1.5)), button('+', () => zoomBy(1.5)));
  if (swipe && arrows) t.append(button('›', () => swipe(1)));
  t.append(button('Close', closeViewer, 'primary'));
  onSwipe = swipe || null;
  $('#vhint').hidden = false;
  $('#viewer').hidden = false;
}
function closeViewer() { pageReq++; $('#viewer').hidden = true; vimg.src = ''; }
function zoomBy(f) { z.s = Math.min(8, Math.max(1, z.s * f)); if (z.s === 1) z.x = z.y = 0; applyZoom(); }

const pts = new Map();
let start = null, pinch = null, lastTap = 0;
stage.addEventListener('pointerdown', e => {
  stage.setPointerCapture(e.pointerId);
  pts.set(e.pointerId, {x: e.clientX, y: e.clientY});
  if (pts.size === 1) start = {x: e.clientX, y: e.clientY, zx: z.x, zy: z.y};
  if (pts.size === 2) {
    const [a, b] = [...pts.values()];
    pinch = {d: Math.hypot(a.x - b.x, a.y - b.y), s: z.s};
  }
});
stage.addEventListener('pointermove', e => {
  if (!pts.has(e.pointerId)) return;
  pts.set(e.pointerId, {x: e.clientX, y: e.clientY});
  if (pinch && pts.size === 2) {
    const [a, b] = [...pts.values()];
    z.s = Math.min(8, Math.max(1, pinch.s * Math.hypot(a.x - b.x, a.y - b.y) / pinch.d));
    applyZoom();
  } else if (start && z.s > 1) {
    z.x = start.zx + e.clientX - start.x; z.y = start.zy + e.clientY - start.y; applyZoom();
  }
});
function up(e) {
  if (!pts.has(e.pointerId)) return;
  pts.delete(e.pointerId);
  if (pinch) { if (pts.size === 0) { pinch = null; start = null; if (z.s === 1) { z.x = z.y = 0; applyZoom(); } } return; }
  if (!start) return;
  const dx = e.clientX - start.x, dy = e.clientY - start.y;
  start = null;
  if (z.s === 1 && Math.abs(dx) > 80 && Math.abs(dx) > Math.abs(dy) && onSwipe) return onSwipe(dx < 0 ? 1 : -1);
  if (Math.abs(dx) < 10 && Math.abs(dy) < 10) {  // a tap or a double tap: zoom in at that point, or back out
    if (Date.now() - lastTap < 350) { lastTap = 0; return; }
    lastTap = Date.now();
    const r = stage.getBoundingClientRect(), cx = e.clientX - r.left - r.width / 2, cy = e.clientY - r.top - r.height / 2;
    z = z.s > 1 ? {s: 1, x: 0, y: 0} : {s: 2.5, x: -1.5 * cx, y: -1.5 * cy};
    applyZoom(); $('#vhint').hidden = true;
  }
}
stage.addEventListener('pointerup', up);
stage.addEventListener('pointercancel', up);
stage.addEventListener('wheel', e => { e.preventDefault(); zoomBy(e.deltaY < 0 ? 1.2 : 1 / 1.2); }, {passive: false});

go(home);
