// Disk Space popover UI. The Swift app pushes state with window.ds.receive({...});
// the page asks for things with send(cmd, args), handled in app/DiskSpace.swift.

const S = {
  onboarded: true, perms: { fda: false, downloads: false }, externalRoots: false, loginItem: true,
  skipped: {}, mode: 'folders', free: null, total: null, report: null, scanning: false,
  update: false, busy: false, emptying: null, open: null, sel: {}, confirm: null, confirmEmpty: false, trashed: 0, excluded: [], askExclude: null, lastCleanup: null, justCleaned: null, freedCard: null, trashBytes: undefined,
};
const STALE_SECONDS = 60 * 60;
const PALETTE = ['#0a84ff', '#5e5ce6', '#ff9f0a', '#32d74b', '#bf5af2', '#64d2ff', '#ff375f', '#ffd60a', '#ac8e68'];

const send = (cmd, args = {}) => {
  const h = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.ds;
  if (h) h.postMessage({ cmd, ...args });
  else console.log('send', cmd, args);
};
window.ds = {
  receive(msg) {
    if (msg.emptied) { S.emptying = null; showEmptied(msg.emptied); delete msg.emptied; }
    // Free space gained so far while the Trash empties; it only ever counts up
    if (msg.emptyFreed != null) { if (S.emptying) S.emptying.freed = Math.max(S.emptying.freed, msg.emptyFreed); delete msg.emptyFreed; }
    if (msg.trashGone) { S.trashed = 0; S.justCleaned = null; msg.lastCleanup = null; delete msg.trashGone; }  // Finder says the Trash is empty
    if (msg.results) { delete msg.lastCleanup; showResults(msg.results); }  // the page's copy is newer
    // A fresh scan already counts what was moved to the Trash
    if (msg.report && msg.report.trash != null && !msg.results) S.trashed = 0;
    // Only a scan made after the cleanup can say the Trash was emptied elsewhere
    if (msg.report && msg.report.trash != null && msg.report.trash < 1e6 && S.lastCleanup
        && msg.report.scanned_at > S.lastCleanup.at) {
      S.lastCleanup = null; S.justCleaned = null; send('clearCleanup');  // emptied in Finder
    }
    Object.assign(S, msg);
    // Can't look in the Trash: free space jumping by most of the cleanup means it was emptied in Finder
    const lc = S.lastCleanup;
    if (lc && !S.emptying && !trashKnown() && !msg.results && lc.free != null && S.free != null && S.free >= lc.free + 0.8 * lc.bytes) {
      S.lastCleanup = null; S.justCleaned = null; S.trashed = 0; send('clearCleanup');
    }
    if (msg.report) pruneSelection();
    render();
  },
};

// --- helpers -------------------------------------------------------------
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const icon = (name, size = 16, cls = '') => `<svg class="ic ${cls}" width="${size}" height="${size}" viewBox="0 0 24 24" aria-hidden="true">${(window.ICONS || {})[name] || ''}</svg>`;
const gb = (b) => b / 1e9;
function fmt(b) {
  if (b == null) return '–';
  if (b >= 1e9) return `${gb(b).toFixed(1)} GB`;
  if (b >= 1e6) return `${Math.round(b / 1e6)} MB`;
  return `${Math.max(0, Math.round(b / 1e3))} KB`;
}
function ago(ts) {
  const s = Date.now() / 1000 - ts;
  if (s < 90) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}
const dotColor = (b) => (gb(b) >= 10 ? 'var(--red)' : gb(b) >= 5 ? 'var(--orange)' : gb(b) >= 1 ? 'var(--yellow)' : 'var(--green)');
const dotLabel = (b) => (gb(b) >= 10 ? '10 GB or more' : gb(b) >= 5 ? '5–10 GB' : gb(b) >= 1 ? '1–5 GB' : 'under 1 GB');
const freeTint = (b) => (gb(b) > 30 ? 'var(--green)' : gb(b) > 20 ? 'var(--yellow)' : gb(b) > 10 ? 'var(--orange)' : 'var(--red)');
const total = (items) => items.reduce((s, i) => s + i.size, 0);

