'use strict';

const dateKey = new Intl.DateTimeFormat('en-CA', {timeZone: timezone, year:'numeric', month:'2-digit', day:'2-digit'});
const longDate = new Intl.DateTimeFormat('en-IN', {timeZone: timezone, weekday:'long', day:'numeric', month:'long', year:'numeric'});
let bucket = 'today';
let editTaskId;
let deferTaskId;
let contextTaskId;
let activeProject;
let projectRevision;
let captureDraft;
let captureDisplayKey;
let undoExpiry;

function updateDayClock() {
  const now = new Date();
  $('clock-main').textContent = clock(now);
  $('clock-main').dateTime = now.toISOString();
  $('clock-date').textContent = longDate.format(now) + ' · IST';
  const focus = work?.day.focus;
  const timer = $('focus-timer');
  if (!timer) return;
  const duration = Number(timer.dataset.duration);
  const elapsed = focus ? focus.elapsed_seconds + (focus.started_at
    ? Math.max(0, Math.floor((Date.now() - Date.parse(focus.started_at)) / 1000)) : 0) : 0;
  const left = Math.max(0, duration - elapsed);
  timer.textContent = focus ? [Math.floor(left / 60), left % 60].map(value => String(value).padStart(2, '0')).join(':')
    : Math.round(duration / 60) + ' min';
  $('focus-progress').value = Math.min(elapsed, duration);
  $('focus-progress').hidden = !focus;
  $('timer-caption').textContent = !focus ? 'focus block' : left ? 'remaining' : 'Focus time elapsed';
}
updateDayClock();
setInterval(updateDayClock, 1000);

function takeWork(data) {
  work = data.work;
  lastSnapshot = workSnapshot(work);
  renderWork();
}

function dayButton(label, action, id, style = 'outline') {
  return `<button type="button" class="${style}" data-day-action="${action}" data-id="${esc(id)}">${label}</button>`;
}

function localDay(value) {
  return value.length === 10 ? value : dateKey.format(new Date(value));
}

function dayTitle(day) {
  return longDate.format(new Date(day + 'T12:00:00+05:30'));
}

function safeSource(url, host) {
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'https:' && parsed.hostname === host ? esc(parsed.href) : '';
  } catch {
    return '';
  }
}

function renderToday(day) {
  const ids = bucket === 'today' ? day.queue : day[bucket];
  const urgent = new Set(day.urgent);
  const openMenu = $('today-queue').querySelector('.today-menu[open]')?.dataset.id;
  const finished = day.done.filter(id => work.tasks[id].completed_at && localDay(work.tasks[id].completed_at) === work.next.date);
  $('today-summary').textContent = `${finished.length} done · ${day.queue.length} remaining`;
  $('task-tab-date').hidden = bucket !== 'tomorrow';
  $('task-tab-date').textContent = dayTitle(work.tomorrow.date);
  const rows = ids.map(id => {
    const task = work.tasks[id];
    const index = day.queue.indexOf(id);
    const title = esc(task.title);
    const detail = task.status === 'waiting' ? 'Waiting' : '';
    return `<li class="today-item${id === day.current ? ' current' : ''}">
      <label class="task-check-label">
        <input class="task-check" type="checkbox" data-complete="${esc(id)}" aria-label="Mark ${title} done">
        <span class="task-copy"><span class="today-task-name" title="${title}">${title}</span>${detail ? `<small>${esc(detail)}</small>` : ''}</span>
        ${urgent.has(id) ? '<span class="urgent-marker" aria-label="Urgent" title="Urgent">!</span>' : ''}
      </label>
      <details class="today-menu" data-id="${esc(id)}" ${openMenu === id ? 'open' : ''}>
        <summary role="button" aria-label="Actions for ${title}">⋯</summary>
        <div class="menu">
          ${dayButton('Add context', 'context', id)}
          ${dayButton('Task details', 'inspect', id)}
          ${id !== day.current && bucket === 'today' ? dayButton('Start focus', 'start', id) : ''}
          ${bucket === 'today' && index > 0 ? dayButton('Move up', 'move-up', id) : ''}
          ${bucket === 'today' && index < day.queue.length - 1 ? dayButton('Move down', 'move-down', id) : ''}
          ${bucket === 'today' ? dayButton('Defer', 'defer', id) : dayButton('Bring to Today', 'restore', id)}
        </div>
      </details>
    </li>`;
  });
  $('today-queue').innerHTML = rows.length ? '<ul class="today-items">' + rows.join('') + '</ul>'
    : '<p class="panel-body muted small">No tasks in this list.</p>';
  if (location.pathname === '/completed') $('completed-task-list').innerHTML = day.done.length ? day.done.map(id =>
      `<div class="archive-row"><span aria-hidden="true" class="checked-mark">✓</span>${taskLink(work.tasks[id])}
        <small>${esc(when(work.tasks[id].completed_at || work.tasks[id].updated_at))}</small>
        ${dayButton('Restore', 'restore', id)}</div>`).join('') : '<p class="muted">No completed tasks.</p>';
  clearTimeout(undoExpiry);
  const undoLeft = day.undo ? 30000 - (Date.now() - Date.parse(day.undo.at)) : 0;
  $('complete-feedback').hidden = undoLeft <= 0;
  if (undoLeft > 0) undoExpiry = setTimeout(() => { $('complete-feedback').hidden = true; }, undoLeft);
  if (day.undo) $('complete-status').textContent = 'Done · ' + work.tasks[day.undo.task_id].title;
}

