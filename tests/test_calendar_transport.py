"""Read-only direct transport contracts; no live connections in these tests."""
import tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import calendar_transport as transport

class Fake:
 def __init__(self):
  import threading
  self.lock=threading.RLock();self.setup_ms=4;self.connection_id='fixture';self.calls=[]
 def start(self):return not self.calls
 def call(self,tool,args):
  self.calls.append((tool,args))
  if tool.endswith('list_calendars'):
   data={'calendars':[{'id':'two'}]} if args.get('next_page_token') else {'calendars':[{'id':'one'}],'next_page_token':'cal2'}
  elif tool.endswith('search_events'):
   data={'events':[]} if args.get('next_page_token') or args['calendar_id']=='two' else {'events':[],'next_page_token':'next'}
  else:data={'id':args['event_id']}
  return {'content':[{'type':'text','text':'Action completed.'}],'structuredContent':data}

class TransportTests(unittest.TestCase):
 def test_complete_host_pagination_without_a_model(self):
  fake=Fake();job={'timing':{'tools':[]}}
  with tempfile.TemporaryDirectory() as root,patch.object(transport,'connection',return_value=fake):
   trace=transport.execute('calendar-read',{'action':'list','range_start':'2026-11-28T00:00:00+05:30','range_end':'2026-11-30T00:00:00+05:30'},root,job)
  self.assertEqual(len(trace),5);self.assertEqual([c[1].get('calendar_id') for c in fake.calls[2:]],['one','one','two']);self.assertEqual(job['timing']['connector_process_starts'],1)
 def test_direct_transport_rejects_every_mutation(self):
  for mode,ctx in [('calendar-action',{'action':'verified_remove'}),('calendar-action',{'action':'move'}),('calendar-book',{})]:
   self.assertFalse(transport.supported(mode,ctx))
   with self.assertRaisesRegex(ValueError,'read-only'):transport.execute(mode,ctx,Path('/private/tmp'))
 def test_tool_allowlist_rejects_mutation_even_if_catalog_exposes_it(self):
  conn=transport.Connection('/private/tmp')
  with self.assertRaises(ValueError):conn.call('google_calendar.delete_event',{'event_id':'x'})
 def test_exact_read_retains_structured_result_for_host(self):
  fake=Fake();job={'timing':{'tools':[]}}
  with tempfile.TemporaryDirectory() as root,patch.object(transport,'connection',return_value=fake):
   trace=transport.execute('calendar-read',{'action':'event','calendar_id':'one','event_id':'id'},root,job)
  self.assertEqual(trace[0]['result']['structured_content']['id'],'id')