function categories() {
  const cats = (S.report && S.report.categories) || [];
  return cats.map((c) => ({ ...c, items: [...c.items].sort((a, b) => b.size - a.size), total: total(c.items) }))
    .sort((a, b) => b.total - a.total);
}
const allItems = () => categories().flatMap((c) => c.items.map((i) => ({ ...i, cat: c.id, info: c.info_only || i.action === 'info' })));
const selected = () => allItems().filter((i) => S.sel[i.id]);
function pruneSelection() {
  const ids = new Set(allItems().map((i) => i.id));
  for (const k of Object.keys(S.sel)) if (!ids.has(k)) delete S.sel[k];
}
// Trash size from the last scan plus anything moved there since (null if it can't be read)
// The app measures the Trash each time the popover opens (trashBytes); null = not allowed to look
const trashSize = () => (S.trashBytes != null ? S.trashBytes
  : S.report && S.report.trash != null ? S.report.trash + S.trashed
  : S.lastCleanup ? S.lastCleanup.bytes : (S.trashed || null));
const TRASH_REMIND = 50e6;  // show the Trash card from 50 MB
// The app only sees inside the Trash with Full Disk Access. Without it, the card goes by what the app itself moved there.
const trashKnown = () => S.trashBytes != null || !!(S.report && S.report.trash != null);
// Short display names for the review sheet: drop path prefixes, name common caches
const CACHE_NAMES = { 'org.swift.swiftpm': 'SwiftPM cache', Homebrew: 'Homebrew cache', store: 'pnpm store', '.npm': 'npm cache',
  pip: 'pip cache', Yarn: 'Yarn cache', CocoaPods: 'CocoaPods cache', 'ms-playwright': 'Playwright browsers', 'go-build': 'Go build cache', uv: 'uv cache' };
function shortLabel(i) {
  if (i.kind === 'docker_volume') return `${i.label} (volume)`;
  if (i.kind.startsWith('docker_')) return i.label;
  const parts = i.path.split('/').filter(Boolean);
  const last = parts[parts.length - 1] || i.label;
  if (i.kind === 'cache') return CACHE_NAMES[last] || last;
  if (i.kind === 'build_dir') return `${parts[parts.length - 2] || last}/${last}`;
  return i.label;
}
// Recommended by the scan and not excluded by you (excluded ids are kept by the app)
const isRec = (i) => i.recommended && !S.excluded.includes(i.id);
const isStale = () => S.report && Date.now() / 1000 - S.report.scanned_at > STALE_SECONDS;

// --- views ---------------------------------------------------------------
function render() {
  const root = document.getElementById('root');
  const scroller = root.querySelector('.list, .ob');
  const top = scroller ? scroller.scrollTop : 0;
  root.innerHTML = S.onboarded ? mainView() : onboardingView();
  const again = root.querySelector('.list, .ob');
  if (again) again.scrollTop = top;  // re-rendering shouldn't jump the list back to the top
  renderModal();
  if (S.animate) { S.animate = false; countUp(); } else root.querySelectorAll('.pop').forEach((e) => e.classList.remove('pop'));
}

function header() {
  const free = S.free ?? (S.report && S.report.disk.free);
  const tot = S.total ?? (S.report && S.report.disk.total);
  if (free == null || !tot) return '<div class="head"></div>';
  const used = tot - free;
  const segs = [];
  if (S.report) {
    categories().forEach((c, i) => { if (c.total > used * 0.004) segs.push([c.title, c.total, PALETTE[i % PALETTE.length]]); });
  }
  const known = segs.reduce((s, x) => s + x[1], 0);
  segs.push([S.report ? 'Everything else' : 'Used', Math.max(0, used - known), '#636366']);
  return `<div class="head">
    <div class="head-top">
      <div class="free"><b style="color:${freeTint(free)}">${gb(free).toFixed(0)}</b><span>GB free</span></div>
      <div class="of">of ${gb(tot).toFixed(0)} GB · ${gb(used).toFixed(0)} GB used</div>
    </div>
    <div class="bar" role="img" aria-label="Disk usage">${segs.map((s) => `<div style="width:${(s[1] / tot * 100).toFixed(2)}%;background:${s[2]}" title="${esc(s[0])} ${fmt(s[1])}"></div>`).join('')}</div>
    <div class="legend">${segs.map((s) => `<span><i class="sw" style="background:${s[2]}"></i>${esc(s[0])} ${fmt(s[1])}</span>`).join('')}</div>
  </div>`;
}

function systemCard() {
  const r = S.report;
  if (!r) return '';
  const swap = fmt(r.temp.swap);
  if (r.system.update_staged) {
    const name = r.system.update_title || 'A macOS update';
    const held = r.system.held ? `It's holding about ${fmt(r.system.held)} until you install it. ` : '';
    return `<div class="card green"><div style="flex:1"><div class="t">${esc(name)} is ready to install</div>
      <div class="d">${held}Restarting also clears ${swap} of swap.</div></div>
      <button class="btn green" data-a="softwareUpdate">Install &amp; restart</button></div>`;
  }
  if (r.reboot_due) {
    const t = r.temp.swap + r.temp.tmp + r.temp.user_temp;
    return `<div class="card plain"><div style="flex:1"><div class="t">A restart would free ${fmt(t)}</div>
      <div class="d">Swap and temp files only clear when your Mac restarts. Up ${r.temp.uptime_days} days.</div></div></div>`;
  }
  return '';
}

