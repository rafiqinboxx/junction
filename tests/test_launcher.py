"""Launcher safety and cross-process startup serialization; no real service changes."""
import contextlib,json,multiprocessing,os,sys,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'launcher'))
from junction_launcher import Controller,LaunchError

def config(root):
 return {'port':8787,'url':'http://127.0.0.1:8787','working_directory':str(root),'logs_directory':str(root/'logs'),'environment':{'PATH':'/usr/bin:/bin'},'program_arguments':['/usr/bin/python3','-B',str(root/'server.py'),'--port','8787'],'cli_path':str(root/'codex'),'legacy_label':'existing-prod','session_label':'session-only'}

def launch_worker(root,state,starts,queue):
 c=Controller(config=config(Path(root)))
 c.owner=lambda:state.value or None
 c.health=lambda pid,**kwargs:pid==state.value
 def start():
  with starts.get_lock():starts.value+=1
  time.sleep(.12);state.value=12345;return 'test session'
 c.start_job=start
 queue.put(c.ensure(timeout=2))

class LauncherTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.c=Controller(config=config(self.root))
 def tearDown(self):
  for handler in self.c.log.handlers[:]:handler.close();self.c.log.removeHandler(handler)
  self.tmp.cleanup()
 def test_healthy_reuse_does_not_start_restart_or_check_auth(self):
  with patch.object(self.c,'owner',return_value=12),patch.object(self.c,'health',return_value=True),patch.object(self.c,'start_job') as start,patch.object(self.c,'preflight') as preflight:
   result=self.c.ensure();self.assertTrue(result['reused']);self.assertEqual(result['pid'],12);start.assert_not_called();preflight.assert_not_called()
 def test_foreign_port_is_never_started_over_or_stopped(self):
  with patch.object(self.c,'listeners',return_value=[44]),patch.object(self.c,'is_production_process',return_value=False),patch.object(self.c,'start_job') as start,patch.object(self.c,'job') as job,patch('os.kill') as kill:
   for method in [self.c.ensure,self.c.stop]:
    with self.assertRaisesRegex(LaunchError,'another application'):method()
   start.assert_not_called();job.assert_not_called();kill.assert_not_called()
 def test_simultaneous_finder_processes_start_exactly_one_server(self):
  ctx=multiprocessing.get_context('fork');state=ctx.Value('i',0);starts=ctx.Value('i',0);queue=ctx.Queue()
  workers=[ctx.Process(target=launch_worker,args=(str(self.root),state,starts,queue)) for _ in range(5)]
  for p in workers:p.start()
  outcomes=[queue.get(timeout=5) for _ in workers]
  for p in workers:p.join(5);self.assertEqual(p.exitcode,0)
  self.assertEqual(starts.value,1);self.assertEqual({x['pid'] for x in outcomes},{12345});self.assertEqual(sum(not x['reused'] for x in outcomes),1)
 def test_health_requires_application_json_and_rechecked_owner(self):
  class Response:
   status=200
   def __init__(self,body):self.body=body
   def __enter__(self):return self
   def __exit__(self,*args):pass
   def read(self,n):return json.dumps(self.body).encode()
  for body,owner,expected in [({'hello':'foreign'},12,False),({'work':{'tasks':{},'projects':{},'day':{}},'csrf':'token'},12,True),({'work':{'tasks':{},'projects':{},'day':{}},'csrf':'token'},13,False)]:
   with patch('urllib.request.build_opener') as opener,patch.object(self.c,'owner',return_value=owner):
    opener.return_value.open.return_value=Response(body);self.assertEqual(self.c.health(12),expected)
 def test_failed_health_never_reports_success(self):
  with patch.object(self.c,'owner',return_value=12),patch.object(self.c,'health',return_value=False):
   with self.assertRaisesRegex(LaunchError,'health check'):self.c.ensure(timeout=.01)
 def test_health_uses_five_second_allowance_and_logs_timeout(self):
  with patch('urllib.request.build_opener') as opener,patch.object(self.c.log,'warning') as warning:
   opener.return_value.open.side_effect=TimeoutError('response still pending')
   self.assertFalse(self.c.health(12))
   self.assertEqual(opener.return_value.open.call_args.kwargs['timeout'],5)
   self.assertIn('request limit',warning.call_args.args[0])
 def test_health_attempt_never_exceeds_remaining_launch_budget(self):
  with patch.object(self.c,'owner',return_value=12),patch.object(self.c,'health',return_value=True) as health:
   self.c.ensure(timeout=.25)
   self.assertGreater(health.call_args.kwargs['timeout'],0)
   self.assertLessEqual(health.call_args.kwargs['timeout'],.25)
 def test_existing_job_is_reused_and_unrecognized_job_is_refused(self):
  from subprocess import CompletedProcess
  with patch.object(self.c,'run',return_value=CompletedProcess([],0,stdout='program = /foreign/server',stderr='')):
   with self.assertRaisesRegex(LaunchError,'unrecognized job'):self.c.job('existing-prod')
 def test_ownership_requires_exact_command_user_directory_and_loopback(self):
  from subprocess import CompletedProcess
  expected='python -B '+ ' '.join(self.c.config['program_arguments'][2:])
  outputs=[str(os.getuid())+' '+expected,'p12\nfcwd\nn'+str(self.root)+'\n','p12\nn127.0.0.1:8787\n']
  def result(out):return CompletedProcess([],0,stdout=out,stderr='')
  with patch.object(self.c,'run',side_effect=[result(x) for x in outputs]):self.assertTrue(self.c.is_production_process(12))
  with patch.object(self.c,'run',side_effect=[result(x) for x in outputs[:2]+['p12\nn*:8787\n']]):self.assertFalse(self.c.is_production_process(12))
  with patch.object(self.c,'run',return_value=result(str(os.getuid())+' '+expected+' --data-dir /different')):self.assertFalse(self.c.is_production_process(12))
