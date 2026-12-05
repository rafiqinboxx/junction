const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const extension = path.join(__dirname, '../edge-chat-context');
const id = 'd0f165d3-638d-5ce3-9146-9f187a3aa16a';

function storage(initial = {}) {
  const saved = {...initial};
  return {saved, async get() { return {...saved}; }, async set(value) { Object.assign(saved, value); },
    async remove(key) { for (const item of Array.isArray(key)?key:[key]) delete saved[item]; }, async clear() { for (const key of Object.keys(saved)) delete saved[key]; }};
}
function harness(fail = false, visible = false) {
  const local = storage({enabled:true, bridgeKey:'local-only'}), session = storage();
  const operations = [], requests = [];
  let tab = {id:101, windowId:5, url:'https://chatgpt.com/', active:false, status:'complete'};
  const chrome = {storage:{local, session}, runtime:{id:'a'.repeat(32), onStartup:{addListener(){}}, onInstalled:{addListener(){}}, onMessage:{addListener(){}}},
    alarms:{onAlarm:{addListener(){}}, async create(){}, async get() { return {}; }}, permissions:{async contains() { return true; }},
    windows:{async create(value) { operations.push(['create', value]); return {id:5, tabs:[{...tab}]}; },
      async get() { return {focused:false}; }, async getLastFocused() { return {id:1}; }, async update(id, value) { operations.push(['focus', id, value]); }},
    tabs:{async query() { return []; }, async create(value) { operations.push(['create-tab', value]); return {...tab}; },
      async get() { return {...tab}; }, async update(ident, value) { operations.push(['update', ident, value]); Object.assign(tab, value); },
      async remove(ident) { operations.push(['remove', ident]); }},
    scripting:{async executeScript(value) {
      if (value.files) { operations.push(['inject', value.files]); return []; }
      if (!value.args) return [{result:false}];
      assert.ok(value.args.every(argument => argument !== undefined), 'Chrome injection arguments must be serializable');
      if (['projectLinks','projectChats'].includes(value.args[0]))return [{result:{value:[]}}];
      if (fail) return [{result:{error:'Sign in required'}}];
      return [{result:{value:value.args[0] === 'discover' ? [{id, title:'Northstar', url:'https://chatgpt.com/c/' + id}] : {
        messages:[{id:'m1', role:'user', text:'I will outline the client brief.'}], source_updated_at:null, content_limited:true}}}];
    }}};
  const context = vm.createContext({chrome, performance, AbortSignal, URL, setTimeout, clearTimeout,
    fetch:async (url, options) => {
      requests.push([url, options]);
      const result = url.endsWith('/select') ? {selected:[{id,title:'Northstar',url:'https://chatgpt.com/c/'+id}],limit:8} : url.endsWith('/pending') ? {request:{id:'request1', visible}} : {sync:{last_successful_check:'2026-11-26T12:00:00+05:30', latest_ids:[id]}};
      return {ok:true, async json() { return result; }};
    }});
  vm.runInContext(fs.readFileSync(path.join(extension, 'worker.js'), 'utf8'), context);
  return {context, local, session, operations, requests};
}

test('closed-tab discovery reads one inactive tab and never creates or focuses a window', async () => {
  const h = harness();
  await vm.runInContext('poll(true)', h.context);
  assert.equal(h.operations.find(x => x[0] === 'create-tab')[1].active, false);
  assert.ok(!h.operations.some(x => ['create','focus'].includes(x[0])));
  assert.equal(h.operations.find(x => x[0] === 'update')[1], 101);
  assert.equal(h.operations.find(x => x[0] === 'remove')[1], 101);
  assert.ok(h.requests.every(([url]) => url.startsWith('http://127.0.0.1:8787/api/chat-history/')));
  const packet = JSON.parse(h.requests.find(([url]) => url.endsWith('/result'))[1].body);
  assert.equal(packet.preexisting_conversation_tabs, 0);
  assert.equal(packet.conversations[0].messages[0].text, 'I will outline the client brief.');
  assert.equal(packet.conversations[0].source_updated_at, null);
  assert.equal(h.local.saved.lastError, '');
  assert.ok(!h.session.saved.ownedTabId);
});