function renderFocus(day) {
  const task = work.tasks[day.current];
  const focus = day.focus;
  const next = work.tasks[day.next_task];
  const nextBlock = next && day.links[next.id];
  const block = task && day.links[task.id];
  const minutes = block && !block.cancelled && !block.expired
    ? Math.round((Date.parse(block.end) - Date.parse(block.start)) / 60000) : task?.minutes;
  $('focus-content').innerHTML = task ? `
    <div class="focus-main"><div class="focus-head"><h2 id="focus-title">${focus?.started_at ? 'In focus' : focus ? 'Paused' : 'Do next'}</h2>
      <span>${esc(work.projects?.[task.project_id]?.name || 'Unassigned')}</span></div>
      <h3 class="focus-title">${esc(task.title)}</h3><p class="focus-action"><span class="action-label">First action</span>${esc(task.first_action || task.reason)}</p>
      <p class="focus-why"><strong>Why now</strong> ${esc(day.why_now)}</p>
    </div>
    <div class="focus-lower">
      <div class="focus-controls">
        <div><span id="focus-timer" data-duration="${minutes * 60}"></span><span id="timer-caption"></span></div>
        <div class="row">${dayButton(focus?.started_at ? 'Pause' : focus ? 'Resume' : 'Start focus',
            focus?.started_at ? 'pause' : 'start', task.id, focus?.started_at ? 'outline' : 'primary')}
          ${dayButton('Done', 'complete', task.id, focus?.started_at ? 'primary' : 'outline')}</div>
      </div>
      <progress id="focus-progress" max="${minutes * 60}" value="0" aria-label="Focus progress"></progress>
      <div class="next-task"><div><p class="muted small">Up next</p>
        ${next ? `<h3>${esc(next.title)}</h3><p class="muted small">${nextBlock && !nextBlock.cancelled && !nextBlock.expired
          ? esc(when(nextBlock.start) + ' · ') : ''}${esc(next.first_action || '')}</p>` : '<p class="muted small">No other tasks in Today.</p>'}</div>
        ${next ? dayButton('View', 'inspect', next.id) : ''}</div>
    </div>` : '<div class="focus-main"><h2 id="focus-title">Current task</h2><p class="muted">Today is clear.</p></div>';
  updateDayClock();
  const alert = day.alerts[0];
  const interrupt = $('work-interrupt');
  interrupt.hidden = !alert;
  if (alert) {
    const switchable = alert.deadline && day.current !== alert.task_id;
    interrupt.innerHTML = `<strong>${esc(alert.attention)}</strong><p>${esc(mailChange(alert))}</p><div class="row">
      ${switchable ? dayButton('Switch task', 'review-switch', alert.id, 'primary') : ''}
      ${dayButton(switchable ? 'Keep current' : 'Dismiss', 'review-keep', alert.id)}</div>`;
  }
}

