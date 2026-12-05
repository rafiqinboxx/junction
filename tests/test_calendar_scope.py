"""Safety correction contracts. Synthetic Calendar records only; no live calls."""
import copy,json,tempfile,unittest,uuid
from pathlib import Path
from unittest.mock import patch
import dashboard as app
import calendar_execution as ce
import calendar_scope as scope
import conversation as conv
import test_execution as fixtures
from test_conversation import action,plan
from test_router import call
from test_day_plan import AT

class RecurringPolicyTests(unittest.TestCase):
 setUp=fixtures.ExecutionTests.setUp
 tearDown=fixtures.ExecutionTests.tearDown
 event=fixtures.ExecutionTests.event
 search=fixtures.ExecutionTests.search
 run_calendar=fixtures.ExecutionTests.run_calendar
 send=fixtures.ExecutionTests.send
 bulk=fixtures.ExecutionTests.bulk
 def test_single_recurring_block_does_not_prevent_independent_following_actions(self):
  self.event('rec',recurring_event_id='master');self.event('ordinary')
  app.change_state(lambda s:s.update(work_sync={'agenda':{'events':list(self.active.values())}}))
  answer=plan(action('calendar.cancel',target=conv.selector(ident='rec'),all_matches=False,end_date=None),action('calendar.cancel',target=conv.selector(ident='ordinary'),all_matches=False,end_date=None),action('note.create',title='Keep outcome',text='Independent local step'))
  ident=uuid.uuid4().hex;r=self.send('Cancel rec and ordinary, then save note',answer,ident)
  self.assertEqual(r['status'],'partial');self.assertEqual(self.writes,['ordinary']);self.assertEqual(len(r['outcomes']),3);self.assertEqual(r['outcomes'][0]['status'],'blocked');self.assertFalse(r['outcomes'][0]['target_cancellation_verified']);self.assertFalse(r['outcomes'][0]['series_preservation_verified']);self.assertEqual(r['reply'].count(scope.NOTICE),1)
  self.assertFalse(app.state().get('conversation_pending'));self.assertEqual(app.state()['captures'][0]['title'],'Keep outcome')
  r=self.send('Cancel rec and ordinary, then save note',answer,ident);self.assertEqual(self.writes,['ordinary']);self.assertEqual(len(app.state()['captures']),1);self.assertEqual(r['status'],'partial')
 def test_mixed_bulk_retry_preserves_completed_and_blocked_items(self):
  self.event('a');self.event('rec',recurring_event_id='master');self.event('rec2',recurring_event_id='master');self.event('b');self.fail_ids={'b'}
  ident=uuid.uuid4().hex;answer=plan(self.bulk());r=self.send('Cancel all today',answer,ident)
  self.assertEqual(r['status'],'partial');self.assertEqual(self.writes,['a']);self.assertEqual(r['reply'].count(scope.NOTICE),1)
  self.fail_ids.clear();r=self.send('Cancel all today',answer,ident);self.assertEqual(self.writes,['a','b']);self.assertEqual(r['status'],'partial');self.assertNotIn('confirmation',r)
  items=next(iter(app.state()['conversation_turns'][ident]['calendar_batches'].values()))['items'];self.assertEqual([x['status'] for x in items],['complete','blocked','blocked','complete']);self.assertEqual([x['attempts'] for x in items],[1,1,1,2]);self.assertFalse(r['outcomes'][0]['retryable'])
 def test_fresh_read_recurring_marker_blocks_stale_non_recurring_discovery(self):
  stale=self.event('opaque');fresh={**stale,'recurring_event_id':'master'}
  def run(mode,ctx):
   self.assertEqual(mode,'calendar-read');return [call('read_event',{'calendar_id':'one','event_id':'opaque'},fresh)]
  with self.assertRaises(scope.RecurringScopeBlocked):ce.change_event(app,stale,'calendar.cancel',runner=run)
  self.assertEqual(self.active['opaque']['status'],'confirmed')
 def test_recurring_moves_and_invitation_responses_are_blocked(self):
  event=self.event('rec',recurring_event_id='master',organizer={'is_self':False})
  with self.assertRaises(scope.RecurringScopeBlocked):app.move_calendar({'event':event,'when':(AT+__import__('datetime').timedelta(days=1)).isoformat()},lambda *args:self.fail('No runner allowed'))
  with self.assertRaises(scope.RecurringScopeBlocked):ce.change_event(app,event,'calendar.decline',runner=lambda *args:self.fail('No runner allowed'))
 def test_ordinary_target_receipt_never_claims_series_scope(self):
  event=self.event('a')
  with patch.object(app,'run_calendar',side_effect=self.run_calendar):r=ce.change_event(app,event,'calendar.cancel')
  self.assertTrue(r['target_cancellation_verified']);self.assertIsNone(r['series_preservation_verified']);self.assertEqual(r['scope_status'],'not_applicable');self.assertNotIn('this occurrence only',r['reply'])
  self.assertTrue(app.state()['calendar_deletions']['a']['target_cancellation_verified'])
 def test_recording_prior_target_cancellation_does_not_assert_parent_preserved(self):
  event=self.event('rec',recurring_event_id='master');r=ce.commit(app,event,'calendar.cancel',already=True)
  self.assertTrue(r['target_cancellation_verified']);self.assertFalse(r['series_preservation_verified']);self.assertIn('preservation is unverified',r['reply']);self.assertNotIn('this occurrence only',r['reply'])
 def test_runner_boundary_refuses_recurring_without_starting_mutation_runner(self):
  with patch.object(app,'timed_connector',side_effect=AssertionError('No mutation runner')):
   with self.assertRaises(scope.RecurringScopeBlocked):app.run_calendar('calendar-action',{'action':'verified_remove','calendar_id':'one','event_id':'opaque','verified_event':self.event('opaque',recurring_event_id='master')})
 def test_legacy_runner_move_fresh_read_blocks_recurring_parent(self):
  import calendar_transport
  master=self.event('master',recurrence=['RRULE:FREQ=DAILY;COUNT=3']);tr=[call('read_event',{'calendar_id':'one','event_id':'master'},master)]
  with patch.object(calendar_transport,'execute',return_value=tr),patch.object(app,'timed_connector',side_effect=AssertionError('No mutation runner')):
   with self.assertRaises(scope.RecurringScopeBlocked):app.run_calendar('calendar-action',{'action':'move','calendar_id':'one','event_id':'master'})
 def test_observed_parent_cancellation_records_evidence_and_never_calls_write(self):
  parent=self.event('master',recurrence=['RRULE:FREQ=DAILY;COUNT=3']);args={'calendar_id':'one','event_id':'master'};job={}
  with patch.object(app,'timed_connector',side_effect=AssertionError('No write')):
   app.record_calendar_scope_reads([call('read_event',args,parent)],job)
   app.record_calendar_scope_reads([call('read_event',args,{**parent,'status':'cancelled'})],job)
  incident=next(iter(app.state()['calendar_scope_incidents'].values()));self.assertEqual(incident['changed_fields'],['status']);self.assertTrue(incident['writes_paused']);self.assertFalse(incident['retryable']);self.assertIn('no restore',job['scope_discrepancy_notice']);self.assertEqual(incident['before']['snapshot']['status'],'confirmed');self.assertEqual(incident['after']['read_call']['result']['structured_content']['status'],'cancelled')
  with self.assertRaises(scope.RecurringScopeBlocked):scope.require_non_recurring({'event_id':'master','calendar_id':'one'},app.state())
 def test_missing_read_fields_do_not_invent_parent_changes_and_404_is_detected(self):
  parent=self.event('master',recurrence=['RRULE:FREQ=DAILY;COUNT=3']);args={'calendar_id':'one','event_id':'master'};s={}
  scope.observe_reads(s,[call('read_event',args,parent)],AT.isoformat());self.assertFalse(scope.observe_reads(s,[call('read_event',args,{'id':'master','status':'confirmed'})],AT.isoformat()));self.assertFalse(s.get('calendar_scope_incidents'))
  missing={'tool':'google_calendar.read_event','arguments':args,'status':'failed','error':'404 Not found','result':{}}
  found=scope.observe_reads(s,[missing],AT.isoformat());self.assertEqual(found[0]['after']['snapshot']['status'],'not_found')
 def test_legacy_display_is_corrected_without_mutating_audit(self):
  record={'reply':'Cancelled event “rec” · this occurrence only. No task was deleted.','calendar_deleted':{'event_id':'rec'}};before=copy.deepcopy(record);shown=scope.display_receipt(record)
  self.assertEqual(record,before);self.assertNotIn('this occurrence only',shown['reply']);self.assertFalse(shown['series_preservation_verified'])