test('failed read reports failure instead of reporting a successful empty snapshot', async () => {
  const h = harness(true);
  await vm.runInContext('poll(true)', h.context);
  const packet = JSON.parse(h.requests.find(([url]) => url.endsWith('/result'))[1].body);
  assert.equal(packet.error, 'Sign in required');
  assert.equal(packet.conversations, undefined);
  assert.equal(h.local.saved.lastRead, undefined);
  assert.equal(h.local.saved.lastError, 'Sign in required');
  assert.ok(h.operations.find(x => x[0] === 'remove'));
});

test('extension does not close an owned tab the user brought to the foreground', async () => {
  const h = harness();
  h.context.chrome.tabs.get = async () => ({id:101,active:true,url:'https://chatgpt.com/'});
  await vm.runInContext('closeOwned(101)', h.context);
  assert.equal(h.operations.length, 0);
});

test('even a legacy visible request stays in an inactive tab without stealing focus', async () => {
  const h = harness(false, true);
  await vm.runInContext('poll(true)', h.context);
  assert.equal(h.operations.find(x => x[0] === 'create-tab')[1].active, false);
  assert.ok(!h.operations.some(x => ['create','focus'].includes(x[0])));
  assert.equal(h.operations.find(x => x[0] === 'remove')[1], 101);
  const packet = JSON.parse(h.requests.find(([url]) => url.endsWith('/result'))[1].body);
  assert.equal(packet.read_mode, 'background-tab');
});

test('reader deduplicates named Recents links and ignores unrelated page content', async () => {
  const rows = ['/g/g-project/c/' + id, '/c/' + id, '/c/' + id];
  const anchors = rows.map((href, index) => ({href:'https://chatgpt.com' + href, textContent:'Chat ' + index,
    getClientRects:() => [1], closest:() => null, querySelector:() => null}));
  const section = {querySelectorAll:() => anchors};
  const heading = {textContent:'', getAttribute:() => 'Recents', getClientRects:() => [1], closest:() => null, parentElement:section};
  const shadowRoot = {querySelectorAll:selector => selector.includes('h1') ? [heading] : []};
  const host = {shadowRoot};
  const context = vm.createContext({addEventListener() {}, location:{origin:'https://chatgpt.com', pathname:'/'}, URL, Date, setTimeout,
    document:{body:{}, querySelectorAll:selector => selector === '*' ? [host] : [], querySelector:() => null}});
  vm.runInContext(fs.readFileSync(path.join(extension, 'reader.js'), 'utf8'), context);
  const found = await vm.runInContext('JarvisChatReader.discover()', context);
  assert.equal(found.length, 1);
  assert.equal(found[0].url, 'https://chatgpt.com/c/' + id);
});

test('new Work layout preserves user and assistant boundaries and removes controls', async () => {
  const text = value => ({nodeType:3, textContent:value});
  const element = (tagName, children) => ({nodeType:1, tagName, childNodes:children, getAttribute:() => null});
  const headings = ['You said:You', 'ChatGPT said:ChatGPT', 'Latest response'].map(textContent => ({textContent, closest:() => null}));
  const chunks = [element('DIV', [text('I will outline the client brief.'), element('BUTTON', [text('Copy message')])]),
    element('DIV', [text('I will invent an assistant action.'), element('BUTTON', [text('Share')])])];
  const root = {querySelectorAll:() => headings};
  let first;
  const document = {querySelectorAll:selector => selector === '[aria-label="Conversation"]' ? [root] : [],
    createRange:() => ({setStartAfter(node) { first = headings.indexOf(node); }, setEndBefore() {}, cloneContents() { return chunks[first]; }})};
  let clock = 0;
  const context = vm.createContext({addEventListener() {}, document, location:{pathname:'/c/' + id}, performance:{getEntriesByType:()=>[{name:'https://chatgpt.com/c/'+id}]},
    Date:{now:() => clock, parse:Date.parse}, setTimeout:fn => { clock += 600; fn(); }});
  vm.runInContext(fs.readFileSync(path.join(extension, 'reader.js'), 'utf8'), context);
  const found = await vm.runInContext(`JarvisChatReader.conversation('${id}')`, context);
  assert.equal(found.messages.length, 2);
  assert.equal(found.messages[0].role, 'user');
  assert.equal(found.messages[0].text, 'I will outline the client brief.');
  assert.equal(found.messages[1].role, 'assistant');
  assert.equal(found.source_updated_at, null);
  assert.equal(found.content_limited, true);
});

