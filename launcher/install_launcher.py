"""Install the locally built launcher only; never register a login item or touch data."""
from pathlib import Path
import shutil,subprocess
root=Path(__file__).resolve().parents[1];source=root/'results/junction-launcher/build/Junction.app';target=Path.home()/'Desktop/Junction.app'
if target.exists():raise SystemExit('Junction.app already exists on Desktop; left it untouched.')
subprocess.run(['/usr/bin/codesign','--verify','--deep','--strict',str(source)],check=True)
shutil.copytree(source,target)
subprocess.run(['/usr/bin/codesign','--verify','--deep','--strict',str(target)],check=True)
logs=Path.home()/'Library/Logs/Junction';logs.mkdir(mode=0o700,parents=True,exist_ok=True)
print('Installed: '+str(target));print('Logs: '+str(logs))
