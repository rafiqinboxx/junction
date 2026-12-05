"""Release boundaries: no external accounts, no imported private workflow state."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
sys.path.insert(0,str(ROOT/'n8n'))
from check_release import check
from build import exports

class ReleaseTests(unittest.TestCase):
    def test_public_selection_and_workflow_contracts(self):
        self.assertEqual(check(),[])
        for name,w in exports().items():
            self.assertEqual(json.loads((ROOT/'n8n'/name).read_text()),w)
            self.assertFalse(w['active'])
            text=json.dumps(w)
            self.assertNotIn('.dataTable',text)
            self.assertNotIn('oppi',text.lower())
            self.assertNotIn('pinData',w)
    def test_standalone_status_message_stays_in_junction_without_oppi(self):
        import dashboard as app
        from whatsapp_checkpoint import Store
        with tempfile.TemporaryDirectory() as folder,patch.object(app,'DATA',Path(folder)):
            settings={'service_token':'fixture-only-not-a-real-secret-00000000',
                      'allowed_sender':'12025550123','phone_number_id':'123456789',
                      'default_handler':'junction','oppi_enabled':False}
            store=Store(settings);store.init()
            packet={'metadata':{'phone_number_id':settings['phone_number_id']},
                    'messages':[{'id':'fixture-standalone-status','from':settings['allowed_sender'],
                                 'type':'text','timestamp':str(int(time.time())),'text':{'body':'status'}}]}
            result=store.route(packet)
            self.assertEqual(result['accepted'],1)
            self.assertIsNone(result['oppi_event'])
    def test_offline_guard_covers_direct_external_boundaries(self):
        spec=importlib.util.spec_from_file_location('junction_run',ROOT/'tools/run.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        for event,args in [('socket.connect',()),('subprocess.Popen',()),('socket.sendto',()),
                           ('socket.gethostbyname',('external.example',))]:
            with self.assertRaises(PermissionError):module.deny_external(event,args)
        module.deny_external('socket.bind',())
