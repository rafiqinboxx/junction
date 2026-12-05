"""Calendar context stays conditional; focusing remains a local task action."""
import copy
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
import dashboard as app
from experience import upcoming_event
from test_planning import AT
from workday import change_task, queue_command, workday_view

class FocusContextTests(unittest.TestCase):
    def setUp(self):
        self.saved={}
        change_task(self.saved,{'action':'add','title':'Draft client response'},AT)
        self.day=workday_view(self.saved,AT)
        self.event={'title':'Client review','start':(AT+timedelta(minutes=20)).isoformat(),
                    'end':(AT+timedelta(minutes=50)).isoformat(),'event_id':'event','calendar_id':'primary'}
        self.saved['work_sync']={'agenda_checked_at':AT.isoformat(),'issues':{},
            'agenda':{'start':(AT-timedelta(hours=1)).isoformat(),'end':(AT+timedelta(days=1)).isoformat(),'events':[self.event]}}
    def test_only_near_or_ongoing_bookings_surface(self):
        self.assertIn('20 min',upcoming_event(self.saved,AT,self.day)['reason'])
        self.event['start']=(AT+timedelta(hours=3)).isoformat()
        self.event['end']=(AT+timedelta(hours=4)).isoformat()
        self.assertIsNone(upcoming_event(self.saved,AT,self.day))
        self.event.update(start=(AT-timedelta(minutes=5)).isoformat(),end=(AT+timedelta(minutes=10)).isoformat())
        self.assertTrue(upcoming_event(self.saved,AT,self.day)['ongoing'])
    def test_completed_declined_and_stale_events_do_not_interrupt(self):
        self.day['links']={'done':{**self.event,'completed':True}}
        self.assertIsNone(upcoming_event(self.saved,AT,self.day))
        self.day['links']={};self.event['response_status']='declined'
        self.assertIsNone(upcoming_event(self.saved,AT,self.day))
        self.event.pop('response_status');self.saved['work_sync']['agenda_checked_at']=(AT-timedelta(hours=3)).isoformat()
        self.assertIsNone(upcoming_event(self.saved,AT,self.day))
    def test_just_confirmed_event_is_available_before_next_source_refresh(self):
        self.saved['work_sync']={}
        self.saved['calendar_adds']={'new':{'event':{**self.event,'confirmed_at':AT.isoformat()}}}
        self.assertEqual(upcoming_event(self.saved,AT,self.day)['event_id'],'event')
        self.assertNotIn('task_bookings',self.saved)
    def test_focus_needs_no_booking_and_completion_stops_it(self):
        queue_command(self.saved,'Start it.',AT)
        self.assertIsNotNone(workday_view(self.saved,AT)['focus'])
        self.assertFalse(self.saved.get('task_bookings'))
        queue_command(self.saved,'Mark it done.',AT+timedelta(minutes=1))
        self.assertIsNone(workday_view(self.saved,AT+timedelta(minutes=1))['focus'])
        self.assertFalse(self.saved.get('task_bookings'))

class ReceiptTests(unittest.TestCase):
    def test_verified_receipt_persists_but_failure_cannot_replace_it(self):
        with tempfile.TemporaryDirectory() as directory,patch.object(app,'DATA',Path(directory)):
            app.init_store()
            block={'event_id':'event','title':'Focus','start':AT.isoformat(),'end':(AT+timedelta(minutes=30)).isoformat(),
                   'url':'https://calendar.google.com/calendar/event?eid=event'}
            result=app.remember_calendar_result({'calendar_block':block,'reply':'Confirmed','work':{'tasks':{}}})
            receipt=copy.deepcopy(app.state()['calendar_receipt'])
            self.assertEqual(result['work']['calendar_receipt'],receipt)
            app.remember_calendar_result({'status':'failed','calendar_block':{**block,'event_id':'unverified'}})
            self.assertEqual(app.state()['calendar_receipt'],receipt)
            app.remember_calendar_result({'reply':'Task saved'})
            self.assertEqual(app.state()['calendar_receipt'],receipt)
