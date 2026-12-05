import base64
import copy
import unittest
import sys
from pathlib import Path
from datetime import datetime, timedelta
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'src'))
from studio_view import coming_up, recent_activity, is_qa_event
from planning import IST

class StudioLayoutTests(unittest.TestCase):
    def test_qa_filter_requires_positive_identity_and_preserves_audit(self):
        ident='c1969e612c215438a7b4f9ffdbbeb6f8'
        eid=base64.urlsafe_b64encode((ident+' owner@example.test').encode()).decode().rstrip('=')
        qa={'title':'Studio verification','url':'https://www.google.com/calendar/event?eid='+eid+'&ctz=Asia/Kolkata'}
        real={'title':'Test coherence across Fieldnotes topics','event_id':'real-work'}
        rows=[qa,real];before=copy.deepcopy(rows)
        self.assertEqual(recent_activity(rows,[]),[real]);self.assertEqual(rows,before)
        self.assertFalse(is_qa_event({'title':qa['title'],'event_id':'different'}))

    def test_filtered_updates_fall_back_to_real_local_activity(self):
        self.assertEqual(recent_activity([{'event_id':'c1969e612c215438a7b4f9ffdbbeb6f8'}],[{'title':'Task completed'}]),[{'title':'Task completed'}])

    def test_coming_up_uses_real_times_ignores_cancelled_declined_and_qa(self):
        at=datetime(2026,11,27,12,tzinfo=IST)
        def event(name,offset):
            return {'event_id':name,'start':(at+timedelta(minutes=offset)).isoformat(),'end':(at+timedelta(minutes=offset+30)).isoformat()}
        ongoing=event('ongoing',-10)
        rows=[event('later',60),event('past',-60),{**event('cancelled',5),'status':'cancelled'},
              {**event('declined',5),'response_status':'declined'},event('07ac73bb437e5e4eaa90353498255c84',1),ongoing]
        self.assertEqual(coming_up(rows,at),[ongoing])
        self.assertEqual(coming_up([],at),[])

    def test_all_day_event_and_malformed_record_do_not_break_preview(self):
        at=datetime(2026,11,27,12,tzinfo=IST)
        event={'event_id':'holiday','start':'2026-11-27','end':'2026-11-28'}
        self.assertEqual(coming_up([event,{'start':'unknown'}],at),[event])