function catSub(c) {
  const nSel = c.items.filter((i) => S.sel[i.id]).length;
  if (nSel) return [`${nSel} selected`, 'sel'];
  if (c.id === 'worktrees') {
    const remote = c.items.filter((i) => i.extra.local_only || i.extra.unpushed).length;
    const dirty = c.items.filter((i) => i.extra.dirty).length;
    if (remote) return [`${remote} with commits not on GitHub`, 'warn'];
    if (dirty) return [`${dirty} with uncommitted changes`, 'warn'];
  }
  if (c.info_only) {
    const other = c.items.filter((i) => i.flagged).length;
    if (other) return [`${other} for other Xcode versions`, 'warn'];
  }
  const rec = c.items.filter(isRec).length;
  if (rec) return [`${rec} recommended`, ''];
  return [`${c.items.length} ${c.items.length === 1 ? 'item' : 'items'}`, ''];
}

function catView(c) {
  const open = S.open === c.id;
  const [sub, subCls] = catSub(c);
  let body = '';
  if (open) {
    body = `<div class="items">${c.items.map((i) => itemView(i, c)).join('')}
      ${c.id === 'docker' ? dockerHint(c) : ''}${c.info_only ? `<div class="hint">macOS protects these, so they're removed in Xcode › Settings › Components. Ones Xcode doesn't list are removed by macOS when space runs low. <button data-a="openXcode">Open Xcode</button></div>` : ''}</div>`;
  }
  return `<div class="cat ${open ? 'open' : ''}">
    <button class="cat-row" data-a="toggle" data-id="${c.id}" aria-expanded="${open}">
      ${icon(c.icon, 18)}
      <span class="cat-txt"><b>${esc(c.title)}</b><span class="sub ${subCls}">${esc(sub)}</span></span>
      <span class="tot"><i class="dot" style="background:${dotColor(c.total)}" title="${dotLabel(c.total)}"></i>${fmt(c.total)}</span>
      ${icon(open ? 'chevron-down' : 'chevron-right', 14, 'chev')}
    </button>${body}</div>`;
}

function dockerHint(c) {
  const off = c.items.find((i) => i.kind === 'docker_data' && i.extra.app);
  const inside = c.items.some((i) => i.action === 'permanent');
  const text = inside ? "Docker items can't go to the Trash; removing them is permanent." : '';
  const open = off ? `<button data-a="openApp" data-id="${esc(off.extra.app)}">Open ${esc(off.label.replace(/ data$/, ''))}</button>` : '';
  return text || open ? `<div class="hint">${text} ${open}</div>` : '';
}

function itemView(i, c) {
  const box = c.info_only || i.action === 'info' ? '' : `<input type="checkbox" data-a="pick" data-id="${esc(i.id)}" ${S.sel[i.id] ? 'checked' : ''} aria-label="Select ${esc(i.label)}">`;
  return `<label class="item">${box}
    <span class="item-txt"><span class="l">${esc(i.label)}${isRec(i) ? '<span class="tag">Recommended</span>' : ''}</span>
      ${S.excluded.includes(i.id) ? `<span class="n">Excluded from recommended · <button class="inline-link" data-a="include" data-id="${esc(i.id)}">Undo</button></span>` : ''}
      ${i.note ? `<span class="n ${i.warn ? 'warn' : ''}">${esc(i.note)}</span>` : ''}</span>
    <span class="size">${fmt(i.size)}</span>
    ${i.path ? `<button class="reveal" data-a="reveal" data-path="${esc(i.path)}" aria-label="Show in Finder" title="Show in Finder">${icon('search', 13)}</button>` : ''}
  </label>`;
}

