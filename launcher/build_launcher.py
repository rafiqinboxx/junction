"""Build a Finder/Dock app from the existing production LaunchAgent configuration."""
from pathlib import Path
import json,plistlib,shutil,subprocess
ROOT=Path(__file__).resolve().parents[1]
B=ROOT/'results/junction-launcher/build'
APP=B/'Junction.app'
production=plistlib.loads((Path.home()/'Library/LaunchAgents/local.jarvis.command-center.plist').read_bytes())
args=production['ProgramArguments'];assert len(args)==5 and args[1]=='-B' and args[-2:]==['--port','8787']
assert all(Path(x).is_absolute() for x in [args[0],args[2],production['WorkingDirectory']])
for directory in ['MacOS','Resources']:(APP/'Contents'/directory).mkdir(parents=True,exist_ok=True)
resources=APP/'Contents/Resources'
config={'program_arguments':args,'working_directory':production['WorkingDirectory'],'environment':production['EnvironmentVariables'],'legacy_label':production['Label'],'session_label':'local.junction.desktop-server','port':8787,'url':'http://127.0.0.1:8787','logs_directory':str(Path.home()/'Library/Logs/Junction'),'stdout_path':production['StandardOutPath'],'stderr_path':production['StandardErrorPath'],'edge_path':'/Applications/Microsoft Edge.app','cli_path':str(Path(production['EnvironmentVariables']['PATH'].split(':')[0])/'codex'),'codex_app_executable':'/Applications/ChatGPT.app/Contents/MacOS/ChatGPT'}
(resources/'production.json').write_text(json.dumps(config,indent=2))
shutil.copy2(ROOT/'launcher/junction_launcher.py',resources/'junction_launcher.py')
shutil.copy2(ROOT/'launcher/verify_after_codex_exit.py',resources/'verify_after_codex_exit.py')
session={'Label':config['session_label'],'ProgramArguments':args,'WorkingDirectory':config['working_directory'],'EnvironmentVariables':config['environment'],'RunAtLoad':False,'KeepAlive':False,'ProcessType':'Background','StandardOutPath':config['stdout_path'],'StandardErrorPath':config['stderr_path']}
with (resources/'Server.plist').open('wb') as f:plistlib.dump(session,f)
verification={'Label':'local.junction.launcher-verification','ProgramArguments':[args[0],'-B',str(Path.home()/'Desktop/Junction.app/Contents/Resources/verify_after_codex_exit.py')],'WorkingDirectory':config['working_directory'],'EnvironmentVariables':config['environment'],'RunAtLoad':False,'KeepAlive':False,'ProcessType':'Background','StandardOutPath':str(Path(config['logs_directory'])/'verification.log'),'StandardErrorPath':str(Path(config['logs_directory'])/'verification-error.log')}
with (resources/'Verification.plist').open('wb') as f:plistlib.dump(verification,f)
info={'CFBundleName':'Junction','CFBundleDisplayName':'Junction','CFBundleIdentifier':'local.junction.desktop-launcher','CFBundleVersion':'1','CFBundleShortVersionString':'1.0','CFBundleExecutable':'Junction','CFBundlePackageType':'APPL','CFBundleIconFile':'Junction.icns','LSMinimumSystemVersion':'11.0','NSHighResolutionCapable':True,'NSHumanReadableCopyright':'Local Junction launcher'}
with (APP/'Contents/Info.plist').open('wb') as f:plistlib.dump(info,f)
(APP/'Contents/PkgInfo').write_bytes(b'APPL????')
subprocess.run(['/usr/bin/clang','-fobjc-arc','-framework','Cocoa','-mmacosx-version-min=11.0',str(ROOT/'launcher/Junction.m'),'-o',str(APP/'Contents/MacOS/Junction')],check=True)
shutil.copy2(ROOT/'assets/brand/Junction.icns',resources/'Junction.icns')
subprocess.run(['/usr/bin/codesign','--force','--sign','-',str(APP)],check=True)
subprocess.run(['/usr/bin/codesign','--verify','--deep','--strict',str(APP)],check=True)
print(APP)
