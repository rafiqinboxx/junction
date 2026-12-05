const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
const code=fs.readFileSync(require('node:path').join(__dirname,'../dashboard/studio.js'),'utf8').split("document.addEventListener('click'")[0];
function context(){
 const storage=new Map(),nodes=new Map();
 const ctx=vm.createContext({location:{pathname:'/',hash:''},sessionStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
 Intl,Date,URL,crypto:{randomUUID:()=> 'a-stable-note-request'},setTimeout:()=>1,clearTimeout(){},document:{getElementById:id=>nodes.get(id)}});
 vm.runInContext(code,ctx);ctx.run=s=>vm.runInContext(s,ctx);ctx.nodes=nodes;return ctx;
}
test('Pending tasks renders the full scoped list and total; My tasks keeps Tomorrow',()=>{
 const c=context();c.run(`work={tasks:Object.fromEntries(Array.from({length:8},(_,i)=>[i,{id:String(i),title:'Work '+i,status:'pending',project:'Personal',minutes:25}])),day:{queue:['0','1','2','3','4','5','6','7'],pending_today:['0','1','2','3','4','5','6','7'],tomorrow:['future']},tomorrow:{date:'2026-11-28'}};`);
 assert.equal((c.run('taskList(true)').match(/data-task-row=/g)||[]).length,8);
 assert.match(c.run('taskList(true)'),/Pending tasks<span class="count">8/);
 assert.match(c.run('taskList(true)'),/pending-task-scroll.*tabindex="0"/);
 assert.match(c.run('taskList(true)'),/View all/);
 assert.equal((c.run('taskList(false)').match(/data-task-row=/g)||[]).length,8);
});
test('compact project cards show saved descriptions and linked names, without tiles or placeholder metadata',()=>{
 const c=context();c.run(`work={projects:{},tasks:{one:{id:'one',title:'Label only',status:'pending',project:'Label only'}}};`);
 assert.equal(c.run('projects().length'),0);
 const empty=c.run(`projectRow({id:'p',name:'Real project',description:'Research brief',stage:'Discovery'})`);
 assert.match(empty,/<h3 class="project-card-title"><button data-project="p">Real project/);assert.match(empty,/Research brief/);assert.doesNotMatch(empty,/Discovery|project-segments/);assert.match(empty,/No tasks yet/);
 c.run(`work.projects={p:{id:'p',name:'Real project'}};work.tasks={one:{id:'one',title:'Completed brief',status:'done',project_id:'p'},two:{id:'two',title:'Prepare sources',status:'pending',project_id:'p'}}`);
 const card=c.run('projectsPage()');assert.match(card,/Completed brief/);assert.match(card,/Prepare sources/);assert.match(card,/2 tasks/);assert.match(card,/class="primary" data-project="p">Open project/);assert.doesNotMatch(card,/project-initial|project-segments|No description saved|No stage set/);
});
test('Quick note failure retains the draft and reuses its request ID on retry',async()=>{
 const c=context();const sent=[];let count=0;
 c.fetch=async(url,options)=>{sent.push(JSON.parse(options.body));return {ok:++count>1,json:async()=>count===1?{error:'Read interrupted'}:{reply:'Saved',work:{}}};};
 c.nodes.set('quick-note-form',{querySelector:()=>({disabled:false,textContent:''})});c.nodes.set('quick-note-status',{});
 c.run(`render=()=>{};toast=()=>{};quickNoteDraft='A note worth keeping';`);
 await c.run('saveQuickNote()');assert.equal(c.run('quickNoteDraft'),'A note worth keeping');
 await c.run('saveQuickNote()');assert.equal(c.run('quickNoteDraft'),'');assert.equal(sent[0].request_id,sent[1].request_id);
 assert.equal(sent[1].text,'A note worth keeping');assert.equal(c.run('quickNoteStatus'),'Saved in Notes.');
});
test('refresh errors remain visible even when an older prepared offer exists',()=>{
 const c=context(),status={};c.nodes.set('refresh-status',status);
 c.run(`work={day_recommendation:{generated_at:'2026-11-27T10:00:00Z'},prepared_plan:{generated_at:'2026-11-27T11:00:00Z'}};currentJob={status:'failed',route:{operation:'refresh_plan'},result:{reply:'Source refresh failed; saved plan retained.'}};renderRefresh();`);
 assert.match(c.run('freshness()'),/Source issue/);assert.match(c.run('refreshDetails()'),/Refresh incomplete/);assert.doesNotMatch(status.innerHTML,/Show updated plan|View plan/);
});
test('Talk failure retains its draft and retries the same request ID',async()=>{
 const c=context(),sent=[];let count=0;
 for(const [id,node] of Object.entries({'command-input':{value:'Assign my research to Fieldnotes'},'send-command':{},'save-note':{},'command-extras':{},'command-result':{dataset:{}},'command-dialog':{open:true}}))c.nodes.set(id,node);
 c.run(`render=()=>{};toast=()=>{};renderConversation=()=>{};renderReceipt=()=>{};`);
 c.fetch=async(url,opt)=>{sent.push(JSON.parse(opt.body));return {ok:true,json:async()=>++count===1?{status:'failed',reply:'Runner usage limit'}:{status:'complete',reply:'Saved exact project link'}};};
 await c.run('sendCommand({preventDefault(){}})');assert.equal(c.nodes.get('command-input').value,'Assign my research to Fieldnotes');assert.equal(c.nodes.get('command-result').dataset.status,'failed');
 await c.run('sendCommand({preventDefault(){}})');assert.equal(sent[0].request_id,sent[1].request_id);assert.equal(c.nodes.get('command-input').value,'');
});
test('successful polling does not turn clarification or partial execution into full success',async()=>{
 const c=context();for(const [id,node] of Object.entries({'command-input':{value:'Do both things'},'send-command':{},'save-note':{},'command-extras':{},'command-result':{dataset:{}},'command-dialog':{open:true}}))c.nodes.set(id,node);
 c.run(`render=()=>{};toast=()=>{};renderConversation=()=>{};renderReceipt=()=>{};watchJob=async()=>({status:'partial',reply:'One action saved; Calendar failed.'});`);
 c.fetch=async()=>({ok:true,json:async()=>({job:{id:'durable',status:'running'}})});
 await c.run('sendCommand({preventDefault(){}})');assert.equal(c.nodes.get('command-result').dataset.status,'partial');assert.equal(c.nodes.get('command-input').value,'Do both things');
});
test('editing a draft during a command never lets its old success clear the new text',async()=>{
 const c=context();for(const [id,node] of Object.entries({'command-input':{value:'Save this instruction'},'send-command':{},'save-note':{},'command-extras':{},'command-result':{dataset:{}},'command-dialog':{open:true}}))c.nodes.set(id,node);
 c.run(`render=()=>{};toast=()=>{};renderConversation=()=>{};renderReceipt=()=>{};`);
 c.fetch=async()=>{c.nodes.get('command-input').value='A different unsent draft';return {ok:true,json:async()=>({status:'complete',reply:'Saved prior instruction'})};};
 await c.run('sendCommand({preventDefault(){}})');assert.equal(c.nodes.get('command-input').value,'A different unsent draft');
});
test('unrelated results never replay a stale task deletion Undo',async()=>{
 const c=context();for(const [id,node] of Object.entries({'command-input':{value:'Show Calendar appointments'},'send-command':{},'save-note':{},'command-extras':{},'command-result':{dataset:{}},'command-dialog':{open:true}}))c.nodes.set(id,node);
 c.run(`render=()=>{};toast=()=>{};renderConversation=()=>{};renderReceipt=()=>{};let undoOffers=0;offerTaskUndo=()=>{undoOffers++};`);
 c.fetch=async()=>({ok:true,json:async()=>({status:'complete',reply:'Found Calendar appointments',route:{operation:'search'},work:{deletion_undo:{task_id:'older-task'},day:{}}})});
 await c.run('sendCommand({preventDefault(){}})');assert.equal(c.run('undoOffers'),0);
});

