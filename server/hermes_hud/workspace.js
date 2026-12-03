'use strict';

const el = id => document.getElementById(id);
const state = {project: null, thread: 'default', view: '', version: 0, pendingDelete: null};
const scope = () => state.project?.id || '';
const key = type => ['jarvis-hermes', type, scope(), state.thread].join(':');
const sameView = version => version === state.version && state.view === 'chat';
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
function uuid() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, n => n.toString(16).padStart(2,'0')).join('');
  return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-');
}
let pollVersion = 0;
let labTimer = null;
let labVersion = 0;

function node(tag, content, cls) {
  const n = document.createElement(tag);
  if (content != null) n.textContent = content;
  if (cls) n.className = cls;
  return n;
}
function button(label, action, cls) {
  const b = node('button', label, cls);
  b.type = 'button';
  b.onclick = () => Promise.resolve(action()).catch(error => notice(error.message));
  return b;
}
function notice(text) { el('notice').textContent = text || ''; }
function getSaved(k) {
  try { return JSON.parse(localStorage.getItem(k)); } catch { return null; }
}
async function api(path, method = 'GET', body) {
  const response = await fetch('/api/' + path, {
    method, credentials: 'same-origin', cache: 'no-store',
    headers: body ? {'Content-Type': 'application/json'} : {},
    body: body === undefined ? undefined : JSON.stringify(body)
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401 && !el('unlock').open) el('unlock').showModal();
    throw Object.assign(new Error(typeof data.detail === 'string' ? data.detail :
      (response.status === 401 ? 'Unlock JARVIS to continue.' : 'Request failed (HTTP ' + response.status + ').')), {status: response.status});
  }
  return data;
}
function query(thread) {
  const q = new URLSearchParams();
  if (scope()) q.set('mission_id', scope());
  if (thread) q.set('conversation_id', thread);
  return q.size ? '?' + q : '';
}
function mode(view) {
  state.view = view;
  ++state.version;
  ++pollVersion;
  notice('');
  el('workspace').hidden = view !== 'chat';
  el('generalNav').hidden = view !== 'chat';
  window.dispatchEvent(new CustomEvent('jarvis-mode-changed'));
  el('projectBrowser').hidden = view !== 'projects';
  el('directModeBtn').setAttribute('aria-pressed','false');
  el('generalModeBtn').setAttribute('aria-pressed', String(view === 'chat' && !scope()));
  el('projectsModeBtn').setAttribute('aria-pressed', String(view === 'projects' || !!scope()));
  return state.version;
}
function renderMessages(messages) {
  const feed = el('administratorFeed');
  feed.replaceChildren();
  for (const m of messages) {
    const div = node('div', null, 'message ' + (m.role === 'user' ? 'user' : 'assistant'));
    div.append(node('small', m.role === 'user' ? 'You' : 'JARVIS'), document.createTextNode(m.text));
    feed.append(div);
  }
  feed.scrollTop = feed.scrollHeight;
}
function pending() { return getSaved(key('pending')); }
function controls(isRunning, status = '') {
  el('administratorSend').disabled = isRunning;
  el('runActions').hidden = !isRunning;
  el('stopRun').disabled = !pending()?.rid;
  el('approval').hidden = status !== 'waiting_for_approval';
  el('administratorStatus').textContent = status === 'waiting_for_approval' ? 'JARVIS is waiting for your decision.' :
    isRunning ? (status === 'queued' ? 'Queued…' : 'JARVIS is working…') : '';
}
async function loadHistory(version, submitted) {
  const h = await api('admin/history' + query(state.thread));
  if (!sameView(version)) return;
  const rows = h.messages || [];
  if (submitted && !(rows.at(-1)?.role === 'user' && rows.at(-1).text === submitted)) rows.push({role: 'user', text: submitted});
  renderMessages(rows);
}
async function threads(version, requested) {
  const data = await api('admin/conversations' + query());
  if (!sameView(version)) return;
  const list = data.conversations;
  state.thread = list.some(t => t.id === requested) ? requested : data.default_id;
  el('directModeBtn').setAttribute('aria-pressed', String(!scope() && state.thread === 'direct'));
  el('generalModeBtn').setAttribute('aria-pressed', String(!scope() && state.thread !== 'direct'));
  if (!scope()) el('workspaceScopeTitle').textContent = state.thread === 'direct' ? 'Chat' : 'General';
  const rail = el('threads');
  rail.replaceChildren();
  for (const t of list) {
    const b = button(t.title, () => openChat(state.project, t.id));
    b.setAttribute('aria-current', String(state.thread === t.id));
    rail.append(b);
  }
}
async function openChat(project = null, requested) {
  state.project = project;
  const version = mode('chat');
  controls(false);
  el('administratorSend').disabled = true;
  el('workspaceScopeTitle').textContent = project?.name || 'General';
  el('projectFolder').textContent = project ? '/home/kali/' + project.folder : '';
  el('labActivityBtn').hidden = !project;
  el('projectBackBtn').hidden = !project;
  el('schedulesBtn').hidden = !!project;
  el('knowledgeBtn').hidden = !!project;
  renderMessages([]);
  await threads(version, requested || localStorage.getItem('jarvis-hermes-thread:' + scope()));
  if (!sameView(version)) return;
  localStorage.setItem('jarvis-hermes-view', project?.id || 'general');
  localStorage.setItem('jarvis-hermes-thread:' + scope(), state.thread);
  el('administratorInput').value = localStorage.getItem(key('draft')) || '';
  const p = pending();
  for (let attempt = 0; sameView(version); ++attempt) {
    try {
      await loadHistory(version, p?.text);
      break;
    } catch (error) {
      if (!sameView(version)) return;
      if (![502,503,504].includes(error.status) || attempt >= 14) {
        controls(false);
        throw error;
      }
      el('administratorStatus').textContent = 'Reconnecting to Hermes…';
      await sleep(2000);
    }
  }
  if (!sameView(version)) return;
  if (p) await sendPending(p, version);
  else { controls(false); el('administratorInput').focus(); }
}
async function showProjects() {
  state.project = null;
  const version = mode('projects');
  el('workspaceScopeTitle').textContent = 'Projects';
  localStorage.setItem('jarvis-hermes-view', 'projects');
  el('projectList').replaceChildren();
  el('projectListStatus').textContent = 'Loading projects…';
  const data = await api('projects');
  if (version !== state.version) return;
  el('projectListStatus').textContent = data.projects.length ? '' : 'No projects yet.';
  for (const p of data.projects) {
    const row = node('li');
    const open = button('', () => openChat(p), 'project-list-item');
    open.append(node('strong', p.name), node('small', '/home/kali/' + p.folder));
    row.append(open, button('Delete', () => {
      state.pendingDelete = p;
      el('deleteMessage').textContent = 'This permanently erases ' + p.name + ' and /home/kali/' + p.folder + ' in the Kali lab.';
      el('confirmDelete').showModal();
    }));
    el('projectList').append(row);
  }
}
async function sendPending(p, version) {
  const storageKey = key('pending');
  const draftKey = key('draft');
  const generation = ++pollVersion;
  controls(true);
  try {
    if (!p.rid) {
      const result = await api('admin/chat', 'POST', {input: p.text, request_id: p.id, mission_id: scope() || null, conversation_id: state.thread});
      p.rid = result.run_id;
      localStorage.setItem(storageKey, JSON.stringify(p));
    }
    while (sameView(version) && generation === pollVersion) {
      const r = await api('runs/' + encodeURIComponent(p.rid));
      if (!sameView(version) || generation !== pollVersion) return;
      if (['completed','failed','cancelled','canceled','interrupted'].includes(r.status)) {
        await loadHistory(version);
        if (!sameView(version)) return;
        localStorage.removeItem(storageKey);
        controls(false);
        if (r.status !== 'completed') {
          const error = typeof r.error === 'string' ? r.error : r.error?.message;
          el('administratorStatus').textContent = error || 'Run ' + r.status + '.';
        } else if (r.output && !el('administratorFeed').lastElementChild?.classList.contains('assistant')) {
          const output = node('div', null, 'message assistant');
          output.append(node('small', 'JARVIS'), document.createTextNode(String(r.output)));
          el('administratorFeed').append(output);
        }
        await threads(version, state.thread);
        return;
      }
      controls(true, r.status);
      if (r.status === 'waiting_for_approval') {
        const reason = r.approval?.description || r.approval?.command || r.approval?.message;
        if (reason) el('administratorStatus').textContent = String(reason);
      }
      await sleep(900);
    }
  } catch (error) {
    if (!sameView(version) || generation !== pollVersion) return;
    controls(false);
    if (p.rid && error.status === 404) {
      localStorage.removeItem(storageKey);
      await loadHistory(version);
    } else if (!p.rid) {
      el('administratorInput').value = p.text;
      localStorage.setItem(draftKey, p.text);
    }
    el('administratorStatus').textContent = error.message + (p.rid ? ' Reopen this conversation to check its history.' : ' Send again to retry.');
  }
}
el('administratorForm').onsubmit = async e => {
  e.preventDefault();
  const input = el('administratorInput');
  const text = input.value.trim();
  if (!text || el('administratorSend').disabled) return;
  const old = pending();
  const p = old && (old.rid || old.text === text) ? old : {id: uuid(), text};
  localStorage.setItem(key('pending'), JSON.stringify(p));
  localStorage.removeItem(key('draft'));
  input.value = '';
  const message = node('div', null, 'message user');
  message.append(node('small','You'),document.createTextNode(p.text));
  el('administratorFeed').append(message);
  el('administratorFeed').scrollTop = el('administratorFeed').scrollHeight;
  await sendPending(p, state.version);
};
el('administratorInput').oninput = e => localStorage.setItem(key('draft'), e.target.value);
el('administratorInput').onkeydown = e => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); el('administratorForm').requestSubmit(); }
};
function on(id, fn) {
  el(id).onclick = () => Promise.resolve(fn()).catch(e => notice(e.message));
}
on('directModeBtn', () => openChat(null,'direct'));
on('generalModeBtn', () => openChat(null,'default'));
on('projectsModeBtn', showProjects);
on('projectBackBtn', showProjects);
on('newConversation', async () => {
  const project = state.project;
  const c = await api('admin/conversations','POST',{id: uuid(), mission_id: scope() || null});
  if (state.project === project) await openChat(project,c.id);
});
on('newProjectBtn', () => {
  el('newProjectError').textContent = '';
  el('newProjectDialog').showModal();
  el('newProjectName').focus();
});
on('cancelNewProject', () => el('newProjectDialog').close());
el('newProjectForm').onsubmit = async e => {
  e.preventDefault();
  const name = el('newProjectName').value.trim();
  if (!name) return;
  const retry = getSaved('jarvis-hermes-create');
  const request = retry?.name === name ? retry : {name, request_id: uuid()};
  localStorage.setItem('jarvis-hermes-create', JSON.stringify(request));
  el('createProjectBtn').disabled = true;
  try {
    const p = await api('projects','POST',request);
    localStorage.removeItem('jarvis-hermes-create');
    el('newProjectDialog').close();
    el('newProjectName').value = '';
    await openChat(p);
  } catch (error) {
    if (el('newProjectDialog').open) el('newProjectError').textContent = error.message;
    else notice(error.message);
  } finally { el('createProjectBtn').disabled = false; }
};
on('cancelDelete', () => el('confirmDelete').close());
on('deleteProject', async () => {
  const id = state.pendingDelete.id;
  el('deleteProject').disabled = true;
  try {
    await api('projects/' + id,'DELETE');
    for (const k of Object.keys(localStorage)) if (k.startsWith('jarvis-hermes') && k.includes(id)) localStorage.removeItem(k);
    el('confirmDelete').close();
    await showProjects();
  } finally { el('deleteProject').disabled = false; }
});
async function decision(choice) {
  const p = pending();
  if (p?.rid) await api('runs/'+p.rid+(choice ? '/approval' : '/stop'),'POST', choice ? {choice} : {});
}
on('stopRun', () => decision());
on('allow', () => decision('once'));
on('deny', () => decision('deny'));
on('closeDetails', () => el('details').close());
el('details').onclose = () => { ++labVersion; clearTimeout(labTimer); };
function detail(title) {
  ++labVersion;
  clearTimeout(labTimer);
  el('detailHeading').textContent = title;
  el('detailBody').replaceChildren();
  el('details').showModal();
  return labVersion;
}
async function liveDetails(title, path, render, interval) {
  const version = detail(title);
  const body = el('detailBody');
  async function refresh() {
    if (version !== labVersion || !el('details').open) return;
    try {
      const result = await api(path);
      if (version !== labVersion) return;
      body.replaceChildren();
      render(body,result);
    } catch (error) { if (version === labVersion) body.textContent = error.message; }
    if (version === labVersion) labTimer = setTimeout(refresh, interval);
  }
  await refresh();
}
function showLabActivity(getWorkerIds, employee) {
  return liveDetails(employee ? employee + ' · Lab activity' : 'Lab activity','projects/' + scope() + '/activity',(body,{events}) => {
  const workers = getWorkerIds?.();
  const visible = workers ? events.filter(ev => workers.has(ev.worker_session)) : events;
  for (const ev of [...visible].reverse()) {
    const row = node('article');
    const label = ev.target || (ev.action === 'maintenance' || (ev.path === '.' && ev.command) ? '' : ev.path);
    row.append(node('small',new Date(ev.time*1000).toLocaleTimeString()),node('div',[ev.command || ev.action,label].filter(Boolean).join(' ')),node('pre',ev.result));
    if (ev.argv) row.insertBefore(node('code',ev.argv.join(' ')),row.lastChild);
    if (ev.exit_code != null) row.append(node('small','Exit ' + ev.exit_code));
    body.append(row);
  }
  if (!visible.length) body.append(node('p','No commands or file operations yet.'));
  },1600);
}
on('labActivityBtn', () => showLabActivity());
on('knowledgeBtn', async () => {
  const version = detail('General knowledge');
  const {lessons} = await api('knowledge');
  if (version !== labVersion) return;
  for (const lesson of lessons) {
    const item = node('details');
    const title = lesson.fields.issue || lesson.concept;
    item.append(node('summary',title + ' · ' + lesson.status));
    for (const [field,value] of Object.entries(lesson.fields)) {
      if (field === 'issue' || !value || Array.isArray(value) && !value.length) continue;
      item.append(node('strong',field.replaceAll('_',' ')),node('p',typeof value === 'string' ? value : JSON.stringify(value)));
    }
    el('detailBody').append(item);
  }
  if (!lessons.length) el('detailBody').textContent = 'No saved knowledge.';
});
on('schedulesBtn', async () => {
  const version = detail('Schedules');
  const result = await api('schedules');
  if (version !== labVersion) return;
  const jobs = result.jobs || result.data || [];
  for (const job of jobs) {
    const item = node('article');
    item.append(node('strong',job.name),node('p',job.state || (job.enabled === false ? 'Paused' : 'Scheduled')));
    if (job.paused_reason) item.append(node('p',job.paused_reason));
    el('detailBody').append(item);
  }
  if (!jobs.length) el('detailBody').textContent = 'No Hermes schedules.';
});
async function start() {
  const view = localStorage.getItem('jarvis-hermes-view');
  if (view === 'projects') return showProjects();
  if (view && view !== 'general') {
    const {projects} = await api('projects');
    const p = projects.find(p => p.id === view);
    return p ? openChat(p) : showProjects();
  }
  return openChat();
}
el('unlockForm').onsubmit = async e => {
  e.preventDefault();
  try {
    await api('unlock','POST',{token:el('pinInput').value});
    el('unlock').close();
    el('pinInput').value = '';
    el('unlockError').textContent = '';
    await start();
  } catch (e) { el('unlockError').textContent = e.message; }
};
start().catch(e => notice(e.message));
