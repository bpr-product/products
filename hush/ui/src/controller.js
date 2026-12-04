import { request, ApiError, setAccountId } from './api/client';
import { mountAuth, hideAuth, mountSettings, unmountSettings, accountLink, publicLink } from './features/account/mount';
import { signalSession } from './features/account/components';
import { renderIntegrations } from './integrations.js';
import { connectionCard, privateResultCard } from './features/integrations/conversation.js';
import { assistantBubble, memoryReceipt, evidenceButton } from './features/conversation/messages.js';
import { actionCard } from './features/actions/components.js';
// HUSH product UI. Real calls only: everything goes to the workspace API in FastAPI (projects, conversations,
// Remember/Ask, memory timeline). A response that arrives after the user switched project or chat is ignored.
const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
try { localStorage.removeItem('pid'); } catch { /* disabled browser storage */ }
const store = { get(k) { try { return localStorage.getItem(k); } catch { return null; } }, set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } } };
const S = { pid: null, cid: null, projects: [], tok: 0, facts: null, filter: 'active', q: '', kind: '', who: '', page: 'chat', highlight: null };
const rid = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random()).replace(/-/g, '');
const timeZone = () => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone; } catch { return 'UTC'; } };
async function resumeConversation(messageId, repository, requestId=rid(), target={pid:S.pid,cid:S.cid}) {
  // Do not hijack another conversation if the user navigated while granting access.
  if(target.pid!==S.pid || target.cid!==S.cid || S.page!=='chat') return;
  if ($('send').disabled) throw new Error('Please let the current response finish first, then continue your question.');
  const tok=S.tok,cid=target.cid; $('send').disabled=true;
  const pending=el('div','msg bot');pending.setAttribute('aria-busy','true');pending.append(el('div','bubble dots','Checking'));$('transcript').append(pending);pending.scrollIntoView({block:'end'});
  try {
    await call('POST',`/p/${target.pid}/chats/${cid}/resume`,{message_id:messageId,request_id:requestId,repository:repository||null,timezone:timeZone()});
    if(tok===S.tok)await openChat(cid);
  } finally {pending.remove();$('send').disabled=false;}
}
async function decideAction(messageId,decision,target) {
  if(target.pid!==S.pid || target.cid!==S.cid || S.page!=='chat')throw new Error('Open the original conversation.');
  if($('send').disabled)throw new Error('Wait for the current response to finish.');
  const tok=S.tok;$('send').disabled=true;
  try {
    await call('POST',`/p/${target.pid}/chats/${target.cid}/actions/${messageId}/decision`,{decision},45000);
    if(tok===S.tok)await openChat(target.cid);
  } finally {$('send').disabled=false;}
}
function attachConnection(w,m,active) {
  const action=m.payload?.connection_action;if(!action)return;
  const target={pid:S.pid,cid:S.cid};
  w.append(connectionCard(action,{active,call,resume:repository=>resumeConversation(m.id,repository,rid(),target),manage:()=>show('integrations')}));
}

async function call(method, path, body, timeoutMs) {
  try { return await request(method,path,body,timeoutMs); }
  catch(e) { if (e instanceof ApiError && e.status === 401 && path !== '/p/account/session' && signedIn) location.replace(location.pathname+'?session=expired'); throw e; }
}
const P = (p) => `/p/${S.pid}${p}`;
const day = (s) => (s || '').slice(0, 10);
const when = (s) => (s || '').replace('T', ' ').slice(0, 16);
const chip = (text, cls = '') => el('span', 'badge ' + cls, text);
const retryBox = (msg, fn) => { const b = el('div', 'errbox'); b.append(msg + ' '); const r = el('button', 'ghost', 'Try again'); r.onclick = fn; b.appendChild(r); return b; };