function renderUpcomingCue() {
  const cue = $('upcoming-cue');
  const event = work.upcoming_event;
  cue.hidden = !event;
  if (!event) { cue.replaceChildren(); return; }
  cue.innerHTML = `<span class="cue-time">${esc(clock(event.start))}–${esc(clock(event.end))} IST</span><div><strong>${esc(event.title)}</strong><p>${esc(event.reason)}</p></div>`;
}

function renderCalendarReceipt(receipt = work?.calendar_receipt) {
  const panel = $('calendar-receipt');
  panel.hidden = !receipt || localStorage.getItem('jarvis-hidden-calendar-receipt') === receipt.id;
  if (panel.hidden) return;
  const block = receipt.block;
  let url = safeSource(block.url, 'calendar.google.com') || safeSource(block.url, 'www.google.com');
  // Google may return a link that opens the browser's other signed-in account.
  // Use the attested event/calendar IDs, including the complete calendar address.
  if (url && block.event_id && /^[\x20-\x7e]+@gmail\.com$/.test(block.calendar_id || '')) {
    const link = new URL('https://calendar.google.com/calendar/event');
    link.searchParams.set('eid', btoa(block.event_id + ' ' + block.calendar_id));
    link.searchParams.set('authuser', block.calendar_id);
    url = link.href;
  }
  panel.innerHTML = `<div><strong>${esc(block.title)}</strong><p>${esc(dayTitle(localDay(block.start)))} · ${esc(clock(block.start))}–${localDay(block.end) !== localDay(block.start) ? esc(dayTitle(localDay(block.end))) + ' ' : ''}${esc(clock(block.end))} IST</p><p class="muted small">${esc(block.kind === 'reminder' ? receipt.reply : 'Confirmed by Google Calendar')}</p>${url ? `<a href="${url}" target="_blank" rel="noopener noreferrer">Open in Google Calendar ↗</a>` : '<span>Google did not return an event link.</span>'}</div><button type="button" class="receipt-close" aria-label="Dismiss Calendar confirmation">×</button>`;
  panel.querySelector('button').addEventListener('click', () => {
    localStorage.setItem('jarvis-hidden-calendar-receipt',receipt.id);
    panel.hidden = true;
  });
}

function mailChange(mail) {
  if (!mail.deadline) return mail.reason;
  const {before, after} = mail.deadline;
  const display = point => date(point.date) + (point.time ? ' at ' + point.time + ' IST' : '');
  return `Due ${display(after)}, moved up from ${display(before)}.`;
}

function renderActivity(day) {
  const inbox = work.updates || {items:[],unread_count:0};
  $('updates-count').textContent = inbox.unread_count;
  $('open-activity').setAttribute('aria-label', `Updates, ${inbox.unread_count} unread actionable updates`);
  $('activity-list').innerHTML = inbox.items.length ? inbox.items.map(update => {
    const host = update.source === 'Gmail' ? 'mail.google.com' : 'calendar.google.com';
    const url = safeSource(update.url, host) || safeSource(update.url,'www.google.com');
    const task = update.task_id && work.tasks[update.task_id];
    return `<article class="activity-row" data-unread="${update.unread}"><span class="activity-icon" aria-hidden="true">${update.source === 'Gmail' ? '↗' : '▤'}</span>
      <div><strong>${url ? `<a href="${url}" target="_blank" rel="noopener noreferrer">${esc(update.title)}</a>` : esc(update.title)}</strong>
      <p>${esc(update.reason)}</p><p class="update-effect"><strong>Effect</strong> ${esc(update.effect)}</p>
      ${task ? taskLink(task) : ''}<p class="muted small">${update.source} · ${update.source === 'Gmail' ? 'Received' : 'Observed'} ${esc(when(update.at))} IST</p>
      ${update.decision_required ? '<p class="notice">A deadline decision is waiting. Review the alert on your current task.</p>' : ''}</div></article>`;
  }).join('') : '<p class="muted">No new actionable updates.</p>';
  $('activity-status').textContent = `${inbox.unread_count} unread. Reviewing updates does not switch your current task.`;
  $('mark-updates-read').hidden = !inbox.unread_count;
}
$('mark-updates-read').addEventListener('click', async () => {
  const button = $('mark-updates-read');
  button.disabled = true;
  try { takeWork(await request('/api/workday/updates/read', {ids:work.updates.items.filter(item => item.unread).map(item => item.id)})); }
  catch (error) { $('activity-status').textContent = error.message; }
  finally { button.disabled = false; }
});