test('position swap retains both components and their actions',()=>{
 const c=context();c.run(`work={tasks:{},projects:{},day:{queue:[],pending_today:[]},tomorrow:{date:'2026-11-29'}}`);
 const html=c.run('home()');
 assert.match(html,/<div class="lower-grid"><section class="suggestion-card">/);
 assert.match(html,/<div class="secondary-column"><section class="panel schedule-mini">/);
 assert.match(html,/Your day plan/);assert.match(html,/Coming up/);
 assert.match(html,/data-action="review-plan"/);assert.match(html,/data-page="schedule"/);
 assert.match(html,/aria-label="Current task"/);assert.doesNotMatch(html,/Do next|Due next/);
});
test('a completed Talk selection refreshes the exact visible card',async()=>{
 const c=context();for(const [id,node] of Object.entries({'command-input':{value:'Make this my next task'},'send-command':{},'save-note':{},'command-extras':{},'command-result':{dataset:{}},'command-dialog':{open:true}}))c.nodes.set(id,node);
 c.run(`let observedCard='';render=()=>{observedCard=focus()};toast=()=>{};renderConversation=()=>{};renderReceipt=()=>{};`);
 c.fetch=async()=>({ok:true,json:async()=>({status:'complete',reply:'Selected',work:{tasks:{exact:{id:'exact',title:'Review practice notes',status:'pending',project:'Personal',minutes:25}},day:{current:'exact',focus:null}}})});
 await c.run('sendCommand({preventDefault(){}})');
 assert.match(c.run('observedCard'),/id="focus-task-title">Review practice notes/);
});

test('opening Talk after reload shows the saved partial result without approval controls',()=>{
 const c=context();c.nodes.set('detail-dialog',{open:false});c.nodes.set('command-dialog',{open:false,showModal(){this.open=true}});c.nodes.set('command-input',{focus(){}});c.nodes.set('command-result',{dataset:{}});
 c.run(`work={conversation_result:{status:'partial',reply:'2 cancelled; lunch failed; tomorrow remains'}};commandOpen();`);
 assert.equal(c.nodes.get('command-result').dataset.status,'partial');assert.match(c.nodes.get('command-result').textContent,/lunch failed/);
});
test('Book time executes a known suggested slot without asking for it again',async()=>{
 const c=context(),sent=[];c.nodes.set('detail-dialog',{open:false});
 c.run(`work={tasks:{},day_recommendation:{id:'plan',priorities:[{task_id:'t',proposal_id:'t',preview:true,start:'2026-11-29T14:00:00+05:30'}]}};toast=()=>{};render=()=>{};`);
 c.fetch=async(url,options)=>{sent.push(JSON.parse(options.body));return {ok:true,json:async()=>({reply:'Verified'})}};
 const button={dataset:{recommendation:'book',id:'t'},closest(){return null}};c.button=button;await c.run('recommendation(button)');
 assert.equal(sent.length,1);assert.equal(sent[0].start,'2026-11-29T14:00:00+05:30');
});

test('discovery review renders every new suggestion and excludes tracked/accepted rows',()=>{
 const c=context();c.nodes.set('detail-dialog',{classList:{add(){}}});
 c.run(`let observedReview='';detail=(title,html)=>{observedReview=html};sourceDetails=()=>'';work={tasks:{tracked:{status:'pending'}},dismissed_chat_proposals:[],day_recommendation:{id:'p',generated_at:'2026-11-28T17:00:00+05:30',priorities:[...Array.from({length:7},(_,i)=>({task_id:'p'+i,proposal_id:'p'+i,title:'New action '+i,first_action:'Distinct action '+i,preview:true,source:{}})),{task_id:'tracked',proposal_id:'tracked',preview:true,title:'Already tracked'},{task_id:'accepted',proposal_id:'accepted',proposal_saved:true,title:'Already accepted'}]}};reviewPlan();`);
 assert.equal((c.run('observedReview').match(/data-recommendation-card=/g)||[]).length,7);
 assert.doesNotMatch(c.run('observedReview'),/Already tracked|Already accepted|Rank [0-9]/);
});
test('unchanged scans can show No new tasks found with existing tasks still in My tasks',()=>{
 const c=context();c.run(`work={tasks:{one:{id:'one',status:'pending',title:'ExampleCo details'}},day_recommendation:{id:'p',priorities:[],generated_at:'2026-11-28T17:00:00+05:30'}}`);
 assert.match(c.run('suggestionCard()'),/No new tasks found/);assert.doesNotMatch(c.run('suggestionCard()'),/ExampleCo details/);
});
test('pending semantic reconciliation never claims that no new work exists',()=>{
 const c=context();c.run(`work={tasks:{},day_recommendation:{id:'p',priorities:[],reconciliation_pending:['unknown'],generated_at:'2026-11-28T17:00:00+05:30'}}`);
 assert.match(c.run('suggestionCard()'),/Checking new work/);assert.doesNotMatch(c.run('suggestionCard()'),/No new tasks found/);
});

