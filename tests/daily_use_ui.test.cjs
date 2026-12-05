const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname,'../dashboard/talk.js'),'utf8');
function component() {
  const elements = new Map();
  const context = vm.createContext({Intl, Date, Math, Set, String, JSON,
    timezone:'Asia/Kolkata',esc:x=>String(x || ''), safeSource:()=>null,
    taskLink:x=>x.title,when:x=>x,slot:()=> '16:00–16:25 IST',dayTitle:x=>x,
    $:id=>{if(!elements.has(id))elements.set(id,{hidden:false,textContent:'',innerHTML:'',value:'',disabled:false,dataset:{},setAttribute(){},addEventListener(){},classList:{toggle(){}}});return elements.get(id);},
    work:{tasks:{},day:{links:{}},next:{date:'2026-11-27'},chat_history:{}}});
  vm.runInContext(source.slice(0,source.indexOf('let displayedPlan;')),context);
  vm.runInContext('let homeStarting=false;let homeJob=null;',context);
  vm.runInContext(source.slice(source.indexOf('function openRecommendationCount'),source.indexOf('window.renderHomeRecommendations')),context);
  return {context,elements,run:s=>vm.runInContext(s,context)};
}
test('an existing plan remains actionable during background preparation; update requires an explicit action',()=>{
  const c=component();c.run(`work.day_recommendation={date:'2026-11-27',partial:true,generated_at:'2026-11-27T14:00:00+05:30',priorities:[]};
    homeJob={status:'running',stage:'google',progress:'Refreshing Gmail and Calendar',route:{background:true}};renderPlanProgress();`);
  assert.equal(c.elements.get('refresh-day-plan').disabled,false);
  assert.match(c.elements.get('plan-feedback').textContent,/Plan ready · background/);
  c.run(`homeJob.status='complete';work.prepared_plan={date:'2026-11-27',generated_at:'2026-11-27T14:02:00+05:30'};renderPlanProgress();`);
  assert.equal(c.elements.get('show-updated-plan').hidden,false);
  assert.equal(c.elements.get('plan-feedback').textContent,'Updated plan ready');
  assert.equal(c.context.work.day_recommendation.generated_at,'2026-11-27T14:00:00+05:30');
});
test('no prepared plan shows truthful in-progress state immediately',()=>{
  const c=component();c.run(`homeJob={status:'running',stage:'chat',progress:'Reading recent ChatGPT context'};renderPlanProgress();`);
  assert.equal(c.elements.get('refresh-day-plan').disabled,true);
  assert.equal(c.elements.get('refresh-day-plan').textContent,'Preparing context…');
  assert.match(c.elements.get('plan-feedback').textContent,/Reading recent ChatGPT context/);
});
test('recommendation includes source ages, rank evidence and all review actions without making an assistant suggestion a commitment',()=>{
  const c=component();const html=c.run(`dayPlanMarkup({date:'2026-11-27',partial:true,considered:[],sources:[
    {name:'ChatGPT recent chats (Edge)',status:'refreshed',last_successful_check:new Date().toISOString()},
    {name:'Gmail',status:'unavailable'},{name:'Google Calendar',status:'cached',last_successful_check:'2026-11-25T00:00:00Z'}],
    priorities:[{task_id:'proposal',preview:true,proposal_id:'proposal',proposal_kind:'suggested_next_action',title:'Test audience fit',
      first_action:'Compare three audiences.',why:'Audience is not chosen.',rank_position:1,ranking_basis:'Unaccepted assistant suggestion',
      source:{name:'ChatGPT recent chats (Edge)',title:'Fieldnotes',observed_at:'2026-11-27T14:00:00Z',quote:'We can test the audience.'}}]})`);
  for(const label of ['Add to Today','Book time','Dismiss','Why this?','Sources used by this plan','Rank 1','Unaccepted assistant suggestion'])assert.ok(html.includes(label),label);
  assert.match(html,/Suggested next action · not yet accepted/);
  assert.match(html,/Gmail<\/strong> unavailable/);
  assert.match(html,/Conversation update time unknown/);
});

test('opening an offered result adopts it without running the refresh command again',async()=>{
  const c=component();const calls=[];
  c.context.request=async(path,value)=>{calls.push([path,value]);return {reply:'Opened the updated plan.',work:{...c.context.work,day_recommendation:c.context.work.prepared_plan}};};
  c.context.takeWork=result=>{c.context.work=result.work;};
  c.context.renderHomeRecommendations=()=>c.run('renderPlanProgress()');
  c.run(`work.prepared_plan={id:'offered',date:'2026-11-27',generated_at:'2026-11-27T14:02:00+05:30',priorities:[]};
    work.day_recommendation={date:'2026-11-27',generated_at:'2026-11-27T14:00:00+05:30',priorities:[]};`);
  c.run(source.slice(source.indexOf('let openingPreparedPlan'),source.indexOf('async function refreshDayPlanFromHome')));
  c.elements.set('day-plan-results',{scrollIntoView(){}});
  await c.run('showUpdatedPlan()');
  assert.equal(calls.length,1);assert.equal(calls[0][0],'/api/workday/prepared-plan');assert.equal(calls[0][1].plan_id,'offered');
  assert.equal(c.context.work.day_recommendation.id,'offered');
  assert.equal(c.elements.get('show-updated-plan').hidden,true);
  assert.equal(c.elements.get('show-updated-plan').disabled,false);
});

test('failed sources distinguish no saved data from an older saved snapshot',()=>{
  const c=component();const workday=fs.readFileSync(require('node:path').join(__dirname,'../dashboard/workday.js'),'utf8');
  c.run(workday.slice(workday.indexOf('function renderFreshness()'),workday.indexOf('function renderReaderAudit()')));
  c.run(`work.sync={issues:{gmail:'Read failed',calendar:'Read failed'},calendar_checked_at:new Date(Date.now()-7200000).toISOString()};renderFreshness();`);
  assert.match(c.elements.get('source-freshness').innerHTML,/Gmail<\/strong> check failed · no saved data/);
  assert.match(c.elements.get('source-freshness').innerHTML,/Calendar<\/strong> check failed · saved 2h old/);
});