// ---- theme, navigation --------------------------------------------------------------------------------------
const wantTheme = new URLSearchParams(location.search).get('theme');
document.documentElement.dataset.theme = ['light', 'dark'].includes(wantTheme) ? wantTheme : (store.get('theme') || 'dark');
$('theme').onclick = () => { const t = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'; document.documentElement.dataset.theme = t; store.set('theme', t); $('theme').textContent = t === 'dark' ? 'Light' : 'Dark'; };
$('theme').textContent = document.documentElement.dataset.theme === 'dark' ? 'Light' : 'Dark';
function show(page) {
  if(S.page==='account' && page!=='account')unmountSettings();
  S.page = page;
  document.querySelectorAll('.page').forEach((p) => { p.hidden = p.id !== 'page-' + page; });
  document.querySelectorAll('#nav button').forEach((b) => { b.classList.toggle('on', b.dataset.page === page); b.setAttribute('aria-current', b.dataset.page === page ? 'page' : 'false'); });
  $('rail-toggle').hidden = page !== 'chat';
  if (page === 'memories') loadMemories();
  if (page === 'system') loadSystem();
  if (page === 'integrations') loadIntegrations();
  if (page === 'account') mountSettings();
}
$('nav').onclick = (e) => e.target.dataset.page && show(e.target.dataset.page);
$('rail-close').onclick = () => { $('rail').classList.remove('open'); $('rail-toggle').setAttribute('aria-expanded', 'false'); $('rail-toggle').focus(); };
$('rail-toggle').onclick = () => { const o = $('rail').classList.toggle('open'); $('rail-toggle').setAttribute('aria-expanded', String(o)); };

// ---- dialogs -------------------------------------------------------------------------------------------------------
function ask({ text, input, value = '', danger = false, ok = 'OK' }) {
  return new Promise((resolve) => {
    $('dlg-text').textContent = text; $('dlg-input').hidden = !input; $('dlg-input').value = value;
    $('dlg-ok').textContent = ok; $('dlg-ok').className = danger ? 'danger' : 'ink';
    const dlg = $('dlg'), opener = document.activeElement;
    const done = () => { dlg.removeEventListener('close', done); if (opener && opener.focus) opener.focus(); resolve(dlg.returnValue === 'ok' ? (input ? $('dlg-input').value.trim() : true) : null); };
    dlg.addEventListener('close', done); dlg.showModal(); if (input) $('dlg-input').focus();
  });
}

// ---- projects -------------------------------------------------------------------------------------------------------
async function loadProjects(prefer) {
  S.projects = (await call('GET', '/p/projects')).projects;
  const cur = S.projects.find((p) => p.id === (prefer || S.pid)) || S.projects[0];
  $('proj-name').textContent = cur.name;
  if (cur.id !== S.pid) await switchProject(cur.id); else renderProjectMenu();
}
function renderProjectMenu() {
  const m = $('proj-menu'); m.replaceChildren();
  S.projects.forEach((p) => { const b = el('button', 'menu-item' + (p.id === S.pid ? ' on' : ''), p.name); b.setAttribute('role', 'menuitemradio'); b.setAttribute('aria-checked', String(p.id === S.pid)); b.onclick = () => { closeMenu(); if (p.id !== S.pid) switchProject(p.id); }; m.appendChild(b); });
  m.appendChild(el('hr'));
  [['New project…', newProject], ['Rename this project…', renameProject], ['Delete this project…', deleteProject]].forEach(([t, fn]) => { const b = el('button', 'menu-item', t); b.setAttribute('role', 'menuitem'); b.onclick = () => { closeMenu(); fn(); }; m.appendChild(b); });
}
const closeMenu = () => { $('proj-menu').hidden = true; $('proj-btn').setAttribute('aria-expanded', 'false'); };
$('proj-btn').onclick = (e) => { e.stopPropagation(); const open = $('proj-menu').hidden; $('proj-menu').hidden = !open; $('proj-btn').setAttribute('aria-expanded', String(open)); if (open) $('proj-menu').querySelector('button').focus(); };
document.addEventListener('click', closeMenu);
async function switchProject(pid) {
  S.tok++; S.pid = pid; S.cid = null; S.facts = null; S.highlight = null;
  $('proj-name').textContent = S.projects.find((p) => p.id === pid).name; renderProjectMenu(); closeDrawer();
  renderTranscript([]); await loadChats();
  if (S.page === 'memories') loadMemories(); if (S.page === 'system') loadSystem();
}
async function newProject() {
  const name = await ask({ text: 'Name the new project. Its memories and conversations are completely separate.', input: true, ok: 'Create' });
  if (!name) return;
  try { const p = await call('POST', '/p/projects', { name }); await loadProjects(p.id); } catch (e) { await ask({ text: e.message }); }
}
async function renameProject() {
  const cur = S.projects.find((p) => p.id === S.pid);
  const name = await ask({ text: 'Rename this project.', input: true, value: cur.name, ok: 'Rename' });
  if (!name) return;
  try { await call('POST', `/p/projects/${S.pid}/rename`, { name }); await loadProjects(S.pid); } catch (e) { await ask({ text: e.message }); }
}
async function deleteProject() {
  const cur = S.projects.find((p) => p.id === S.pid);
  if (!(await ask({ text: `Delete "${cur.name}" with all its memories and conversations? This cannot be undone.`, danger: true, ok: 'Delete project' }))) return;
  try { await call('POST', `/p/projects/${S.pid}/delete`); S.pid = null; await loadProjects(); } catch (e) { await ask({ text: e.message }); }
}

// ---- conversations ----------------------------------------------------------------------------------------------------
async function loadChats() {
  const tok = S.tok;
  try {
    const { chats } = await call('GET', P('/chats'));
    if (tok !== S.tok) return;
    renderRail(chats);
    if (S.cid === null && chats.length) await openChat(chats[0].id);
  } catch (e) { if (tok === S.tok) $('chat-list').replaceChildren(retryBox('Could not load conversations: ' + e.message, loadChats)); }
}
function renderRail(chats) {
  const box = $('chat-list'); box.replaceChildren();
  if (!chats.length) box.appendChild(el('div', 'empty small', 'No conversations yet in this project. Start one with New chat.'));
  const today = new Date().toISOString().slice(0, 10); let last = '';
  chats.forEach((c) => {
    const group = (c.updated_ts || '').slice(0, 10) === today ? 'Today' : 'Earlier';
    if (group !== last) { box.appendChild(el('div', 'group', group)); last = group; }
    const row = el('div', 'chat-row' + (c.id === S.cid ? ' on' : '')), b = el('button', 'chat-title', c.title);
    b.title = `${c.messages} message(s) · ${when(c.updated_ts)}`; if (c.id === S.cid) b.setAttribute('aria-current', 'true');
    b.onclick = () => { $('rail').classList.remove('open'); openChat(c.id); };
    const r = el('button', 'icon', 'Rename'), d = el('button', 'icon', 'Delete');
    r.setAttribute('aria-label', `Rename conversation ${c.title}`); d.setAttribute('aria-label', `Delete conversation ${c.title}`);
    r.onclick = async () => { const t = await ask({ text: 'Rename this conversation.', input: true, value: c.title, ok: 'Rename' }); if (t) { await call('POST', P(`/chats/${c.id}/rename`), { title: t }); loadChats(); } };
    d.onclick = async () => {
      if (!(await ask({ text: 'Delete this conversation? The memories it created stay.', danger: true, ok: 'Delete' }))) return;
      await call('POST', P(`/chats/${c.id}/delete`)); if (S.cid === c.id) { S.cid = null; renderTranscript([]); }
      const tok = S.tok; const { chats: rest } = await call('GET', P('/chats')); if (tok === S.tok) { renderRail(rest); if (S.cid === null && rest.length) openChat(rest[0].id); }
    };
    row.append(b, r, d); box.appendChild(row);
  });
}
async function openChat(cid) {
  const tok = ++S.tok; S.cid = cid; closeDrawer();
  $('transcript').replaceChildren(el('div', 'empty dots', 'Loading'));
  try {
    const chat = await call('GET', P(`/chats/${cid}`));
    if (tok !== S.tok) return;
    renderTranscript(chat.messages);
    const { chats } = await call('GET', P('/chats')); if (tok === S.tok) renderRail(chats);
  } catch (e) { if (tok === S.tok) $('transcript').replaceChildren(retryBox('Could not open this conversation: ' + e.message, () => openChat(cid))); }
}
$('new-chat').onclick = async () => {
  const tok = ++S.tok;
  try { const c = await call('POST', P('/chats')); if (tok !== S.tok) return; S.cid = c.id; renderTranscript([]); const { chats } = await call('GET', P('/chats')); if (tok === S.tok) renderRail(chats); $('input').focus(); }
  catch (e) { renderTranscript([]); $('transcript').appendChild(retryBox(e.message, () => $('new-chat').click())); }
};
$('clear-chats').onclick = async () => { if (await ask({ text: 'Delete every conversation in this project? Memories stay.', danger: true, ok: 'Delete conversations' })) { await call('POST', P('/chats/clear')); S.cid = null; renderTranscript([]); loadChats(); } };

// ---- transcript ----------------------------------------------------------------------------------------------------------
$('input').addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); $('composer').requestSubmit(); } });
$('input').addEventListener('input', () => { const t = $('input'); t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight, window.innerHeight * 0.3) + 'px'; $('count').textContent = t.value.length > 3000 ? `${t.value.length}/4000` : ''; });