class SeriesEvidenceTests(unittest.TestCase):
 def seed(self):
  parent={'id':'master','status':'confirmed','recurrence':['RRULE:FREQ=DAILY;COUNT=3'],'start':'2026-11-28T10:00:00+05:30','end':'2026-11-28T10:10:00+05:30'}
  sibling={'id':'sibling','recurring_event_id':'master','status':'confirmed'};event={'event_id':'target','recurring_event_id':'master'};before={'parent':parent,'siblings':[sibling],'complete':True};return event,before,copy.deepcopy(before)
 def test_target_readback_alone_cannot_verify_series(self):
  event,before,after=self.seed();self.assertFalse(scope.verify_series_evidence(event,{}, {})['series_preservation_verified']);after['complete']=False;self.assertFalse(scope.verify_series_evidence(event,before,after)['series_preservation_verified'])
 def test_parent_and_complete_siblings_required_and_positive_proof_cannot_enable_writes(self):
  event,before,after=self.seed();self.assertTrue(scope.verify_series_evidence(event,before,after)['series_preservation_verified'])
  with self.assertRaises(scope.RecurringScopeBlocked):scope.require_non_recurring(event)
  after['parent']['status']='cancelled';self.assertEqual(scope.verify_series_evidence(event,before,after)['scope_status'],'discrepancy')
 def test_unaffected_sibling_change_is_a_discrepancy(self):
  event,before,after=self.seed();after['siblings'][0]['status']='cancelled';self.assertFalse(scope.verify_series_evidence(event,before,after)['series_preservation_verified'])
 def test_occurrence_id_marker_blocks_even_when_metadata_is_missing(self):
  with self.assertRaises(scope.RecurringScopeBlocked):scope.require_non_recurring({'event_id':'master_20261130T171000Z'})
