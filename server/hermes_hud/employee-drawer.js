'use strict';

(() => {
  const jarvisId = 'jarvis';
  const states = {idle:'Idle', active:'Running', queued:'Queued', waiting:'Waiting', unknown:'Unknown'};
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

  function project() { return state.view === 'chat' ? state.project : null; }
  function visible() { return !document.hidden && document.body.dataset.rightPanel === 'open' && !el('unlock').open; }
  function matches(agent, worker) { return agent.id === jarvisId || agent.name === worker.employee; }
  function lastCommand(worker) {
    const c = worker?.last_command;
    if (!c) return '';
    const arg = c.target || (c.path === '.' || c.path === '/' ? '' : c.path);
    return [c.command,arg].filter(Boolean).join(' ') + (c.exit_code == null ? '' : ' · Exit ' + c.exit_code);
  }
  function activityButton(agent) {
    const trigger = button('>_', () => {
      const ids = agent.id === jarvisId ? null : () => new Set(jobs.filter(w => matches(agent,w)).map(w => w.id));
      return showLabActivity(ids,agent.name);
    },'agent-terminal-open');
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
    const img = node('img',null,'agent-portrait');
    img.alt = ''; img.width = 240; img.height = 240;
    img.onerror = () => { img.hidden = true; };
    img.src = '/hud/portraits/' + agent.face + '.webp';
    frame.append(initials,img,node('span',states[agent.activity],'agent-activity'));
    card.append(frame,node('span',agent.name,'agent-name'),node('span',agent.caption,'agent-specialization'));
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
    details.append(block('Current work',current),block('Last activity',lastCommand(last) || last?.task || 'No recorded activity yet.'));
    if (tasks.length) {
      const group = node('details',null,'agent-group');
      group.open = !!expanded;
      group.append(node('summary','Assignments'));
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
    const assigned = data.workers || [];
    let reserve = 0;
    const people = [{id:jarvisId,name:'JARVIS',caption:'Master Orchestrator',face:'jarvis',activity:offline ? 'unknown' : data.jarvis_activity || 'unknown'}];
    for (const hire of data.employees || []) {
      const key = hire.name.toLowerCase().replace(/^jarvis\s+/,'');
      const face = originalFaces[key] || reserveFaces[reserve++ % reserveFaces.length];
      const activity = offline ? 'unknown' : assigned.some(w => w.employee===hire.name && w.active) ? 'active' : 'idle';
      people.push({...hire,role:hire.role,caption:key === 'systems' ? 'Systems Engineering' : hire.role.split(/[.;]/)[0],face,activity});
    }
    const next = JSON.stringify([project()?.id || '',people,assigned]);
    if (signature === next) return;
    signature=next; team=people; jobs=assigned;
    const focused = document.activeElement.closest?.('.agent-station')?.dataset.agentId;
    const leader = node('div'); leader.id='agentLeader'; leader.append(portrait(team[0]));
    map.replaceChildren(leader);
    if (team.length>1) {
      const members=node('ul'); members.id='agentTeam'; members.setAttribute('aria-label','Team members');
      for (const person of team.slice(1)) { const item=node('li');item.append(portrait(person));members.append(item); }
      map.append(members);
    }
    el('agentsHeading').textContent=project() ? 'Project agents' : 'Agents';
    const active = team.filter(person => person.activity==='active').length;
    el('agentsActivitySummary').textContent=offline ? 'Status unavailable' : team.length + (team.length===1?' agent':' agents') + ' · '+active+' running now';
    select(selectedId);
    if (focused) Array.from(map.querySelectorAll('.agent-station')).find(b => b.dataset.agentId===focused)?.focus({preventScroll:true});
  }
  let lastData = null;
  function schedule() {
    clearTimeout(timer);
    const version=++generation;
    if (!visible() || !state.view) return;
    async function refresh() {
      try {
        const p=project();
        const result=await api('team'+(p?'?mission_id='+p.id:''));
        if (generation!==version || !visible()) return;
        lastData=result; el('agentsNotice').textContent=''; render(result);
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
  window.addEventListener('jarvis-mode-changed',() => {
    lastData=null; selectedId=null; signature=''; jobs=[]; team=[];
    map.replaceChildren();details.hidden=true;el('agentsActivitySummary').textContent='';el('agentsNotice').textContent='';
    schedule();
  });
  document.addEventListener('visibilitychange',schedule);
  schedule();
})();
