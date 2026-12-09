'use strict';

const el = id => document.getElementById(id);
const state = {project: null, thread: 'default', version: 0, pendingDelete: null};
const scope = () => state.project?.id || '';
const key = type => ['jarvis-hermes', type, scope(), state.thread].join(':');
const sameView = version => version === state.version;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
let localModel;
let modelProbe = 0;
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
let labStream = null;
let labVersion = 0;
let projectsVersion = 0;
let conversationListRequest = null;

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
function setWorkspaceTitle(title) {
  const heading = el('workspaceScopeTitle');
  heading.textContent = title;
  heading.title = title;
}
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
function beginConversation() {
  ++state.version;
  ++pollVersion;
  el('chatModelControl').inert = true;
  notice('');
  el('workspace').hidden = false;
  el('projectConversations').hidden = !scope();
  el('labActivityBtn').hidden = !scope();
  updateNavigation();
  window.dispatchEvent(new CustomEvent('jarvis-mode-changed'));
  return state.version;
}
function updateNavigation() {
  const projectId = scope();
  for (const link of el('sidebarProjects').querySelectorAll('[data-project-id]')) {
    link.setAttribute('aria-current', String(link.dataset.projectId === projectId));
  }
  for (const [id, active] of [['threads', !projectId], ['projectThreads', !!projectId]]) {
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
    const author = node('small', m.role === 'user' ? 'You' : m.model ? 'JARVIS · Local Ollama' : 'JARVIS');
    if (m.model) author.title = m.model;
    div.append(author, document.createTextNode(m.text));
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
    const link = button(thread.title, () => openChat(project, thread.id, thread.title), 'sidebar-link');
    link.dataset.threadId = thread.id;
    link.title = thread.title;
    return link;
  }));
  updateNavigation();
  if (focused) [...rail.children].find(link => link.dataset.threadId === focused)?.focus({preventScroll: true});
}
function loadStandaloneConversations() {
  if (!conversationListRequest) {
    conversationListRequest = api('admin/conversations').then(data => {
      renderThreadLinks('threads', data.conversations, null);
      el('sidebarChatStatus').textContent = '';
      return data;
    }).catch(error => {
      el('sidebarChatStatus').textContent = error.message;
      throw error;
    }).finally(() => { conversationListRequest = null; });
  }
  return conversationListRequest;
}
async function threads(version, requested) {
  const project = state.project;
  const data = await (project ? api('admin/conversations' + query()) : loadStandaloneConversations());
  if (!sameView(version)) return;
  const thread = data.conversations.find(thread => thread.id === requested) ||
    data.conversations.find(thread => thread.id === data.default_id);
  state.thread = thread?.id || data.default_id;
  if (project) renderThreadLinks('projectThreads', data.conversations, project);
  else setWorkspaceTitle(thread ? 'Convo: ' + thread.title : '');
  updateNavigation();
  renderModelControl();
}
async function openChat(project = null, requested, title = '') {
  if (state.project?.id !== project?.id) el('projectThreads').replaceChildren();
  state.project = project;
  state.thread = requested || localStorage.getItem('jarvis-hermes-thread:' + scope()) || 'default';
  setWorkspaceTitle(project ? 'Project: ' + project.name : title && 'Convo: ' + title);
  const version = beginConversation();
  controls(false);
  el('administratorSend').disabled = true;
  el('projectFolder').textContent = project ? '/home/kali/' + project.folder : '';
  el('projectFolder').hidden = !project;
  renderMessages([]);
  renderModelControl();
  await threads(version, state.thread);
  if (!sameView(version)) return;
  el('chatModelControl').inert = false;
  refreshModels();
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
  el('sidebarProjects').replaceChildren(...projects.map(project => {
    const row = node('li', null, 'sidebar-project');
    const open = button(project.name, () => openChat(project), 'sidebar-link');
    open.dataset.projectId = project.id;
    open.title = project.name;
    const actions = node('div', null, 'sidebar-project-actions');
    const options = node('details', null, 'sidebar-project-options');
    const summary = node('summary', '⋯', 'sidebar-icon');
    summary.title = 'Options for ' + project.name;
    summary.setAttribute('aria-label', summary.title);
    const menu = node('div', null, 'sidebar-project-menu');
    const create = button('New conversation', () => {
      options.open = false;
      return newConversation(project, create);
    });
    const activity = button('Lab activity', () => {
      options.open = false;
      summary.focus();
      return showLabActivity(null, '', project.id);
    });
    menu.append(create, activity);
    options.append(summary, menu);
    const remove = button('Delete', () => confirmProjectDeletion(project), 'sidebar-project-delete');
    remove.title = 'Delete project ' + project.name;
    remove.setAttribute('aria-label', remove.title);
    actions.append(options, remove);
    row.append(open, actions);
    return row;
  }));
  updateNavigation();
}
document.addEventListener('click', event => {
  for (const options of el('sidebarProjects').querySelectorAll('details[open]')) {
    if (!options.contains(event.target)) options.open = false;
  }
});
el('sidebarProjects').addEventListener('keydown', event => {
  const options = event.target.closest('details[open]');
  if (event.key === 'Escape' && options) {
    options.open = false;
    options.querySelector('summary').focus();
    event.stopPropagation();
  }
});
async function loadProjects() {
  const version = ++projectsVersion;
  const status = el('sidebarProjectStatus');
  status.textContent = 'Loading projects…';
  try {
    const {projects} = await api('projects');
    if (version === projectsVersion) {
      renderProjects(projects);
      status.textContent = projects.length ? '' : 'No projects yet.';
    }
    return projects;
  } catch (error) {
    if (version === projectsVersion) status.textContent = error.message;
    return null;
  }
}
async function sendPending(p, version) {
  const storageKey = key('pending');
  const draftKey = key('draft');
  const generation = ++pollVersion;
  controls(true);
  try {
    if (!p.rid) {
      const result = await api('admin/chat', 'POST', {input: p.text, request_id: p.id, mission_id: scope() || null, conversation_id: state.thread, inference: p.inference || 'codex'});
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
  const inference = el('ollamaModel').checked ? 'ollama' : 'codex';
  const p = old && (old.rid || old.text === text && (old.inference || 'codex') === inference) ?
    old : {id: uuid(), text, inference};
  localStorage.setItem(key('pending'), JSON.stringify(p));
  localStorage.removeItem(key('draft'));
  input.value = '';
  const message = node('div', null, 'message user');
  message.append(node('small','You'),document.createTextNode(p.text));
  el('administratorFeed').append(message);
  el('administratorFeed').scrollTop = el('administratorFeed').scrollHeight;
  await sendPending(p, state.version);
};
function renderModelControl() {
  const local = el('ollamaModel');
  local.disabled = localModel === null;
  local.checked = !local.disabled && localStorage.getItem(key('inference')) === 'ollama';
  el('codexModel').checked = !local.checked;
}

const modelStatus = {
  codex: {online: 'Codex gateway reachable', offline: 'Codex gateway unreachable'},
  ollama: {
    online: 'Ollama reachable',
    offline: 'Ollama unreachable. Selecting it requests the SSH forward.',
    unconfigured: 'Ollama is not configured'
  }
};
function renderModelStatus(model, status) {
  const dot = el(model + 'ModelStatus');
  const detail = modelStatus[model][status] || 'Status unavailable';
  dot.dataset.state = status || 'unknown';
  dot.parentElement.title = model === 'ollama' && localModel ? detail + ' · ' + localModel : detail;
  el(model + 'ModelState').textContent = detail;
}
async function refreshModels() {
  if (el('chatModelControl').inert) return;
  const probe = ++modelProbe;
  const connection = el('ollamaModel').checked ? '?connect_ollama=true' : '';
  try {
    const data = await api('admin/models' + connection);
    if (probe !== modelProbe) return;
    localModel = data.ollama || null;
    renderModelControl();
    renderModelStatus('codex', data.status?.codex);
    renderModelStatus('ollama', data.status?.ollama);
  } catch {
    if (probe !== modelProbe) return;
    renderModelStatus('codex');
    renderModelStatus('ollama');
  }
}
el('chatModelControl').onchange = e => {
  if (el('chatModelControl').inert) return;
  localStorage.setItem(key('inference'), e.target.value);
  refreshModels();
};
setInterval(() => {
  if (!document.hidden && !el('workspace').hidden && !el('unlock').open) refreshModels();
}, 8000);
el('administratorInput').oninput = e => localStorage.setItem(key('draft'), e.target.value);
el('administratorInput').onkeydown = e => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); el('administratorForm').requestSubmit(); }
};
function on(id, fn) {
  el(id).onclick = () => Promise.resolve(fn()).catch(e => notice(e.message));
}
async function newConversation(project, control) {
  const version = state.version;
  control.disabled = true;
  try {
    const conversation = await api('admin/conversations', 'POST', {id: uuid(), mission_id: project?.id || null});
    if (version === state.version) await openChat(project, conversation.id, conversation.title);
    else if (!project) await loadStandaloneConversations();
  } finally { control.disabled = false; }
}
on('newConversation', () => newConversation(null, el('newConversation')));
on('sidebarNewProjectBtn', () => {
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
    await Promise.all([loadProjects(), scope() === id ? openChat() : null]);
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
el('details').onclose = () => {
  ++labVersion;
  clearTimeout(labTimer);
  closeLabStream();
};
function closeLabStream() {
  if (labStream) {
    labStream.close();
    labStream = null;
  }
}

function detail(title) {
  closeLabStream();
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
function liveEventDetails(title, path, render, interval) {
  const version = detail(title);
  const body = el('detailBody');
  const dialog = el('details');

  let fallbackActive = false;
  let fallbackGeneration = 0;

  const active = () =>
    version === labVersion && dialog.open;

  function display(result) {
    if (!active()) return;

    const scrollPosition = dialog.scrollTop;

    body.replaceChildren();
    render(body, result);

    dialog.scrollTop = scrollPosition;
  }

  function stopFallback() {
    fallbackActive = false;
    ++fallbackGeneration;
    clearTimeout(labTimer);
  }

  function startFallback() {
    if (!active() || fallbackActive) return;

    fallbackActive = true;
    const generation = ++fallbackGeneration;

    async function refresh() {
      if (
        !active() ||
        !fallbackActive ||
        generation !== fallbackGeneration
      ) return;

      try {
        const result = await api(path);

        if (
          active() &&
          fallbackActive &&
          generation === fallbackGeneration
        ) {
          display(result);
        }
      } catch (error) {
        if (
          active() &&
          generation === fallbackGeneration
        ) {
          body.textContent = error.message;
        }
      }

      if (
        active() &&
        fallbackActive &&
        generation === fallbackGeneration
      ) {
        labTimer = setTimeout(refresh, interval);
      }
    }

    refresh();
  }

  if (!window.EventSource) {
    startFallback();
    return;
  }

  const source = new EventSource(
    '/api/' + path + '/stream'
  );

  labStream = source;

  source.onopen = () => {
    if (!active()) {
      source.close();
      return;
    }
  };

  source.addEventListener('activity', event => {
    if (!active()) {
      source.close();
      return;
    }

    try {
      const result = JSON.parse(event.data);

      stopFallback();
      display(result);
    } catch (error) {
      source.close();
      startFallback();
    }
  });

  source.addEventListener('activity-error', () => {
    startFallback();
  });

  source.onerror = () => {
    if (!active()) {
      source.close();
      return;
    }

    // EventSource reconnects automatically.
    // Polling provides continuity meanwhile.
    startFallback();
  };
}

function showLabActivity(getWorkerIds, employee, projectId = scope()) {
  return liveEventDetails(employee ? employee + ' · Lab activity' : 'Lab activity','projects/' + projectId + '/activity',(body,{events}) => {
  const workers = getWorkerIds?.();
  const visible = workers ? events.filter(ev => workers.has(ev.worker_session)) : events;
  const executions = new Map();
  const activity = [];

  for (const ev of visible) {
    if (ev.execution_id) {
      executions.set(ev.execution_id, ev);
    } else {
      activity.push(ev);
    }
  }

  activity.push(...executions.values());

  activity.sort(
    (a, b) => (b.finished_at || b.time) -
              (a.finished_at || a.time)
  );

  for (const ev of activity) {
    const row = node('article');
    row.classList.add('lab-event');

    const state = ev.policy_denied ? 'denied'
      : ev.cancelled ? 'timeout'
      : ev.timed_out ? 'timeout'
      : ev.exit_code === 0 ? 'success'
      : ev.exit_code != null ? 'failed'
      : ev.execution_id ? 'running'
      : 'neutral';

    row.dataset.state = state;
    const label = ev.target || (ev.action === 'maintenance' || (ev.path === '.' && ev.command) ? '' : ev.path);
    const administrative = ev.mode === 'systems_admin';

    row.append(
      node('small', new Date(ev.time*1000).toLocaleTimeString()),
      node('div', administrative
        ? ev.command
        : [ev.command || ev.action,label].filter(Boolean).join(' '))
    );

    if (administrative && ev.path) {
      row.append(node('span', 'CWD: ' + ev.path, 'lab-cwd'));
    }

    row.append(node('pre', ev.result || ''));

    if (ev.live_stale && ev.exit_code == null) {
      row.dataset.state = 'neutral';
    }
    if (ev.argv) row.insertBefore(node('code',ev.argv.join(' ')),row.lastChild);
    const metadata = [];

    if (ev.policy_denied) {
      metadata.push('DENIED');
    } else {
      if (ev.uid != null) metadata.push('UID ' + ev.uid);

      if (ev.exit_code != null) {
        metadata.push('Exit ' + ev.exit_code);
      } else if (ev.execution_id) {
        metadata.push('Running / completion pending');
      }

      if (Number.isFinite(ev.duration_ms)) {
        metadata.push(
          (ev.duration_ms / 1000).toFixed(3) + 's'
        );
      }

      if (ev.timed_out) metadata.push('Timeout');
      if (ev.truncated) metadata.push('Output truncated');
    }

    const footer = node('div', '', 'lab-event-footer');

    if (ev.policy_denied) {
      footer.append(
        node('span', 'ACCESS DENIED', 'lab-status'),
        node('span', 'Not executed', 'lab-muted')
      );
    } else {
      if (ev.uid != null) {
        footer.append(node(
          'span',
          ev.uid === 0 ? 'UID 0 · ROOT' : 'UID ' + ev.uid,
          ev.uid === 0 ? 'lab-root' : 'lab-muted'
        ));
      }

      if (ev.cancelled) {
        footer.append(node(
          'span', 'CANCELLED', 'lab-status'
        ));
      } else if (ev.exit_code != null) {
        footer.append(node(
          'span', 'Exit ' + ev.exit_code, 'lab-status'
        ));
      } else if (ev.execution_id) {
        footer.append(node(
          'span',
          ev.live_stale ? 'COMPLETION UNKNOWN' : 'RUNNING',
          'lab-status'
        ));
      }

      if (ev.timed_out) {
        footer.append(node(
          'span', 'TIMEOUT', 'lab-status'
        ));
      }

      if (ev.truncated) {
        footer.append(node(
          'span', 'OUTPUT TRUNCATED', 'lab-muted'
        ));
      }

      if (Number.isFinite(ev.duration_ms)) {
        footer.append(node(
          'span',
          (ev.duration_ms / 1000).toFixed(3) + 's',
          'lab-duration'
        ));
      }
    }

    if (ev.live && Number.isFinite(ev.elapsed_ms)) {
      footer.append(node(
        'span',
        (ev.elapsed_ms / 1000).toFixed(1) + 's elapsed',
        'lab-duration'
      ));

      footer.append(node(
        'span', 'LIVE', 'lab-live'
      ));
    }

    if (Number.isFinite(ev.output_bytes)) {
      footer.append(node(
        'span',
        (ev.output_bytes / 1024).toFixed(2) + ' KiB',
        'lab-muted'
      ));
    }

    if (footer.childNodes.length) row.append(footer);
    body.append(row);
  }
  if (!visible.length) body.append(node('p','No commands or file operations yet.'));
  },750);
}
on('labActivityBtn', () => showLabActivity());
on('knowledgeBtn', async () => {
  const version = detail('Knowledge');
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
  loadStandaloneConversations().catch(() => {});
  const projectList = loadProjects();
  if (view && !['general', 'projects'].includes(view)) {
    const projects = await projectList;
    const project = projects?.find(project => project.id === view);
    if (project) return openChat(project);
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