function renderTranscript(msgs) {
  const t = $('transcript'); t.replaceChildren();
  if (!msgs.length) {
    const w = el('section', 'welcome'); w.append(el('h1', null, 'What’s on your mind?'),
      el('p', null, 'Think things through, talk about your goals, or ask about your work. I’ll use the context you share to help.'));
    t.appendChild(w); return;
  }
  msgs.forEach((m,i) => {
    // A resumed operation retains its original question in the database for
    // audit/recovery, but does not render an identical question twice.
    if(m.role==='user'&&i>=2&&msgs[i-1].payload?.connection_action&&msgs[i-2].role==='user'&&msgs[i-2].content===m.content)return;
    t.appendChild(m.role === 'user' ? userBubble(m) : botBubble(m,i===msgs.length-1));
  });
  t.lastChild.scrollIntoView({ block: 'end' });
}
function userBubble(m) {
  const w = el('div', 'msg user'), b = el('div', 'bubble', m.content);
  w.append(b); return w;
}
function botBubble(m,active=true) {
  const w=el('div','msg bot'),p=m.payload||{};
  w.append(assistantBubble(m.content));
  if(m.mode==='tell' && !p.verification && !String(p.extraction||'').startsWith('forget')) {
    const receipt=memoryReceipt(p);if(receipt)w.append(receipt);
  }
  if(p.verification) w.append(chip(p.verification.verified?'Removed from live memory':'Removal needs review',p.verification.verified?'good':'bad'));
  if(p.private_results?.length) p.private_results.forEach(result=>w.append(privateResultCard(result)));
  if(p.action){const target={pid:S.pid,cid:S.cid};const card=actionCard(p.action,{active,decide:decision=>decideAction(m.id,decision,target)});if(card)w.append(card);}
  const evidence=evidenceButton(p,()=>openAnswer(m));if(evidence)w.append(evidence);
  if(p.investigation_status==='incomplete')w.append(el('div','meta','Some information could not be verified.'));
  attachConnection(w,m,active);return w;
}
async function submit(text, node, requestId) {
  const tok = S.tok, id = requestId || rid();
  if (S.cid === null) { const c = await call('POST', P('/chats')); if (tok !== S.tok) return; S.cid = c.id; }
  const box = $('transcript'); if (box.querySelector('.welcome')) box.replaceChildren();
  const pending = node || el('div', 'msg bot');
  if (!node) { box.querySelectorAll('.connection-card button:not(.authorization-cancel)').forEach(b=>{b.disabled=true;}); const u = userBubble({ content: text }); box.appendChild(u); box.appendChild(pending); pending.userNode = u; }
  pending.className = 'msg bot'; pending.setAttribute('aria-busy', 'true');
  pending.replaceChildren(el('div', 'bubble dots', 'Thinking')); pending.scrollIntoView({ block: 'end' });
  try {
    const out = await call('POST', P(`/chats/${S.cid}/send`), { text, request_id: id, timezone:timeZone() });
    if (tok !== S.tok) return;                                  // the user moved on: do not draw into another project or chat
    const a = out.assistant.payload || {};
    if (a.forgotten || String(a.extraction || '').startsWith('forget')) { await openChat(S.cid); S.facts = null; return; }   // saved chat content may have changed: reload it
    pending.userNode.replaceWith(userBubble(out.user)); pending.replaceWith(botBubble(out.assistant));
    const { chats } = await call('GET', P('/chats')); if (tok === S.tok) renderRail(chats);
    S.facts = null;
  } catch (e) {
    if (tok !== S.tok) return;
    pending.className = 'msg bot error'; pending.removeAttribute('aria-busy');
    const retry = el('button', 'ghost', 'Retry'); retry.onclick = () => submit(text, pending, id);   // same request id: it can never be applied twice
    const meta = el('div', 'meta'); meta.append('Retry uses the same request ID. Check the result before repeating an action. ', retry);
    pending.replaceChildren(el('div', 'bubble', e.message), meta);
  }
}
$('composer').onsubmit = async (e) => {
  e.preventDefault(); const text = $('input').value.trim(); if (!text || $('send').disabled) return;
  $('input').value = ''; $('input').style.height = 'auto'; $('count').textContent = ''; $('send').disabled = true;
  try { await submit(text); } catch (err) { $('input').value = text; $('input').dispatchEvent(new Event('input')); await ask({ text: err.message || 'Could not send your message. Please try again.' }); }
  finally { $('send').disabled = false; $('input').focus(); }
};