function listView() {
  if (!S.report) {
    if (!S.scanning) return `<div class="empty">Not scanned yet.<br><button class="btn soft" data-a="scan" style="margin-top:10px">Scan now</button></div>`;
    const sk = [['52%', '34%'], ['64%', '40%'], ['46%', '30%'], ['58%', '44%'], ['40%', '28%'], ['54%', '36%']];
    return `<div class="scan-note"><div style="display:flex;justify-content:space-between"><span class="label">Reclaimable</span><span class="label">Scanning…</span></div>
      <div class="prog"><div></div></div>
      <span class="sub" style="font-size:12px;line-height:1.4">Checking DerivedData, simulators, worktrees, caches, Docker and Downloads. Usually under a minute; free space above is already live.</span></div>
      <div class="list" style="padding:0 16px;display:flex;flex-direction:column;gap:14px">${sk.map((w) => `<div style="display:flex;align-items:center;gap:10px;padding:4px 2px">
        <div style="flex:1;display:flex;flex-direction:column;gap:6px"><div class="sk" style="width:${w[0]};height:11px"></div><div class="sk" style="width:${w[1]};height:9px"></div></div>
        <div class="sk" style="width:46px;height:11px"></div></div>`).join('')}</div>`;
  }
  const cats = categories();
  const reclaim = total(allItems().filter((i) => !i.info));
  const rec = allItems().filter((i) => isRec(i) && !i.info);
  const label = isStale() ? `Reclaimable · as of ${ago(S.report.scanned_at)}` : 'Reclaimable';
  const recBtn = rec.length ? `<button class="btn soft" data-a="recommended" style="display:flex;align-items:center;gap:6px">${icon('sparkles', 13)}Clean recommended · ${fmt(total(rec))}</button>` : '';
  if (!cats.length) return `<div class="sect"><span class="label">${label}</span></div><div class="empty">Nothing to clean up right now.</div>`;
  return `<div class="sect"><span class="label">${label} · ${fmt(reclaim)}</span>${recBtn}</div>
    <div class="list">${cats.map(catView).join('')}</div>`;
}

function footer() {
  const sel = selected();
  if (S.busy) return `<div class="foot"><span class="st">${S.emptying ? 'Emptying the Trash…' : 'Cleaning up…'}</span></div>`;
  if (sel.length) {
    return `<div class="foot"><span class="st" style="color:var(--text2)">${sel.length} selected · ${fmt(total(sel))} · <button data-a="confirm" style="color:var(--blue-text);text-decoration:none">Edit</button></span>
      <button class="btn ghost" data-a="clear">Clear</button>
      <button class="btn blue" data-a="confirm">${sel.every((i) => i.action === 'trash') ? 'Move to Trash' : 'Remove'}…</button></div>`;
  }
  const trashBytes = trashSize();
  const known = trashKnown();
  const canEmpty = known ? trashBytes > 0 && trashBytes < TRASH_REMIND : !(trashBytes >= TRASH_REMIND);  // bigger: the card has the button
  const trash = known && trashBytes === 0 ? ` · <button data-a="openTrash">Trash empty</button>` : '';
  let st;
  if (S.scanning) st = `<span class="st">Scanning…${trash}</span>`;
  else if (isStale()) st = `<span class="st stale">${icon('triangle-alert', 14)}Last scan ${ago(S.report.scanned_at)} · may be out of date</span>`;
  else if (S.report) st = `<span class="st">Scanned ${ago(S.report.scanned_at)}${trash}</span>`;
  else st = '<span class="st"></span>';
  const blue = isStale() && !S.scanning;
  const empty = canEmpty
    ? `<button class="btn quiet" data-a="askEmpty" title="Empty Trash" style="display:flex;align-items:center;gap:6px">${icon('trash-2', 13)}${known ? `Empty ${fmt(trashBytes)}` : 'Empty Trash'}</button>` : '';
  return `<div class="foot">${st}${empty}<button class="btn ${blue ? 'blue' : 'quiet'}" data-a="scan" ${S.scanning ? 'disabled' : ''} style="display:flex;align-items:center;gap:6px">${icon('refresh-cw', 13)}Rescan</button></div>`;
}