function renderCaptures(day) {
  const notes = day.captures.map(note => `<article class="note-card"><p class="saved-task-context">${esc(note.text)}</p>
    <div class="row"><small class="muted">${esc(when(note.at))}</small>${note.task_id && work.tasks[note.task_id] ? taskLink(work.tasks[note.task_id])
      : dayButton('Turn into task','convert',note.id)}${dayButton('Delete','delete-note',note.id,'text-button')}</div></article>`);
  $('note-undo').innerHTML = day.capture_undo.map(note => `<div class="complete-feedback"><span>Note deleted</span>
    ${dayButton('Undo','undo-note',note.id)}</div>`).join('');
  if (day.scratchpad.text) notes.push(`<article class="dialog-item"><h3>Saved scratchpad</h3><p class="saved-task-context">${esc(day.scratchpad.text)}</p></article>`);
  $('captures-list').innerHTML = notes.join('') || '<p class="muted">No quick notes yet.</p>';
}

function renderActive() { /* Projects have one navigation location in the header. */ }

function renderProject() {
  const project=work.projects?.[activeProject];
  $('project-view-title').textContent=project?.name || 'Projects';
  $('project-view').hidden=!project;
  $('project-picker').hidden=Boolean(project);
  $('project-create-form').hidden=Boolean(project);
  $('project-matches').hidden=Boolean(project);
  if (!project) {
    $('project-picker').innerHTML=Object.values(work.projects || {}).map(p=>`<button type="button" class="project-row" data-project="${esc(p.id)}"><strong>${esc(p.name)}</strong><span>${Object.values(work.tasks).filter(t=>t.project_id===p.id && t.status==='pending').length} open</span></button>`).join('') || '<p class="muted">No projects yet. Add one here or tell Jarvis.</p>';
    $('project-matches').innerHTML=(work.project_match_suggestions || []).map(match=>`<article class="dialog-item"><h3>Review project match</h3><p>${esc(match.title)}</p><p class="muted small">${esc(match.reason)}</p><blockquote>${esc(match.quote)}</blockquote><select aria-label="Project for ${esc(match.title)}" data-match-select="${esc(match.id)}">${match.project_ids.map(id=>`<option value="${esc(id)}">${esc(work.projects[id]?.name || '')}</option>`).join('')}</select><button type="button" class="outline" data-match="${esc(match.id)}">Link source</button><button type="button" class="text-button" data-match-dismiss="${esc(match.id)}">Dismiss match</button></article>`).join('');
    return;
  }
  const tasks=Object.values(work.tasks).filter(t=>t.project_id===project.id && !['deleted','done'].includes(t.status));
  $('project-pending').innerHTML=tasks.length ? '<ul class="compact-list">'+tasks.map(task=>`<li>${taskLink(task)} <small>${esc(task.status)}</small></li>`).join('')+'</ul>' : '<p class="muted small">No pending tasks in this project.</p>';
}
function openProject(id) {
  activeProject=id;
  const project=work.projects?.[id];
  projectRevision=project?.updated_at;
  $('project-name').value=project?.name || '';
  $('project-instructions').value=project?.instructions || '';
  $('project-feedback').textContent='';
  renderProject();
  openDialog('project-dialog');
}

