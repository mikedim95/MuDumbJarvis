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
let projectsVersion = 0;
let generalThreadsRequest = null;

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
  el('projectBrowser').hidden = view !== 'projects';
  el('projectConversations').hidden = !scope();
  el('labActivityBtn').hidden = !scope();
  updateNavigation();
  window.dispatchEvent(new CustomEvent('jarvis-mode-changed'));
  return state.version;
}
function updateNavigation() {
  const projectId = scope();
  const globalChat = state.view === 'chat' && !projectId;
  el('directModeBtn').setAttribute('aria-current', String(globalChat && state.thread === 'direct'));
  el('generalModeBtn').setAttribute('aria-current', String(globalChat && state.thread === 'default'));
  el('projectsModeBtn').setAttribute('aria-current', String(state.view === 'projects'));
  for (const link of el('sidebarProjects').querySelectorAll('[data-project-id]')) {
    link.setAttribute('aria-current', String(link.dataset.projectId === projectId));
  }
  for (const [id, active] of [['threads', globalChat], ['projectThreads', !!projectId]]) {
    for (const link of el(id).children) {
      link.setAttribute('aria-current', String(active && link.dataset.threadId === state.thread));
    }
  }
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
function renderThreadLinks(id, list, project) {
  const rail = el(id);
  const focused = rail.contains(document.activeElement) ? document.activeElement.dataset.threadId : null;
  rail.replaceChildren(...list.map(thread => {
    const link = button(thread.title, () => openChat(project, thread.id), 'sidebar-link');
    link.dataset.threadId = thread.id;
    link.title = thread.title;
    return link;
  }));
  updateNavigation();
  if (focused) [...rail.children].find(link => link.dataset.threadId === focused)?.focus({preventScroll: true});
}
function loadGeneralThreads() {
  if (!generalThreadsRequest) {
    generalThreadsRequest = api('admin/conversations').then(data => {
      renderThreadLinks('threads', data.conversations.filter(thread => thread.id !== data.default_id && thread.id !== 'direct'), null);
      el('sidebarChatStatus').textContent = '';
      return data;
    }).catch(error => {
      el('sidebarChatStatus').textContent = error.message;
      throw error;
    }).finally(() => { generalThreadsRequest = null; });
  }
  return generalThreadsRequest;
}
async function threads(version, requested) {
  const project = state.project;
  const data = await (project ? api('admin/conversations' + query()) : loadGeneralThreads());
  if (!sameView(version)) return;
  const thread = data.conversations.find(thread => thread.id === requested);
  state.thread = thread?.id || data.default_id;
  if (project) renderThreadLinks('projectThreads', data.conversations, project);
  else el('workspaceScopeTitle').textContent = state.thread === 'direct' ? 'Chat' :
    state.thread === data.default_id ? 'General' : thread.title;
  updateNavigation();
}
async function openChat(project = null, requested) {
  if (state.project?.id !== project?.id) el('projectThreads').replaceChildren();
  state.project = project;
  state.thread = requested || localStorage.getItem('jarvis-hermes-thread:' + scope()) || 'default';
  el('workspaceScopeTitle').textContent = project?.name || 'General';
  const version = mode('chat');
  controls(false);
  el('administratorSend').disabled = true;
  el('projectFolder').textContent = project ? '/home/kali/' + project.folder : '';
  el('projectBackBtn').hidden = !project;
  renderMessages([]);
  await threads(version, state.thread);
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
function confirmProjectDeletion(project) {
  state.pendingDelete = project;
  el('deleteMessage').textContent = 'This permanently erases ' + project.name + ' and /home/kali/' + project.folder + ' in the Kali lab.';
  el('confirmDelete').showModal();
  el('cancelDelete').focus();
}
function renderProjects(projects) {
  el('projectList').replaceChildren(...projects.map(project => {
    const row = node('li');
    const open = button('', () => openChat(project), 'project-list-item');
    open.append(node('strong', project.name), node('small', '/home/kali/' + project.folder));
    row.append(open, button('Delete', () => confirmProjectDeletion(project)));
    return row;
  }));
  el('sidebarProjects').replaceChildren(...projects.map(project => {
    const row = node('li', null, 'sidebar-project');
    const open = button(project.name, () => openChat(project), 'sidebar-link');
    open.dataset.projectId = project.id;
    open.title = project.name;
    const actions = node('div', null, 'sidebar-project-actions');
    const create = button('+', () => newConversation(project, create), 'sidebar-icon');
    const remove = button('Delete', () => confirmProjectDeletion(project));
    create.title = 'New conversation in ' + project.name;
    remove.title = 'Delete project ' + project.name;
    for (const action of [create, remove]) action.setAttribute('aria-label', action.title);
    actions.append(create, remove);
    row.append(open, actions);
    return row;
  }));
  updateNavigation();
}
function projectListStatus(message) {
  el('projectListStatus').textContent = message;
  el('sidebarProjectStatus').textContent = message;
}
async function loadProjects() {
  const version = ++projectsVersion;
  projectListStatus('Loading projects…');
  try {
    const {projects} = await api('projects');
    if (version === projectsVersion) {
      renderProjects(projects);
      projectListStatus(projects.length ? '' : 'No projects yet.');
    }
    return projects;
  } catch (error) {
    if (version === projectsVersion) projectListStatus(error.message);
    return null;
  }
}
function showProjects() {
  state.project = null;
  el('projectThreads').replaceChildren();
  el('workspaceScopeTitle').textContent = 'Projects';
  mode('projects');
  el('workspaceScopeTitle').focus({preventScroll: true});
  localStorage.setItem('jarvis-hermes-view', 'projects');
  return loadProjects();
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
async function newConversation(project, control) {
  const version = state.version;
  control.disabled = true;
  try {
    const conversation = await api('admin/conversations', 'POST', {id: uuid(), mission_id: project?.id || null});
    if (version === state.version) await openChat(project, conversation.id);
    else if (!project) await loadGeneralThreads();
  } finally { control.disabled = false; }
}
on('newConversation', () => newConversation(null, el('newConversation')));
function showNewProjectDialog() {
  el('newProjectError').textContent = '';
  el('newProjectDialog').showModal();
  el('newProjectName').focus();
}
on('newProjectBtn', showNewProjectDialog);
on('sidebarNewProjectBtn', showNewProjectDialog);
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
    await Promise.all([loadProjects(), openChat(p)]);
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
    if (scope() === id) await showProjects();
    else await loadProjects();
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
  const version = detail('Cron jobs');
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
  loadGeneralThreads().catch(() => {});
  if (view === 'projects') return showProjects();
  const projectList = loadProjects();
  if (view && view !== 'general') {
    const projects = await projectList;
    const project = projects?.find(project => project.id === view);
    if (project) return openChat(project);
    if (projects) return showProjects();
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