// ---- drawers: answer details, job details, memory inspector ---------------------------------------------------------------
let drawerOpener = null;
function drawer(title, build) {
  drawerOpener = document.activeElement; $('drawer-title').textContent = title;
  const b = $('drawer-body'); b.replaceChildren(); build(b); b.scrollTop = 0;
  $('drawer').hidden = $('scrim').hidden = false; $('close').focus();
}
function closeDrawer() { if ($('drawer').hidden) return; $('drawer').hidden = $('scrim').hidden = true; if (drawerOpener && document.contains(drawerOpener) && drawerOpener.focus) drawerOpener.focus(); }
$('close').onclick = $('scrim').onclick = closeDrawer;
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') { closeDrawer(); closeMenu(); }
  if (e.key === 'Tab' && !$('drawer').hidden) {                // keep keyboard focus inside the open drawer
    const f = [...$('drawer').querySelectorAll('button, [tabindex="0"], summary, a')].filter((x) => !x.disabled);
    if (!f.length) return; const first = f[0], last = f[f.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); } else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  }
});
const h = (b, t) => b.appendChild(el('h4', null, t));
function evidenceCard(c) {
  const d = el('div', 'evcard'); d.appendChild(el('div', 'evlabel', c.label));
  d.appendChild(el('blockquote', 'evquote', `“${c.quote}”`));
  const chips = el('div', 'chips-row');
  if (c.kind !== 'source') chips.append(chip(c.kind.toLowerCase()), chip(c.attribution === 'other' ? 'said by someone else' : 'about you', c.attribution === 'other' ? 'other' : ''), statusChip(c));
  else chips.append(chip('source message'));
  chips.append(chip(`${c.source_kind === 'event' ? 'app event' : 'chat'}${c.source_origin ? ' · ' + c.source_origin : ''} · message ${c.message_id}`));
  d.appendChild(chips);
  if (c.fact_id) { const open = el('button', 'ghost small', `Open memory #${c.fact_id}`); open.onclick = () => openMemory(c.fact_id); d.appendChild(open); }
  return d;
}
function openAnswer(m) {
  const p = m.payload || {}, ev = p.cited || [], external = p.external_sources || [];
  drawer('Answer details', (b) => {
    h(b, ev.length || external.length ? 'Evidence used' : 'No evidence cited');
    if (!ev.length && !external.length) b.appendChild(el('div', 'muted', 'Nothing stored supports a firm answer, so none is shown.'));
    ev.forEach((c) => b.appendChild(evidenceCard(c)));
    if (external.length) {
      h(b, 'Live GitHub sources');
      external.forEach((c) => {
        const d = el('div', 'evcard');
        d.append(el('div', 'evlabel', `${c.ref} · ${c.title}`));
        if (c.state) d.append(chip(c.state));
        if (c.description) d.append(el('p', null, c.description));
        if (c.observed_at) d.append(el('div', 'muted', `Checked: ${when(c.observed_at)}`));
        if (typeof c.url === 'string' && /^https:\/\/github\.com\/[A-Za-z0-9-]+\/[A-Za-z0-9_.-]+\/(issues|pull|pulls)(\/\d+)?$/.test(c.url)) {
          const a = el('a', 'ghost small', 'View on GitHub'); a.href = c.url; a.target = '_blank'; a.rel = 'noopener noreferrer'; d.append(a);
        }
        b.append(d);
      });
    }
    if (p.investigation_status === 'incomplete') b.append(el('p', 'muted', 'The investigation could not verify all requested information.'));
  });
}
async function openMemory(fid) {
  const tok = S.tok;
  try {
    const m = await call('GET', P(`/memory/${fid}`)); if (tok !== S.tok) return;
    drawer(`Memory #${m.fact.id}`, (b) => {
      const f = m.fact; b.appendChild(el('div', 'evlabel', `${f.subject} · ${f.relation}: ${f.value}`));
      b.appendChild(el('blockquote', 'evquote', `“${f.quote}”`));
      const chips = el('div', 'chips-row'); chips.append(chip(f.kind.toLowerCase()), chip(f.attribution === 'other' ? 'said by someone else' : 'about you', f.attribution === 'other' ? 'other' : ''),
        statusChip({ status: f.status, replaced: f.ended_ts }), chip(`noted ${day(f.created_ts)}`)); if (f.when_ts || f.when_date) chips.append(chip('date ' + when(f.when_ts || f.when_date)));
      if (f.sensitive) chips.append(chip('private', 'bad')); b.appendChild(chips);
      h(b, 'Evidence'); m.evidence.forEach((e) => { const d = el('div', 'evcard'); d.append(el('blockquote', 'evquote', `“${e.quote}”`), el('div', 'muted', `${e.source_kind === 'event' ? 'app event' : 'chat'}${e.origin ? ' · ' + e.origin : ''} · message ${e.message_id} · ${when(e.ts)}`));
        const det = el('details', 'raw'); det.appendChild(el('summary', null, 'Source text')); det.appendChild(el('pre', null, e.source_text)); d.appendChild(det); b.appendChild(d); });
      if (!m.evidence.length) b.appendChild(el('div', 'muted', 'No evidence rows.'));
      const link = (r) => { const x = el('button', 'ghost small', `#${r.id} ${r.label}`); x.onclick = () => openMemory(r.id); return x; };
      if (m.earlier_versions.length || m.replaced_by.length) { h(b, 'Version timeline'); m.replaced_by.forEach((id) => b.appendChild(el('div', 'ver', `Replaced by memory #${id}`)));
        b.appendChild(el('div', 'ver', `This version: noted ${day(f.created_ts)}${f.ended_ts ? `, ended ${day(f.ended_ts)}` : ' (current)'}`));
        m.earlier_versions.forEach((v) => { const d = el('div', 'ver'); d.append(link(v), el('span', 'muted', ` noted ${day(v.noted)}${v.ended ? `, replaced ${day(v.ended)}` : ''}`)); b.appendChild(d); }); }
      if (m.derived_from.length) { h(b, 'Derived from'); m.derived_from.forEach((r) => b.appendChild(link(r))); }
      if (m.derived_facts.length) { h(b, 'Facts derived from this'); m.derived_facts.forEach((r) => b.appendChild(link(r))); }
      const show_ = el('button', 'ghost small', 'Show in Memories'); show_.onclick = () => { S.highlight = f.id; S.filter = 'all'; closeDrawer(); show('memories'); }; b.appendChild(show_);
    });
  } catch (e) { drawer('Memory', (b) => b.appendChild(retryBox('Could not open this memory: ' + e.message, () => openMemory(fid)))); }
}