function renderChatCaptures() {
  const key = JSON.stringify([work.captured_chats, work.chat_proposals, work.day.links]);
  if (key === captureDisplayKey) return;
  captureDisplayKey = key;
  $('chat-captures-list').innerHTML = work.captured_chats.map(chat => `<article class="note-card">
    <a href="${safeSource(chat.url, 'chatgpt.com')}" target="_blank" rel="noopener noreferrer">${esc(chat.title)}</a>
    <p class="muted small">${chat.excerpt_count} ${chat.excerpt_count === 1 ? 'excerpt' : 'excerpts'} · Last captured ${esc(sourceTime(chat.last_captured_at))}</p>
    ${work.chat_proposals.filter(item => item.chat_id === chat.id).map(item =>
      `<section class="dialog-item" data-recommendation="${esc(item.id)}" data-proposal-id="${esc(item.id)}">
        <h3>${esc(item.title)}</h3>
        <p class="muted small">${item.approved_task_id ? 'Task saved' : 'Proposed commitment'} · Captured ${esc(sourceTime(item.source.timestamp))}</p>
        <blockquote class="saved-task-context">${esc(item.source.quote)}</blockquote>
        ${recommendationControls(!item.approved_task_id)}
      </section>`).join('')}
    </article>`).join('') || '<p class="muted small">No captured chats yet.</p>';
}

function sendSelectionToJarvis(base) {
  if (!/^(chatgpt\.com|chat\.openai\.com)$/.test(location.hostname) || !/\/c\/[a-f0-9-]{36}\/?$/i.test(location.pathname)) {
    alert('Open an individual ChatGPT conversation first.');
    return;
  }
  const selection = getSelection();
  const text = selection.toString().trim();
  if (!text || text.length > 12000) {
    alert('Select 1–12,000 characters of work text first.');
    return;
  }
  const fromRole = node => (node?.nodeType === 1 ? node : node?.parentElement)
    ?.closest('[data-message-author-role]')?.getAttribute('data-message-author-role');
  const first = fromRole(selection.anchorNode), last = fromRole(selection.focusNode);
  const author = first && last && first !== last ? 'mixed' : first || last;
  const capture = {url: location.origin + location.pathname, title: document.title.slice(0,180), text, author};
  window.open(base + '#send-chat=' + encodeURIComponent(JSON.stringify(capture)), '_blank', 'noopener,noreferrer');
}

function reviewChatCapture() {
  const prefix = '#send-chat=';
  if (!location.hash.startsWith(prefix)) return;
  let draft;
  try { draft = JSON.parse(decodeURIComponent(location.hash.slice(prefix.length))); } catch { return; }
  history.replaceState(null, '', location.pathname);
  if (typeof draft?.text !== 'string' || typeof draft.url !== 'string' || !safeSource(draft.url, 'chatgpt.com') &&
      !safeSource(draft.url, 'chat.openai.com')) return;
  captureDraft = draft;
  $('chat-capture-label').textContent = typeof draft.title === 'string' ? draft.title.slice(0,180) : 'ChatGPT conversation';
  $('chat-excerpt').value = draft.text;
  $('chat-capture-form').hidden = false;
  openDialog('chat-captures-dialog');
}

window.renderWorkday = () => {
  if (!work?.day) return;
  renderToday(work.day);
  renderFocus(work.day);
  renderUpcomingCue();
  renderCalendarReceipt();
  renderCaptures(work.day);
  const undo=work.deletion_undo;
  $('delete-undo').hidden=!undo?.task_id;
  $('delete-undo').innerHTML=undo?.task_id ? '<button type="button" class="outline" id="undo-delete-task">Undo task deletion</button>' : '';
  if (undo?.task_id) $('undo-delete-task').addEventListener('click',async()=>{
    try{const data=await request('/api/workday/task',{action:'undo_delete',...undo});takeWork(data);talkStatus(data.reply,'complete');}catch(error){talkStatus(error.message,'failed');}
  });
  renderActivity(work.day);
  renderActive(work.day);
  renderChatCaptures();
  window.renderHomeRecommendations?.();
  if ($('project-dialog').open) renderProject();
};

window.setDayTaskControls = task => {
  const index = work.day.queue.indexOf(task.id);
  const actions = [dayButton('Edit','edit',task.id), dayButton('Add context','context',task.id)];
  if (index >= 0) actions.push(dayButton('Defer','defer',task.id));
  else actions.push(dayButton('Bring to Today','restore',task.id));
  $('day-task-actions').innerHTML = actions.join('');
};

