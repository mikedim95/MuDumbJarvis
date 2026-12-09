'use strict';

(() => {
  const jarvisId = 'jarvis';
  const states = {idle:'Idle', active:'Running', queued:'Queued', waiting:'Waiting',
    ended:'Session ended', inactive:'Inactive', unknown:'Unknown'};
  const originalFaces = {systems:'systems',software:'software',security:'security',osint:'osint',research:'osint'};
  const reserveFaces = ['prism','relay','halo','vector'];
  const map = el('agentsMap');
  const details = el('agentDetails');
  let selectedId = null;
  let team = [];
  let jobs = [];
  let signature = '';
  let generation = 0;
  let timer;

  function project() { return state.project; }
  function visible() { return !document.hidden && document.body.dataset.rightPanel === 'open' && !el('unlock').open; }
  function matches(agent, worker) {
    if (agent.workerId) return agent.workerId === worker.id;
    return agent.id === jarvisId || agent.name === worker.employee;
  }
  function lastCommand(worker) {
    const c = worker?.last_command;
    if (!c) return '';
    const arg = c.target || (c.path === '.' || c.path === '/' ? '' : c.path);
    const duration = Number.isFinite(c.duration_ms)
      ? ' · ' + (c.duration_ms / 1000).toFixed(3) + 's'
      : '';
    const timeout = c.timed_out ? ' · Timeout' : '';
    return [c.command,arg].filter(Boolean).join(' ')
      + (c.exit_code == null ? '' : ' · Exit ' + c.exit_code)
      + duration + timeout;
  }
  function activityButton(agent) {
    const trigger = button('>_', () => {
      const ids = agent.id === jarvisId
        ? () => new Set([undefined, null])
        : () => new Set(jobs.filter(w => matches(agent,w)).map(w => w.id));
      return showLabActivity(ids,agent.name);
    },'agent-terminal-open');
    trigger.dataset.agentId = agent.id;
    trigger.setAttribute('aria-label', 'Open ' + agent.name + ' lab activity');
    trigger.title = trigger.getAttribute('aria-label');
    return trigger;
  }
  function portrait(agent) {
    const card = button('', () => select(selectedId === agent.id ? null : agent.id,true),'agent-station');
    card.dataset.agentId = agent.id;
    card.dataset.activity = agent.activity;
    card.setAttribute('aria-controls','agentDetails');
    card.setAttribute('aria-expanded',String(selectedId === agent.id));
    card.setAttribute('aria-label',[agent.name,agent.caption,states[agent.activity]].join(', '));
    const frame = node('span',null,'agent-likeness');
    const initials = node('span',agent.name.split(/\s+/).slice(0,2).map(s => s[0]).join(''),'agent-initials');
    initials.setAttribute('aria-hidden','true');
    frame.append(initials);
    if (agent.face) {
      const img = node('img',null,'agent-portrait');
      img.alt = ''; img.width = 36; img.height = 36;
      img.onerror = () => { img.hidden = true; };
      img.src = '/hud/portraits/' + agent.face + '.webp';
      frame.append(img);
    }
    const info = node('span',null,'agent-info');
    info.append(node('span',agent.name,'agent-name'),node('span',agent.caption,'agent-specialization'),
      node('span',states[agent.activity],'agent-activity'));
    card.append(frame,info);
    if (!project()) return card;
    const tile = node('div',null,'agent-terminal-tile');
    tile.append(card,activityButton(agent));
    return tile;
  }
  function block(heading, content) {
    const section = node('section',null,'agent-work-summary');
    section.append(node('h4',heading),node('p',content));
    return section;
  }
  function select(id,reveal=false) {
    selectedId=id;
    const agent = team.find(person => person.id === id);
    for (const card of map.querySelectorAll('.agent-station')) card.setAttribute('aria-expanded',String(card.dataset.agentId === id));
    const expanded = details.querySelector('details')?.open;
    details.replaceChildren();
    details.hidden = !agent;
    if (!agent) return;
    details.dataset.activity = agent.activity;
    const top = node('div',null,'agent-detail-heading');
    const name = node('h3',agent.name); name.id='agentDetailsHeading';
    top.append(name,node('span',states[agent.activity],'agent-activity'));
    details.append(top);
    if (agent.role) details.append(node('p',agent.role,'agent-reason'));
    const tasks = jobs.filter(w => matches(agent,w));
    const inProgress = tasks.find(w => w.active);
    const last = tasks[0];
    const current = inProgress?.task || (agent.activity==='active' ? 'Responding to the owner.' :
      agent.activity==='waiting' ? 'Waiting for your decision.' : agent.activity==='queued' ? 'Queued in Hermes.' : 'No current assignment.');
    details.append(
      block(agent.id === jarvisId ? 'Supervised work' : 'Current work', current),
      block(
        agent.id === jarvisId ? 'Last delegated activity' : 'Last activity',
        lastCommand(last) || last?.task || 'No recorded activity yet.'
      )
    );
    if (tasks.length) {
      const group = node('details',null,'agent-group');
      group.open = !!expanded;
      group.append(node('summary',
        agent.id === jarvisId ? 'Supervised assignments' : 'Assignments'
      ));
      for (const work of tasks) {
        const row = node('p',null,'agent-relation');
        row.append(node('strong',work.employee || 'Temporary worker'),node('span',work.task || 'Delegated work'),
          node('small',work.active ? 'Running' : work.ended_at ? 'Session ended' : 'Inactive'));
        group.append(row);
      }
      details.append(group);
    }
    if (reveal && details.getBoundingClientRect().top > el('agentsPanel').getBoundingClientRect().bottom - 38) {
      details.scrollIntoView({block:'nearest'});
    }
  }
  function render(data,offline=false) {
    const currentProject = project();
    const assigned = data.workers || [];
    const activity = assignments => offline ? 'unknown' : assignments.some(w => w.active) ? 'active' :
      currentProject && assignments.length ? (assignments[0].ended_at ? 'ended' : 'inactive') : 'idle';
    let reserve = 0;
    const people = [{id:jarvisId,name:'JARVIS',caption:'Master Orchestrator',face:'jarvis',activity:offline ? 'unknown' : data.jarvis_activity || 'unknown'}];
    for (const hire of data.employees || []) {
      const key = hire.name.toLowerCase().replace(/^jarvis\s+/,'');
      const face = originalFaces[key] || reserveFaces[reserve++ % reserveFaces.length];
      const assignments = assigned.filter(worker => worker.employee === hire.name);
      if (currentProject && !assignments.length) continue;
      people.push({...hire,caption:key === 'systems' ? 'Systems Engineering' : hire.role.split(/[.;]/)[0],
        face,activity:activity(assignments)});
    }
    if (currentProject) {
      for (const worker of assigned.filter(worker => !worker.employee)) {
        people.push({id:'worker:'+worker.id, workerId:worker.id, name:'Temporary worker',
          caption:worker.task || 'Delegated work', activity:activity([worker])});
      }
    }
    people.sort((a,b) => a.name.localeCompare(b.name));
    const next = JSON.stringify([currentProject?.id || '',people,assigned,offline]);
    if (signature === next) return;
    signature=next; team=people; jobs=assigned;
    const focused = map.contains(document.activeElement) ? document.activeElement : null;
    const members = node('ul');
    members.id = 'agentTeam';
    for (const person of team) {
      const item = node('li');
      item.append(portrait(person));
      members.append(item);
    }
    map.replaceChildren(members);
    const active = team.filter(person => person.activity==='active').length;
    el('agentsActivitySummary').textContent=offline ? 'Status unavailable' : team.length + (team.length===1?' agent':' agents') + ' · '+active+' running now';
    select(selectedId);
    if (focused) [...map.querySelectorAll('button')].find(button => button.dataset.agentId === focused.dataset.agentId &&
      button.className === focused.className)?.focus({preventScroll:true});
  }
  let lastData = null;
  let loadedScope = null;
  function schedule() {
    clearTimeout(timer);
    const mission = project()?.id || null;
    if (mission !== loadedScope) {
      loadedScope = mission;
      lastData = null; selectedId = null; signature = ''; jobs = []; team = [];
      map.replaceChildren();
      details.hidden = true;
      el('agentsActivitySummary').textContent = '';
      el('agentsNotice').textContent = '';
    }
    el('agentsHeading').textContent = mission ? 'Project agents' : 'Agents';
    const version=++generation;
    if (!visible() || !state.version) return;
    async function refresh() {
      try {
        const result=await api('team'+(mission?'?mission_id='+mission:''));
        if (generation!==version || !visible()) return;
        lastData=result; el('agentsNotice').textContent=result.activity_notice || ''; render(result);
      } catch(error) {
        if (generation!==version || !visible()) return;
        el('agentsNotice').textContent=error.message;
        if (lastData) render(lastData,true);
      }
      if (generation===version && visible()) timer=setTimeout(refresh,2200);
    }
    refresh();
  }
  window.addEventListener('jarvis-panels-changed',schedule);
  document.addEventListener('visibilitychange',schedule);
  schedule();
})();