function trashCard() {
  const free = S.free ?? (S.report && S.report.disk.free) ?? 0;
  if (S.emptying) {
    const e = S.emptying, pct = e.size && e.freed > 50e6 ? Math.min(96, Math.max(4, e.freed / e.size * 100)) : 0;
    const slow = Date.now() - e.at > 20000;
    // The card is redrawn every second; a negative delay keeps the spinner and stripe from jumping
    const at = (ms) => `animation-delay:-${(Date.now() - e.at) % ms}ms`;
    return `<div class="tc fresh emptying" role="status"><div class="tc-top">
      <span class="tc-badge spin"><i style="${at(900)}"></i>${icon('trash-2', 18)}</span>
      <div class="tc-txt"><div class="tc-big">Emptying the Trash…</div>
        <div class="tc-sub">${slow ? 'A big Trash can take a few minutes. You can close this; it keeps going.' : e.size ? `Deleting ${fmt(e.size)} for good.` : 'Deleting everything in it for good.'}</div></div></div>
    <div class="tc-gain"><div class="tc-bar big">${pct ? `<b class="fill" style="width:${pct.toFixed(1)}%"></b>` : `<b class="slide" style="${at(1400)}"></b>`}</div>
      <div class="tc-nums"><span>${gb(free).toFixed(0)} GB free now</span><span class="up">${pct ? `${fmt(e.freed)} back so far` : 'Working…'}</span></div></div></div>`;
  }
  if (S.freedCard) {
    const f = S.freedCard;
    return `<div class="tc done"><div class="tc-top">
      <span class="tc-badge pop">${icon('check', 22)}</span>
      <div class="tc-txt"><div class="tc-big"><span data-countup="${f.freed}">${fmt(f.freed)}</span> freed</div>
        <div class="tc-sub">You're at ${gb(free).toFixed(0)} GB free now.</div></div>
      <button class="btn quiet" data-a="dismissFreed">Done</button></div></div>`;
  }
  const size = trashSize();
  if (!size || size < TRASH_REMIND) return '';
  const fresh = S.justCleaned;
  const lc = S.lastCleanup;
  const after = free + size;
  // Bar runs to the free space you'll have after emptying; green is the gain
  const pctNow = after ? free / after * 100 : 0, pctAfter = 100;
  const head = fresh
    ? `<div class="tc-big">Cleared <span data-countup="${fresh.bytes}">${fmt(fresh.bytes)}</span></div>
       <div class="tc-sub">${fresh.count} item${fresh.count === 1 ? '' : 's'} moved to the Trash. One step left.</div>`
    : `<div class="tc-big">${fmt(size)} in the Trash</div>
       <div class="tc-sub">${lc ? `From your cleanup ${ago(lc.at)}. ` : ''}It still takes up space until you empty it.</div>`;
  const known = trashKnown();
  return `<div class="tc ${fresh ? 'fresh' : ''}"><div class="tc-top">
      <span class="tc-badge ${fresh ? 'pop' : 'soft'}">${icon(fresh ? 'check' : 'trash-2', fresh ? 22 : 18)}</span>
      <div class="tc-txt">${head}</div></div>
    <div class="tc-gain"><div class="tc-bar"><i style="width:${pctNow.toFixed(1)}%"></i><b style="left:${pctNow.toFixed(1)}%;width:${(pctAfter - pctNow).toFixed(1)}%"></b></div>
      <div class="tc-nums"><span>${gb(free).toFixed(0)} GB free now</span><span class="up">${gb(after).toFixed(0)}${known ? '' : '+'} GB after emptying</span></div></div>
    <div class="tc-act"><button class="btn ghost" data-a="openTrash">Open Trash</button>
      <button class="btn green" data-a="askEmpty">Empty Trash${known ? ` · ${fmt(size)}` : ''}</button></div></div>`;
}

function mainView() {
  const upd = S.update ? `<div class="upd">${icon('arrow-up', 15)}<span>A new version of Disk Space is available</span><button class="btn blue" data-a="installUpdate">Install Update</button></div>` : '';
  return header() + trashCard() + systemCard() + listView() + footer() + upd;
}