test('a collapsed Home navigation is opened before reading recent personal chats', async () => {
  let opened = false, clock = 0, clicks = 0;
  const anchor = {href:'https://chatgpt.com/c/' + id, textContent:'Northstar', getClientRects:() => [1], closest:() => null, querySelector:() => null};
  const section = {querySelectorAll:selector => selector === 'a[href]' ? [anchor] : []};
  const heading = {textContent:'Recents', getAttribute:() => null, getClientRects:() => [1], closest:() => null, parentElement:section};
  const home = {textContent:'Home', getAttribute:() => null, getClientRects:() => [1], click() { opened = true; clicks++; }};
  const context = vm.createContext({addEventListener() {}, location:{origin:'https://chatgpt.com', pathname:'/'}, URL,
    Date:{now:() => clock}, setTimeout:fn => { clock += 500; fn(); },
    document:{body:{}, querySelectorAll:selector => selector.startsWith('button,') ? [home] : selector.includes('h1') && opened ? [heading] : []}});
  vm.runInContext(fs.readFileSync(path.join(extension,'reader.js'),'utf8'),context);
  const found = await vm.runInContext('JarvisChatReader.discover()',context);
  assert.equal(found[0].id,id);
  assert.equal(clicks,1);
});

test('Recents discovers project conversations and preserves their project URL', async()=>{
  const second='7ffaf39d-b458-5ca9-9df9-a0d74e358ce7';
  const anchors=[['https://chatgpt.com/g/g-p-fieldnotes/c/'+second,'Fieldnotes research'],['https://chatgpt.com/c/'+id,'Personal chat']].map(([href,textContent])=>({href,textContent,getClientRects:()=>[1],closest:()=>null,querySelector:()=>null}));
  const section={querySelectorAll:()=>anchors};
  const heading={textContent:'Recents',getAttribute:()=>'',getClientRects:()=>[1],closest:()=>null,parentElement:section};
  const context=vm.createContext({addEventListener(){},location:{origin:'https://chatgpt.com',pathname:'/'},URL,Date,setTimeout,
    document:{body:{},querySelectorAll:selector=>selector.includes('h1')?[heading]:[],querySelector:()=>null}});
  vm.runInContext(fs.readFileSync(path.join(extension,'reader.js'),'utf8'),context);
  const rows=await vm.runInContext('JarvisChatReader.discover()',context);
  assert.equal(rows.length,2);assert.equal(rows[0].url,'https://chatgpt.com/g/g-p-fieldnotes/c/'+second);
});

test('one failed chat retains other readable messages and reports incomplete coverage', async () => {
  const h=harness(), second='56ead2b5-a240-5362-a56c-6c96a515e49e';
  const originalFetch=h.context.fetch;
  h.context.fetch=async (url, options)=>url.endsWith('/select')?{ok:true,async json(){return {selected:[{id,title:'One',url:'https://chatgpt.com/c/'+id},{id:second,title:'Two',url:'https://chatgpt.com/c/'+second}],limit:8};}}:originalFetch(url,options);
  const originalScript=h.context.chrome.scripting.executeScript;
  h.context.chrome.scripting.executeScript=async value=>value.args?.[1]===id?[{result:{error:'Fixture unreadable chat'}}]:originalScript(value);
  await vm.runInContext('poll(true)',h.context);
  const packet=JSON.parse(h.requests.find(([url])=>url.endsWith('/result'))[1].body);
  assert.equal(packet.conversations.length,1);assert.equal(packet.conversations[0].id,second);
  assert.equal(packet.read_errors[0].id,id);assert.equal(h.operations.filter(x=>x[0]==='create-tab').length,1);
  assert.ok(packet.stages.some(x=>x.stage==='read'&&x.messages===1));assert.equal(h.local.saved.lastError,'Fixture unreadable chat');
});

test('a restarted reader finishes the interrupted request rather than spawning another tab', async()=>{
  const h=harness();Object.assign(h.session.saved,{ownedTabId:101,scanRequestId:'request1'});
  await vm.runInContext('poll(true)',h.context);
  assert.equal(h.operations.filter(x=>x[0]==='create-tab').length,0);
  const packet=JSON.parse(h.requests.find(([url])=>url.endsWith('/result'))[1].body);
  assert.match(packet.error,/restarted/);assert.equal(h.session.saved.scanRequestId,undefined);
});