// ---- memories: current, timeline, all versions, search and filters --------------------------------------------------------------
$('filters').onclick = (e) => { if (!e.target.dataset.f) return; S.filter = e.target.dataset.f; syncFilters(); renderMemories(); };
$('mem-q').oninput = () => { S.q = $('mem-q').value.trim().toLowerCase(); renderMemories(); };
$('mem-kind').onchange = () => { S.kind = $('mem-kind').value; renderMemories(); };
$('mem-who').onchange = () => { S.who = $('mem-who').value; renderMemories(); };
$('refresh').onclick = loadMemories;
function syncFilters() { document.querySelectorAll('#filters button').forEach((b) => { const on = b.dataset.f === S.filter; b.classList.toggle('on', on); b.setAttribute('aria-pressed', String(on)); }); }
async function loadMemories() {
  const tok = S.tok; syncFilters(); $('facts').replaceChildren(el('div', 'empty dots', 'Loading'));
  try { const m = await call('GET', P('/memory')); if (tok !== S.tok) return; S.facts = m; renderMemories(); }
  catch (e) { if (tok === S.tok) $('facts').replaceChildren(retryBox("Could not read this project's memory: " + e.message, loadMemories)); }
}
function factCard(f, by) {
  const card = el('div', 'card' + (f.status === 'active' ? '' : ' old') + (S.highlight === f.id ? ' flash' : '')), head = el('div', 'head');
  card.id = 'fact-' + f.id;
  const title = el('button', 'val link', `${f.subject} · ${f.relation}: ${f.value}`); title.onclick = () => openMemory(f.id);
  head.append(title, chip(f.kind.toLowerCase()), chip(f.attribution === 'other' ? 'said by someone else' : 'about you', f.attribution === 'other' ? 'other' : ''));
  if (f.when_ts || f.when_date) head.append(chip(when(f.when_ts || f.when_date)));
  if (f.sensitive) head.append(chip('private', 'bad'));
  if (f.status === 'superseded') head.append(chip('replaced ' + day(f.ended_ts), 'history'));
  if (f.status === 'stale') head.append(chip('no longer valid ' + day(f.ended_ts), 'history'));
  if (f.conflict_with && by[f.conflict_with] && by[f.conflict_with].status === 'active') head.append(chip(`conflicts with #${f.conflict_with}`, 'bad'));
  if (f.derived_from.length) head.append(chip('derived from ' + f.derived_from.map((i) => '#' + i).join(', ')));
  card.append(head, el('div', 'quote', `“${f.quote}”`), el('div', 'muted', `#${f.id} · from message ${f.first_message_id} · noted ${day(f.created_ts)} · ${f.evidence_count} source(s)`));
  return card;
}
function renderMemories() {
  const m = S.facts; if (!m) return;
  const box = $('facts'); box.replaceChildren(); const by = Object.fromEntries(m.facts.map((f) => [f.id, f]));
  $('counts').textContent = `${m.counts.active} current · ${m.counts.history} earlier · ${m.counts.sources} source(s)`;
  let rows = m.facts;
  if (S.filter === 'active') rows = rows.filter((f) => f.status === 'active');
  if (S.filter === 'timeline') rows = rows.filter((f) => f.is_head).sort((a, b) => (b.created_ts || '').localeCompare(a.created_ts || ''));
  if (S.kind) rows = rows.filter((f) => f.kind === S.kind);
  if (S.who) rows = rows.filter((f) => f.attribution === S.who);
  if (S.q) rows = rows.filter((f) => `${f.subject} ${f.relation} ${f.value} ${f.quote}`.toLowerCase().includes(S.q));
  if (!rows.length) box.appendChild(el('div', 'empty', m.counts.sources ? 'Nothing matches this view and these filters.' : 'Nothing is stored in this project yet. Tell me something on the Chat page.'));
  rows.forEach((f) => {
    const card = factCard(f, by);
    if (S.filter === 'timeline' && f.versions.length) {
      const hist = el('div', 'versions'); hist.appendChild(el('h4', null, 'Earlier versions'));
      f.versions.forEach((id) => { const v = by[id]; hist.appendChild(el('div', 'ver', `${v.value}  ·  noted ${day(v.created_ts)}${v.ended_ts ? `, replaced ${day(v.ended_ts)}` : ''}  ·  “${v.quote}”`)); });
      card.appendChild(hist);
    }
    box.appendChild(card);
  });
  if (S.highlight) { const t = $('fact-' + S.highlight); if (t) t.scrollIntoView({ block: 'center' }); S.highlight = null; }
  const fb = $('forgets'); fb.replaceChildren();
  if (!m.forgets.length) fb.appendChild(el('div', 'empty', 'Nothing has been forgotten in this project.'));
  m.forgets.forEach((r) => { const d = el('div', 'card'), hd = el('div', 'head');
    hd.append(el('span', null, `${r.facts_removed} fact(s) and ${r.sources_removed} source(s) erased`), chip(r.verified ? 'live removal verified' : `${r.problems} problem(s)`, r.verified ? 'good' : 'bad'), el('span', 'muted', day(r.ts)));
    d.appendChild(hd); fb.appendChild(d); });
}

