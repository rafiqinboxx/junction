"""Backlog arrival ordering: isolated SQLite, frozen IST time, no live sends."""
import copy
import json
import tempfile
import unittest
from datetime import datetime,timedelta
from pathlib import Path
from unittest.mock import patch
import dashboard as app
import conversation as conv
from planning import IST
from workday import change_task,rollover_tasks,save_task_order,workday_view,migrate_backlog_order
from test_conversation import action,plan,InlineThread
import test_whatsapp_checkpoint as wa_fixture

BEFORE=datetime(2026,11,30,23,59,58,tzinfo=IST)
MIDNIGHT=BEFORE+timedelta(seconds=2)

def add(saved,title,bucket='today',at=BEFORE):
    change_task(saved,{'action':'add','title':title,'bucket':bucket},at)
    return saved['last_manual_task']

def backlog(saved,at=BEFORE):return workday_view(saved,at)['backlog']

class ArrivalOrder(unittest.TestCase):
    def test_old_task_enters_above_newer_tasks_and_edits_never_reenter(self):
        s={};old=add(s,'Old task',at=BEFORE-timedelta(days=10));a=add(s,'First backlog','backlog');b=add(s,'Second backlog','backlog',BEFORE+timedelta(milliseconds=1))
        at=BEFORE+timedelta(seconds=1)
        change_task(s,{'action':'defer','task_id':old,'until':'backlog'},at)
        self.assertEqual(backlog(s),[old,b,a]);stamp=s['tasks'][old]['backlog_entered_at']
        change_task(s,{'action':'edit','task_id':a,'title':'Renamed oldest backlog','project':'Personal'},at)
        change_task(s,{'action':'set_priority','task_id':a,'urgent':True},at)
        self.assertEqual(backlog(s),[old,b,a]);self.assertEqual(s['tasks'][old]['backlog_entered_at'],stamp)
        kept=copy.deepcopy(s)
        change_task(s,{'action':'defer','task_id':a,'until':'backlog'},at)
        self.assertEqual(s,kept)

    def test_midnight_batch_keeps_previous_today_order_above_existing_backlog(self):
        s={};a=add(s,'Existing backlog A','backlog');b=add(s,'Existing backlog B','backlog')
        first=add(s,'Today first');second=add(s,'Today second');future=add(s,'Tomorrow work','tomorrow')
        save_task_order(s,[a,second,b,first,future],BEFORE,scope='all')
        protected=copy.deepcopy(s['tasks'])
        rollover_tasks(s,MIDNIGHT)
        self.assertEqual(backlog(s,MIDNIGHT),[second,first,a,b]);self.assertEqual(workday_view(s,MIDNIGHT)['working_today'],[future])
        for i in [first,second]:self.assertEqual(s['tasks'][i]['backlog_entered_at'],MIDNIGHT.isoformat())
        for i,t in protected.items():
            for k,v in t.items():
                if k not in ['backlog','updated_at']:self.assertEqual(s['tasks'][i][k],v)
        unchanged=copy.deepcopy(s)
        for _ in range(3):self.assertFalse(rollover_tasks(s,MIDNIGHT+timedelta(hours=2)))
        self.assertEqual(s,unchanged)

    def test_new_arrivals_keep_dragged_backlog_order_and_return_is_a_new_entry(self):
        s={};a=add(s,'One','backlog');b=add(s,'Two','backlog');c=add(s,'Three','backlog')
        save_task_order(s,[b,a,c],BEFORE,scope='all')
        original_time=s['tasks'][b]['backlog_entered_at'];at=BEFORE+timedelta(seconds=1)
        d=add(s,'New arrival','backlog',at)
        self.assertEqual(backlog(s),[d,b,a,c])
        change_task(s,{'action':'restore','task_id':c},at)
        change_task(s,{'action':'defer','task_id':c,'until':'backlog'},at+timedelta(milliseconds=1))
        self.assertEqual(backlog(s),[c,d,b,a]);self.assertEqual(s['tasks'][b]['backlog_entered_at'],original_time)

    def test_running_focus_enters_only_after_it_stops(self):
        s={};a=add(s,'Existing work','backlog');running=add(s,'Running task');batch=add(s,'Batch task')
        change_task(s,{'action':'start','task_id':running},BEFORE)
        rollover_tasks(s,MIDNIGHT);self.assertEqual(backlog(s,MIDNIGHT),[batch,a]);self.assertNotIn('backlog_entered_at',s['tasks'][running])
        later=MIDNIGHT+timedelta(minutes=5);change_task(s,{'action':'pause','task_id':running},later);rollover_tasks(s,later)
        self.assertEqual(backlog(s,later),[running,batch,a]);self.assertEqual(s['tasks'][running]['backlog_entered_at'],later.isoformat())

    def test_legacy_repair_uses_transition_times_preserves_batch_order_and_other_data(self):
        s={};a=add(s,'Old backlog A','backlog',BEFORE-timedelta(days=1));b=add(s,'Old backlog B','backlog',BEFORE-timedelta(days=1))
        first=add(s,'Rolled first');second=add(s,'Rolled second');later=add(s,'Later arrival','backlog',MIDNIGHT+timedelta(minutes=2))
        save_task_order(s,[a,second,b,first,later],BEFORE,scope='all')
        # Historical implementation set membership and audit entries but left order unchanged.
        from planning import record_change
        for i in [first,second]:
            s['tasks'][i]['backlog']=True
            record_change(s,MIDNIGHT.isoformat(),s['tasks'][i],detail='Moved to Backlog after scheduled day 2026-11-30.')
        s.pop('backlog_order_version');s.pop('backlog_order_migration',None)
        for t in s['tasks'].values():t.pop('backlog_entered_at',None)
        before=copy.deepcopy(s['tasks']);self.assertTrue(migrate_backlog_order(s,MIDNIGHT+timedelta(minutes=3)))
        self.assertEqual(backlog(s,MIDNIGHT),[later,second,first,a,b])
        for i,t in before.items():self.assertEqual({k:v for k,v in s['tasks'][i].items() if k!='backlog_entered_at'},t)
        save_task_order(s,[a,first,b,second,later],MIDNIGHT,scope='all')
        kept=copy.deepcopy(s);self.assertFalse(migrate_backlog_order(s,MIDNIGHT));self.assertEqual(s,kept)

    def test_unknown_legacy_entry_does_not_use_creation_or_edit_time(self):
        s={};a=add(s,'Unknown entry A','backlog');b=add(s,'Unknown entry B','backlog')
        s['tasks'][a]['updated_at']='2099-01-01T00:00:00+05:30';s['work_changes']=[];s.pop('backlog_order_version')
        for t in s['tasks'].values():t.pop('backlog_entered_at',None)
        original=backlog(s);migrate_backlog_order(s,BEFORE)
        self.assertEqual(backlog(s),original);self.assertTrue(all('backlog_entered_at' not in t for t in s['tasks'].values()))