test('an existing conversation is read without navigating or scrolling that user tab', async()=>{
 const h=harness();h.context.URL=URL;
 h.context.chrome.tabs.query=async()=>[{id:909,url:'https://chatgpt.com/c/'+id,title:'Actually open chat'}];
 const original=h.context.chrome.scripting.executeScript;let observed=false;
 h.context.chrome.scripting.executeScript=async value=>{if(value.args?.[0]==='conversation'){assert.equal(value.target.tabId,909);assert.equal(value.args[2],true);observed=true;}return original(value);};
 await vm.runInContext('poll(true)',h.context);
 assert.ok(observed);assert.ok(!h.operations.some(x=>x[0]==='update'&&x[1]===909));
 const selection=JSON.parse(h.requests.find(([url])=>url.endsWith('/select'))[1].body);
 assert.equal(selection.conversations[0].discovery_origin,'open_tab');
});

test('an unreadable open tab falls back to the single owned tab without navigating the user tab',async()=>{
 const h=harness();h.context.URL=URL;h.context.chrome.tabs.query=async()=>[{id:909,url:'https://chatgpt.com/c/'+id,title:'Sleeping source'}];
 const original=h.context.chrome.scripting.executeScript;
 h.context.chrome.scripting.executeScript=async value=>{if(value.target.tabId===909)throw new Error('Fixture sleeping tab');return original(value);};
 await vm.runInContext('poll(true)',h.context);
 assert.equal(h.operations.filter(x=>x[0]==='create-tab').length,1);assert.ok(!h.operations.some(x=>x[0]==='update'&&x[1]===909));
 const packet=JSON.parse(h.requests.find(([url])=>url.endsWith('/result'))[1].body);assert.equal(packet.conversations.length,1);assert.ok(packet.stages.some(x=>x.stage==='open_tab_unreadable_fallback'));
});

test('fresh discovery reads accessible current project listings and reports their coverage',async()=>{
 const h=harness();const original=h.context.chrome.scripting.executeScript;
 h.context.chrome.tabs.query=async()=>[{id:909,url:'https://chatgpt.com/g/g-p-4465ab0c7c0d56d28d0c98126554a43b/c/'+id,title:'Current project chat',discarded:true}];
 h.context.chrome.scripting.executeScript=async value=>{
  if(value.args?.[0]==='projectChats')return [{result:{value:[{id,url:'https://chatgpt.com/g/g-p-4465ab0c7c0d56d28d0c98126554a43b/c/'+id,title:'Current rendered project discussion',discovery_origin:'project_listing'}]}}];
  return original(value);
 };
 await vm.runInContext('poll(true)',h.context);const packet=JSON.parse(h.requests.find(([url])=>url.endsWith('/result'))[1].body);
 assert.equal(packet.reader_build,'0.4.1');assert.equal(packet.project_coverage.pages_checked.length,1);assert.equal(packet.project_coverage.pages_checked[0].conversations,1);
 assert.equal(h.operations.filter(x=>x[0]==='create-tab').length,1);assert.ok(h.operations.some(x=>x[0]==='update'&&x[2].url.endsWith('/project')));
});

test('project URLs discovered in current Recents feed the project reader without saved history',async()=>{
 const h=harness(),original=h.context.chrome.scripting.executeScript;
 h.context.chrome.scripting.executeScript=async value=>{
  if(value.args?.[0]==='discover')return [{result:{value:[{id,url:'https://chatgpt.com/g/g-p-4465ab0c7c0d56d28d0c98126554a43b/c/'+id,title:'Current project conversation'}]}}];
  if(value.args?.[0]==='projectChats')return [{result:{value:[{id,url:'https://chatgpt.com/g/g-p-4465ab0c7c0d56d28d0c98126554a43b/c/'+id,title:'Current project listing',discovery_origin:'project_listing'}]}}];
  return original(value);
 };
 await vm.runInContext('poll(true)',h.context);const packet=JSON.parse(h.requests.find(([url])=>url.endsWith('/result'))[1].body);
 assert.equal(packet.project_coverage.pages_checked.length,1);assert.ok(packet.project_coverage.pages_discovered[0].endsWith('/project'));assert.equal(packet.conversations.length,1);
});
