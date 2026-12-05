import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'launcher'))
from vps_launcher import VPSController
from junction_launcher import LaunchError


class VPSTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        root=Path(self.temp.name)
        self.c=VPSController(config={'port':8787,'working_directory':str(root),'logs_directory':str(root),
            'environment':{},'tunnel_arguments':['/usr/bin/ssh','-N','example'],'dataset_id':'live',
            'url':'http://127.0.0.1:8787','session_label':'test-tunnel','ssh_host':'example'})
    def tearDown(self):
        for h in self.c.log.handlers[:]:h.close();self.c.log.removeHandler(h)
        self.temp.cleanup()
    def test_local_python_writer_is_never_accepted_as_tunnel(self):
        result=subprocess.CompletedProcess([],0,stdout=str(os.getuid())+' python3 -B dashboard.py',stderr='')
        with patch.object(self.c,'run',return_value=result):
            self.assertFalse(self.c.is_production_process(123))
        with patch.object(self.c,'listeners',return_value=[123]),patch.object(self.c,'is_production_process',return_value=False):
            with self.assertRaises(LaunchError):self.c.ensure()
    def test_wrong_or_disposable_dataset_is_rejected(self):
        class Response:
            def __enter__(self):return self
            def __exit__(self,*a):pass
            def read(self,*a):return json.dumps(self.value).encode()
        for value in [{'dataset_id':'other','disposable':False},{'dataset_id':'live','disposable':True}]:
            response=Response();response.value=value
            with patch('urllib.request.build_opener') as opener:
                opener.return_value.open.return_value=response
                self.assertFalse(self.c.health(123))


if __name__=='__main__':unittest.main()