function onboardingView() {
  const fda = S.perms.fda;
  const folderMode = S.mode === 'folders';
  const chips = ['Downloads', 'Trash'].concat(S.externalRoots ? ['External drives'] : []);
  const card = (o) => `<div class="ob-card ${o.done ? 'done' : ''}">
    <div class="ob-row"><span class="ob-ic" style="background:${o.done ? 'var(--green)' : o.tint + '26'};color:${o.done ? '#04200b' : o.tint}">${icon(o.done ? 'check' : o.icon, 18)}</span>
      <span><b>${o.title}</b><span class="d">${o.desc}</span></span></div>
    ${o.chips ? `<div class="chips ${o.done ? 'on' : ''}">${o.chips.map((c) => `<span>${o.done ? '✓ ' : ''}${c}</span>`).join('')}</div>` : ''}
    <div class="ob-act"><span class="s">${o.done ? 'All set' : o.skipped ? '<span style="color:var(--text3)">Skipped. No problem, we\'ll leave it out.</span>' : ''}</span>
      ${!o.done && !o.skipped ? `<button class="btn ghost" data-a="skip" data-key="${o.key}">Not now</button><button class="btn blue pill" data-a="${o.action}">${o.cta}</button>` : ''}</div></div>`;
  const first = folderMode
    ? card({ key: 'folders', icon: 'download', tint: '#0a84ff', title: 'Let it check Downloads', done: S.perms.downloads, skipped: S.skipped.folders,
        desc: `macOS asks before an app looks in Downloads${S.externalRoots ? ' or on external drives' : ''}. Disk Space opens ${S.externalRoots ? 'them' : 'it'} now so the pop-up shows once. Click Allow and it won't come back.`,
        chips: ['Downloads'].concat(S.externalRoots ? ['External drives'] : []), cta: 'Ask now', action: 'askFolders' })
    : card({ key: 'fda', icon: 'hard-drive', tint: '#ff9f0a', title: 'Let it see every folder', done: fda, skipped: S.skipped.fda,
        desc: `Optional. Full Disk Access also lets Disk Space show how much is in your Trash. macOS makes this a few steps in System Settings and warns you sternly; Disk Space works fine without it.`,
        chips, cta: 'Open Settings', action: 'openFDA' });
  const login = card({ key: 'login', icon: 'power', tint: '#bf5af2', title: 'Start with your Mac', done: S.loginItem, skipped: S.skipped.login,
    desc: 'Keeps your free space up in the menu bar, even after a restart.', cta: 'Turn on', action: 'enableLogin' });
  const answered = (fda || S.perms.downloads || S.skipped.fda || S.skipped.folders) && (S.loginItem || S.skipped.login);
  return `<div class="ob">
    <div class="ob-head"><div class="ob-logo">${icon('hard-drive', 32)}<span class="spark">${icon('sparkles', 15)}</span></div>
      <h1>Welcome to Disk Space</h1>
      <p>Two quick questions and you're set. Disk Space only looks at sizes and dates.</p></div>
    <div class="ob-cards">${first}${login}
      <button class="link" data-a="mode">${folderMode ? 'Want the Trash size too? Use Full Disk Access' : 'Back to the simple way'}</button>
      <p class="small">Everything stays on your Mac. Disk Space only looks at sizes and dates, and nothing goes to the Trash unless you say so.</p></div>
    <div class="ob-foot"><button class="btn ${answered ? 'blue' : 'quiet'}" data-a="finish">${answered ? "Let's go" : 'Start scanning'}</button>
      <span class="small">You can change any of this later in System Settings</span></div></div>`;
}

// --- confirm sheet + results ----------------------------------------------
function renderModal() {
  const m = document.getElementById('modal');
  if (S.confirmEmpty) {
    const size = trashKnown() ? trashSize() : null;
    m.hidden = false;
    m.innerHTML = `<div class="sheet" role="dialog" aria-modal="true" aria-label="Empty Trash">
      <h2>Empty the Trash${size ? ` (${fmt(size)})` : ''}?</h2>
      <div class="warn">Everything in the Trash is deleted for good, including things you put there yourself. This can't be undone.</div>
      <div class="row"><button class="btn quiet" data-a="cancel">Cancel</button><button class="btn blue" data-a="doEmpty">Empty Trash</button></div></div>`;
    return;
  }
  if (!S.confirm) { m.hidden = true; m.innerHTML = ''; return; }
  const shown = S.confirm;  // everything that was selected when the sheet opened, checked or not
  const items = shown.filter((i) => S.sel[i.id]);
  const prevList = m.querySelector('.pick-list');
  const scroll = prevList ? prevList.scrollTop : 0;
  const perm = items.filter((i) => i.action === 'permanent');
  const remote = items.filter((i) => i.extra && (i.extra.local_only || i.extra.unpushed));
  const dirty = items.filter((i) => i.extra && i.extra.dirty);
  const notes = [];
  if (remote.length) notes.push(`${remote.length} worktree${remote.length > 1 ? 's have' : ' has'} commits not on GitHub (the branch stays on this Mac).`);
  const vols = items.filter((i) => i.kind === 'docker_volume').length, boxes = items.filter((i) => i.kind === 'docker_container').length;
  if (vols) notes.push(`${vols > 1 ? `${vols} Docker volumes are` : 'A Docker volume is'} selected. Any database in ${vols > 1 ? 'them' : 'it'} is deleted for good.`);
  if (boxes) notes.push(`Files saved inside ${boxes > 1 ? `the ${boxes} containers` : 'the container'} are deleted for good. Volumes are kept unless you picked them.`);
  if (dirty.length) notes.push(`${dirty.length} worktree${dirty.length > 1 ? 's have' : ' has'} uncommitted changes.`);
  const where = !items.length ? '' : perm.length === 0 ? 'Everything goes to the Trash.'
    : perm.length === items.length ? (perm.every((i) => i.recommended || !i.kind.startsWith('docker_')) ? 'These are removed for good; they come back when needed.' : "These are removed for good. This can't be undone.")
    : `Everything goes to the Trash except ${perm.map((i) => esc(shortLabel(i))).join(', ')}, which ${perm.length > 1 ? 'are' : 'is'} removed for good.`;
  const titles = Object.fromEntries(categories().map((c) => [c.id, c.title]));
  const order = categories().map((c) => c.id);
  // Biggest first: groups by how much of them is in this list, items by size
  const groups = order.map((id) => [id, shown.filter((i) => i.cat === id).sort((a, b) => b.size - a.size)])
    .filter((g) => g[1].length).sort((a, b) => total(b[1]) - total(a[1]));
  m.hidden = false;
  m.innerHTML = `<div class="sheet" role="dialog" aria-modal="true" aria-label="Confirm cleanup">
    <h2>${items.length ? `Remove ${items.length} item${items.length > 1 ? 's' : ''} · ${fmt(total(items))}` : 'Nothing selected'}</h2>
    <div class="pick-list">${groups.map(([id, list]) => `<div class="pick-head">${esc(titles[id] || id)}</div>${list.map((i) => S.askExclude === i.id ? `<div class="pick ask">
      <span class="pl">Stop recommending ${esc(shortLabel(i))}?</span>
      <button class="inline-link muted" data-a="cancelExclude">Cancel</button><button class="inline-link" data-a="doExclude" data-id="${esc(i.id)}">Exclude</button></div>`
    : `<label class="pick">
      <input type="checkbox" data-a="pick" data-id="${esc(i.id)}" ${S.sel[i.id] ? 'checked' : ''} aria-label="${esc(i.label)}">
      <span class="pl" title="${esc(i.path)}">${esc(shortLabel(i))}</span>${i.warn ? icon('triangle-alert', 12, 'pw') : ''}
      ${isRec(i) ? `<button class="inline-link ex" data-a="askExclude" data-id="${esc(i.id)}">Exclude</button>` : ''}
      <span class="ps">${fmt(i.size)}</span></label>`).join('')}`).join('')}</div>
    <div class="small" style="text-align:left">${where}</div>
    ${notes.map((n) => `<div class="warn">${n}</div>`).join('')}
    <div class="row"><button class="btn quiet" data-a="cancel">Cancel</button><button class="btn blue" data-a="doRemove" ${items.length ? '' : 'disabled'}>Remove</button></div></div>`;
  const list = m.querySelector('.pick-list');
  if (list) list.scrollTop = scroll;
}

