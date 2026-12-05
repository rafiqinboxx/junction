const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const root=path.join(__dirname,'../n8n');
const workflows=['inbound','replies','reminders'].map(name=>JSON.parse(fs.readFileSync(path.join(root,name+'.json'),'utf8')));
test('all standalone workflow code compiles and exports import inactive',()=>{
 for(const workflow of workflows){
  assert.equal(workflow.active,false);
  assert.equal(workflow.settings.saveDataSuccessExecution,'none');
  for(const node of workflow.nodes){
   if(node.parameters.jsCode)new Function('$input','$',node.parameters.jsCode);
   assert.ok(!node.type.endsWith('.dataTable'));
  }
 }
});
test('native and raw Meta envelopes normalize to the backend event shape',()=>{
 const node=workflows[0].nodes.find(n=>n.name==='Normalize Meta event');
 const normalize=new Function('$input',node.parameters.jsCode);
 const event={metadata:{phone_number_id:'fixture-number'},messages:[{id:'fixture-message',type:'text'}]};
 const run=data=>normalize({all:()=>data.map(json=>({json}))});
 assert.deepEqual(run([event]),[{json:event}]);
 assert.deepEqual(run([{body:{entry:[{changes:[{value:event}]}]}}]),[{json:event}]);
 const receipt={metadata:event.metadata,statuses:[{id:'fixture-provider',status:'delivered'}]};
 assert.deepEqual(run([receipt]),[{json:receipt}]);
 assert.deepEqual(run([{unexpected:'ignored'}]),[]);
});
test('outgoing provider send nodes do not retry automatically',()=>{
 for(const name of ['Send Junction reply','Send reminder']){
  const node=workflows.flatMap(w=>w.nodes).find(n=>n.name===name);
  assert.equal(node.retryOnFail,false);
 }
});
