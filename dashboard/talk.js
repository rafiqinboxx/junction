'use strict';

let talkBusy = false;
let retryRequest;

function talkStatus(text, state = '') {
  const line = $('talk-result');
  line.hidden = !text;
  line.textContent = text || '';
  line.dataset.state = state;
}

function syncComposerDraft() {
  $('quick-update').classList.toggle('has-draft', Boolean($('talk-input').value.trim()));
}
$('talk-input').addEventListener('input', syncComposerDraft);
syncComposerDraft();

function showTiming(route, timing, elapsed) {
  const details = $('talk-trace');
  details.hidden = !route || !timing;
  if (details.hidden) return;
  const label = route.system.replace('_', ' ');
  const tools = timing.tools || [];
  const toolTime = Math.round(tools.reduce((sum, tool) => sum + tool.ms, 0));
  $('talk-timing').textContent = [
    `${route.operation} · ${label} · ${route.target_label || route.item || ""}${route.when ? " · " + route.when : ""}`,
    `Routing ${timing.routing_ms} ms`,
    timing.classification_ms ? `Tool-free interpretation ${timing.classification_ms} ms` : '',
    timing.chat_history_ms !== undefined ? `Chat context ${timing.chat_history_ms} ms` : '',
    timing.action_ms !== undefined ? `Action ${timing.action_ms} ms` : '',
    timing.connector_runner_ms !== undefined ? `Connector runner ${timing.connector_runner_ms} ms` : '',
    tools.length ? `Connector calls ${toolTime} ms (${tools.map(tool => tool.name.split('.').at(-1)).join(', ')})` : 'No connector calls',
    `Browser ${Math.round(elapsed)} ms`,
  ].filter(Boolean).join(' · ');
}

