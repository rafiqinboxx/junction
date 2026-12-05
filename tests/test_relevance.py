import copy, unittest
from datetime import timedelta
from planning import IST,stable_id
from test_normal_usage import AT,ID
from discovery_fixtures import verified_snapshot as apply_snapshot
from chat_history import select_conversations
from chat_commitments import chat_proposals,anchor_dismissals,action_key,evidence_revision
from understanding import extraction_input,store_extractions
from recommendation_dismissals import record as dismiss, migrate

class RelevanceTests(unittest.TestCase):
 def seed(self):
  s={};apply_snapshot(s,{'conversations':[{'id':ID,'title':'Project evidence','url':'https://chatgpt.com/c/'+ID,'messages':[{'id':'m1','role':'assistant','text':'Prepare seven content examples.'}]}]},AT)
  s['context_extractions']={ID:{'fingerprint':s['automatic_chats'][ID]['fingerprint'],'version':3,'items':[{'title':'Compare content examples','kind':'suggested_next_action','quote':'Prepare seven content examples.','message_id':'m1','first_action':'Prepare examples','why':'Not done','source_observed_at':AT.isoformat()}]}}
  return s
 def test_unchanged_dismissal_is_plan_only_and_new_plan_reconsiders(self):
  s=self.seed();ident=next(iter(chat_proposals(s)));s['day_recommendation']={'id':'p1'}
  dismiss(s,'p1',proposal_id=ident,at=AT.isoformat());self.assertFalse(chat_proposals(s))
  same=copy.deepcopy(s);self.assertFalse(chat_proposals(same));self.assertIn(ident,chat_proposals(same,plan_id='p2'))
  self.assertFalse(chat_proposals(same,plan_id='p2')[ident]['renewed_evidence'])
 def test_priority_project_chats_are_not_crowded_out_by_first_four(self):
  s={'projects':{'u':{'id':'u','name':'Fieldnotes','aliases':[]}},'automatic_chats':{}}
  rows=[{'id':f'{i:08x}-1234-1234-1234-123456789abc','title':'Trivial reply '+str(i),'url':f'https://chatgpt.com/c/{i:08x}-1234-1234-1234-123456789abc'} for i in range(12)]
  rows[10]['title']='Consolidate Fieldnotes Knowledge';result=select_conversations(s,rows,AT,limit=8)
  self.assertIn(rows[10]['id'],[r['id'] for r in result['selected']]);self.assertEqual(len(result['selected']),8)
  self.assertFalse(any('YouTube' in x for r in result['selected'] for x in r['selection_reasons']))
 def test_extraction_checks_indexed_chats_outside_latest_four(self):
  s=self.seed();s['chat_history_sync']['latest_ids']=[];s['context_extractions'][ID]['version']=2
  self.assertEqual(extraction_input(s),[])
 def test_suppression_audit_explains_dismissal_and_keeps_quote(self):
  s=self.seed();ident=next(iter(chat_proposals(s)));s['day_recommendation']={'id':'p1'};dismiss(s,'p1',proposal_id=ident);audit=[]
  self.assertFalse(chat_proposals(s,audit));self.assertEqual(audit[0]['reason'],'Dismissed in this plan only');self.assertEqual(audit[0]['source']['quote'],'Prepare seven content examples.')
 def test_rephrased_quote_of_unchanged_message_does_not_revive_dismissal(self):
  s=self.seed();ident=next(iter(chat_proposals(s)));s['day_recommendation']={'id':'p1'};dismiss(s,'p1',proposal_id=ident)
  s['context_extractions'][ID]['items'][0]['quote']='seven content examples.'
  self.assertFalse(chat_proposals(s))
  # An unrelated new turn must not revive an alternate quote from the old message.
  apply_snapshot(s,{'conversations':[{'id':ID,'url':'https://chatgpt.com/c/'+ID,'messages':[{'id':'m2','role':'user','text':'Thank you.'}]}]},AT+timedelta(hours=1))
  self.assertFalse(chat_proposals(s));self.assertIn(ident,chat_proposals(s,plan_id='p2'))
 def test_absence_of_messages_is_never_successful_capture(self):
  with self.assertRaises(ValueError):apply_snapshot({}, {'conversations':[{'id':ID,'url':'https://chatgpt.com/c/'+ID,'messages':[]}]},AT)