class Persistence(unittest.TestCase):
    def test_manual_endpoint_rollover_drag_reload_and_restart_share_saved_order(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(app,'DATA',Path(temp)),patch.object(app,'current_time',return_value=BEFORE) as clock:
            app.init_store()
            def create(title,bucket):
                app.manual_commit('task',{'action':'add','title':title,'bucket':bucket});return app.state()['last_manual_task']
            a=create('Prior backlog','backlog');b=create('Today one','today');c=create('Today two','today')
            app.manual_commit('task-order',{'order':[a,c,b],'scope':'all'})
            clock.return_value=MIDNIGHT;self.assertEqual(app.work_payload(app.state())['day']['backlog'],[c,b,a])
            app.manual_commit('task-order',{'order':[b,a,c],'scope':'all'})
            app.init_store();self.assertEqual(app.work_payload(app.state())['day']['backlog'],[b,a,c])
            d=create('Inserted after drag','backlog');self.assertEqual(app.work_payload(app.state())['day']['backlog'],[d,b,a,c])
            kept=app.state()
            for _ in range(3):self.assertEqual(app.state(),kept)

class Messaging(unittest.TestCase):
    setUp=wa_fixture.CheckpointTests.setUp
    tearDown=wa_fixture.CheckpointTests.tearDown
    event=wa_fixture.CheckpointTests.event
    run_fixture=wa_fixture.CheckpointTests.run_fixture
    def test_whatsapp_and_desktop_talk_moves_share_order_with_no_live_transport(self):
        self.settings['default_handler']='junction'
        # Clock both source channels to one disposable day, independent of test host time.
        with patch.object(app,'current_time',return_value=BEFORE),patch.object(app,'now',return_value=BEFORE.isoformat()):
            app.change_state(lambda s:change_task(s,{'action':'add','title':'Existing backlog','bucket':'backlog'},BEFORE));old=app.state()['last_manual_task']
            self.store.route(self.event('backlog-create','Add a task called New work in Backlog'))
            self.run_fixture(plan(action('task.create',title='New work',when='backlog')))
            created=next(i for i,t in app.state()['tasks'].items() if t['title']=='New work');self.assertEqual(backlog(app.state()),[created,old])
            app.change_state(lambda s:change_task(s,{'action':'add','title':'Move via WhatsApp'},BEFORE));moving=app.state()['last_manual_task']
            self.store.route(self.event('backlog-move','Move Move via WhatsApp to Backlog'))
            self.run_fixture(plan(action('task.reschedule',targets=[conv.selector(ident=moving)],when='backlog')))
            self.assertEqual(backlog(app.state()),[moving,created,old])
            with patch.object(app,'tool_free',return_value=(plan(action('task.reschedule',targets=[conv.selector(ident=old)],when='today')),'fixture')),patch.object(app.threading,'Thread',InlineThread):
                _,r=app.route_result('Move Existing backlog to Today','talk-out');self.assertEqual((app.get_job(r['job']['id'])['result'] if r.get('job') else r)['status'],'complete')
            with patch.object(app,'tool_free',return_value=(plan(action('task.reschedule',targets=[conv.selector(ident=old)],when='backlog')),'fixture')),patch.object(app.threading,'Thread',InlineThread):
                _,r=app.route_result('Move it back to Backlog','talk-in');self.assertEqual((app.get_job(r['job']['id'])['result'] if r.get('job') else r)['status'],'complete')
            self.assertEqual(backlog(app.state()),[old,moving,created]);self.store.init();self.assertEqual(backlog(app.state()),[old,moving,created])
