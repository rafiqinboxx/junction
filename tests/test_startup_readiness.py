"""Startup keeps saved-work HTTP readiness independent of background sources."""
import io,json,sys,threading,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import dashboard as app

class StartupReadinessTests(unittest.TestCase):
    def handler(self,path='/api/work'):
        h=object.__new__(app.Handler);h.path=path
        h.trusted_host=lambda:True
        h.send=lambda status,content:(status,content)
        return h

    def test_sources_wait_until_first_work_is_delivered(self):
        ready=threading.Event();started=threading.Event();stop=threading.Event()
        def prepare():
            self.assertTrue(ready.is_set());started.set();stop.wait(2)
        class Finished(Exception):pass
        def worker():
            try:app.sync_loop()
            except Finished:pass
        with patch.object(app,'DASHBOARD_READY',ready),patch.object(app,'start_preparation',side_effect=prepare),patch.object(app.SYNC_NOW,'wait',side_effect=Finished):
            thread=threading.Thread(target=worker);thread.start()
            try:
                self.assertFalse(started.wait(.03))
                h=self.handler()
                def send(status,data):
                    self.assertFalse(started.is_set());self.assertFalse(ready.is_set())
                    return status,data
                h.send=send
                with patch.object(app,'state',return_value={}),patch.object(app,'work_payload',return_value={'tasks':{},'projects':{},'day':{}}),patch.object(app,'get_refresh_job',return_value=None):
                    self.assertEqual(h.do_GET()[0],200)
                    self.assertTrue(started.wait(1))
                    # An indefinitely waiting source never blocks later HTTP data.
                    h.send=lambda status,data:(status,data)
                    self.assertEqual(h.do_GET()[0],200)
            finally:stop.set();ready.set();thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_failed_work_response_cannot_release_background_sources(self):
        ready=threading.Event();h=self.handler();h.send=lambda *args:(_ for _ in ()).throw(BrokenPipeError())
        with patch.object(app,'DASHBOARD_READY',ready),patch.object(app,'state',return_value={}),patch.object(app,'work_payload',return_value={}),patch.object(app,'get_refresh_job',return_value=None):
            with self.assertRaises(BrokenPipeError):h.do_GET()
        self.assertFalse(ready.is_set())

    def test_reader_auto_request_is_deferred_not_opened_before_readiness(self):
        from chat_history import Bridge
        ready=threading.Event();bridge=Bridge();h=self.handler('/api/chat-history/request')
        h.command='POST';h.headers={'Origin':'chrome-extension://'+'a'*32,'X-Jarvis-Extension':'a'*32,'Content-Type':'application/json','Content-Length':'2'};h.rfile=io.BytesIO(b'{}')
        with patch.object(app,'DASHBOARD_READY',ready),patch.object(app,'CHAT_BRIDGE',bridge),patch.object(app,'authorized',return_value=True):
            status,result=h.chat_bridge_request('/api/chat-history/request')
            self.assertEqual(status,202);self.assertIsNone(result['request']);self.assertIsNone(bridge.active)
            ready.set();h.rfile=io.BytesIO(b'{}')
            status,result=h.chat_bridge_request('/api/chat-history/request')
            self.assertEqual(status,202);self.assertEqual(result['request']['id'],bridge.active['id'])

    def test_reader_pending_does_not_release_queued_read_before_readiness(self):
        from chat_history import Bridge
        ready=threading.Event();bridge=Bridge();queued=bridge.request();h=self.handler();h.command='GET';h.headers={'Origin':'chrome-extension://'+'a'*32,'X-Jarvis-Extension':'a'*32}
        with patch.object(app,'DASHBOARD_READY',ready),patch.object(app,'CHAT_BRIDGE',bridge),patch.object(app,'authorized',return_value=True),patch.object(app,'state',return_value={}):
            self.assertIsNone(h.chat_bridge_request('/api/chat-history/pending')[1]['request'])
            ready.set();self.assertEqual(h.chat_bridge_request('/api/chat-history/pending')[1]['request']['id'],queued['id'])