function editDayTask(task) {
  editTaskId = task?.id;
  $('edit-task-title').textContent = task ? 'Edit task' : 'Add to ' + (bucket === 'tomorrow' ? dayTitle(work.tomorrow.date)
    : bucket === 'backlog' ? 'Backlog' : 'Today');
  $('task-name').value = task?.title || '';
  $('task-project').value = task?.project || '';
  $('task-first').value = task?.first_action || '';
  $('task-urgent').checked = task?.urgency === 'high';
  $('edit-task-feedback').textContent = '';
  openDialog('edit-task-dialog');
  $('task-name').focus();
}

async function taskAction(body) {
  const data = await request('/api/workday/task', body);
  takeWork(data);
  $('day-feedback').textContent = body.action === 'complete' ? '' : data.reply;
  if (body.action === 'complete' && !$('complete-feedback').hidden) $('undo-task').focus({preventScroll:true});
}

async function calendarRequest(taskId) {
  talkStatus('Checking Google Calendar and booking…', 'pending');
  try {
    const data = await request('/api/workday/book', {task_id:taskId});
    takeWork(data);
    talkStatus(data.reply, 'complete');
    renderCalendarReceipt(data.calendar_receipt);
  } catch (error) { talkStatus(error.message, 'failed'); }
}

$('add-task').addEventListener('click', () => editDayTask());
$('open-captures').addEventListener('click', () => openDialog('captures-dialog'));
$('open-activity').addEventListener('click', () => openDialog('activity-dialog'));
$('open-projects').addEventListener('click', () => { if (work) openProject(); });
$('open-chat-captures').addEventListener('click', () => openDialog('chat-captures-dialog'));
$('chat-captures-list').addEventListener('click', event => handleRecommendationAction(event));
$('copy-capture-bookmark').addEventListener('click', async () => {
  const code = 'javascript:(' + sendSelectionToJarvis.toString().replace(/\n\s*/g,' ') + ')(' + JSON.stringify(location.origin + '/') + ')';
  try {
    await navigator.clipboard.writeText(code);
    $('bookmark-status').textContent = 'Copied. In Edge Favorites, add a favorite named Send to Jarvis and paste this as its URL.';
  } catch {
    $('bookmark-status').textContent = 'Edge couldn’t copy the bookmark address.';
  }
});
$('chat-capture-form').addEventListener('submit', event => submitLocal(event, async () => {
  const data = await request('/api/workday/chat-capture',{...captureDraft, text:$('chat-excerpt').value,
    commitment:$('chat-commitment').value, project:$('chat-project').value});
  takeWork(data);
  $('chat-capture-feedback').textContent = data.reply;
}, 'chat-capture-feedback', () => {
  $('chat-capture-form').reset();
  $('chat-capture-form').hidden = true;
  captureDraft = null;
}));
$('project-instructions-form').addEventListener('submit', event => submitLocal(event, async () => {
  const data = await request('/api/workday/project',{project_id:activeProject,name:$('project-name').value, text:$('project-instructions').value, revision:projectRevision});
  takeWork(data);
  projectRevision = work.projects[activeProject]?.updated_at;
  $('project-feedback').textContent = data.reply;
}, 'project-feedback', () => {}));

if (location.pathname === '/completed') {
  $('workday').hidden = true;
  $('completed-page').hidden = false;
  document.title = 'Completed · Jarvis';
}
reviewChatCapture();
for (const tab of document.querySelectorAll('[data-bucket]')) tab.addEventListener('click', () => {
  bucket = tab.dataset.bucket;
  for (const item of document.querySelectorAll('[data-bucket]')) item.setAttribute('aria-pressed', String(item === tab));
  if (work) renderToday(work.day);
});
$('undo-task').addEventListener('click', async () => {
  const undo = work?.day.undo;
  if (!undo) return;
  $('undo-task').disabled = true;
  try {
    await taskAction({action:'undo', ...undo});
  } catch (error) {
    $('day-feedback').textContent = error.message;
    await refreshWork().catch(showError);
  } finally {
    $('undo-task').disabled = false;
  }
});

