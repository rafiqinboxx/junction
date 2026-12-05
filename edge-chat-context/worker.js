/* All transfers stay between chatgpt.com's rendered DOM and loopback Jarvis.
 * No cookies, auth tokens, browser history permission, remote code, or telemetry. */
const BASE = 'http://127.0.0.1:8787';
chrome.storage.local.set({readerBuild:'0.4.1'});
const ORIGINS = ['https://chatgpt.com/*', 'http://127.0.0.1/*'];
let busy = false;
async function bounded(promise, milliseconds, message) {
  let timer;
  try {
    return await Promise.race([promise, new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(message)), milliseconds);
    })]);
  } finally { clearTimeout(timer); }
}
async function api(path, body, extra = {}) {
  const config = await chrome.storage.local.get(['bridgeKey']);
  const response = await fetch(BASE + '/api/chat-history/' + path, {
    method:body === undefined ? 'GET' : 'POST', cache:'no-store',
    headers:{'X-Jarvis-Extension':chrome.runtime.id, 'X-Jarvis-Bridge-Key':config.bridgeKey || '',
      ...(body === undefined ? {} : {'Content-Type':'application/json'}), ...extra},
    ...(body === undefined ? {} : {body:JSON.stringify(body)}), signal:AbortSignal.timeout(10000)
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || `Jarvis returned ${response.status}.`);
  return result;
}
async function tabReady(tabId, deadline) {
  const began = Date.now();
  while (Date.now() - began < 30000 && Date.now() < deadline) {
    const tab = await chrome.tabs.get(tabId);
    if (tab.url && !tab.url.startsWith('https://chatgpt.com/')) throw new Error('ChatGPT redirected away from the allowed site. Sign in in Edge first.');
    if (tab.status === 'complete') return;
    await new Promise(resolve => setTimeout(resolve, 400));
  }
  throw new Error('The background ChatGPT page did not load in time.');
}
async function read(tabId, operation, ident, deadline = Date.now()+60000, observeOnly = false) {
  const within = (promise, limit, message) => bounded(promise, Math.max(1, Math.min(limit, deadline-Date.now())), message);
  await chrome.storage.local.set({status:`ChatGPT source check · waiting for ${operation === 'discover' ? 'Home' : 'conversation'} to load`});
  await tabReady(tabId, deadline);
  if (operation === 'discover') {
    await chrome.storage.local.set({status:'ChatGPT source check · opening Home navigation'});
    // Activate only the named navigation control in the page's own event world.
    // No application state, credentials or private JavaScript objects are read.
    await within(chrome.scripting.executeScript({target:{tabId}, world:'MAIN', func:() => {
      const roots = [document];
      for (let index = 0; index < roots.length; index++) {
        for (const element of roots[index].querySelectorAll('*')) if (element.shadowRoot) roots.push(element.shadowRoot);
      }
      const controls = roots.flatMap(root => [...root.querySelectorAll('button,[role="button"]')]);
      const text = element => (element.getAttribute('aria-label') || element.textContent).trim();
      const hasSidebar = roots.some(root => [...root.querySelectorAll('a[href]')].some(link => /\/c\/[a-f0-9-]{36}/i.test(link.getAttribute('href'))));
      const home = controls.find(element => element.getClientRects().length && text(element) === 'Home');
      if (!hasSidebar && home) home.click();
    }}), 10000, 'ChatGPT navigation activation did not respond within 10 seconds.');
  }
  await chrome.storage.local.set({status:`ChatGPT source check · loading ${operation} reader`});
  await within(chrome.scripting.executeScript({target:{tabId}, files:['reader.js']}), 10000,
    'ChatGPT page-reader injection did not respond within 10 seconds.');
  await chrome.storage.local.set({status:`ChatGPT source check · ${operation === 'discover' ? 'reading Recents' : 'reading messages'}`});
  const results = await within(chrome.scripting.executeScript({target:{tabId}, func:async (op, id, observeOnly) => {
    try { return {value:await globalThis.JarvisChatReader[op](id,{observeOnly})}; }
    catch (error) { return {error:error.message}; }
  }, args:[operation, ident ?? null, observeOnly]}), 50000, `ChatGPT ${operation === 'discover' ? 'recent-chat navigation' : 'message read'} did not respond within 50 seconds.`);
  const result = results[0]?.result;
  if (!result || result.error) throw new Error(result?.error || 'The ChatGPT page reader returned no content.');
  return result.value;
}
async function closeOwned(tabId) {
  if (!tabId) return;
  try {
    const tab = await chrome.tabs.get(tabId);
    if (!tab.active && tab.url?.startsWith('https://chatgpt.com/')) await chrome.tabs.remove(tabId);
  } catch (_) { /* The user may already have closed the tab. */ }
}
async function discover(request) {
  let tab, recent = [], count = null, projectCoverage={pages_checked:[],pages_discovered:[],gaps:[]};
  const began = Date.now(), deadline = began+120000, stages = [], readErrors = [];
  const mark = async (stage, extra={}) => {
    const row={stage, elapsed_ms:Date.now()-began, ...extra}; stages.push(row);
    await api('progress', {request_id:request.id, ...row});
  };
  try {
    await chrome.storage.local.set({status:'Refreshing ChatGPT in the background…', lastError:''});
    const existing = await chrome.tabs.query({url:'https://chatgpt.com/*'});
    count = existing.filter(tab => /\/c\/[a-f0-9-]{36}(?:[/?#]|$)/i.test(tab.url || '')).length;
    // Always use an inactive owned tab in an existing browser window. Never
    // create, activate, minimize or refocus a window to complete a source read.
    const window = await chrome.windows.getLastFocused({windowTypes:['normal']});
    if (!window?.id) throw new Error('Open Edge with the connector enabled. Jarvis will not open a reader window.');
    tab = await chrome.tabs.create({windowId:window.id, url:'https://chatgpt.com/', active:false});
    if (!tab?.id) throw new Error('The background reader tab could not be created.');
    await chrome.storage.session.set({ownedTabId:tab.id, scanRequestId:request.id});
    await mark('discovery');
    try { recent = await read(tab.id, 'discover', null, Math.min(deadline,Date.now()+45000)); }
    catch (error) {
      if (/interacted|signed out|sign in|permission|cannot access|no tab with id/i.test(error.message)) throw error;
      stages.push({stage:'discovery_retry',error:error.message,elapsed_ms:Date.now()-began});
      if (Date.now()+15000 >= deadline) throw error;
      // Retry once in the same owned tab: no additional tabs or permission changes.
      await chrome.tabs.update(tab.id, {url:'https://chatgpt.com/'});
      try {recent = await read(tab.id, 'discover', null, Math.min(deadline,Date.now()+45000));}
      catch(retryError){projectCoverage.gaps.push('Home Recents could not be read: '+retryError.message);}
    }
    const conversationId=url=>{try{return new URL(url).pathname.match(/\/c\/([a-f0-9-]{36})\/?$/i)?.[1]?.toLowerCase();}catch{return null;}};
    const openRows=existing.flatMap(t=>{const id=conversationId(t.url);return id?[{id,url:t.url,title:t.title||'Open conversation',discovery_origin:'open_tab'}]:[];});
    let projects=[];
    try { projects=await read(tab.id,'projectLinks',null,Math.min(deadline,Date.now()+10000)); }catch(error){projectCoverage.gaps.push('Visible project links could not be checked.');}
    for(const t of [...existing,...recent]) {
      try {const url=new URL(t.url); const prefix=url.pathname.match(/^(\/g\/g-p-[a-f0-9]{32})(?:-[^/]+)?\/(?:c\/|project)/i)?.[1];
        if(prefix)projects.push({url:url.origin+prefix+'/project',title:'Current project'});
      }catch{}
    }
    projects=[...new Map(projects.map(p=>[p.url,p])).values()];
    projectCoverage.pages_discovered=projects.map(p=>p.url);
    if(!projects.length)projectCoverage.gaps.push('No recent project listing was accessible from this discovery. Open project conversations are still checked.');
    const projectRows=[];
    // Two current project pages at most; all reads share the same scan deadline/tab.
    for(const project of projects.slice(0,2)) {
      if(Date.now()+15000>=deadline){projectCoverage.gaps.push('Project listing scan reached its bounded time window.');break;}
      try {
        await chrome.tabs.update(tab.id,{url:project.url});
        const rows=await read(tab.id,'projectChats',null,Math.min(deadline,Date.now()+15000));
        projectCoverage.pages_checked.push({url:project.url,conversations:rows.length});
        projectRows.push(...rows);
        if(!rows.length)projectCoverage.gaps.push('No rendered conversation links were readable in '+project.url);
      }catch(error){projectCoverage.gaps.push('A current project listing could not be read: '+error.message);}
    }
    if(projects.length>2)projectCoverage.gaps.push('Additional visible project listings were outside this bounded scan.');
    const unique=new Map();for(const row of [...openRows,...projectRows,...recent])if(!unique.has(row.id))unique.set(row.id,row);
    recent=[...unique.values()].slice(0,32);
    await mark('discovered', {count:recent.length});
    await chrome.storage.local.set({status:`Found ${recent.length} recent personal chats. Reading messages…`});
    const selection=await api('select',{conversations:recent});
    const selected=request.targets?.length?request.targets:selection.selected;
    const conversations = [];
    // Host selects relevant project/unfinished-work sources plus bounded exploration;
    // existing rendered-message capture, pairing and read-only permissions remain intact.
    for (const row of selected) {
      if (Date.now() >= deadline) {
        readErrors.push(...selected.slice(conversations.length+readErrors.length).map(r=>({id:r.id,error:'The bounded source-read window ended before this chat was read.'})));
        break;
      }
      await chrome.storage.local.set({status:`Reading chat ${conversations.length + 1} of ${recent.length} · ${row.title}`});
      const existingTab=existing.find(t=>conversationId(t.url)===row.id && t.id!==tab.id && !t.discarded && !t.frozen);
      // Existing open chats are observed without navigation or scrolling. Their
      // current rendered window is preferable to a newly hydrated older window.
      if (!existingTab) await chrome.tabs.update(tab.id, {url:row.url});
      try {
        await mark('reading', {chat_id:row.id});
        let content;
        try { content=await read(existingTab?.id || tab.id, 'conversation', row.id, Math.min(deadline,Date.now()+45000),!!existingTab); }
        catch (error) {
          if (!existingTab || Date.now()+8000>=deadline) throw error;
          await mark('open_tab_unreadable_fallback',{chat_id:row.id});
          await chrome.tabs.update(tab.id,{url:row.url});
          content=await read(tab.id,'conversation',row.id,Math.min(deadline,Date.now()+45000));
        }
        if (content.unavailable) {
          readErrors.push({id:row.id,availability:content.unavailable.status,evidence:content.unavailable.evidence,error:content.unavailable.evidence});
          await mark('unavailable',{chat_id:row.id});continue;
        }
        conversations.push({...row, ...content});
        await mark('read', {chat_id:row.id, messages:content.messages.length});
      } catch (error) { if (/interacted|no tab with id/i.test(error.message)) throw error; readErrors.push({id:row.id,error:error.message}); }
    }
    if (!conversations.length) throw new Error(readErrors[0]?.error || 'No selected conversation returned readable messages.');
    await mark('delivering', {count:conversations.length});
    const result = await api('result', {request_id:request.id, conversations,
      discovered_conversations:recent, selected_limit:selection.limit, selection_audit:request.targets?.length?{...selection,selected:request.targets,basis:"Explicit source audit targets"}:selection, reader_build:'0.4.1', read_errors:readErrors, stages, project_coverage:projectCoverage, coverage_gaps:projectCoverage.gaps,
      preexisting_conversation_tabs:count, read_mode:'background-tab', reader_ms:Date.now() - began});
    if (result.accepted === false) throw new Error('This source-read request expired. Saved information was retained; retry is safe.');
    await chrome.storage.local.set({status:readErrors.length?'Read incomplete · saved context retained':`Read ${conversations.length} recent chats · Partial account coverage`,
      lastError:readErrors[0]?.error || '', lastAttempt:Date.now(), lastRead:Date.now(), lastCheck:result.sync.last_successful_check, lastSync:result.sync});
  } catch (error) {
    await chrome.storage.local.set({status:'Read failed · saved context retained', lastError:error.message, lastAttempt:Date.now()});
    try { await api('result', {request_id:request.id, error:error.message, read_errors:readErrors, discovered_conversations:recent,
      preexisting_conversation_tabs:count, read_mode:'background-tab', stages, reader_build:'0.4.1', project_coverage:projectCoverage, coverage_gaps:projectCoverage.gaps, reader_ms:Date.now()-began}); } catch (_) { /* retained error is visible in popup */ }
  } finally {
    if (tab) {
      let interacted = false;
      try {
        const result = await bounded(chrome.scripting.executeScript({target:{tabId:tab.id}, func:() => !!globalThis.JarvisReaderUserInput}),
          5000, 'Reader did not respond to its final interaction check.');
        interacted = result[0]?.result === true;
      } catch (_) { /* The tab may have been closed already. */ }
      if (!interacted) await closeOwned(tab.id);
    }
    await chrome.storage.session.remove(['ownedTabId','scanRequestId']);
  }
}
async function poll(force = false) {
  if (busy) return;
  busy = true;
  try {
    const config = await chrome.storage.local.get(['enabled', 'lastRead', 'lastAttempt']);
    if (!config.enabled) return;
    if (!await chrome.permissions.contains({origins:ORIGINS})) throw new Error('Required site access was revoked. Reconnect to opt in again.');
    // Recover only the tab this extension previously created after a worker restart.
    const {ownedTabId, scanRequestId} = await chrome.storage.session.get(['ownedTabId','scanRequestId']);
    await closeOwned(ownedTabId);
    await chrome.storage.session.remove('ownedTabId');
    let {request} = await api('pending');
    if (!request && (force || Date.now() - Math.max(config.lastRead || 0, config.lastAttempt || 0) > 120 * 60000)) {
      ({request} = await api('request', {}));
    }
    if (request && request.id === scanRequestId) {
      await api('result', {request_id:request.id,error:'The Edge reader restarted during this scan. Saved content retained; retry is safe.',reader_build:'0.4.1'});
      await chrome.storage.session.remove('scanRequestId');
      return;
    }
    if (request) await discover(request);
  } catch (error) {
    await chrome.storage.local.set({status:'Jarvis connection unavailable', lastError:error.message});
  } finally { busy = false; }
}
chrome.alarms.onAlarm.addListener(async alarm => {
  if (alarm.name !== 'jarvis-chat-poll') return;
  const {lastTick} = await chrome.storage.local.get('lastTick');
  const woke = !lastTick || Date.now() - lastTick > 120000;
  await chrome.storage.local.set({lastTick:Date.now()});
  return poll(woke);
});
chrome.runtime.onStartup.addListener(() => { chrome.alarms.create('jarvis-chat-poll', {periodInMinutes:0.5}); return poll(true); });
chrome.runtime.onInstalled.addListener(() => chrome.alarms.create('jarvis-chat-poll', {periodInMinutes:0.5}));
chrome.alarms.get('jarvis-chat-poll').then(alarm => {
  if (!alarm) return chrome.alarms.create('jarvis-chat-poll', {periodInMinutes:0.5});
});
chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (sender.id !== chrome.runtime.id) return;
  (async () => {
    if (message.action === 'connect') {
      const {csrf} = await api('bootstrap');
      const {key} = await api('pair', {}, {'X-Jarvis-Token':csrf});
      await chrome.storage.local.set({enabled:true, bridgeKey:key, lastError:''});
      await chrome.alarms.create('jarvis-chat-poll', {periodInMinutes:0.5});
      reply({ok:true});
      return poll(true);
    }
    if (message.action === 'refresh') { reply({ok:true}); return poll(true); }
    if (message.action === 'disconnect') {
      if (busy) throw new Error('Wait for the active read to finish before disconnecting.');
      await api('disconnect', {});
      await chrome.storage.local.clear();
      await chrome.permissions.remove({origins:ORIGINS});
      reply({ok:true});
      return;
    }
    throw new Error('Unknown connector action.');
  })().catch(error => reply({error:error.message}));
  return true;
});