// Tick the big number up from zero once, right after a cleanup
function countUp() {
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  document.querySelectorAll('[data-countup]').forEach((el) => {
    const target = Number(el.dataset.countup), t0 = performance.now(), dur = 900;
    const step = (t) => {
      const k = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - k, 3);
      el.textContent = fmt(target * e);
      if (k < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  });
}

let toastTimer;
function showResults(results) {
  const ok = results.filter((r) => r.ok), bad = results.filter((r) => !r.ok);
  const moved = ok.filter((r) => r.trashed).reduce((s, r) => s + (r.size || 0), 0);
  S.trashed += moved;
  // Docker reports what its disk file really gave back, which can be less than what was removed inside it
  const freedNow = ok.filter((r) => !r.trashed).reduce((s, r) => s + (r.docker ? r.freed || 0 : r.size || 0), 0);
  const inDocker = ok.filter((r) => r.docker).reduce((s, r) => s + (r.size || 0), 0);
  const dockerFreed = ok.reduce((s, r) => s + (r.docker ? r.freed || 0 : 0), 0);
  if (moved) {
    S.justCleaned = { bytes: moved, count: ok.filter((r) => r.trashed).length };
    const prev = S.lastCleanup || { bytes: 0, count: 0 };
    S.lastCleanup = { bytes: prev.bytes + moved, count: prev.count + S.justCleaned.count, at: Date.now() / 1000, free: prev.free ?? S.free };
    send('cleaned', { cleanup: S.lastCleanup });
    S.animate = true;
  } else if (freedNow) {
    S.freedCard = { freed: freedNow }; S.animate = true;
  }
  const dockerNote = ok.some((r) => r.docker) && (dockerFreed < inDocker / 2 || !(moved || freedNow))
    ? `<div>Removed ${fmt(inDocker)} inside Docker; ${dockerFreed >= 1e6 ? `your Mac got ${fmt(dockerFreed)} back so far` : "your Mac's free space hasn't changed yet"}. Docker returns space on its own schedule.</div>` : '';
  if (bad.length || dockerNote) {
    const t = document.getElementById('toast');
    t.innerHTML = `${dockerNote}${bad.length ? `<div style="color:var(--amber)">${bad.map((r) => `${esc(r.label)}: ${esc(r.error || 'failed')}`).join('<br>')}</div>` : ''}`;
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, 9000);
  }
  document.querySelector('.list') && (document.querySelector('.list').scrollTop = 0);
  S.sel = {};
  S.busy = false;
}