async function submitLocal(event, body, feedback, next) {
  event.preventDefault();
  const button = event.currentTarget.querySelector('[type="submit"]');
  button.disabled = true;
  try {
    await body();
    next();
  } catch (error) {
    $(feedback).textContent = error.message;
  } finally {
    button.disabled = false;
  }
}
$('edit-task-form').addEventListener('submit', event => submitLocal(event, () => taskAction({
  action:editTaskId ? 'edit' : 'add', task_id:editTaskId, bucket, title:$('task-name').value,
  project:$('task-project').value, first_action:$('task-first').value, urgent:$('task-urgent').checked,
}), 'edit-task-feedback', () => $('edit-task-dialog').close()));
$('task-context-form').addEventListener('submit', event => submitLocal(event, () => taskAction({
  action:'context', task_id:contextTaskId, context:$('task-context').value,
}), 'context-feedback', () => {
  $('task-context-dialog').close();
  if ($('task-dialog').open) showTask(contextTaskId);
}));
$('defer-form').addEventListener('submit', event => submitLocal(event, () => taskAction({
  action:'defer', task_id:deferTaskId, until:$('defer-date').value,
}), 'defer-feedback', () => {
  $('defer-dialog').close();
  if ($('task-dialog').open) $('task-dialog').close();
}));

document.addEventListener('change', async event => {
  const checkbox = event.target.closest('[data-complete]');
  if (!checkbox) return;
  checkbox.disabled = true;
  try {
    await taskAction({action:'complete', task_id:checkbox.dataset.complete});
  } catch (error) {
    checkbox.checked = false;
    $('day-feedback').textContent = error.message;
  } finally {
    checkbox.disabled = false;
  }
});

