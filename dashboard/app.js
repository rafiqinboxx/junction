'use strict';

const $ = id => document.getElementById(id);
const htmlEntities = {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'};
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => htmlEntities[c]);
const timezone = 'Asia/Kolkata';
const dateFormat = new Intl.DateTimeFormat('en-IN', {timeZone: timezone, weekday: 'short', day: 'numeric', month: 'short'});
const timeFormat = new Intl.DateTimeFormat('en-GB', {timeZone: timezone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
const date = day => dateFormat.format(new Date(day + 'T12:00:00+05:30'));
const clock = value => timeFormat.format(new Date(value));
const when = value => dateFormat.format(new Date(value)) + ' · ' + clock(value);
const slot = block => block.start ? clock(block.start) + '–' + clock(block.end) + ' IST' : 'Time unverified';
const statuses = ['pending', 'waiting', 'done'];
const capitalize = text => text.charAt(0).toUpperCase() + text.slice(1);

let work;
let workspace;
let csrf;
let filter = 'all';
let selectedTask;
let selectedNote;
let proposal;
let checking = false;
let lastSnapshot;

function workSnapshot(value) {
  return JSON.stringify(value, (key, item) => key === 'focus_seconds' ? undefined : item);
}

async function request(path, body) {
  const response = await fetch(path, body === undefined ? {} : {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Jarvis-Token': csrf},
    body: JSON.stringify(body)
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'Jarvis could not finish the request.');
  return data;
}

function showError(error) {
  $('error-banner').textContent = error.message;
  $('error-banner').hidden = false;
}

function openDialog(id) {
  const menu = $('workspace-menu');
  const opener = menu.contains(document.activeElement) ? menu.querySelector('summary') : document.activeElement;
  const dialog = $(id);
  menu.open = false;
  if (dialog.open) return;
  dialog.addEventListener('close', () => {
    if (opener?.isConnected && !document.querySelector('dialog[open]')) opener.focus();
  }, {once: true});
  dialog.showModal();
}

function taskLink(task) {
  return '<button type="button" class="task-link" data-task="' + esc(task.id) + '">' + esc(task.title) + '</button>';
}

function statusBadge(status) {
  return '<span class="badge ' + esc(status) + '">' + esc(status) + '</span>';
}

function considered(plan, tasks, open) {
  const pending = plan.considered.map(item => ({...item, task: tasks[item.task_id]})).filter(item => item.task);
  const groups = [
    ['Pending', pending.map(({task, selected, reason}) => ({
      task, detail: (selected ? 'Ranked. ' : '') + reason
    }))],
    ['Waiting', plan.waiting.map(id => tasks[id]).filter(Boolean).map(task => ({task, detail: task.reason}))],
    ['Done', plan.done.map(id => tasks[id]).filter(Boolean).map(task => ({task, detail: task.reason}))]
  ];
  const count = groups.reduce((total, [, items]) => total + items.length, 0);
  return `<details class="considered" ${open ? 'open' : ''}><summary>What Jarvis considered · ${count} items</summary>
    ${groups.map(([label, items]) => `<div class="considered-group"><strong>${label} · ${items.length}</strong>
      ${items.length ? `<ul>${items.map(({task, detail}) => `<li>${taskLink(task)}<p class="muted small">${esc(detail)}</p></li>`).join('')}</ul>`
          : '<p class="muted small">None in the saved list.</p>'}</div>`).join('')}</details>`;
}

function tomorrowMarkup(plan, tasks, expanded = false) {
  const blocks = plan.blocks.filter(block => tasks[block.task_id]);
  let intro = '';
  if (!plan.calendar_checked) {
    intro = '<p class="panel-body muted small">Calendar availability is unverified. Tasks are ranked without booking a time.</p>';
  }
  const list = blocks.length ? `<ol class="rank-list">${blocks.map(block => {
    const task = tasks[block.task_id];
    return `<li><span class="rank">${String(block.rank).padStart(2, '0')}</span><div>
      ${taskLink(task)}<p class="slot">${slot(block)} · ${block.minutes} min</p>
      <p class="rank-why">${esc(block.why)}</p>
    </div></li>`;
  }).join('')}</ol>` : `<p class="panel-body muted">${plan.considered.length
    ? 'No pending item fits the checked hours.' : 'No actionable items in the saved inventory yet.'}</p>`;
  return intro + list + considered(plan, tasks, expanded);
}

function renderProjects() {
  const all = Object.values(work.tasks).filter(task => task.status !== "deleted");
  const projects = new Map();
  for (const task of all) {
    if (filter !== 'all' && task.status !== filter) continue;
    if (!projects.has(task.project)) projects.set(task.project, []);
    projects.get(task.project).push(task);
  }
  const rank = new Map(work.tomorrow.considered.map((item, i) => [item.task_id, i]));
  const sortScore = task => rank.get(task.id) ?? (task.status === 'waiting' ? 1000 : 2000);
  const groups = [...projects].sort((a,b) => Math.min(...a[1].map(sortScore)) - Math.min(...b[1].map(sortScore)));
  $('project-count').textContent = new Set(all.map(task => task.project)).size + ' workstreams';
  $('work-filters').innerHTML = ['all', ...statuses].map(key => `<button type="button" data-filter="${key}" aria-pressed="${key === filter}">
    ${capitalize(key)} ${key === 'all' ? all.length : all.filter(task => task.status === key).length}</button>`).join('');
  $('project-list').innerHTML = groups.length ? groups.map(([project, tasks]) => `<div class="project-section"><h3>${esc(project)}</h3>
    ${tasks.slice().sort((a,b) => sortScore(a)-sortScore(b)).map(task => `<div class="task-row">${taskLink(task)}${statusBadge(task.status)}</div>`).join('')}</div>`).join('')
    : '<p class="panel-body muted">No tasks in this view.</p>';
}

function renderChanges() {
  const expanded = $('changes-content').querySelector('details[open]');
  const list = items => '<ul class="change-list">' + items.map(change => `<li>
    <p class="change-meta">${esc(when(change.at))} · ${esc(change.old_status
      ? change.old_status === change.status ? 'Source updated' : capitalize(change.old_status) + ' → ' + change.status
      : 'Added · ' + change.status)}</p>
    ${taskLink({id: change.task_id, title: change.title})}<p>${esc(change.reason)}</p></li>`).join('') + '</ul>';
  const changes = work.changes;
  $('changes-content').innerHTML = changes.length ? list(changes.slice(0,4)) +
    (changes.length > 4 ? `<details class="considered more-changes" ${expanded ? 'open' : ''}><summary>Earlier updates</summary>${list(changes.slice(4))}</details>` : '')
    : '<p class="panel-body muted">Source updates will appear here as they change a task.</p>';
}

function renderWork() {
  const {sync} = work;
  $('local-date').textContent = date(work.next.date) + ' · IST';
  $('tomorrow-date').textContent = date(work.tomorrow.date);
  $('source-label').textContent = 'Connections';
  $('open-sources').dataset.state = sync.status || 'unknown';
  renderFreshness();
  $('refresh-work').disabled = checking || sync.status === 'checking';
  const expanded = $('tomorrow-content').querySelector('details[open]');
  $('tomorrow-content').innerHTML = tomorrowMarkup(work.tomorrow, work.tasks, Boolean(expanded));
  renderProjects();
  renderChanges();
  window.renderWorkday?.();
  if ($('sources-dialog').open) renderSources();
}

function renderSources() {
  const sync = work.sync;
  const chats = work.chat_history || {};
  const ago = at => at ? sourceAge(Math.max(0, Math.floor((Date.now() - Date.parse(at)) / 1000))) : '';
  const row = (name, icon, checked, issue, detail) => `<section class="connection-row">
    <span class="connection-icon" aria-hidden="true">${icon}</span><div><div class="connection-name"><h3>${name}</h3>
      <span class="connection-state ${issue || !checked ? 'needs-setup' : ''}">${issue ? 'Needs setup' : checked ? 'Connected' : 'Not connected'}</span></div>
      <p class="muted small">${checked ? 'Last checked ' + esc(when(checked)) + ' IST · ' + esc(ago(checked)) : 'No successful check yet'}</p>
      <details><summary>${issue ? 'How to reconnect' : 'Details'}</summary><p>${esc(issue || detail)}</p>
      ${issue ? `<p>${name === 'ChatGPT' ? 'Enable the Jarvis reader in the signed-in Edge profile.' : 'Connect ' + name + ' in the ChatGPT account used by the Jarvis runner, then check again.'}</p>` : ''}</details></div></section>`;
  $('source-list').innerHTML = row('ChatGPT', '✦', chats.last_successful_check,
    chats.issue || (!chats.paired ? 'The Edge reader is not paired.' : ''),
    `${chats.indexed_count || chats.conversations?.length || 0} conversations indexed locally. Recent chats refresh in the background. Account-wide coverage is partial; ChatGPT Memory is not connected. Source update times stay separate from observation times.`)
    + row('Gmail', '↗', sync.gmail_checked_at, sync.issues?.gmail, 'Read-only mail context. Only messages that change your work affect the plan.')
    + row('Calendar', '▤', sync.calendar_checked_at, sync.issues?.calendar, 'Google Calendar agenda, availability, and bookings you request. Saved events remain visible when a refresh fails.');
}

async function refreshWork() {
  const data = await request('/api/work');
  work = data.work;
  csrf = data.csrf;
  const snapshot = workSnapshot(work);
  if (snapshot !== lastSnapshot) {
    lastSnapshot = snapshot;
    renderWork();
  }
  window.resumePlanJob?.(data.plan_job);
}

async function readWorkspace() {
  const data = await request('/api/state');
  workspace = data.state;
  csrf = data.csrf;
  return data;
}

function showTask(id) {
  const task = work.tasks[id];
  if (!task) return;
  selectedTask = id;
  const evidence = task.evidence;
  const sourceUrl = evidence.url?.replace('https://mail.google.com/mail/u/#', 'https://mail.google.com/mail/u/0/#');
  const source = evidence.kind === 'gmail' && sourceUrl?.startsWith('https://mail.google.com/')
    ? `<a href="${esc(sourceUrl)}" target="_blank" rel="noopener noreferrer">Open Gmail message</a>`
    : evidence.kind === 'note' ? `<button type="button" class="outline" data-note="${esc(evidence.id)}">Open note</button>`
      : evidence.kind === 'chat_capture' && safeSource(evidence.url,'chatgpt.com')
        ? `<a href="${safeSource(evidence.url,'chatgpt.com')}" target="_blank" rel="noopener noreferrer">Open captured chat</a>` : '';
  $('task-title').textContent = task.title;
  $('task-detail').innerHTML = `<p class="project-name">${esc(task.project)}</p><p>${esc(task.reason)}</p>
    ${task.first_action && task.status === 'pending' ? `<p><strong>Start here.</strong> ${esc(task.first_action)}</p>` : ''}
    ${task.due_date ? `<p class="slot">Due ${esc(date(task.due_date))}${task.due_time ? ' at ' + esc(task.due_time) + ' IST' : ''}</p>` : ''}
    ${task.context ? `<div class="dialog-item"><h3>Your context</h3><p class="saved-task-context">${esc(task.context)}</p></div>` : ''}
    <div class="dialog-item"><p class="muted small">${esc({gmail:'Gmail', note:'Project note', manual:'Manual task', chat_capture:'Captured chats · Captured'}[evidence.kind])} · ${esc(when(evidence.at))} IST</p>
    <h3>${esc(evidence.title)}</h3>${evidence.quote ? '<blockquote>' + esc(evidence.quote) + '</blockquote>' : ''}${source}</div>`;
  $('task-status').value = task.status;
  $('task-feedback').textContent = '';
  window.setDayTaskControls?.(task);
  openDialog('task-dialog');
}

function renderConversation() {
  const messages = workspace.messages;
  const recent = messages.slice(-20);
  const plans = new Map(workspace.plans.map(plan => [plan.id, plan]));
  $('conversation-messages').innerHTML = recent.length ? recent.map(message => {
    const daily = message.work_plan;
    const plan = plans.get(message.plan_id);
    const blocks = daily ? `<div class="chat-plan"><p class="panel-body project-name">${esc(date(daily.date))} · IST</p>
      ${tomorrowMarkup(daily, daily.tasks, true)}</div>` : '';
    // Calendar review still uses the existing simulated single-block flow.
    const review = plan && plan.id === workspace.plans.at(-1)?.id && Date.parse(plan.start) > Date.now()
      ? '<button type="button" class="outline" data-review>Review calendar block</button>' : '';
    return `<div class="chat-line"><strong>${message.role === 'user' ? 'YOU' : 'JARVIS'}</strong>${esc(message.text)}${blocks}${review}</div>`;
  }).join('') : '<p class="muted">Ask Jarvis about your work from Talk to Jarvis.</p>';
  $('conversation-status').scrollIntoView({block: 'nearest'});
}

function editNote(note) {
  selectedNote = note?.id;
  $('note-id').value = note?.id || '';
  $('note-title').value = note?.title || '';
  $('note-text').value = note?.text || '';
  $('note-feedback').textContent = '';
  $('note-list').innerHTML = workspace.notes.map(n =>
    `<button type="button" class="outline" data-note-tab="${esc(n.id)}">${esc(n.title)}</button>`).join('');
}

async function showNotes(id) {
  await readWorkspace();
  const note = workspace.notes.find(n => n.id === (id || selectedNote));
  editNote(note);
  openDialog('notes-dialog');
}

async function readHistory() {
  await readWorkspace();
  const plans = workspace.plans.map(plan => ({title: plan.title, at: plan.created_at, time: when(plan.start) + ' IST', detail: plan.outcome}));
  for (const message of workspace.messages) {
    if (!message.work_plan) continue;
    const plan = message.work_plan;
    plans.push({title: 'Tomorrow · ' + date(plan.date), at: message.created_at,
      detail: plan.blocks.map(block => plan.tasks[block.task_id]?.title).filter(Boolean).join(' · ') || message.text});
  }
  $('history-content').innerHTML = plans.length ? plans.sort((a,b) => b.at.localeCompare(a.at)).map(plan =>
    `<div class="dialog-item"><h3>${esc(plan.title)}</h3><p class="muted small">${esc(plan.time || when(plan.at))}</p><p class="muted small">${esc(plan.detail)}</p></div>`).join('')
    : '<p class="muted">No saved plans yet.</p>';
  openDialog('history-dialog');
}

async function reviewCalendar() {
  const plan = workspace.plans.at(-1);
  ({proposal} = await request('/api/proposals', {plan_id: plan.id}));
  $('calendar-review').innerHTML = `<h3>${esc(proposal.title)}</h3><p class="slot">${esc(when(proposal.start))}–${clock(proposal.end)} IST</p>`;
  $('calendar-feedback').textContent = '';
  $('confirm-simulation').hidden = false;
  $('confirm-simulation').disabled = false;
  $('cancel-proposal').textContent = 'Back';
  openDialog('calendar-dialog');
}

async function cancelProposal() {
  if (proposal) await request('/api/proposals/cancel', {proposal_id: proposal.id});
  proposal = null;
  $('calendar-dialog').close();
}

$('refresh-work').addEventListener('click', async () => {
  if (checking) return;
  checking = true;
  $('refresh-work').disabled = true;
  $('sync-status').textContent = 'Checking Gmail and Calendar…';
  try {
    await request('/api/work/refresh', {});
  } catch (error) {
    showError(error);
  } finally {
    checking = false;
    await refreshWork().catch(showError);
    $('refresh-work').disabled = work?.sync.status === 'checking';
  }
});
$('open-sources').addEventListener('click', () => {
  if (!work) return;
  renderSources();
  openDialog('sources-dialog');
});
$('open-notes').addEventListener('click', () => showNotes().catch(showError));
$('open-history').addEventListener('click', () => readHistory().catch(showError));
$('open-conversation').addEventListener('click', async () => {
  try {
    await readWorkspace();
    openDialog('conversation-dialog');
    renderConversation();
  } catch (error) { showError(error); }
});
$('open-planning').addEventListener('click', () => { if (work) openDialog('planning-dialog'); });
$('new-note').addEventListener('click', () => { editNote(); $('note-title').focus(); });
$('note-form').addEventListener('submit', async event => {
  event.preventDefault();
  try {
    const {note} = await request('/api/notes', {id: $('note-id').value || undefined,
      title: $('note-title').value, text: $('note-text').value});
    await readWorkspace();
    editNote(note);
    $('note-feedback').textContent = 'Saved. Included in the next source check if it describes work.';
  } catch (error) {
    $('note-feedback').textContent = error.message;
  }
});
$('save-task').addEventListener('click', async () => {
  try {
    ({work} = await request('/api/work/status', {task_id: selectedTask, status: $('task-status').value}));
    lastSnapshot = workSnapshot(work);
    renderWork();
    $('task-feedback').textContent = 'Saved.';
  } catch (error) { $('task-feedback').textContent = error.message; }
});
$('confirm-simulation').addEventListener('click', async () => {
  if (!proposal) return;
  $('confirm-simulation').disabled = true;
  try {
    await request('/api/proposals/confirm-simulation', {proposal_id: proposal.id});
    proposal = null;
    $('confirm-simulation').hidden = true;
    $('cancel-proposal').textContent = 'Done';
    $('calendar-feedback').textContent = 'Simulation confirmed. No event was added to Google Calendar.';
  } catch (error) {
    $('calendar-feedback').textContent = error.message;
    $('confirm-simulation').disabled = false;
  }
});
for (const id of ['close-calendar', 'cancel-proposal']) {
  $(id).addEventListener('click', () => cancelProposal().catch(showError));
}
$('calendar-dialog').addEventListener('cancel', event => {
  event.preventDefault();
  cancelProposal().catch(showError);
});
document.addEventListener('click', event => {
  const menu = $('workspace-menu');
  if (!menu.contains(event.target)) menu.open = false;
  const target = event.target.closest('button');
  if (!target) return;
  if (target.dataset.close) $(target.dataset.close).close();
  if (target.dataset.task) showTask(target.dataset.task);
  if (target.dataset.filter) {
    filter = target.dataset.filter;
    renderProjects();
    $('work-filters').querySelector('[aria-pressed="true"]').focus();
  }
  if (target.dataset.note) showNotes(target.dataset.note).catch(showError);
  if (target.dataset.noteTab) editNote(workspace.notes.find(note => note.id === target.dataset.noteTab));
  if (target.hasAttribute('data-review')) reviewCalendar().catch(error => {
    $('talk-result').textContent = error.message;
    $('talk-result').hidden = false;
  });
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && $('workspace-menu').open) {
    $('workspace-menu').open = false;
    $('workspace-menu').querySelector('summary').focus();
  }
});
refreshWork().catch(showError);
setInterval(() => refreshWork().catch(showError), 20000);