// ---- system ---------------------------------------------------------------------------------------------------------------------
async function loadSystem() {
  const dl = $('sys'), idx = $('index'); dl.replaceChildren(); idx.replaceChildren(); const row = (k, v) => dl.append(el('dt', null, k), el('dd', null, v));
  try {
    const s = await call('GET', '/p/system');
    row('Projects', String(s.projects)); row('Product storage', s.root);
    row('Model', s.model + (s.model_configured ? '' : '  (no API key configured: set LLM_API_KEY and LLM_MODEL in .env)'));
    const sem = el('span'); sem.append(chip(s.semantic.ready ? 'configured' : 'not configured', s.semantic.ready ? 'good' : 'bad'), ` ${s.semantic.model}${s.semantic.reason ? ': ' + s.semantic.reason : ''}`);
    dl.append(el('dt', null, 'Semantic search'), (() => { const d = el('dd'); d.appendChild(sem); return d; })());
    const tbl = el('table', 'tbl'); tbl.appendChild(el('caption', null, 'Search index per project'));
    const head = el('tr'); ['Project', 'Facts indexed', 'Messages indexed', ''].forEach((t) => head.appendChild(el('th', null, t))); tbl.appendChild(head);
    s.index.forEach((p) => {
      const r = el('tr'), missing = (p.facts - p.facts_indexed) + (p.sources - p.sources_indexed);
      r.append(el('td', null, p.name), el('td', null, `${p.facts_indexed} of ${p.facts}`), el('td', null, `${p.sources_indexed} of ${p.sources}`));
      const c = el('td'); if (missing && s.semantic.ready) { const b = el('button', 'ghost small', `Index ${missing} missing`); b.onclick = async () => { b.disabled = true; try { await call('POST', `/p/${p.id}/reindex`); } catch (e) { await ask({ text: e.message }); } loadSystem(); }; c.appendChild(b); } else if (missing) c.appendChild(el('span', 'muted', 'waiting for the model')); else c.appendChild(chip('complete', 'good'));
      r.appendChild(c); tbl.appendChild(r);
    });
    idx.appendChild(tbl);
  } catch (e) { dl.replaceChildren(); idx.appendChild(retryBox('Could not read the system status: ' + e.message, loadSystem)); }
}
$('reset').onclick = async () => { if (await ask({ text: 'Delete your projects, memories and conversations? This cannot be undone.', danger: true, ok: 'Delete all' })) { try { await call('POST', '/p/reset-all'); S.pid = null; await loadProjects(); loadSystem(); } catch (e) { await ask({ text: 'Failed: ' + e.message }); } } };

