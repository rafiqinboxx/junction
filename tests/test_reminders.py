"""Isolated real SQLite/actions/outbox tests; Calendar and model outputs are fixtures."""
import copy,datetime as dt,json,sys,tempfile,threading,time,unittest,uuid
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'deploy/whatsapp'))
import dashboard as app
import conversation as conv
import conversation_channels as channels
from reminders import IST,action,reconcile,auto_id,eligible,notification_key
from reminder_scheduler import Scheduler
from whatsapp_checkpoint import Store
from test_conversation import plan,action as typed,InlineThread
from workday import change_task
REAL_THREAD=threading.Thread

class Reader:
    def __init__(self):self.rows={};self.failed=False
    def events(self,start,end):
        if self.failed:raise ValueError('Temporary provider failure')
        return 'owner@example.com',list(copy.deepcopy(self.rows).values())
    def event(self,calendar,ident):
        if self.failed:raise ValueError('Temporary provider failure')
        return copy.deepcopy(self.rows.get(ident,{'id':ident,'event_id':ident,'status':'cancelled'}))

class Reminders(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.at=dt.datetime(2026,12,1,7,0,tzinfo=IST);self.epoch=self.at.timestamp()
        self.patches=[patch.object(app,'DATA',Path(self.tmp.name)),patch.object(app,'current_time',side_effect=lambda:dt.datetime.fromtimestamp(self.epoch,IST)),patch.object(app.threading,'Thread',InlineThread)]
        for p in self.patches:p.start()
        self.settings={'service_token':'s'*40,'allowed_sender':'919000000001','phone_number_id':'111222333','default_handler':'junction','reminders_enabled':True}
        self.store=Store(self.settings,clock=lambda:self.epoch);self.store.init();self.reader=Reader();self.scheduler=Scheduler(self.store,self.reader,clock=lambda:self.epoch);self.scheduler.init();self.store.reminders=self.scheduler
    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.tmp.cleanup()
    def send(self,text,answer,channel=None,ident=None):
        with patch.object(app,'tool_free',return_value=(answer,'fixture')),patch.object(app,'execute',side_effect=AssertionError('No Calendar bookings permitted')):
            _,result=app.route_result(text,ident or uuid.uuid4().hex,channel_id=channel)
        return app.get_job(result['job']['id'])['result'] if result.get('job') else result
    def create(self,seconds=60,task=None,event=None):
        args={'text':'Prepare interview','when':dt.datetime.fromtimestamp(self.epoch+seconds,IST).isoformat(),'target':None,'target_kind':None}
        if task:args.update(target=conv.selector(ident=task),target_kind='task')
        if event:args.update(target=conv.selector(ident=event),target_kind='calendar')
        return self.send('Remind me to prepare interview',plan(typed('reminder.create',**args)))['outcomes'][0]['reminder']['id']
    def row(self,ident):return app.state()['notification_reminders'][ident]
    def event(self,ident='event',start='2026-12-01T08:00:00+05:30',**fields):
        row={'id':ident,'event_id':ident,'calendar_id':'owner@example.com','title':'Interview','start':start,'end':'2026-12-01T08:30:00+05:30','status':'confirmed',**fields};self.reader.rows[ident]=row;return row
    def accept(self,delivery,provider='provider-alert'):
        return self.scheduler.result({**delivery,'outcome':'accepted','provider_id':provider})
    def permit(self,delivery):
        return self.scheduler.recheck({**delivery,'payload':{'messaging_product':'whatsapp','to':self.settings['allowed_sender'],'type':'template','template':{}}})
    def packet(self,ident,text,quote=None):
        m={'id':ident,'from':self.settings['allowed_sender'],'timestamp':str(int(self.epoch)),'type':'text','text':{'body':text}}
        if quote:m['context']={'id':quote}
        return {'metadata':{'phone_number_id':self.settings['phone_number_id']},'messages':[m]}
    def test_both_channels_share_records_and_edit_cancel_without_calendar_writes(self):
        ident=self.create();when='2026-12-01T09:00:00+05:30'
        self.send('Move Prepare interview reminder to 9 am',plan(typed('reminder.update',target=conv.selector(ident=ident),when=when)),channel='whatsapp:test')
        self.assertEqual(self.row(ident)['due_at'],when)
        result=self.send('Cancel that reminder',plan(typed('reminder.cancel',target=conv.selector(reference='last'))),channel='whatsapp:test')
        self.assertEqual(self.row(ident)['status'],'cancelled');self.assertEqual(len(app.state()['notification_reminders']),1)
    def test_missing_time_clarifies_and_resumes_same_draft(self):
        result=self.send('Remind me to prepare interview',plan(typed('reminder.create',text='Prepare interview')))
        self.assertEqual(result['status'],'clarification')
        result=self.send('Tomorrow at 8 am',plan(resolution={'choice_ids':[],'value':'2026-12-02T08:00:00+05:30'}))
        self.assertEqual(result['status'],'complete');self.assertIn('2 Dec 2026',result['reply'])
    def test_legacy_reminder_tool_maps_to_notification_not_booking(self):
        r=self.send('Remind me to prepare interview tomorrow at 8 am',plan(typed('calendar.remind',title='Prepare interview',start='2026-12-02T08:00:00+05:30')))
        self.assertEqual(r['outcomes'][0]['tool'],'reminder.create');self.assertTrue(app.state()['notification_reminders'])
    def test_request_retry_creates_one_schedule(self):
        request=uuid.uuid4().hex;answer=plan(typed('reminder.create',text='Prepare interview',when='2026-12-02T08:00:00+05:30'))
        self.send('Remind me tomorrow at 8 am',answer,ident=request);self.send('Remind me tomorrow at 8 am',answer,ident=request)
        self.assertEqual(len(app.state()['notification_reminders']),1)
    def test_task_completion_and_deletion_cancel_outstanding_linked_reminders(self):
        for status in ['done','deleted']:
            saved=app.change_state(lambda s:change_task(s,{'action':'add','title':'Linked task'},self.at));task=saved['last_manual_task'];ident=self.create(task=task)
            app.change_state(lambda s:s['tasks'][task].update(status=status))
            self.assertEqual(self.row(ident)['status'],'cancelled')
    def test_8am_30minute_and_onehour_defaults(self):
        self.event();self.scheduler.tick(force=True);ident=auto_id('owner@example.com','event');self.assertEqual(self.row(ident)['due_at'],'2026-12-01T07:30:00+05:30')
        self.send('Remind me an hour before meetings',plan(typed('reminder.settings',enabled=True,minutes=60)))
        self.scheduler.tick(force=True);self.assertEqual(self.row(ident)['due_at'],'2026-12-01T07:00:00+05:30')
    def test_all_day_declined_unanswered_cancelled_excluded_accepted_invite_included(self):
        for ident,fields in [('declined',{'attendees':[{'email':'owner@example.com','response_status':'declined'}]}),('all-day',{'start':'2026-12-01'}),('cancelled',{'status':'cancelled'}),('unanswered',{'attendees':[{'self':True,'responseStatus':'needsAction'}]})]:self.event(ident,**fields)
        self.event('accepted',attendees=[{'email':'owner@example.com','response_status':'accepted'}]);self.scheduler.tick(force=True)
        self.assertEqual(len(app.state()['notification_reminders']),1)
    def test_single_event_override_does_not_change_global_default(self):
        self.event();self.scheduler.tick(force=True)
        self.send('For the interview remind me an hour before',plan(typed('reminder.event',target=conv.selector(ident='event'),minutes=45,enabled=True)))
        self.assertEqual(app.state()['meeting_reminder_settings']['minutes'],30)
        self.assertEqual(self.row(auto_id('owner@example.com','event'))['due_at'],'2026-12-01T07:15:00+05:30')
    def test_disable_and_reenable_automatic_schedules(self):
        self.event();self.scheduler.tick(force=True);ident=auto_id('owner@example.com','event')
        self.send('Turn off automatic meeting reminders',plan(typed('reminder.settings',enabled=False)))
        self.epoch+=1800;self.scheduler.tick();self.assertIsNone(self.scheduler.claim()['delivery'])
        self.send('Turn automatic meeting reminders on',plan(typed('reminder.settings',enabled=True)))
        self.scheduler.tick(force=True);self.assertIsNotNone(self.scheduler.claim()['delivery'])
    def test_event_rescheduling_rechecked_before_send_and_replacement_due_time(self):
        e=self.event();self.scheduler.tick(force=True);self.epoch+=1800;self.scheduler.queue_due()
        e['start']='2026-12-01T09:00:00+05:30'
        self.assertIsNone(self.scheduler.claim()['delivery']);self.scheduler.queue_due();self.assertIsNone(self.scheduler.claim()['delivery'])
        self.assertEqual(self.row(auto_id('owner@example.com','event'))['due_at'],'2026-12-01T08:30:00+05:30')
        self.epoch+=3600;self.scheduler.queue_due();self.assertIsNotNone(self.scheduler.claim()['delivery'])
    def test_cancel_or_decline_after_queuing_prevents_send(self):
        for field in ['status','attendees']:
            self.event();self.scheduler.tick(force=True);self.epoch=self.at.timestamp()+1800;self.scheduler.queue_due()
            self.reader.rows['event'][field]='cancelled' if field=='status' else [{'self':True,'responseStatus':'declined'}]
            self.assertIsNone(self.scheduler.claim()['delivery'])
            self.epoch=self.at.timestamp()
    def test_disappeared_calendar_event_is_rechecked_and_cancelled_during_poll(self):
        self.event();self.scheduler.tick(force=True);ident=auto_id('owner@example.com','event')
        del self.reader.rows['event'];self.scheduler.tick(force=True)
        self.assertEqual(self.row(ident)['status'],'cancelled')
    def test_same_due_time_can_recover_an_unsent_invalidated_revision(self):
        self.event();self.scheduler.tick(force=True);self.epoch+=1800;self.scheduler.queue_due()
        self.send('Use 15 minute reminders',plan(typed('reminder.settings',enabled=True,minutes=15)))
        self.assertIsNone(self.scheduler.claim()['delivery'])
        self.send('Use 30 minute reminders',plan(typed('reminder.settings',enabled=True,minutes=30)))
        self.scheduler.queue_due();self.assertIsNotNone(self.scheduler.claim()['delivery'])
    def test_duplicate_event_time_automatic_and_explicit_one_alert(self):
        self.event();self.scheduler.tick(force=True);self.create(seconds=1800,event='event');self.epoch+=1800
        self.scheduler.queue_due();self.scheduler.queue_due()
        with app.db() as db:self.assertEqual(db.execute('select count(*) from wa_messages where alert_key is not null').fetchone()[0],1)
    def test_cancellation_after_queue_suppresses_alert(self):
        ident=self.create();self.epoch+=60;self.scheduler.queue_due()
        self.send('Cancel reminder',plan(typed('reminder.cancel',target=conv.selector(ident=ident))))
        self.assertIsNone(self.scheduler.claim()['delivery'])
    def test_late_and_missed_times_explicitly_recorded(self):
        ident=self.create();self.epoch+=180;self.scheduler.queue_due();delivery=self.scheduler.claim()['delivery'];self.assertIn('Delayed reminder',delivery['reply'])
        other=self.create();self.epoch+=86461;self.scheduler.queue_due();self.assertEqual(self.row(other)['status'],'missed')
    def test_restart_persists_schedule_and_uncertain_send_is_never_retried(self):
        ident=self.create();self.epoch+=60;self.scheduler.queue_due();d=self.scheduler.claim()['delivery'];self.assertTrue(d)
        self.store.init();self.scheduler.init();self.scheduler.audit_deliveries();self.scheduler.queue_due()
        self.assertIsNone(self.scheduler.claim()['delivery']);self.assertEqual(self.row(ident)['status'],'uncertain')
    def test_transient_rejection_retries_and_duplicate_result_is_idempotent(self):
        self.create();self.epoch+=60;self.scheduler.queue_due();d=self.scheduler.claim()['delivery']
        self.scheduler.result({**d,'outcome':'retry','provider_id':None,'error':'Meta HTTP 429'})
        self.assertIsNone(self.scheduler.claim()['delivery']);self.epoch+=61;d=self.scheduler.claim()['delivery'];self.accept(d)
        self.assertTrue(self.accept(d)['duplicate']);self.assertIsNone(self.scheduler.claim()['delivery'])
    def test_failed_calendar_read_blocks_and_recovers_without_losing_schedule(self):
        self.event();self.scheduler.tick(force=True);self.epoch+=1800;self.scheduler.queue_due();self.reader.failed=True
        self.assertIsNone(self.scheduler.claim()['delivery']);self.assertIn('could not be verified',self.row(auto_id('owner@example.com','event'))['reason'])
        self.reader.failed=False;self.epoch+=61;self.assertIsNotNone(self.scheduler.claim()['delivery'])
    def test_closed_service_window_requests_template_without_fabricated_user_activity(self):
        self.create();self.epoch+=60;self.scheduler.queue_due();self.assertTrue(self.scheduler.claim()['delivery']['needs_template'])
        with app.db() as db:self.assertEqual(db.execute('select count(*) from wa_sessions').fetchone()[0],0)
    def test_standalone_oppi_status_also_refreshes_service_window(self):
        self.store.route(self.packet('oppi-status','Status'));self.create();self.epoch+=60;self.scheduler.queue_due()
        self.assertFalse(self.scheduler.claim()['delivery']['needs_template'])
    def test_shared_oppi_activity_requires_matching_authorised_pair_and_actual_time(self):
        self.scheduler.claim({'sender':'wrong','phone_id':self.settings['phone_number_id'],'last_user_at':self.epoch})
        with app.db() as db:self.assertEqual(db.execute('select count(*) from wa_sessions').fetchone()[0],0)
        self.scheduler.claim({'sender':self.settings['allowed_sender'],'phone_id':self.settings['phone_number_id'],'last_user_at':self.epoch})
        with app.db() as db:self.assertEqual(db.execute('select count(*) from wa_sessions').fetchone()[0],1)
    def test_quoted_alert_and_unquoted_snooze_preserve_reminder_context(self):
        ident=self.create();self.epoch+=60;self.scheduler.queue_due();d=self.scheduler.claim()['delivery'];self.accept(d)
        e=self.packet('quote-snooze','Remind me again in an hour','provider-alert');self.store.route(e)
        with patch.object(app,'tool_free',return_value=(plan(typed('reminder.snooze',target=conv.selector(reference='last'),when='2026-12-01T08:01:00+05:30')),'fixture')):self.store.process_next()
        self.assertEqual(self.row(ident)['revision'],2);self.assertEqual(self.row(ident)['due_at'],'2026-12-01T08:01:00+05:30')
    def test_claim_is_atomic_across_concurrent_callers(self):
        self.create();self.epoch+=60;self.scheduler.queue_due();results=[]
        # Use real threads, independent of the synchronous Talk test harness.
        from concurrent.futures import ThreadPoolExecutor
        with patch.object(threading,'Thread',REAL_THREAD):
            with ThreadPoolExecutor(max_workers=4) as pool:results=list(pool.map(lambda _:self.scheduler.claim(),range(4)))
        self.assertEqual(sum(bool(x['delivery']) for x in results),1)
    def test_final_send_permit_checks_cancel_after_claim_and_is_single_use(self):
        ident=self.create();self.epoch+=60;d=self.scheduler.claim()['delivery']
        self.send('Cancel reminder',plan(typed('reminder.cancel',target=conv.selector(ident=ident))))
        self.assertFalse(self.permit(d)['send'])
        self.create();self.epoch+=60;d=self.scheduler.claim()['delivery']
        self.assertTrue(self.permit(d)['send']);self.assertFalse(self.permit(d)['send'])
    def test_final_event_recheck_saves_reschedule_instead_of_sending_old_alert(self):
        event=self.event();self.scheduler.tick(force=True);self.epoch+=1800;d=self.scheduler.claim()['delivery']
        event['start']='2026-12-01T09:00:00+05:30';self.assertFalse(self.permit(d)['send'])
        self.assertEqual(self.row(auto_id('owner@example.com','event'))['due_at'],'2026-12-01T08:30:00+05:30')

if __name__=='__main__':unittest.main()
