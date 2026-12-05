"""One-shot independent read-only verification after the desktop host fully quits."""
from pathlib import Path
import json,os,subprocess,time,traceback
from junction_launcher import Controller
os.umask(0o077)
c=Controller();result_path=c.logs/'after-codex-exit.json';bundle=c.resources.parent.parent

def write(**result):
 result['checked_at']=time.strftime('%Y-%m-%dT%H:%M:%S%z')
 temp=result_path.with_suffix('.new');temp.write_text(json.dumps(result,indent=2));temp.replace(result_path)

def codex_desktop_pids():
 result=c.run(['/bin/ps','-axo','pid=,command='])
 if result.returncode:raise RuntimeError('Cannot verify whether the desktop host has quit.')
 expected=c.config['codex_app_executable'];pids=[]
 for line in result.stdout.splitlines():
  row=line.strip().split(None,1)
  if len(row)==2 and (row[1]==expected or row[1].startswith(expected+' ')):pids.append(int(row[0]))
 return pids

try:
 initial=codex_desktop_pids();write(status='waiting',message='Quit the Codex desktop app with Command-Q. The independent verifier will then launch Junction and check its health, Edge request and saved CLI login.',desktop_pids=initial)
 deadline=time.monotonic()+1200
 while codex_desktop_pids():
  if time.monotonic()>=deadline:
   write(status='not_verified',reason='Codex desktop did not fully quit within the 20-minute verification window.');raise SystemExit(0)
  time.sleep(2)
 write(status='checking',desktop_absent=True)
 log=c.logs/'launcher.log';offset=log.stat().st_size if log.exists() else 0
 opened=c.run(['/usr/bin/open',str(bundle)])
 if opened.returncode:raise RuntimeError('LaunchServices could not open Junction.app: '+opened.stderr.strip())
 deadline=time.monotonic()+50;healthy=False;edge=False;pid=None
 while time.monotonic()<deadline:
  pid=c.owner();healthy=bool(pid and c.health(pid))
  if log.exists():
   with log.open() as f:f.seek(offset);edge='Edge accepted Junction URL after application health check' in f.read()
  if healthy and edge:break
  time.sleep(.3)
 auth=c.runtime_check();still_absent=not codex_desktop_pids()
 parent=c.run(['/bin/ps','-p',str(pid or 0),'-o','ppid=']).stdout.strip()
 passed=healthy and edge and auth['ok'] and still_absent and parent=='1'
 write(status='passed' if passed else 'incomplete',desktop_absent_during_check=still_absent,healthy=healthy,pid=pid,server_parent_pid=parent,edge_url_accepted=edge,cli_auth=auth,application_records_written=False)
except SystemExit:raise
except Exception as error:
 write(status='failed',error=str(error));c.log.error('after-Codex verification failed: %s',traceback.format_exc())
