"""Arm one session-only read-only check. It is not a login item or recurring job."""
from pathlib import Path
import json,os,plistlib,shutil,subprocess
APP=Path.home()/'Desktop/Junction.app';resources=APP/'Contents/Resources';config=json.loads((resources/'production.json').read_text());logs=Path(config['logs_directory']);stage=logs/'verification-helper';stage.mkdir(mode=0o700,exist_ok=True)
for name in ['junction_launcher.py','production.json']:shutil.copy2(resources/name,stage/name)
source=(resources/'verify_after_codex_exit.py').read_text().replace('bundle=c.resources.parent.parent',"bundle=Path.home()/'Desktop/Junction.app'")
(stage/'verify_after_codex_exit.py').write_text(source)
label='local.junction.launcher-verification';target='gui/'+str(os.getuid())+'/'+label
old=subprocess.run(['/bin/launchctl','print',target],capture_output=True,text=True)
if old.returncode==0:raise SystemExit('A verifier already exists; it was left untouched.')
job={'Label':label,'ProgramArguments':[config['program_arguments'][0],'-B',str(stage/'verify_after_codex_exit.py')],'WorkingDirectory':config['working_directory'],'EnvironmentVariables':config['environment'],'RunAtLoad':False,'KeepAlive':False,'ProcessType':'Background','StandardOutPath':str(logs/'verification.log'),'StandardErrorPath':str(logs/'verification-error.log')}
plist=stage/'Verification.plist'
with plist.open('wb') as f:plistlib.dump(job,f)
subprocess.run(['/bin/launchctl','bootstrap','gui/'+str(os.getuid()),str(plist)],check=True)
subprocess.run(['/bin/launchctl','kickstart',target],check=True)
print('Armed once for this login session. Result: '+str(logs/'after-codex-exit.json'))