function showEmptied(r) {
  if (r.ok && r.alreadyEmpty) {
    // Emptied somewhere else since the cleanup: drop the reminder, don't claim the space as freed now
    S.trashed = 0; S.lastCleanup = null; S.justCleaned = null;
    if (S.report) S.report.trash = 0;
    const t = document.getElementById('toast');
    t.innerHTML = '<span>The Trash was already empty.</span>';
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, 5000);
  } else if (r.ok) {
    const freed = Math.max(r.freed || 0, 0) || trashSize() || 0;
    S.freedCard = { freed }; S.animate = true;
    S.trashed = 0; S.lastCleanup = null; S.justCleaned = null;
    if (S.report) S.report.trash = 0;
  } else {
    const t = document.getElementById('toast');
    t.innerHTML = `<span style="color:var(--amber)">Couldn't empty the Trash: ${esc(r.error || 'unknown error')}</span>`;
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, 9000);
  }
  S.busy = false;
}

// --- events ----------------------------------------------------------------
document.addEventListener('click', (e) => {
  const el = e.target.closest('[data-a]');
  if (!el || el.tagName === 'INPUT') return;
  const a = el.dataset.a;
  if (a === 'reveal') { e.preventDefault(); send('reveal', { path: el.dataset.path }); return; }
  switch (a) {
    case 'toggle': S.open = S.open === el.dataset.id ? null : el.dataset.id; break;
    case 'scan': send('scan'); break;
    case 'recommended':
      allItems().filter((i) => isRec(i) && !i.info).forEach((i) => { S.sel[i.id] = true; });
      S.open = null; break;
    case 'clear': S.sel = {}; break;
    case 'confirm': S.confirm = selected(); break;
    case 'cancel': S.confirm = null; S.confirmEmpty = false; S.askExclude = null; break;
    case 'askExclude': e.preventDefault(); S.askExclude = el.dataset.id; break;
    case 'cancelExclude': S.askExclude = null; break;
    case 'dismissFreed': S.freedCard = null; break;
    case 'doExclude':
      S.askExclude = null;
      delete S.sel[el.dataset.id];
      if (!S.excluded.includes(el.dataset.id)) S.excluded = [...S.excluded, el.dataset.id];
      send('exclude', { id: el.dataset.id }); break;
    case 'include':
      e.preventDefault();
      S.excluded = S.excluded.filter((x) => x !== el.dataset.id);
      send('include', { id: el.dataset.id }); break;
    case 'askEmpty': document.getElementById('toast').hidden = true; S.confirmEmpty = true; break;
    case 'doEmpty': S.confirmEmpty = false; S.busy = true; S.freedCard = null;
      S.emptying = { at: Date.now(), size: trashSize() || 0, freed: 0 }; send('emptyTrash'); break;
    case 'doRemove':
      send('act', { items: S.confirm.filter((i) => S.sel[i.id]).map((i) => ({ id: i.id, kind: i.kind, path: i.path, label: i.label, size: i.size, action: i.action, extra: i.extra })) });
      if (!S.confirm.some((i) => S.sel[i.id])) return;
      S.confirm = null; S.busy = true; break;
    case 'openTrash': send('openTrash'); return;
    case 'openApp': e.preventDefault(); send('openApp', { name: el.dataset.id }); return;
    case 'openXcode': send('openApp', { name: 'Xcode' }); return;
    case 'softwareUpdate': send('open', { url: 'x-apple.systempreferences:com.apple.Software-Update-Settings.extension' }); return;
    case 'installUpdate': send('installUpdate'); return;
    case 'openFDA': send('openFDA'); return;
    case 'askFolders': send('askFolders'); return;
    case 'enableLogin': send('enableLogin'); return;
    case 'skip': S.skipped[el.dataset.key] = true; send('skip', { key: el.dataset.key }); break;
    case 'mode': S.mode = S.mode === 'fda' ? 'folders' : 'fda'; break;
    case 'finish': S.onboarded = true; send('finishOnboarding'); break;
    default: return;
  }
  render();
});
document.addEventListener('change', (e) => {
  const el = e.target;
  if (el.dataset.a !== 'pick') return;
  if (el.checked) S.sel[el.dataset.id] = true; else delete S.sel[el.dataset.id];
  render();
});
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && (S.confirm || S.confirmEmpty)) { S.confirm = null; S.confirmEmpty = false; render(); } });
setInterval(() => { if (S.onboarded && S.report) render(); }, 60000);  // keep "x min ago" fresh

render();
send('ready');