const sourceClock = new Intl.DateTimeFormat('en-IN', {timeZone: timezone, day:'numeric', month:'short',
  year:'numeric', hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23'});

function sourceTime(value) {
  return value ? sourceClock.format(new Date(value)) + ' IST' : 'No successful check recorded';
}

function sourceAge(seconds) {
  if (seconds == null) return 'No saved data';
  if (seconds < 60) return seconds + ' seconds old';
  if (seconds < 3600) return Math.floor(seconds / 60) + ' minutes old';
  if (seconds < 86400) return Math.floor(seconds / 3600) + ' hours old';
  return Math.floor(seconds / 86400) + ' days old';
}

function recommendationControls(editable) {
  return `<div class="row recommendation-actions">
    <button type="button" class="primary" data-plan-action="today">Add to Today</button>
    <button type="button" class="outline" data-plan-action="book">Book time</button>
    ${editable ? '<button type="button" class="text-button" data-plan-action="edit">Edit title</button>' : ''}
    <button type="button" class="text-button" data-plan-action="dismiss">Dismiss</button>
  </div>
  <div class="row recommendation-actions" data-plan-time hidden><label>Start in IST <input type="datetime-local" step="60"></label>
    <button type="button" class="outline" data-plan-action="confirm-time">Confirm booking</button></div>
  ${editable ? `<div class="row recommendation-actions" data-plan-edit hidden><label>Proposal title <input type="text" maxlength="180"></label>
    <button type="button" class="outline" data-plan-action="save-title">Save title</button></div>` : ''}
  <p class="small muted" data-plan-feedback role="status"></p>`;
}

function dayPlanMarkup(plan, compact = false) {
  const checks = plan.sources.filter(source => ['ChatGPT recent chats (Edge)', 'Gmail', 'Google Calendar'].includes(source.name)).map(source => {
    if (source.status === 'captured') return `<li><strong>Captured chats · ${source.count}</strong>
      <p class="muted small">${esc(source.issue)}</p>
      ${source.last_capture ? `<p class="muted small">Last captured ${esc(sourceTime(source.last_capture))}</p>` : ''}</li>`;
    const label = {refreshed:'Refreshed', cached:'Using saved data', unavailable:'Unavailable'}[source.status];
    return `<li><strong>${esc(source.name)} · ${label}</strong>
      <p class="muted small">${esc(source.issue)}</p>
      ${source.coverage ? `<p class="muted small">${esc(source.coverage)}</p>` : ''}
      <p class="muted small">${source.last_successful_check
        ? 'Last successful check ' + esc(sourceTime(source.last_successful_check)) + ' · ' + esc(sourceAge(Math.max(0, Math.floor((Date.now() - Date.parse(source.last_successful_check)) / 1000))))
        : 'No successful check recorded'}</p></li>`;
  }).join('');
  const priorities = plan.priorities.filter(item => !item.dismissed && (item.preview || work.tasks[item.task_id]?.status === 'pending')).map(item => {
    const proof = item.source;
    const url = safeSource(proof.url, 'mail.google.com') || safeSource(proof.url, 'chatgpt.com');
    const title = url ? `<a href="${url}" target="_blank" rel="noopener noreferrer">${esc(proof.title)}</a>` : esc(proof.title);
    const booked = work.day.links[item.task_id];
    const future = booked && !booked.cancelled && !booked.expired;
    return `<li class="dialog-item" data-recommendation="${esc(item.task_id)}" ${item.proposal_id ? `data-proposal-id="${esc(item.proposal_id)}"` : ''}><h3>${esc(item.title)}</h3>
      ${item.proposal_id && !item.proposal_saved ? `<p class="muted small">${item.proposal_kind === 'suggested_next_action' ? 'Suggested next action · not yet accepted' : 'Unfinished commitment · review'}</p>` : ''}
      <p><strong>First action</strong> ${esc(item.first_action)}</p>
      <details class="recommendation-detail"><summary>Why this?</summary><div>
      ${item.ranking_basis ? `<p class="muted small">Rank ${item.rank_position} · ${esc(item.ranking_basis)}</p>` : ''}
      <p class="muted small">${esc(item.why)}</p>
      ${item.instruction ? `<p class="muted small">Project instructions · ${esc(item.instruction)}</p>` : ''}
      <p class="muted small">${esc(proof.name)} · ${title}${proof.name === 'ChatGPT recent chats (Edge)' ? '' : ' · ' + esc(proof.timestamp_label || 'Source time') + ' ' + esc(sourceTime(proof.timestamp))}</p>
      ${proof.name === 'ChatGPT recent chats (Edge)' ? `<p class="muted small">Conversation update time ${proof.conversation_updated_at ? esc(sourceTime(proof.conversation_updated_at)) : 'unknown'} · Observed ${esc(sourceTime(proof.observed_at))}</p>` : ''}
      ${proof.quote ? `<blockquote class="saved-task-context">${esc(proof.quote)}</blockquote>` : ''}
      </div></details>
      <p class="slot">${future ? esc(when(booked.start)) + ' IST · Booked' : item.start && Date.parse(item.start) > Date.now()
        ? esc(slot(item)) + ' · Suggested' : 'Choose a time to book'}</p>
      ${recommendationControls(item.proposal_id && !item.proposal_saved)}</li>`;
  }).join('');
  const considered = plan.considered.map(item => `<li>${item.preview ? esc(item.title) : taskLink({id:item.task_id,title:item.title})}
      <p class="muted small">${esc(item.why)} · Source ${esc(sourceTime(item.source.timestamp))}</p></li>`).join('');
  const freshness = plan.sources.filter(s => ['ChatGPT recent chats (Edge)','Gmail','Google Calendar'].includes(s.name)).map(s => {
    const name = {'ChatGPT recent chats (Edge)':'Chats','Google Calendar':'Calendar'}[s.name] || s.name;
    return `<span><strong>${name}</strong> ${esc(s.last_successful_check ? sourceAge(Math.max(0,Math.floor((Date.now()-Date.parse(s.last_successful_check))/1000))) : 'unavailable')}${s.status !== 'refreshed' ? ' · saved/unavailable' : ''}</span>`;
  }).join('');
  return `<section class="day-plan-result" aria-label="Today’s refreshed plan">
    <div class="plan-source-freshness" aria-label="Sources used by this plan">${freshness}<span>Partial chat coverage</span></div>
    ${plan.extraction_status?.status === 'failed' ? `<p class="small">Latest action extraction failed. Using earlier prepared actions: ${esc(plan.extraction_status.error || '')}</p>` : ''}
    ${compact ? '' : `<p class="small muted">${esc(dayTitle(plan.date))}</p>`}
    ${plan.direction ? `<p class="small muted">${plan.direction_applied ? 'For this plan' : 'No matching task or supported direction'} · ${esc(plan.direction)}</p>` : ''}
    ${priorities ? `<ol class="day-priorities">${priorities}</ol>` : '<p class="muted">No open suggestions. Reviewed items stay out of your plan.</p>'}
    <details class="source-details"><summary>Sources · ${plan.partial ? 'Partial coverage' : 'Checked'}</summary><ul class="plan-sources">${checks}</ul></details>
    <details class="considered"><summary>Considered tasks · ${plan.considered.length}</summary>
      ${considered ? `<ul>${considered}</ul>` : '<p class="muted small">No eligible open tasks.</p>'}</details></section>`;
}

let displayedPlan;
let recommendationBusy = false;
let homePlanKey;
let homeJob;
let homeStarting = false;
let homePollId;
let lastCompletedPlan;
let quickPlanJobId;

function openRecommendationCount(plan) {
  return (plan?.priorities || []).filter(item => !item.dismissed && (item.preview || work.tasks[item.task_id]?.status === 'pending')).length;
}

function renderPlanProgress() {
  const running = homeStarting || homeJob?.status === 'running';
  const feedback = $('plan-feedback');
  const plan = work?.day_recommendation;
  const waiting = homeStarting || (running && !plan);
  const updated = work?.prepared_plan?.date === work?.next.date && plan && Date.parse(work.prepared_plan.generated_at) > Date.parse(plan.generated_at);
  $('show-updated-plan').hidden = !updated;
  $('refresh-day-plan').disabled = waiting;
  $('refresh-day-plan').textContent = homeStarting ? 'Opening plan…' : waiting ? 'Preparing context…' : 'Plan my day';
  $('refresh-day-plan').setAttribute('aria-busy', String(waiting));
  $('home-recommendations').setAttribute('aria-busy', String(waiting));
  $('home-plan-label').textContent = plan ? (plan.partial ? 'Partial context' : 'Prepared context') : running ? 'Preparing context' : 'Not planned yet';
  feedback.dataset.state = running ? 'running' : homeJob?.status || 'idle';
  if (running) feedback.textContent = (plan ? 'Plan ready · background: ' : '') + (homeJob?.progress || 'Starting refresh…');
  else if (updated) feedback.textContent = 'Updated plan ready';
  else if (homeJob?.status === 'failed' || homeJob?.status === 'interrupted') feedback.textContent = 'Refresh failed · saved plan retained';
  else if (homeJob?.status === 'complete' && plan) feedback.textContent = !openRecommendationCount(plan) ? 'No open suggestions' : plan.outcome?.kind === 'unchanged' ? 'Refreshed · same priorities' : `${openRecommendationCount(plan)} priorities ready`;
  else feedback.textContent = plan ? `${openRecommendationCount(plan)} priorities ready` : '';
  $('view-plan').hidden = !plan && !homeJob;
  const stages = [['chat','Read chats'],['google','Read Google'],['extracting','Extract actions'],['planning','Rank priorities'],['saving','Save plan']];
  $('read-progress').textContent = work?.chat_history?.last_successful_check ? `Chats read ${sourceTime(work.chat_history.last_successful_check)} · ${work.chat_history.latest_ids?.length || 0} conversations${work?.context_extraction_status?.status === 'running' ? ' · extracting actions' : ''}` : 'No successful automatic chat read yet.';
  const completed = new Set((homeJob?.stages || []).map(item => item.stage));
  $('plan-stages').hidden = !running;
  $('plan-stages').innerHTML = stages.map(([stage,label]) => `<li data-state="${stage === homeJob?.stage ? 'current' : completed.has(stage) ? 'done' : 'pending'}">${label}</li>`).join('');
  if (homeJob?.status === 'failed' || homeJob?.status === 'interrupted') {
    $('recommendation-status').textContent = (homeJob.result?.reply || homeJob.error || 'The refresh could not finish.') + ' Your previous saved plan remains below.';
  }
}

window.renderHomeRecommendations = () => {
  const plan = work?.day_recommendation;
  const key = JSON.stringify([plan, work?.day.links, Object.values(work?.tasks || {}).map(task => [task.id, task.status])]);
  if (key !== homePlanKey) {
    homePlanKey = key;
    $('home-recommendations').innerHTML = plan ? dayPlanMarkup(plan, true)
      : '<div class="plan-empty"><p>No day plan yet.</p><p class="muted">Use Plan my day to refresh your sources and choose what comes next.</p></div>';
    $('plan-generated').textContent = plan?.generated_at ? `Plan saved ${sourceTime(plan.generated_at)}${plan.prepared_at ? ' · context prepared '+sourceTime(plan.prepared_at) : ' · using saved source context'}` : plan ? 'Saved plan · refresh for current context' : '';
    $('recommendation-status').textContent = plan && !openRecommendationCount(plan) && plan.priorities.length ? 'All suggestions reviewed or completed.' : plan?.outcome?.summary || (plan ? `${openRecommendationCount(plan)} saved priorities. Refresh to check for changes.` : '');
  }
  renderPlanProgress();
};

async function watchPlanJob(initial) {
  if (homePollId === initial.id) return;
  homePollId = initial.id;
  let job = initial;
  try {
    while (job.status === 'running') {
      homeJob = job;
      renderPlanProgress();
      await new Promise(resolve => setTimeout(resolve, 700));
      job = (await request('/api/jobs/' + encodeURIComponent(job.id))).job;
    }
    homeJob = job;
    if (quickPlanJobId === job.id) talkStatus(job.result?.reply || job.error || 'Refresh finished.', job.status);
    sessionStorage.removeItem('jarvis-plan-request');
    await refreshWork();
    renderHomeRecommendations();
    renderPlanProgress();
    if (lastCompletedPlan !== job.id) {
      lastCompletedPlan = job.id;
      $('plan-feedback').dataset.fullRefreshMs = Math.round(Date.now() - Date.parse(job.created_at));
      if (!job.route?.background) $('day-plan-results').scrollIntoView({block:'nearest', behavior:matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'});
    }
  } catch (error) {
    $('plan-feedback').textContent = 'Connection lost · retry to resume';
    $('plan-feedback').dataset.state = 'failed';
    $('recommendation-status').textContent = error.message + ' Your saved plan is retained.';
    $('refresh-day-plan').disabled = false;
    $('refresh-day-plan').textContent = 'Resume refresh';
  } finally { homePollId = null; }
}
window.resumePlanJob = job => {
  if (!job || !work || (job.status !== 'running' && localDay(job.created_at) !== work.next.date)) return;
  homeJob = job;
  renderPlanProgress();
  if (job.status === 'running' && homePollId !== job.id) watchPlanJob(job);
};
$('home-recommendations').addEventListener('click', event => handleRecommendationAction(event, work.day_recommendation));
$('refresh-day-plan').addEventListener('click', refreshDayPlanFromHome);
$('show-updated-plan').addEventListener('click', showUpdatedPlan);
let openingPreparedPlan = false;
async function showUpdatedPlan() {
  if (openingPreparedPlan || !work?.prepared_plan) return;
  openingPreparedPlan = true;
  const button = $('show-updated-plan');
  button.disabled = true;
  try {
    const result = await request('/api/workday/prepared-plan', {plan_id:work.prepared_plan.id});
    takeWork(result);
    renderHomeRecommendations();
    $('recommendation-status').textContent = result.reply;
    $('day-plan-results').scrollIntoView({block:'nearest', behavior:'instant'});
  } catch (error) {
    await refreshWork();
    $('recommendation-status').textContent = error.message;
  } finally {
    openingPreparedPlan = false;
    button.disabled = false;
  }
}
async function refreshDayPlanFromHome() {
  if (homeStarting) return;
  homeStarting = true;
  homeJob = null;
  const began = performance.now();
  renderPlanProgress();
  requestAnimationFrame(() => { $('plan-feedback').dataset.ackMs = Math.round(performance.now() - began); });
  const id = work?.day_recommendation ? crypto.randomUUID() : sessionStorage.getItem('jarvis-plan-request') || crypto.randomUUID();
  sessionStorage.setItem('jarvis-plan-request', id);
  try {
    const result = await request('/api/workday/command', {text:'Plan my day', request_id:id});
    homeStarting = false;
    if (result.job) {
      sessionStorage.setItem('jarvis-plan-request', result.job.id);
      homeJob = result.job;
      await watchPlanJob(result.job);
    } else {
      if (result.work) takeWork(result);
      if (result.day_plan) {
        renderHomeRecommendations();
        $('day-plan-results').scrollIntoView({block:'nearest', behavior:'instant'});
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        const visibleMs = Math.round(performance.now() - began);
        $('plan-feedback').dataset.visiblePlanMs = visibleMs;
        window.jarvisPlanTiming = {clickToVisibleMs:visibleMs,serverPlanMs:result.timing?.visible_plan_ms,backgroundJobId:result.background_job?.id || null};
      }
      sessionStorage.removeItem('jarvis-plan-request');
      window.resumePlanJob(result.background_job);
      $('recommendation-status').textContent = result.reply || 'The request finished without a new plan.';
    }
  } catch (error) {
    homeStarting = false;
    $('plan-feedback').textContent = 'Could not start · retry';
    $('plan-feedback').dataset.state = 'failed';
    $('recommendation-status').textContent = error.message;
  } finally {
    homeStarting = false;
    if (!homeJob || homeJob.status !== 'running') $('refresh-day-plan').disabled = false;
  }
}

function renderTalkPlan(plan) {
  displayedPlan = plan;
  $('talk-plan').innerHTML = dayPlanMarkup(plan);
  $('talk-plan').hidden = false;
}

$('talk-plan').addEventListener('click', async event => {
  const batch = event.target.closest('[data-apply-batch]');
  if (batch) {
    batch.disabled = true;
    try {
      const result = await request('/api/workday/project-batch', {id:batch.dataset.applyBatch});
      takeWork(result);
      talkStatus(result.reply, 'complete');
      $('talk-plan').replaceChildren();
      $('talk-plan').hidden = true;
    } catch (error) {
      talkStatus(error.message, 'failed');
      batch.disabled = false;
    }
    return;
  }
  await handleRecommendationAction(event, displayedPlan);
});

async function handleRecommendationAction(event, plan) {
  const button = event.target.closest('[data-plan-action]');
  if (!button || recommendationBusy) return;
  const card = button.closest('[data-recommendation]');
  const taskId = card.dataset.recommendation;
  const proposalId = card.dataset.proposalId;
  const fromHome = Boolean(card.closest('#home-recommendations'));
  const item = plan ? plan.priorities.find(row => row.task_id === taskId)
    : work.chat_proposals.find(row => row.id === proposalId);
  if (!item) return;
  const operation = button.dataset.planAction;
  const start = card.querySelector('[data-plan-time] input');
  const title = card.querySelector('[data-plan-edit] input');
  const link = work.day.links[item.task_id || taskId];
  if (operation === 'edit') {
    card.querySelector('[data-plan-edit]').hidden = false;
    title.value = item.title;
    title.focus();
    return;
  }
  if (operation === 'book' && !(link && !link.expired && !link.cancelled) &&
      (!item.start || Date.parse(item.start) <= Date.now())) {
    card.querySelector('[data-plan-time]').hidden = false;
    start.focus();
    return;
  }
  const booking = ['book','confirm-time'].includes(operation);
  const editing = operation === 'save-title';
  const field = editing ? title : operation === 'confirm-time' ? start : null;
  if (field && !field.value.trim()) {
    field.focus();
    return;
  }
  recommendationBusy = true;
  for (const control of card.querySelectorAll('button')) control.disabled = true;
  const feedback = card.querySelector('[data-plan-feedback]');
  feedback.textContent = booking ? 'Checking Google Calendar and booking…' : 'Saving…';
  try {
    const path = proposalId ? '/api/workday/chat-proposal' : '/api/workday/recommendation';
    const result = await request(path, {plan_id:plan?.id, proposal_id:proposalId, task_id:taskId,
      action:booking ? 'book' : editing ? 'edit' : operation,
      start:operation === 'confirm-time' ? start.value : undefined, title:editing ? title.value.trim() : undefined});
    takeWork(result);
    if (fromHome) $('recommendation-status').textContent = result.reply;
    if (plan) {
      talkStatus(result.reply, result.status || 'complete');
      if (!fromHome) renderTalkPlan(work.day_recommendation);
    } else {
      $('chat-capture-feedback').textContent = result.reply;
    }
    if (result.status === 'failed' && proposalId) {
      const target = $(plan ? 'talk-plan' : 'chat-captures-list').querySelector(`[data-proposal-id="${proposalId}"] [data-plan-time]`);
      if (target) target.hidden = false;
    }
    if (result.calendar_block) {
      renderCalendarReceipt(result.calendar_receipt);
    }
  } catch (error) {
    feedback.textContent = error.message;
    if (fromHome) $('recommendation-status').textContent = error.message;
    feedback.dataset.state = 'failed';
    if (booking) card.querySelector('[data-plan-time]').hidden = false;
  } finally {
    recommendationBusy = false;
    for (const control of card.querySelectorAll('button')) control.disabled = false;
  }
}

async function finishRoutedJob(job) {
  while (job.status === 'running') {
    talkStatus(job.progress || 'Working on your request…', 'pending');
    await new Promise(resolve => setTimeout(resolve, 450));
    job = (await request('/api/jobs/' + encodeURIComponent(job.id))).job;
  }
  return {...job.result, route: job.route, timing: job.timing, status: job.status};
}

$('talk-button').addEventListener('click', () => {
  if (!work) return;
  $('quick-update').scrollIntoView({block:'nearest',behavior:'smooth'});
  $('talk-input').focus({preventScroll:true});
});

$('talk-form').addEventListener('submit', async event => {
  event.preventDefault();
  const input = $('talk-input');
  const text = input.value.trim();
  if (!text || talkBusy) return;
  talkBusy = true;
  displayedPlan = null;
  $('talk-send').disabled = true;
  $('save-quick-note').disabled = true;
  $('talk-plan').hidden = true;
  $('talk-plan').replaceChildren();
  $('talk-trace').hidden = true;
  talkStatus('Reading your request…', 'pending');
  const started = performance.now();
  const id = retryRequest?.text === text ? retryRequest.id : crypto.randomUUID();
  retryRequest = {text, id};
  try {
    let result = await request('/api/workday/command', {text, request_id: id});
    if (result.job?.route?.operation === 'refresh_plan') {
      quickPlanJobId = result.job.id;
      resumePlanJob(result.job);
      input.value = '';
      retryRequest = null;
      talkStatus('Plan refresh started · progress and results are in Your day plan.', 'pending');
      return;
    }
    if (result.job) {
      result = await finishRoutedJob(result.job);
      await refreshWork();
    } else if (result.work) {
      takeWork(result);
    }
    if (result.status !== 'interrupted') retryRequest = null;
    if (['complete', 'clarification'].includes(result.status) && input.value.trim() === text) input.value = '';
    talkStatus(result.reply || 'Jarvis could not verify the outcome.', result.status);
    showTiming(result.route, result.timing, performance.now() - started);
    const calendar = result.calendar_block;
    if (calendar) {
      renderCalendarReceipt(result.calendar_receipt);
    }
    if (result.day_plan) {
      work.day_recommendation = result.day_plan;
      renderHomeRecommendations();
      $('day-plan-results').scrollIntoView({block:'nearest',behavior:'smooth'});
      window.resumePlanJob(result.background_job);
    } else if (result.batch) {
      $('talk-plan').innerHTML = `<section class="dialog-item"><h3>${esc(result.batch.project)}</h3>
        <ul class="compact-list">${result.batch.rows.map(row => `<li>${esc(row.title)}
          <small>${row.existing ? 'Already saved · ' + esc(row.existing) : 'Add to Today'}</small></li>`).join('')}</ul>
        <button type="button" class="primary" data-apply-batch="${esc(result.batch.id)}">Save tasks</button></section>`;
      $('talk-plan').hidden = false;
    } else if (result.work_plan) {
      $('talk-plan').innerHTML = tomorrowMarkup(result.work_plan, result.work_plan.tasks, false);
      for (const item of result.mail_context || []) {
        const source = safeSource(item.url, 'mail.google.com');
        if (source) $('talk-plan').insertAdjacentHTML('beforeend',
          `<div class="dialog-item"><a href="${source}" target="_blank" rel="noopener noreferrer">${esc(item.title)}</a><p>${esc(item.why)}</p><blockquote>${esc(item.quote)}</blockquote></div>`);
      }
      $('talk-plan').hidden = false;
    }
    input.focus({preventScroll:true});
  } catch (error) {
    talkStatus(error.message, 'failed');
  } finally {
    talkBusy = false;
    syncComposerDraft();
    $('talk-send').disabled = false;
    $('save-quick-note').disabled = false;
  }
});
document.addEventListener('keydown', event => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k' && !document.querySelector('dialog[open]')) {
    event.preventDefault();
    $('talk-button').click();
  }
});

$('save-quick-note').addEventListener('click', async () => {
  const input = $('talk-input');
  const text = input.value.trim();
  if (!text || talkBusy) { input.focus(); return; }
  talkBusy = true;
  $('talk-send').disabled = true;
  $('save-quick-note').disabled = true;
  talkStatus('Saving note…', 'pending');
  try {
    const data = await request('/api/workday/capture', {text});
    takeWork(data);
    if (input.value.trim() === text) input.value = '';
    talkStatus(data.reply, 'complete');
  } catch (error) { talkStatus(error.message, 'failed'); }
  finally { talkBusy = false; syncComposerDraft(); $('talk-send').disabled = false; $('save-quick-note').disabled = false; }
});
$('talk-input').addEventListener('keydown', event => {
  if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') { event.preventDefault(); $('talk-form').requestSubmit(); }
});
