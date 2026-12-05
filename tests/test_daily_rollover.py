"""Frozen IST clock and disposable SQLite only: no sources, model or Calendar writes."""
import copy
import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import dashboard as app
from workday import change_task, rollover_tasks, save_task_order, workday_view
from planning import IST, apply_candidates
from test_planning import candidate, evidence

BEFORE = datetime(2026, 11, 29, 23, 59, 58, tzinfo=IST)
MIDNIGHT = BEFORE + timedelta(seconds=2)


class RolloverTests(unittest.TestCase):
    def add(self, saved, title, bucket='today', at=BEFORE):
        change_task(saved, {'action': 'add', 'title': title, 'bucket': bucket}, at)
        return saved['last_manual_task']

    def test_midnight_promotes_by_schedule_and_preserves_deadlines_details_and_order(self):
        saved = {}
        old = self.add(saved, 'Finish old work')
        new = self.add(saved, 'Start scheduled work', 'tomorrow')
        done = self.add(saved, 'Completed work')
        waiting = self.add(saved, 'Await response')
        saved['tasks'][waiting]['status'] = 'waiting'
        saved['tasks'][old].update(project_id='stable-project', project='Linked project', urgency='high',
                                   due_date='2026-12-12', due_time='17:00', context='Saved evidence', first_action='Keep context')
        change_task(saved, {'action': 'complete', 'task_id': done}, BEFORE)
        save_task_order(saved, [new, waiting, old], BEFORE, scope='all')
        protected = copy.deepcopy(saved['tasks'][old])
        completed = copy.deepcopy(saved['tasks'][done])
        order = saved['today_order'][:]
        self.assertFalse(rollover_tasks(saved, BEFORE))
        self.assertTrue(rollover_tasks(saved, MIDNIGHT))
        view = workday_view(saved, MIDNIGHT)
        self.assertEqual(view['working_today'], [new])
        self.assertEqual(set(view['backlog']), {old, waiting})
        self.assertEqual(saved['tasks'][done], completed)
        self.assertEqual(saved['today_order'], order)
        for key in ['project_id', 'project', 'urgency', 'due_date', 'due_time', 'context', 'first_action', 'scheduled_date']:
            self.assertEqual(saved['tasks'][old][key], protected[key])
        after = copy.deepcopy(saved)
        for _ in range(5):
            self.assertFalse(rollover_tasks(saved, MIDNIGHT + timedelta(hours=2)))
        self.assertEqual(saved, after)

    def test_explicit_tomorrow_before_midnight_is_not_swept_and_can_postpone_again(self):
        saved = {}
        task = self.add(saved, 'Postpone explicitly')
        change_task(saved, {'action': 'reschedule', 'task_id': task, 'when': '2026-11-30'}, BEFORE)
        rollover_tasks(saved, MIDNIGHT)
        self.assertIn(task, workday_view(saved, MIDNIGHT)['working_today'])
        self.assertFalse(saved['tasks'][task].get('backlog'))
        change_task(saved, {'action': 'reschedule', 'task_id': task, 'when': '2026-12-01'}, MIDNIGHT)
        rollover_tasks(saved, MIDNIGHT)
        self.assertIn(task, workday_view(saved, MIDNIGHT)['tomorrow'])
        self.assertFalse(saved['tasks'][task].get('backlog'))

    def test_missed_days_use_each_date_and_never_advance_missed_work_to_today(self):
        saved = {}
        old = self.add(saved, 'Missed Today')
        missed = self.add(saved, 'Missed Tomorrow', 'tomorrow')
        current = self.add(saved, 'Scheduled after absence')
        future = self.add(saved, 'Later scheduled work')
        change_task(saved, {'action': 'reschedule', 'task_id': current, 'when': '2026-12-03'}, BEFORE)
        change_task(saved, {'action': 'reschedule', 'task_id': future, 'when': '2026-12-04'}, BEFORE)
        catchup = datetime(2026, 12, 3, 9, tzinfo=IST)
        rollover_tasks(saved, catchup)
        view = workday_view(saved, catchup)
        self.assertEqual(set(view['backlog']), {old, missed})
        self.assertEqual(view['working_today'], [current])
        self.assertEqual(view['tomorrow'], [future])

    def test_running_focus_survives_midnight_and_missed_days_then_moves_when_stopped(self):
        saved = {}
        task = self.add(saved, 'Keep running focus')
        change_task(saved, {'action': 'start', 'task_id': task, 'duration_minutes': 40}, BEFORE)
        focus = copy.deepcopy(saved['focus'])
        rollover_tasks(saved, MIDNIGHT)
        later = MIDNIGHT + timedelta(days=3)
        rollover_tasks(saved, later)
        self.assertEqual(saved['focus'], focus)
        self.assertFalse(saved['tasks'][task].get('backlog'))
        self.assertEqual(workday_view(saved, later)['current'], task)
        self.assertEqual(workday_view(saved, later)['focus_duration_minutes'], 40)
        change_task(saved, {'action': 'pause', 'task_id': task}, later)
        paused = copy.deepcopy(saved['focus'])
        rollover_tasks(saved, later)
        self.assertTrue(saved['tasks'][task]['backlog'])
        self.assertEqual(saved['focus'], paused)
        self.assertNotIn('rollover_deferred_for', saved['tasks'][task])
        after = copy.deepcopy(saved)
        self.assertFalse(rollover_tasks(saved, later))
        self.assertEqual(saved, after)
        # Resume is a focus operation, not an implicit move back to Today.
        change_task(saved, {'action': 'start', 'task_id': task}, later)
        self.assertEqual(saved['focus']['elapsed_seconds'], paused['elapsed_seconds'])
        self.assertEqual(saved['focus']['duration_minutes'], 40)
        self.assertEqual(workday_view(saved, later)['current'], task)
        self.assertTrue(saved['tasks'][task]['backlog'])

    def test_completion_and_rescheduling_override_deferred_focus_move(self):
        for action in ['complete', 'reschedule', 'restore']:
            with self.subTest(action=action):
                saved = {}
                task = self.add(saved, 'Handle explicit choice')
                change_task(saved, {'action': 'start', 'task_id': task}, BEFORE)
                rollover_tasks(saved, MIDNIGHT)
                data = {'action': action, 'task_id': task}
                if action == 'reschedule':data['when'] = '2026-12-02'
                change_task(saved, data, MIDNIGHT)
                rollover_tasks(saved, MIDNIGHT)
                self.assertFalse(saved['tasks'][task].get('backlog'))
                if action == 'complete':self.assertEqual(saved['tasks'][task]['status'], 'done')
                else:self.assertNotIn('rollover_deferred_for', saved['tasks'][task])

    def test_restore_backlog_to_today_keeps_waiting_status_and_deadline(self):
        saved = {}
        task = self.add(saved, 'Return waiting work', 'backlog')
        saved['tasks'][task].update(status='waiting', due_date='2026-12-09', planned_at='2026-12-10')
        change_task(saved, {'action': 'restore', 'task_id': task}, MIDNIGHT)
        rollover_tasks(saved, MIDNIGHT)
        row = saved['tasks'][task]
        self.assertEqual(row['status'], 'waiting')
        self.assertEqual(row['due_date'], '2026-12-09')
        self.assertEqual(row['planned_at'], '2026-12-10')
        self.assertEqual(workday_view(saved, MIDNIGHT)['working_today'], [task])
        self.assertFalse(rollover_tasks(saved, MIDNIGHT))

    def test_legacy_assignment_is_anchored_not_rebased_on_each_startup(self):
        saved = {}
        old = self.add(saved, 'Legacy assignment')
        new = self.add(saved, 'Legacy postponement', 'tomorrow')
        backlog = self.add(saved, 'Legacy backlog', 'backlog')
        for task in saved['tasks'].values():task.pop('scheduled_date')
        rollover_tasks(saved, MIDNIGHT)
        self.assertTrue(saved['tasks'][old]['backlog'])
        self.assertEqual(saved['tasks'][new]['scheduled_date'], '2026-11-30')
        self.assertIsNone(saved['tasks'][backlog]['scheduled_date'])
        after = copy.deepcopy(saved)
        self.assertFalse(rollover_tasks(saved, MIDNIGHT))
        self.assertEqual(saved, after)

    def test_calendar_and_deadlines_cannot_reschedule_canonical_task(self):
        saved = {}
        task = self.add(saved, 'Keep task schedule')
        saved['tasks'][task].update(due_date='2026-12-10', planned_at='2026-12-09T16:00:00+05:30')
        saved['task_bookings'] = {task: {'start':'2026-11-30T15:00:00+05:30', 'end':'2026-11-30T16:00:00+05:30'}}
        self.assertNotIn(task, workday_view(saved, BEFORE)['tomorrow'])
        rollover_tasks(saved, MIDNIGHT)
        self.assertTrue(saved['tasks'][task]['backlog'])
        self.assertEqual(saved['tasks'][task]['due_date'], '2026-12-10')
        self.assertEqual(saved['task_bookings'][task]['start'], '2026-11-30T15:00:00+05:30')

    def test_utc_input_uses_ist_midnight(self):
        saved = {}
        task = self.add(saved, 'Time zone boundary')
        rollover_tasks(saved, datetime(2026, 11, 29, 18, 29, 59, tzinfo=timezone.utc))
        self.assertFalse(saved['tasks'][task].get('backlog'))
        rollover_tasks(saved, datetime(2026, 11, 29, 18, 30, tzinfo=timezone.utc))
        self.assertTrue(saved['tasks'][task]['backlog'])

    def test_source_update_preserves_rollover_and_manual_schedule(self):
        proof = evidence('first', BEFORE - timedelta(hours=2), 'Please review the brief.')
        saved = {}
        ids, _ = apply_candidates(saved, [candidate(proof)], {'first': proof}, {}, BEFORE.isoformat())
        task = ids[0]
        change_task(saved, {'action':'restore', 'task_id':task}, BEFORE)
        rollover_tasks(saved, MIDNIGHT)
        newer = evidence('newer', MIDNIGHT, 'Please review the brief.')
        update = {**candidate(newer), 'existing_id':task}
        apply_candidates(saved, [update], {'newer':newer}, {}, MIDNIGHT.isoformat())
        self.assertTrue(saved['tasks'][task]['backlog'])
        self.assertEqual(saved['tasks'][task]['scheduled_date'], BEFORE.date().isoformat())


class RolloverStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = BEFORE
        self.patches = [patch.object(app, 'DATA', Path(self.tmp.name)),
                        patch.object(app, 'current_time', side_effect=lambda:self.clock),
                        patch.object(app, 'execute', side_effect=AssertionError('No model')),
                        patch.object(app, 'run_calendar', side_effect=AssertionError('No Calendar')),
                        patch.object(app, 'sync_work', side_effect=AssertionError('No sources'))]
        for p in self.patches:p.start()
        app.init_store()

    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.tmp.cleanup()

    def test_startup_catchup_persists_and_repeated_reads_do_not_repeat_audit(self):
        app.manual_commit('task', {'action':'add', 'title':'Catch up after shutdown'})
        task = app.state()['last_manual_task']
        self.clock = MIDNIGHT + timedelta(days=3)
        app.init_store()
        first = app.state()
        self.assertTrue(first['tasks'][task]['backlog'])
        for _ in range(3):self.assertEqual(app.state(), first)
        app.init_store()
        self.assertEqual(app.state(), first)

    def test_running_loop_catches_boundary_without_browser_or_source_refresh(self):
        app.manual_commit('task', {'action':'add', 'title':'Move while server runs'})
        task = app.state()['last_manual_task']
        owner = self
        class Stop:
            stopped = False
            def is_set(self):return self.stopped
            def wait(self, seconds):
                self.asserted_delay = seconds
                if owner.clock == BEFORE:owner.clock = MIDNIGHT
                else:self.stopped = True
        stop = Stop()
        app.rollover_loop(stop)
        self.assertTrue(app.state()['tasks'][task]['backlog'])

    def test_concurrent_checks_commit_once_and_explicit_move_resumes_normally(self):
        app.manual_commit('task', {'action':'add', 'title':'Concurrent midnight check'})
        task = app.state()['last_manual_task']
        self.clock = MIDNIGHT
        threads = [threading.Thread(target=app.state) for _ in range(8)]
        for t in threads:t.start()
        for t in threads:t.join()
        saved = app.state()
        changes = [r for r in saved['work_changes'] if r['reason'].startswith('Moved to Backlog after')]
        self.assertEqual(len(changes), 1)
        data = {'action':'restore', 'task_id':task, 'request_id':'a'*24}
        app.manual_commit('task', data)
        self.assertEqual(app.work_payload(app.state())['day']['working_today'], [task])
        self.assertTrue(app.manual_commit('task', data)['cached'])
        self.assertFalse(app.state()['tasks'][task].get('backlog'))