test('finished conversational jobs adopt the committed work without an extra refresh',async()=>{
 const c=context();c.nodes.set('refresh-status',{});c.run(`let adopted=null;takeWork=data=>{adopted=data.work};renderRefresh=()=>{};`);
 c.fetch=()=>{throw Error('No redundant work request after a committed result')};
 await c.run(`watchJob({id:'finished',status:'complete',result:{status:'complete',reply:'Saved',work:{marker:'committed'}}})`);
 assert.equal(c.run('adopted.marker'),'committed');
});
test('clarification keeps the composer draft and its request ID',async()=>{
 const c=context();for(const [id,node] of Object.entries({'command-input':{value:'Create five tasks'},'send-command':{},'save-note':{},'command-extras':{},'command-result':{dataset:{}},'command-dialog':{open:true}}))c.nodes.set(id,node);
 c.run(`render=()=>{};toast=()=>{};renderConversation=()=>{};renderReceipt=()=>{};`);
 const sent=[];c.fetch=async(url,options)=>{sent.push(JSON.parse(options.body));return {ok:true,json:async()=>({status:'clarification',reply:'What are the five titles?'})}};
 await c.run('sendCommand({preventDefault(){}})');await c.run('sendCommand({preventDefault(){}})');
 assert.equal(c.nodes.get('command-input').value,'Create five tasks');assert.equal(sent[0].request_id,sent[1].request_id);
});

test('basic task form needs only title and inherits an explicit project ID',()=>{
 const c=context();c.run(`let dialogHTML='';detail=(title,html)=>{dialogHTML=html};work={projects:{p:{id:'p',name:'Field guide'}},tasks:{},day:{pending_today:[]}};addTaskDialog('p');`);
 const html=c.run('dialogHTML');assert.match(html,/name="title".*required/);assert.equal((html.match(/required/g)||[]).length,1);assert.match(html,/<option value="p" selected>Field guide/);assert.match(html,/<details><summary>More options/);assert.doesNotMatch(html,/first_action|First action|name="project"/);assert.match(html,/type="submit">Save task/);
});
test('manual task failure preserves input and request ID until a committed save',async()=>{
 const c=context(),sent=[];let count=0;const status={},button={},fields={title:'Prepare release brief',first_action:'',bucket:'today'};
 c.FormData=class{constructor(){return Object.entries(fields)}};
 c.form={id:'add-task-form',dataset:{draftKey:'add-task-form:personal'},querySelector:s=>s==='[type=submit]'?button:status};
 c.run(`render=()=>{};toast=()=>{};closeDetails=()=>{};`);
 c.fetch=async(url,opt)=>{sent.push(JSON.parse(opt.body));return {ok:++count>1,json:async()=>count===1?{error:'Database busy; retry'}:{reply:'Saved',work:{}}}};
 await c.run('saveManualForm(form)');assert.match(status.textContent,/Database busy/);assert.equal(fields.title,'Prepare release brief');
 await c.run('saveManualForm(form)');assert.equal(sent[0].request_id,sent[1].request_id);assert.equal(sent[1].action,'add');assert.equal(c.run(`manualDraft('add-task-form:personal')`),null);
});
test('drop saves the complete intended order only after a successful service response',async()=>{
 const c=context(),sent=[];c.run(`work={day:{pending_today:['a','b','c']}};render=()=>{};toast=()=>{};`);c.fetch=async(url,opt)=>{sent.push({url,...JSON.parse(opt.body)});return {ok:true,json:async()=>({reply:'Task order saved.',work:{day:{pending_today:['c','a','b']}}})}};
 await c.run(`dropTask('c','a',false)`);assert.deepEqual(sent[0].order,['c','a','b']);assert.equal(sent[0].url,'/api/workday/task-order');assert.equal(c.run('work.day.pending_today.join()'),'c,a,b');
});
test('task editing stays available; ordering uses the handle; project has direct add and deletion',()=>{
 const c=context();c.run(`let dialogHTML='';detail=(title,html)=>{dialogHTML=html};work={tasks:{t:{id:'t',title:'Local task',status:'pending',project:'Field guide'}},projects:{p:{id:'p',name:'Field guide',instructions:'Keep the source',updated_at:'v1'}},day:{queue:['t'],pending_today:['t'],links:{}}};showTask('t');`);
 assert.match(c.run('dialogHTML'),/data-task-action="select"/);assert.doesNotMatch(c.run('dialogHTML'),/Move up|Move down/);
 c.run(`projectDialog('p')`);assert.match(c.run('dialogHTML'),/data-add-project-task="p"/);assert.match(c.run('dialogHTML'),/data-archive-project="p"/);
});