let signedIn = false;
let integrationLoad = 0;
async function loadIntegrations() {
  const version = ++integrationLoad;
  const list = $('integration-list');
  list.replaceChildren(el('p','muted','Loading integrations…'));
  try {
    const data = await call('GET','/p/integrations');
    if (version !== integrationLoad || S.page !== 'integrations') return;
    renderIntegrations(list,data.integrations,{ call, reload:loadIntegrations, confirm:ask, investigate:(prompt)=>{
      show('chat');
      $('input').value=prompt; $('input').dispatchEvent(new Event('input')); $('input').focus();
    } });
  } catch(e) {
    if (version === integrationLoad) list.replaceChildren(retryBox(e.message,loadIntegrations));
  }
}
$('integrations-refresh').onclick = loadIntegrations;
async function enterWorkspace(account) {
  signedIn = true; activeAccount=account.user_id||null; setAccountId(activeAccount);
  hideAuth(); $('account-loading').hidden=true;
  $('app-header').hidden = false;
  $('sign-out').title = `Signed in as ${account.email}`;
  const query = new URLSearchParams(location.search);
  const page = accountLink || query.get('page')==='account' ? 'account' : query.get('page') === 'integrations' ? 'integrations' : 'chat';
  if(query.has('auth_result')) history.replaceState(null,'',location.pathname+(page==='account'?'?page=account':''));
  if(query.get('auth_result')==='success')signalSession();
  try {
    await loadProjects();show(page);
  }
  catch(e) { show('chat'); $('transcript').replaceChildren(retryBox('The workspace is not reachable: ' + e.message,()=>location.reload())); }
}
$('account-nav').onclick = () => show('account');
$('sign-out').onclick = async () => {
  try { await call('POST','/p/account/logout'); signalSession(); location.replace(location.pathname); }
  catch(e) { await ask({text:e.message}); }
};
// Reload to clear private DOM, in-flight data and controller state when another tab changes session.
window.addEventListener('storage',e=>{if(e.key==='account-session-event')location.reload();});
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
let activeAccount=null;
async function checkSession(){if(!signedIn||document.hidden)return;try{const current=await request('GET','/p/account/session?touch=false');if(activeAccount&&current.user_id!==activeAccount)location.reload();}catch(e){if(e instanceof ApiError&&e.status===401)location.replace(location.pathname+'?session=expired');}}
window.addEventListener('focus',checkSession);
window.addEventListener('hashchange',()=>{if(new URLSearchParams(location.hash.slice(1)).has('auth'))location.reload();});
setInterval(checkSession,60000);
call('GET','/p/account/session').then(account=>{
  if(publicLink){$('account-loading').hidden=true;mountAuth(enterWorkspace);return;}
  return enterWorkspace(account);
}).catch(e=>{
  $('account-loading').hidden=true;
  mountAuth(enterWorkspace,!(e instanceof ApiError)||e.status!==401,new URLSearchParams(location.search).get('session')==='expired');
});
export {};