document.addEventListener('click', async event => {
  const rowMenu = event.target.closest('.today-menu');
  for (const menu of document.querySelectorAll('.today-menu[open]')) if (menu !== rowMenu) menu.open = false;
  const project = event.target.closest('[data-project]')?.dataset.project;
  if (project) openProject(project);
  const button = event.target.closest('[data-day-action]');
  if (!button || !work?.day) return;
  const {dayAction:action, id} = button.dataset;
  const task = work.tasks[id];
  if (rowMenu) rowMenu.open = false;
  if (action === 'inspect') return showTask(id);
  if (action === 'edit') return editDayTask(task);
  if (action === 'context') {
    contextTaskId = id;
    $('context-task-name').textContent = task.title;
    $('task-context').value = task.context || '';
    $('context-feedback').textContent = '';
    openDialog('task-context-dialog');
    $('task-context').focus();
    return;
  }
  if (action === 'defer') {
    deferTaskId = id;
    $('defer-task-name').textContent = task.title;
    $('defer-date').min = $('defer-date').value = work.tomorrow.date;
    $('defer-feedback').textContent = '';
    openDialog('defer-dialog');
    return;
  }
  button.disabled = true;
  try {
    if (action === 'book') await calendarRequest(id);
    else if (['convert','delete-note','undo-note'].includes(action)) {
      const data = await request('/api/workday/capture',{id, action:action.split('-')[0],
        at:work.day.capture_undo.find(note => note.id === id)?.at});
      takeWork(data);
      $('captures-feedback').textContent = data.reply;
    } else if (action.startsWith('review-')) {
      takeWork(await request('/api/workday/review-mail',{id, decision:action.slice(7)}));
    } else {
      await taskAction({action:action.startsWith('move-') ? 'move' : action, direction:action.split('-')[1], task_id:id});
      if (location.pathname === '/completed') $('completed-feedback').textContent = $('day-feedback').textContent;
      if ($('task-dialog').open) showTask(id);
    }
  } catch (error) {
    (['convert','delete-note','undo-note'].includes(action) ? $('captures-feedback') : $('task-dialog').open ? $('task-feedback')
      : location.pathname === '/completed' ? $('completed-feedback') : $('day-feedback')).textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

$('project-create-form').addEventListener('submit', event=>submitLocal(event,async()=>{
  const data=await request('/api/workday/project-create',{name:$('project-new-name').value});
  takeWork(data);$('project-create-feedback').textContent=data.reply;$('project-new-name').value='';
},'project-create-feedback'));
$('project-matches').addEventListener('click',async event=>{
  const button=event.target.closest('[data-match],[data-match-dismiss]');if(!button)return;
  const id=button.dataset.match || button.dataset.matchDismiss;
  const select=[...$('project-matches').querySelectorAll('select')].find(e=>e.dataset.matchSelect===id);
  try{takeWork(await request('/api/workday/project-match',{id,project_id:button.dataset.match ? select.value : null}));}catch(error){$('project-create-feedback').textContent=error.message;}
});

function renderFreshness() {
  if (!work) return;
  const sync=work.sync || {},chat=work.chat_history || {};
  const age=stamp=>{if(!stamp)return 'not checked';const seconds=Math.max(0,Math.floor((Date.now()-Date.parse(stamp))/1000));return seconds<60 ? `${seconds}s old` : seconds<3600 ? `${Math.floor(seconds/60)}m old` : `${Math.floor(seconds/3600)}h old`;};
  const sources=[['Chats',chat.last_successful_check,chat.issue,`${chat.latest_ids?.length || 0} read · partial coverage`],['Gmail',sync.gmail_checked_at,sync.issues?.gmail,'read-only'],['Calendar',sync.calendar_checked_at,sync.issues?.calendar,'availability']];
  $('source-freshness').innerHTML=sources.map(([name,stamp,error,scope])=>`<span class="freshness-item${error ? ' source-failed' : ''}"><strong>${name}</strong> ${esc(error ? 'check failed · '+(stamp ? 'saved '+age(stamp) : 'no saved data') : age(stamp))}<small>${esc(scope)}</small></span>`).join('');
  $('sync-status').textContent=sync.status==='checking' ? 'Google source check running' : chat.issue || sync.status==='partial' ? 'Some sources need attention' : 'Chat coverage is partial';
  if ($('reader-audit-dialog').open) renderReaderAudit();
}
function renderReaderAudit() {
  const sync=work.chat_history || {},rows=work.chat_read_audit || [];
  const extraction=work.context_extraction_status;
  $('reader-audit-content').innerHTML=`<p>${sync.issue ? esc(sync.issue) : `${rows.length} conversations discovered in Recents. Account-wide coverage remains partial.`}</p><p class="muted small">Last successful read: ${esc(sourceTime(sync.last_successful_check))}. Extraction: ${esc(extraction?.status || 'not run')}. Plan saved: ${esc(work.day_recommendation?.generated_at ? sourceTime(work.day_recommendation.generated_at) : 'not yet')}.</p>`+rows.map(row=>{
    const url=safeSource(row.url,'chatgpt.com');
    return `<article class="reader-audit-row"><h3>${url ? `<a href="${url}" target="_blank" rel="noopener noreferrer">${esc(row.title)}</a>` : esc(row.title)}</h3><p class="muted small">${row.message_count} messages in latest rendered window · ${row.indexed_message_count || row.message_count} indexed · Last read ${esc(sourceTime(row.observed_at))}<br>Source update: ${row.source_updated_at ? esc(sourceTime(row.source_updated_at)) : 'not exposed by ChatGPT'}</p>${row.latest_messages.map(message=>`<details><summary>Latest ${esc(message.author)} message read · ${esc(message.message_id)}</summary><blockquote>${esc(message.text)}</blockquote><p class="muted small">First observed ${esc(sourceTime(message.captured_at))} · source time ${message.source_updated_at ? esc(sourceTime(message.source_updated_at)) : 'unknown'}</p></details>`).join('')}<div class="audit-extraction">${(row.extraction?.resolutions || []).map(x=>`<p><strong>${esc(x.title)}</strong> · ${esc(x.state)}</p><blockquote>${esc(x.quote)}</blockquote><p class="muted small">${esc(x.reason)}</p>`).join('')}${row.extraction?.items?.length ? row.extraction.items.map(item=>`<p><strong>${esc(item.title)}</strong> · ${esc(item.kind.replaceAll('_',' '))}</p><blockquote>${esc(item.quote)}</blockquote><p class="muted small">${esc(item.why)}</p>`).join('') : `<p class="muted small">Omission: ${esc(row.extraction?.omission || 'No contextual extraction yet; explicit commitments may still be considered.')}</p>`}</div></article>`;
  }).join('');
}
$('open-reader-audit').addEventListener('click',()=>{renderReaderAudit();openDialog('reader-audit-dialog');});
setInterval(renderFreshness,30000);