test('compact menu includes the requested bucket transitions and hides the current destination',()=>{
 const c=context();c.run(`work={day:{pending_today:['a'],tomorrow:['b'],backlog:['c']},tasks:{}};`);
 assert.equal(c.run(`taskMenuItems({id:'a',urgency:'normal'}).map(x=>x[1]).join('|')`),'Mark high priority|Move to Tomorrow|Move to Backlog|Delete task');
 assert.equal(c.run(`taskMenuItems({id:'b',urgency:'high'}).map(x=>x[1]).join('|')`),'Remove high priority|Move to Backlog|Delete task');
 assert.equal(c.run(`taskMenuItems({id:'c',backlog:true}).map(x=>x[1]).join('|')`),'Mark high priority|Move to Today|Move to Tomorrow|Delete task');
});
test('three dots open a menu, titles edit, and drag handles describe keyboard use',()=>{
 const c=context();c.run(`work={day:{pending_today:['a']},tomorrow:{date:'2026-11-29'}};`);
 const html=c.run(`taskRow({id:'a',title:'Research',status:'pending',project:'Studio',urgency:'high'})`);
 assert.match(html,/data-task-menu="a".*aria-haspopup="menu"/);assert.doesNotMatch(html,/data-task="a" aria-label="Details/);assert.match(html,/class="task-title" data-task="a"/);assert.match(html,/data-drag-task="a"/);assert.match(html,/High priority/);assert.doesNotMatch(html,/draggable="true"/);
});
test('project cards open the project; deletion appears once in its management menu',()=>{
 const c=context();c.run(`let dialogHTML='';detail=(title,html)=>{dialogHTML=html};work={projects:{p:{id:'p',name:'Studio',instructions:'Keep',updated_at:'v1'}},tasks:{}};`);
 const cards=c.run('projectsPage()');assert.match(cards,/class="primary" data-project="p">Open project/);assert.doesNotMatch(cards,/Delete project|data-archive-project/);
 c.run(`projectDialog('p')`);const dialog=c.run('dialogHTML');assert.match(dialog,/project-management.*Manage project.*data-archive-project="p">Delete project/);assert.equal((dialog.match(/Delete project/g)||[]).length,1);
});

test('project selector preserves legacy and archived associations explicitly and lists only active destinations',()=>{
 const c=context();c.run(`work={projects:{a:{id:'a',name:'Available'},z:{id:'z',name:'Archived work',deleted_at:'yesterday'}}};`);
 const legacy=c.run(`taskProjectSelector({project:'Legacy wording'})`);assert.match(legacy,/value="__keep__" selected>Keep Legacy wording \(legacy label\)/);assert.match(legacy,/No project \/ Personal/);assert.doesNotMatch(legacy,/<option value="z"/);
 const archived=c.run(`taskProjectSelector({project_id:'z',project:'Archived work'})`);assert.match(archived,/Keep Archived work \(archived project\)/);
 const linked=c.run(`taskProjectSelector({project_id:'a',project:'Old display name'})`);assert.match(linked,/<option value="a" selected>Available/);assert.doesNotMatch(linked,/__keep__/);
});

test('overview rows retain exact task order and controls without metadata subtitles',()=>{
 const c=context();c.run(`work={tasks:{a:{id:'a',title:'First task',status:'pending',project:'Cedar research',minutes:25,urgency:'high'},b:{id:'b',title:'Second task',status:'pending',project:'Field guide',minutes:45}},day:{queue:['b','a'],pending_today:['b','a'],all_open:['b','a'],tomorrow:[]},tomorrow:{date:'2026-11-30'}};`);
 const html=c.run('taskList(true)');assert.ok(html.indexOf('Second task')<html.indexOf('First task'));assert.match(html,/data-task-action="complete"/);assert.match(html,/data-drag-task="a"/);assert.match(html,/data-task-menu="a"/);assert.match(html,/aria-label="High priority"/);assert.doesNotMatch(html,/task-description|class="task-date"|Cedar research|Field guide|25 min|45 min/);assert.doesNotMatch(html,/Today &amp; overdue|pending-scope|Planned date takes precedence/);
 c.run(`page='tasks'`);const full=c.run('taskList(false)');assert.match(full,/Cedar research/);assert.doesNotMatch(full,/25 min|45 min/);assert.match(full,/class="task-date"/);
});
test('overview project panel displays linked names only while full cards retain content',()=>{
 const c=context();c.run(`work={projects:{p:{id:'p',name:'Cedar research',description:'Saved project description'},e:{id:'e',name:'Empty project'}},tasks:{t:{id:'t',project_id:'p',title:'Linked action',status:'pending'}}};`);
 const overview=c.run('projectsPanel()');assert.match(overview,/data-project="p">Cedar research/);assert.match(overview,/Empty project/);assert.doesNotMatch(overview,/Saved project description|Linked action|No tasks yet|project-task-preview|project-task-count/);
 const full=c.run('projectsPage()');assert.match(full,/Saved project description/);assert.match(full,/Linked action/);assert.match(full,/No tasks yet/);assert.equal((full.match(/>Open project</g)||[]).length,2);
});
test('IST clock and date cross midnight and recover directly from a long suspended gap',()=>{
 const c=context(),clock={},date={};c.nodes.set('overview-clock',clock);c.nodes.set('overview-date',date);
 c.run(`work={tasks:{},day:{current:null},updates:{}};updateOverviewClock(new Date('2026-11-28T18:29:59Z'))`);assert.equal(clock.textContent,'11:59 PM IST');assert.equal(date.textContent,'Sat, 28 Nov');
 c.run(`updateOverviewClock(new Date('2026-11-28T18:30:01Z'))`);assert.equal(clock.textContent,'12:00 AM IST');assert.equal(date.textContent,'Sun, 29 Nov');
 c.run(`updateOverviewClock(new Date('2026-11-30T03:42:00Z'))`);assert.equal(clock.textContent,'9:12 AM IST');assert.equal(date.textContent,'Mon, 30 Nov');assert.equal(clock.dateTime,'2026-11-30T03:42:00.000Z');
 const html=c.run(`header(new Date('2026-11-28T18:56:00Z'))`);assert.match(html,/<h1>Hello, Your workspace<\/h1>/);assert.match(html,/12:26 AM IST/);assert.doesNotMatch(html,/<h1>Junction/);assert.doesNotMatch(html,/Good morning|Good evening|clarity|personal workspace/);
 const source=fs.readFileSync(require('node:path').join(__dirname,'../dashboard/studio.js'),'utf8');assert.match(source,/visibilitychange',tickUI/);assert.match(source,/focus',tickUI/);assert.match(source,/pageshow',tickUI/);
});
test('relative activity times use IST days and expose unchanged audit evidence only in details',()=>{
 const c=context();assert.equal(c.run(`relativeTime('2026-11-29T05:55:00+05:30',new Date('2026-11-29T06:00:00+05:30'))`),'5m ago');assert.equal(c.run(`relativeTime('2026-11-28T23:59:00+05:30',new Date('2026-11-29T00:01:00+05:30'))`),'Yesterday');
 c.run(`work={recent_activity:[{title:'Research call',source:'Google Calendar',reason:'calendar.cancel · exact-ID readback verified',at:'2026-11-29T00:26:00+05:30'},{title:'Write brief',status:'done',reason:'Completed by you.',at:'2026-11-29T00:20:00+05:30'}]};let auditBefore=JSON.stringify(work);`);
 const html=c.run('activityItems()'),summary=html.split('<summary>')[1].split('</summary>')[0];assert.match(summary,/Cancelled Research call/);assert.doesNotMatch(summary.replace(/<[^>]*>/g,''),/exact-ID|00:26|November|2026/);assert.match(html,/exact-ID readback verified/);assert.match(html,/29 Nov/);assert.match(html,/Completed Write brief/);assert.equal(c.run('JSON.stringify(work)===auditBefore'),true);
 assert.equal(c.run(`activitySummary({title:'Call',source:'Google Calendar',reason:'calendar.decline · exact-ID readback verified'})`),'Declined invitation: Call');assert.equal(c.run(`activitySummary({title:'Call',source:'Google Calendar',reason:'calendar.remove · exact-ID readback verified'})`),'Removed from calendar: Call');assert.equal(c.run(`activitySummary({title:'Call',reason:'Write failed during readback'})`),'Change failed: Call');
});

test('Junction is visible branding while persisted keys and protocol identity stay compatible',()=>{
 const c=context();c.run(`work={tasks:{},updates:{}}`);assert.match(c.run('brand()'),/>Junction</);assert.match(c.run('brand()'),/<img src="\/junction-icon.svg\?v=logo-a" alt="" width="31" height="33">/);assert.doesNotMatch(c.run('brand()'),/m12 3 2.5/);assert.match(c.run('header()'),/Talk to Junction/);assert.doesNotMatch(c.run('header()'),/Jarvis/);
 const index=fs.readFileSync(require('node:path').join(__dirname,'../dashboard/index.html'),'utf8');assert.match(index,/<title>Junction · Overview/);assert.match(index,/Talk to Junction/);assert.doesNotMatch(index,/Jarvis/);
 const source=fs.readFileSync(require('node:path').join(__dirname,'../dashboard/studio.js'),'utf8');assert.match(source,/document.title=`Junction ·/);assert.match(source,/X-Jarvis-Token/);assert.match(source,/jarvis-studio-draft/);
});
test('task rows keep aligned project text and a labelled priority badge without duration numbers',()=>{
 const c=context();c.run(`work={day:{pending_today:['t']},tomorrow:{date:'2026-11-30'}};`);
 const html=c.run(`taskRow({id:'t',title:'Review material',status:'pending',project:'Research',minutes:35,urgency:'high'})`);assert.match(html,/is-high-priority/);assert.match(html,/<div class="task-description">Research<\/div>/);assert.match(html,/class="task-high-priority" aria-label="High priority">High priority/);assert.doesNotMatch(html,/35| min|project-dot/);
 const compact=c.run(`taskRow({id:'t',title:'Review material',status:'pending',project:'Research',minutes:25,urgency:'high'},true,true)`);assert.match(compact,/>High priority</);assert.doesNotMatch(compact,/Research|25 min/);
});
test('new focus duration is adjustable and independent of task estimate; active timer uses session snapshot',()=>{
 const c=context();c.run(`work={tasks:{t:{id:'t',title:'Read evidence',project:'Research',minutes:75}},day:{current:'t',focus:null}}`);
 const idle=c.run('focus()');assert.match(idle,/data-focus-duration="t".*value="25"/);assert.match(idle,/not a task completion estimate/);assert.match(idle,/min focus session/);assert.doesNotMatch(idle,/value="75"/);
 c.nodes.set('focus-timer',{});c.nodes.set('timer-caption',{});c.nodes.set('focus-progress',{});c.run(`work.day.focus={task_id:'t',started_at:null,elapsed_seconds:600,duration_minutes:12};work.day.focus_duration_minutes=12;let savedTimer=JSON.stringify(work.day.focus);updateTimer();`);
 assert.equal(c.nodes.get('focus-timer').textContent,'2:00');assert.equal(c.nodes.get('focus-progress').max,720);assert.equal(c.run('JSON.stringify(work.day.focus)===savedTimer'),true);assert.doesNotMatch(c.run('focus()'),/data-focus-duration=/);
});
test('starting focus sends the selected session duration without editing the task estimate',async()=>{
 const c=context(),sent=[];c.run('render=()=>{};toast=()=>{};');c.fetch=async(url,opt)=>{sent.push(JSON.parse(opt.body));return {ok:true,json:async()=>({reply:'Started'})}};
 c.button={closest(){return {querySelector(){return {value:'45',reportValidity(){return true}}}}}};
 await c.run(`taskAction('start','stable-task-id',button)`);assert.equal(sent[0].duration_minutes,45);assert.equal(sent[0].task_id,'stable-task-id');assert.equal(sent[0].action,'start');assert.equal(sent[0].minutes,undefined);
});

test('overview groups Today first before taking ten, with full count and All open navigation',()=>{
 const c=context();c.run(`work={tasks:Object.fromEntries(Array.from({length:14},(_,i)=>['t'+i,{id:'t'+i,title:'Task '+i,status:i===2?'waiting':'pending',project:'Work',minutes:25,backlog:i===3,deferred_until:i===1?'2026-11-30':null}])),day:{all_open:['t9','t0','t1','t2','t3','t4','t5','t6','t7','t8','t10','t11','t12','t13'],pending_today:[],working_today:['t0']},tomorrow:{date:'2026-11-30'}}`);
 const html=c.run('taskList(true)');assert.equal((html.match(/data-task-row=/g)||[]).length,10);assert.match(html,/Pending tasks<span class="count">14/);assert.match(html,/data-page="tasks" data-task-filter="all"/);assert.match(html,/data-task-row="t1"/);assert.match(html,/data-task-row="t2"/);assert.match(html,/data-task-row="t3"/);assert.ok(html.indexOf('data-task-row="t0"')<html.indexOf('data-task-row="t9"'));assert.doesNotMatch(html,/data-task-row="t10"|pending-scope|overdue/);
 c.run(`page='tasks';filter='all'`);const all=c.run('taskList(false)');assert.equal((all.match(/data-task-row=/g)||[]).length,14);assert.equal((all.match(/data-drag-task=/g)||[]).length,14);assert.match(all,/All open/);assert.doesNotMatch(all,/Overdue|Start task/);
 const stats=c.run('stats()');assert.match(stats,/>14<\/span>/);assert.match(stats,/>1<\/span>.*Working today/);assert.doesNotMatch(stats,/In progress/);
});
test('dropping a ten-row preview saves the complete global order without losing hidden tasks',async()=>{
 const c=context();c.document.body={classList:{remove(){}}};c.document.querySelector=()=>null;
 c.run(`let recordedOrder,recordedScope;saveTaskOrder=async(order,scope)=>{recordedOrder=order;recordedScope=scope};work={day:{all_open:Array.from({length:14},(_,i)=>'t'+i)}};let rows=Array.from({length:10},(_,i)=>({dataset:{taskRow:'t'+i},style:{}}));dragState={id:'t9',scope:'all',rows,valid:true,clone:{remove(){}},row:{classList:{remove(){}}},handle:{setAttribute(){},focus(){}},list:{querySelectorAll(){return [rows[9],...rows.slice(0,9)]}}};finishDrag(true);`);
 await Promise.resolve();assert.deepEqual(JSON.parse(c.run('JSON.stringify(recordedOrder)')),['t9','t0','t1','t2','t3','t4','t5','t6','t7','t8','t10','t11','t12','t13']);assert.equal(c.run('recordedScope'),'all');
});
test('refresh summary uses successful check times, with warnings and source specifics in expandable details',()=>{
 const c=context();c.run(`work={sync:{gmail_checked_at:'2026-11-29T06:00:00+05:30',calendar_checked_at:'2026-11-29T05:00:00+05:30',agenda_checked_at:'2026-11-29T06:10:00+05:30',checked_at:'2026-11-29T08:00:00+05:30',issues:{gmail:'Gmail read failed'}},chat_history:{last_successful_check:'2026-11-29T05:30:00+05:30'},day_recommendation:{generated_at:'2026-11-29T09:00:00+05:30'}}`);
 assert.equal(c.run('refreshState().last'),'2026-11-29T06:10:00+05:30');assert.equal(c.run(`updatedLabel(refreshState().last,new Date('2026-11-29T06:15:00+05:30'))`),'Last updated 5 minutes ago');assert.equal(c.run(`updatedLabel(null)`),'Not updated yet');assert.equal(c.run(`sourceStatus('2026-11-29T06:00:00+05:30',true,new Date('2026-11-29T06:10:00+05:30'))`),'Couldn’t refresh · Saved information from 10 minutes ago');assert.equal(c.run(`sourceStatus(null,true)`),'Couldn’t refresh · No saved information');assert.equal(c.run(`sourceStatus('2026-11-29T06:00:00+05:30',false,new Date('2026-11-29T06:10:00+05:30'))`),'Updated 10 minutes ago');
 const html=c.run('freshness()');assert.match(html,/<details id="source-refresh-details">/);assert.match(html,/Source issue/);assert.match(html,/Couldn’t refresh/);assert.match(html,/Saved information from/);assert.match(html,/Recent chats only/);assert.equal((html.match(/class="source-status-row"/g)||[]).length,3);assert.doesNotMatch(html,/Gmail read failed|Successful check:|Last attempt:|More source evidence|Actual chat reads|fingerprint|Account-wide/);const collapsed=html.split('<details')[0];assert.doesNotMatch(collapsed,/Gmail|Calendar|Recent chats only/);
 c.run(`work={tasks:{},day:{},sync:{},chat_history:{}}`);assert.match(c.run('freshness()'),/Not updated yet/);assert.match(c.run('freshness()'),/Incomplete refresh/);
});

test('All open date labels never turn Backlog or unscheduled records into Today',()=>{
 const c=context();c.run(`work={day:{working_today:['today']},tomorrow:{date:'2026-11-30'}}`);
 assert.equal(c.run(`taskDateLabel({id:'back',status:'waiting',backlog:true})`),'Backlog');assert.equal(c.run(`taskDateLabel({id:'next',status:'pending',deferred_until:'2026-11-30'})`),'Tomorrow');assert.equal(c.run(`taskDateLabel({id:'today',status:'pending'})`),'Today');assert.equal(c.run(`taskDateLabel({id:'undated',status:'pending'})`),'No date');
});

test('midnight and wake refresh saved task buckets once without source acquisition',async()=>{
 const c=context();c.run(`work={day:{date:'2026-11-29'}};let dayReads=0;refreshWork=async()=>{dayReads++;work.day.date='2026-11-30'};`);
 c.run(`checkTaskDay(new Date('2026-11-29T23:59:59+05:30'))`);assert.equal(c.run('dayReads'),0);
 c.run(`checkTaskDay(new Date('2026-11-30T00:00:00+05:30'));checkTaskDay(new Date('2026-11-30T00:00:01+05:30'))`);
 await Promise.resolve();await Promise.resolve();assert.equal(c.run('dayReads'),1);
 c.run(`taskDayAttempt=0;work.day.date='2026-11-26';checkTaskDay(new Date('2026-11-30T08:00:00+05:30'))`);
 await Promise.resolve();await Promise.resolve();assert.equal(c.run('dayReads'),2);
});

test('Backlog Move to Today saves directly through the task service and returns committed state',async()=>{
 const c=context(),sent=[];c.run(`work={tasks:{b:{id:'b',title:'Return this work',status:'waiting',backlog:true}},day:{backlog:['b']}};render=()=>{};toast=()=>{};`);
 c.button={dataset:{id:'b',taskMenuAction:'today'}};
 c.fetch=async(url,opt)=>{sent.push({url,...JSON.parse(opt.body)});return {ok:true,json:async()=>({reply:'Returned',work:{tasks:{b:{id:'b',status:'waiting',scheduled_date:'2026-11-30'}},day:{working_today:['b']}}})}};
 await c.run('runTaskMenu(button)');assert.equal(sent.length,1);assert.equal(sent[0].url,'/api/workday/task');assert.equal(sent[0].action,'restore');assert.equal(sent[0].task_id,'b');assert.equal(c.run('work.day.working_today[0]'),'b');
});

test('scratchpad cards show editable text and labelled deletion without task conversion',()=>{
 const c=context();c.run(`work={local_notes:[{id:'n',kind:'capture',title:'Preserved legacy title',text:'A short thought.\\nA second line.',at:'2026-11-29T04:00:22+05:30',task_id:'keep-task'}]}`);
 const html=c.run('notesPage()');assert.match(html,/data-note-edit="n"/);assert.match(html,/A short thought/);assert.match(html,/Delete note/);assert.match(html,/29 Nov/);assert.doesNotMatch(html,/Make task|Task created|data-note-action="convert"|04:00:22 IST|Preserved legacy title/);
 assert.match(c.run('brand()'),/<a class="brand" href="#home" data-page="home"/);assert.match(c.run('brand()'),/Junction — Overview/);
 const source=fs.readFileSync(require('node:path').join(__dirname,'../dashboard/studio.js'),'utf8');
 assert.match(source,/<input type="hidden" name="note_id"/);assert.doesNotMatch(source,/<input type="hidden" name="id"/);
});

test('scratchpad save failure retains text and reuses the save reference without creating task requests',async()=>{
 const c=context(),sent=[],status={},input={value:'Do not lose this text'},button={disabled:false};let count=0;
 c.FormData=class{constructor(){return new Map([['text',input.value],['note_id',''],['kind','capture'],['revision','']])}};
 c.form={dataset:{draftKey:'scratch-note:new'},querySelector:s=>s==='textarea'?input:s==='[type=submit]'?button:status};
 c.run(`render=()=>{};toast=()=>{};closeDetails=()=>{};storeManualDraft=()=>({id:'repeat-note-reference-12345'});`);c.nodes.set('note-form',c.form);
 c.fetch=async(url,opt)=>{sent.push({url,...JSON.parse(opt.body)});return {ok:++count>1,json:async()=>count===1?{error:'A disposable save error'}:{reply:'Saved',work:{}}}};
 await c.run('saveScratchNote(form)');assert.equal(input.value,'Do not lose this text');assert.equal(input.readOnly,false);assert.match(status.textContent,/save error/);
 await c.run('saveScratchNote(form)');assert.equal(sent[0].request_id,sent[1].request_id);assert.equal(sent[1].url,'/api/workday/note');assert.equal(sent[1].action,'create');assert.equal(sent[1].task_id,undefined);
});

test('partial refresh exits loading, enables retry, and does not claim no new tasks',()=>{
 const c=context(),status={},button={setAttribute(){}};c.nodes.set('refresh-status',status);c.nodes.set('plan-day',button);
 c.run(`work={tasks:{},day_recommendation:{generated_at:'2026-11-29T12:00:00Z',priorities:[],outcome:{failed_sources:['ChatGPT']}}};currentJob={status:'partial',route:{operation:'refresh_plan'}};renderRefresh();`);
 assert.equal(button.disabled,false);assert.doesNotMatch(status.innerHTML,/class="spinner"/);assert.match(status.innerHTML,/Refresh incomplete/);
 assert.match(c.run('suggestionCard()'),/Source check incomplete/);assert.doesNotMatch(c.run('suggestionCard()'),/No new tasks found/);
 c.run(`work.day_recommendation.outcome.failed_sources=[];currentJob.status='failed';`);
 assert.doesNotMatch(c.run('suggestionCard()'),/No new tasks found/);
});

test('fresh research keeps an unfinished task visible with its existing destination link',()=>{
 const c=context();c.run(`work={tasks:{existing:{id:'existing',title:'Compare audiences',status:'pending'}},day_recommendation:{id:'fresh',research_version:1,priorities:[{task_id:'proposal',proposal_id:'proposal',title:'Compare audiences',existing_task_id:'existing',existing_task_label:'Already in Tomorrow',source:{}}]}};`);
 assert.equal(c.run('openRecommendations().length'),1);const link=c.run('researchTaskLink(openRecommendations()[0])');assert.match(link,/data-task="existing"/);assert.match(link,/Already in Tomorrow/);
 c.run(`work.day_recommendation.priorities[0].accepted_task_id='existing';`);assert.equal(c.run('openRecommendations().length'),0);
});


test('Overview stable grouping preserves manual order within Today, Tomorrow and Backlog without changing All open',()=>{
 const c=context();c.run(`work={tasks:Object.fromEntries(['b1','d2','m2','b2','d1','m1'].map(id=>[id,{id,title:id,status:'pending',project:'Personal'}])),day:{all_open:['b1','d2','m2','b2','d1','m1'],working_today:['d1','d2'],tomorrow:['m1','m2'],backlog:['b1','b2']}};`);
 const baseline=c.run('JSON.stringify(work)');assert.deepEqual(JSON.parse(c.run('JSON.stringify(overviewOpenIds())')),['d2','d1','m2','m1','b1','b2']);
 assert.equal(c.run('JSON.stringify(work)'),baseline);
 c.run(`page='tasks';filter='all'`);const all=c.run('taskList(false)');const ids=[...all.matchAll(/data-task-row="([^"]+)"/g)].map(m=>m[1]);assert.deepEqual(ids,['b1','d2','m2','b2','d1','m1']);
});
test('Overview drag merges only each group into its saved slots, retaining hidden and unrelated order',()=>{
 const c=context();c.run(`work={day:{all_open:['b1','d2','m2','b2','d1','m1','hidden'],working_today:['d1','d2'],tomorrow:['m1','m2']}};`);
 assert.deepEqual(JSON.parse(c.run(`JSON.stringify(mergeDraggedOrder(['d1','d2','m2','m1','b1','b2'],'all',true))`)),['b1','d1','m2','b2','d2','m1','hidden']);
 assert.deepEqual(JSON.parse(c.run(`JSON.stringify(mergeDraggedOrder(['b2','d2','m2','b1','d1','m1'],'all',true))`)),['b2','d2','m2','b1','d1','m1','hidden']);
 // Crossing a visual group boundary never changes task dates or normalizes the
 // saved global interleaving merely because the Overview is grouped.
 assert.deepEqual(JSON.parse(c.run(`JSON.stringify(mergeDraggedOrder(['m2','d2','m1','d1','b1','b2'],'all',true))`)),['b1','d2','m2','b2','d1','m1','hidden']);
});
test('new committed task membership is adopted immediately by Overview and completion refills its ten slots',()=>{
 const c=context();c.run(`let rendered='';render=()=>{rendered=taskList(true)};work={tasks:Object.fromEntries(Array.from({length:12},(_,i)=>['t'+i,{id:'t'+i,title:'Work '+i,status:'pending',project:'Personal'}])),day:{all_open:Array.from({length:12},(_,i)=>'t'+i),working_today:['t10','t11'],tomorrow:[]}};`);
 const next=JSON.parse(c.run('JSON.stringify(work)'));next.tasks.new={id:'new',title:'New Today action',status:'pending',project:'Personal'};next.day.all_open.push('new');next.day.working_today.push('new');c.data={work:next};c.run('takeWork(data)');let ids=[...c.run('rendered').matchAll(/data-task-row="([^"]+)"/g)].map(m=>m[1]);assert.deepEqual(ids.slice(0,3),['t10','t11','new']);assert.equal(ids.length,10);
 const moved=structuredClone(next);moved.day.working_today.push('t5');c.data={work:moved};c.run('takeWork(data)');ids=[...c.run('rendered').matchAll(/data-task-row="([^"]+)"/g)].map(m=>m[1]);assert.deepEqual(ids.slice(0,4),['t5','t10','t11','new']);
 const completed=structuredClone(moved);completed.tasks.t10.status='done';completed.day.all_open=completed.day.all_open.filter(id=>id!=='t10');completed.day.working_today=completed.day.working_today.filter(id=>id!=='t10');c.data={work:completed};c.run('takeWork(data)');ids=[...c.run('rendered').matchAll(/data-task-row="([^"]+)"/g)].map(m=>m[1]);assert.equal(ids.length,10);assert.ok(!ids.includes('t10'));assert.deepEqual(ids.slice(0,3),['t5','t11','new']);
});

test('Backlog filter exposes persistent drag handles and matches Overview Backlog order',()=>{
 const c=context();c.run(`work={tasks:Object.fromEntries(['old','today','new','tomorrow','middle'].map(id=>[id,{id,title:id,status:'pending',project:'Personal'}])),day:{all_open:['today','new','middle','old','tomorrow'],working_today:['today'],tomorrow:['tomorrow'],backlog:['new','middle','old']}};page='tasks';filter='backlog';`);
 const html=c.run('taskList(false)'),ids=[...html.matchAll(/data-task-row="([^"]+)"/g)].map(m=>m[1]);
 assert.deepEqual(ids,['new','middle','old']);assert.equal((html.match(/data-drag-task=/g)||[]).length,3);
 assert.deepEqual(JSON.parse(c.run('JSON.stringify(overviewOpenIds())')),['today','tomorrow','new','middle','old']);
 assert.deepEqual(JSON.parse(c.run(`JSON.stringify(mergeDraggedOrder(['old','new','middle'],'all'))`)),['today','old','new','middle','tomorrow']);
 c.run(`work.day.all_open=mergeDraggedOrder(['old','new','middle'],'all');work.day.backlog=['old','new','middle'];`);
 const reloaded=c.run('taskList(false)');assert.deepEqual([...reloaded.matchAll(/data-task-row="([^"]+)"/g)].map(m=>m[1]),['old','new','middle']);
 assert.deepEqual(JSON.parse(c.run('JSON.stringify(overviewOpenIds())')),['today','tomorrow','old','new','middle']);
});

test('active focus exposes inline Extend beside Pause or Resume with a native submit form',()=>{
 const c=context();c.run(`work={tasks:{t:{id:'t',title:'Private focus task',project:'Personal',status:'pending'}},day:{current:'t',focus:{session_id:'session-one',task_id:'t',started_at:'2026-12-04T09:00:00Z',elapsed_seconds:0,duration_minutes:25},focus_session_id:'session-one',focus_duration_seconds:1500}};`);
 let html=c.run('focus()');assert.ok(html.indexOf('Pause')<html.indexOf('>Extend</button>'));assert.ok(html.indexOf('>Extend</button>')<html.indexOf('>Done</button>'));assert.doesNotMatch(html,/<form id="focus-extension-form"/);
 c.run(`focusExtension={task_id:'t',session_id:'session-one',minutes:'7',open:true};work.day.focus.started_at=null;`);html=c.run('focus()');assert.match(html,/Resume/);assert.match(html,/<form id="focus-extension-form"/);assert.match(html,/Additional minutes/);assert.match(html,/type="number" min="1" max="1440" step="1" required/);assert.match(html,/value="7"/);assert.match(html,/<button type="submit" class="primary">Add time/);
 c.run(`work.day.focus=null;`);assert.doesNotMatch(c.run('focus()'),/>Extend</);
});
test('extension countdown and progress share the exact saved total without changing running time',()=>{
 const c=context();for(const id of ['focus-timer','timer-caption','focus-progress'])c.nodes.set(id,{});
 c.run(`Date.now=()=>Date.parse('2026-12-04T09:10:00Z');work={tasks:{t:{id:'t',minutes:25}},day:{current:'t',focus:{task_id:'t',started_at:'2026-12-04T09:00:00Z',elapsed_seconds:120},focus_duration_seconds:1800}};updateTimer();`);
 assert.equal(c.nodes.get('focus-timer').textContent,'18:00');assert.equal(c.nodes.get('focus-progress').max,1800);assert.equal(c.nodes.get('focus-progress').value,720);
 c.run(`work.day.focus.started_at=null;work.day.focus.elapsed_seconds=720;work.day.focus_duration_seconds=2100;updateTimer();`);assert.equal(c.nodes.get('focus-timer').textContent,'23:00');assert.equal(c.nodes.get('focus-progress').value,720);
 c.run(`work.day.focus_duration_seconds=720.2;updateTimer();`);assert.equal(c.nodes.get('focus-timer').textContent,'0:01');
});
test('lost extension response keeps its request ID across retry and page reload',async()=>{
 const c=context(),sent=[];let attempt=0;
 const input={value:'5',readOnly:false},button={},status={},form={reportValidity:()=>true,querySelector:s=>s==='input'?input:s==='button'?button:status};c.form=form;
 c.run(`render=()=>{};toast=()=>{};work={day:{current:'t',focus_session_id:'sid'}};focusExtension={task_id:'t',session_id:'sid',minutes:'5',request_id:'existing-request-id-12345',open:true};`);
 c.fetch=async(url,opt)=>{sent.push({url,...JSON.parse(opt.body)});if(++attempt===1)throw new Error('Connection interrupted');return {ok:true,json:async()=>({reply:'Added 5 minutes.',work:{day:{}}})};};
 await c.run('extendFocus(form)');assert.match(status.textContent,/Connection interrupted/);assert.equal(input.readOnly,false);assert.equal(button.disabled,false);
 const retained=c.run(`sessionStorage.getItem('jarvis-focus-extension')`);c.restored=retained;c.run(`focusExtension=JSON.parse(restored)`);await c.run('extendFocus(form)');
 assert.equal(sent[0].request_id,sent[1].request_id);assert.equal(sent[0].session_id,'sid');assert.equal(sent[0].additional_minutes,5);assert.equal(sent[0].action,'extend');assert.equal(sent[0].url,'/api/workday/task');assert.equal(c.run('focusExtension'),null);assert.equal(c.run(`sessionStorage.getItem('jarvis-focus-extension')`),null);
});
test('double submit is blocked while an extension request is in flight',async()=>{
 const c=context();let resolve,count=0;const pending=new Promise(r=>resolve=r);const input={value:'8'},button={},status={};c.form={reportValidity:()=>true,querySelector:s=>s==='input'?input:s==='button'?button:status};
 c.run(`render=()=>{};toast=()=>{};work={day:{current:'t',focus_session_id:'sid'}};focusExtension={task_id:'t',session_id:'sid',minutes:'8',request_id:'retry-12345',open:true}`);
 c.fetch=async()=>{count++;await pending;return {ok:true,json:async()=>({reply:'Saved',work:{day:{}}})};};const first=c.run('extendFocus(form)');await c.run('extendFocus(form)');assert.equal(count,1);assert.equal(button.disabled,true);resolve();await first;
});
