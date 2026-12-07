"""Today drag selection uses disposable SQLite, with no connected services."""
import copy
import json
import sys
import tempfile
import unittest
import uuid
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import dashboard as app
from workday import workday_view
from test_planning import AT


class ReorderCurrentTaskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(app, 'DATA', Path(self.tmp.name)),
                        patch.object(app, 'current_time', return_value=AT),
                        patch.object(app, 'now', return_value=AT.isoformat()),
                        patch.object(app, 'execute', side_effect=AssertionError('No model call')),
                        patch.object(app, 'run_calendar', side_effect=AssertionError('No calendar call'))]
        for item in self.patches:
            item.start()
        app.init_store()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def save(self, kind, **data):
        return app.manual_commit(kind, {'request_id': uuid.uuid4().hex, **data})

    def add(self, title, bucket='today'):
        self.save('task', action='add', title=title, bucket=bucket)
        return app.state()['last_manual_task']

    def view(self):
        return workday_view(app.state(), AT)

    def test_today_and_overview_drag_replace_old_selection_and_persist(self):
        for scope in ['all', 'today']:
            with self.subTest(scope=scope):
                a, b = [self.add(title) for title in ['Prepare pilot brief', 'Review pilot findings']]
                self.save('task', action='select', task_id=a)
                original = copy.deepcopy(app.state()['tasks'])
                view = self.view()
                key = 'all_open' if scope == 'all' else 'pending_today'
                order = [b] + [i for i in view[key] if i != b]
                result = self.save('task-order', order=order, scope=scope)
                self.assertEqual(result['work']['day']['current'], b)
                app.init_store()
                self.assertEqual(self.view()['current'], b)
                self.assertEqual(app.state()['tasks'], original)
                self.assertIsNone(self.view()['focus'])
                self.assertEqual(self.view()['focus_seconds'], 0)

    def test_priority_and_source_selection_do_not_override_new_first_today(self):
        a, b = [self.add(title) for title in ['Original priority', 'Next deliverable']]
        app.change_state(lambda s: s.update(
            today_priority={'date': AT.date().isoformat(), 'task_id': a},
            source_hold={'date': AT.date().isoformat(), 'task_id': a}))
        self.save('task-order', order=[b, a], scope='all')
        self.assertEqual(self.view()['current'], b)

    def test_tomorrow_and_backlog_drags_do_not_change_current_or_dates(self):
        a, b = [self.add(title) for title in ['First today', 'Explicit choice']]
        t1, t2 = [self.add(title, 'tomorrow') for title in ['Future one', 'Future two']]
        b1, b2 = [self.add(title, 'backlog') for title in ['Later one', 'Later two']]
        self.save('task', action='select', task_id=b)
        original = copy.deepcopy(app.state()['tasks'])
        self.save('task-order', order=[t2, b1, a, t1, b2, b], scope='all')
        app.init_store()
        self.assertEqual(self.view()['current'], b)
        self.assertEqual(app.state()['tasks'], original)
        self.assertEqual(self.view()['working_today'], [a, b])

    def test_only_actionable_today_tasks_can_become_current(self):
        a, b, waiting = [self.add(title) for title in ['Prepare notes', 'Review notes', 'Await response']]
        future = self.add('Future review', 'tomorrow')
        backlog = self.add('Later review', 'backlog')
        app.change_state(lambda s: s['tasks'][waiting].update(status='waiting'))
        self.save('task-order', order=[future, backlog, waiting, b, a], scope='all')
        self.assertEqual(self.view()['current'], b)
        self.assertEqual(app.state()['tasks'][waiting]['status'], 'waiting')

    def test_running_and_paused_sessions_keep_identity_elapsed_and_duration(self):
        for paused in [False, True]:
            with self.subTest(paused=paused):
                a, b = [self.add(title) for title in ['Focus work', 'Another deliverable']]
                self.save('task', action='select', task_id=a)
                self.save('task', action='start', task_id=a, duration_minutes=35)
                if paused:
                    self.save('task', action='pause', task_id=a)
                original = copy.deepcopy(app.state()['focus'])
                order = [b] + [i for i in self.view()['all_open'] if i != b]
                self.save('task-order', order=order, scope='all')
                app.init_store()
                self.assertEqual(self.view()['current'], a)
                self.assertEqual(app.state()['focus'], original)
                self.assertEqual(self.view()['focus_duration_minutes'], 35)
                self.save('task', action='complete', task_id=a)

    def test_replayed_order_cannot_restore_an_older_current_task(self):
        a, b, c = [self.add(title) for title in ['Draft brief', 'Review brief', 'Share brief']]
        data = {'request_id': uuid.uuid4().hex, 'order': [b, a, c], 'scope': 'all'}
        app.manual_commit('task-order', data)
        self.save('task-order', order=[c, b, a], scope='all')
        app.manual_commit('task-order', data)
        app.init_store()
        self.assertEqual(self.view()['current'], c)
        self.assertEqual(self.view()['all_open'], [c, b, a])

    def test_invalid_reorder_leaves_selection_and_tasks_unchanged(self):
        a, b = [self.add(title) for title in ['Prepare session', 'Run session']]
        self.save('task', action='select', task_id=a)
        original = app.state()
        with self.assertRaises(ValueError):
            self.save('task-order', order=[b], scope='all')
        self.assertEqual(app.state(), original)


if __name__ == '__main__':
    unittest.main()