class IncrementalUnderstandingTests(unittest.TestCase):
 def seed(self):
  s={};apply_snapshot(s,{'conversations':[{'id':ID,'title':'Misleading title','url':'https://chatgpt.com/c/'+ID,'messages':[{'id':'u1','role':'user','text':'We are comparing audience hypotheses for Fieldnotes.'},{'id':'a1','role':'assistant','text':'Compare two audience hypotheses.'}]}]},AT)
  inputs=extraction_input(s);answer={'conversations':[{'id':ID,'items':[],'resolved':[],'omission':'Discussion only.','understanding':{'purpose':{'text':'Compare Fieldnotes audiences','message_id':'u1','quote':'comparing audience hypotheses for Fieldnotes'},'latest_decisions':[]},'needs_older_context':False}]};store_extractions(s,answer,AT,inputs)
  return s
 def test_unchanged_content_reuses_understanding_without_model_input(self):
  s=self.seed();apply_snapshot(s,{'conversations':[{'id':ID,'title':'Renamed discovery label','url':'https://chatgpt.com/c/'+ID,'messages':[{'id':'u1','role':'user','text':'We are comparing audience hypotheses for Fieldnotes.'},{'id':'a1','role':'assistant','text':'Compare two audience hypotheses.'}]}]},AT+timedelta(minutes=5))
  self.assertEqual(extraction_input(s),[]);self.assertEqual(s['context_extractions'][ID]['understanding']['purpose']['message_id'],'u1')
 def test_delta_contains_changed_message_not_whole_conversation(self):
  s=self.seed()
  # Many old indexed messages are already represented in durable understanding.
  r=s['automatic_chats'][ID]
  for i in range(20):r['excerpts'].insert(0,{**r['excerpts'][0],'message_id':'old'+str(i)})
  old=s['context_extractions'][ID];old['reviewed_messages'].update({e['message_id']:__import__('understanding').message_digest(e) for e in r['excerpts']})
  apply_snapshot(s,{'conversations':[{'id':ID,'url':r['url'],'messages':[{'id':'u2','role':'user','text':'We chose employed professionals as the first audience.'}]}]},AT+timedelta(minutes=1))
  value=extraction_input(s)[0];self.assertEqual(value['window']['mode'],'delta');self.assertEqual(len(value['messages']),2);self.assertIn('u2',[m['id'] for m in value['messages']]);self.assertTrue(value['previous_understanding']['purpose'])
 def test_summary_rejects_title_only_or_invented_evidence(self):
  s=self.seed();store_extractions(s,{'conversations':[{'id':ID,'items':[],'omission':'','understanding':{'purpose':{'text':'Invented','message_id':'title','quote':'Misleading title'},'latest_decisions':[{'text':'Agreed to launch','message_id':'u1','quote':'Agreed to launch'}]}}]},AT)
  u=s['context_extractions'][ID]['understanding'];self.assertEqual(u['purpose']['text'],'Compare Fieldnotes audiences');self.assertFalse(u['latest_decisions'])
 def test_older_context_request_gets_one_bounded_lookback(self):
  s=self.seed();s['context_extractions'][ID]['needs_older_context']=True
  inputs=extraction_input(s);self.assertEqual(inputs[0]['window']['mode'],'bounded_lookback')
  store_extractions(s,{'conversations':[{'id':ID,'items':[],'omission':'Insufficient readable context.','needs_older_context':True}]},AT,inputs)
  self.assertEqual(extraction_input(s),[]);self.assertTrue(s['context_extractions'][ID]['context_gap'])
 def test_model_result_does_not_mark_a_newer_capture_processed(self):
  s=self.seed();s['context_extractions'][ID]['version']=3;inputs=extraction_input(s);s['automatic_chats'][ID]['fingerprint']='newer'
  store_extractions(s,{'conversations':[{'id':ID,'items':[],'omission':'Reviewed old window'}]},AT,inputs)
  self.assertNotEqual(s['context_extractions'][ID]['fingerprint'],'newer');self.assertTrue(extraction_input(s))

 def test_old_unread_indexed_messages_are_not_treated_as_new_delta(self):
  s=self.seed();r=s['automatic_chats'][ID]
  for i in range(20):r['excerpts'].insert(0,{**r['excerpts'][0],'message_id':'unread-old'+str(i)})
  apply_snapshot(s,{'conversations':[{'id':ID,'url':r['url'],'messages':[{'id':'new','role':'user','text':'We chose a first audience.'}]}]},AT+timedelta(minutes=1))
  value=extraction_input(s)[0];self.assertEqual(value['window']['changed_message_ids'],['new']);self.assertFalse(any(m['id'].startswith('unread-old') for m in value['messages']))
