#!/usr/bin/python3
"""Junction Finder launcher controller. No shell, credentials, or application writes."""
import argparse
import contextlib
import fcntl
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import plistlib
import re
import socket
import subprocess
import sys
import time
import urllib.request

class LaunchError(Exception):
    pass

class Controller:
    def __init__(self, resources=None, config=None):
        self.resources = Path(resources or Path(__file__).resolve().parent)
        self.config = config or json.loads((self.resources / 'production.json').read_text())
        self.port = self.config['port']
        self.directory = Path(self.config['working_directory'])
        self.logs = Path(self.config['logs_directory'])
        self.logs.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.log = logging.getLogger('junction-launcher')
        if not self.log.handlers:
            handler = RotatingFileHandler(self.logs/'launcher.log', maxBytes=2*1024*1024, backupCount=2)
            handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
            self.log.addHandler(handler)
            self.log.setLevel(logging.INFO)
        self.domain = 'gui/' + str(os.getuid())
        self.env = os.environ.copy()
        self.env.update(self.config['environment'])

    def run(self, args, timeout=8):
        return subprocess.run(args, cwd=str(self.directory), env=self.env, capture_output=True, text=True, timeout=timeout)

    @contextlib.contextmanager
    def lock(self, timeout=50):
        with (self.logs/'startup.lock').open('a') as handle:
            until = time.monotonic()+timeout
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= until:
                        raise LaunchError('Another Junction launch is still in progress. Try again shortly.')
                    time.sleep(.15)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def listeners(self):
        result = self.run(['/usr/sbin/lsof','-nP','-t','-iTCP:'+str(self.port),'-sTCP:LISTEN'])
        if result.returncode not in (0,1):
            raise LaunchError('Could not inspect port 8787 safely. See the launcher log.')
        return sorted(set(int(p) for p in result.stdout.split() if p.isdigit()))

    def is_production_process(self, pid):
        result = self.run(['/bin/ps','-ww','-p',str(pid),'-o','uid=,command='])
        if result.returncode:
            return False
        row = result.stdout.strip().split(None,1)
        if len(row)!=2 or row[0]!=str(os.getuid()):
            return False
        # ps doesn't quote paths containing spaces. Match the entire script/arg
        # suffix rather than splitting it, and independently check its cwd/bind.
        arguments = self.config['program_arguments']
        suffix = ' '.join(arguments[2:])
        command = row[1]
        if not command.endswith(' -B '+suffix):
            return False
        cwd = self.run(['/usr/sbin/lsof','-a','-p',str(pid),'-d','cwd','-Fn'])
        binds = self.run(['/usr/sbin/lsof','-nP','-a','-p',str(pid),'-iTCP:'+str(self.port),'-sTCP:LISTEN','-Fn'])
        names = [line[1:] for line in binds.stdout.splitlines() if line.startswith('n')]
        return ('n'+str(self.directory)) in cwd.stdout.splitlines() and names == ['127.0.0.1:'+str(self.port)]

    def owner(self):
        pids = self.listeners()
        if not pids:
            return None
        if len(pids)!=1 or not self.is_production_process(pids[0]):
            raise LaunchError('Port 8787 is occupied by another application or an unrecognized server (PID '+', '.join(map(str,pids))+'). Nothing was stopped. Close that application or resolve the conflict, then try Junction again.')
        return pids[0]

    def health(self, pid, timeout=5):
        began=time.monotonic()
        try:
            # Ignore web proxies for the loopback-only application check.
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open('http://127.0.0.1:'+str(self.port)+'/api/work', timeout=timeout) as response:
                if response.status!=200:
                    self.log.warning('application health failed: HTTP %s',response.status)
                    return False
                data = json.loads(response.read(16*1024*1024))
            work = data.get('work')
            if not (isinstance(work,dict) and isinstance(work.get('tasks'),dict) and isinstance(work.get('projects'),dict) and isinstance(work.get('day'),dict) and isinstance(data.get('csrf'),str)):
                self.log.warning('application health failed: invalid saved-work response')
                return False
            return self.owner()==pid
        except (OSError, ValueError, TimeoutError) as error:
            self.log.warning('application health failed after %s ms (request limit %.2fs): %s: %s',
                             round((time.monotonic()-began)*1000),timeout,type(error).__name__,str(error)[:180])
            return False

    def preflight(self):
        for label, path in [('Python',self.config['program_arguments'][0]),('installed server',self.config['program_arguments'][2]),('standalone Codex CLI',self.config['cli_path'])]:
            if not Path(path).is_file():
                raise LaunchError(label+' is missing at '+path+'. Reinstall that existing runtime; your saved data has not been changed.')
        if not self.directory.is_dir():
            raise LaunchError('The installed Junction runtime directory is missing.')

    def job(self, label):
        result = self.run(['/bin/launchctl','print',self.domain+'/'+label])
        if result.returncode:
            return None
        if self.config['program_arguments'][2] not in result.stdout:
            raise LaunchError('The service name '+label+' belongs to an unrecognized job. Nothing was changed.')
        return result.stdout

    def start_job(self):
        self.preflight()
        legacy = self.config['legacy_label']
        session = self.config['session_label']
        if self.job(legacy) is not None:
            label, mode = legacy, 'existing production LaunchAgent'
        else:
            label, mode = session, 'on-demand session job'
            if self.job(session) is None:
                result = self.run(['/bin/launchctl','bootstrap',self.domain,str(self.resources/'Server.plist')])
                if result.returncode:
                    self.log.error('bootstrap failed: %s',result.stderr.strip())
                    raise LaunchError('macOS could not load the on-demand Junction server. See the launcher log.')
        result = self.run(['/bin/launchctl','kickstart',self.domain+'/'+label])
        if result.returncode:
            self.log.error('kickstart failed: %s',result.stderr.strip())
            raise LaunchError('macOS could not start Junction. See the launcher and server logs.')
        self.log.info('start requested: %s',mode)
        return mode

    def ensure(self, timeout=35):
        began = time.monotonic()
        with self.lock():
            pid = self.owner()
            reused = pid is not None
            mode = 'existing healthy server' if reused else self.start_job()
            until = time.monotonic()+timeout
            while time.monotonic()<until:
                pid = self.owner()
                remaining=until-time.monotonic()
                if pid and remaining>0 and self.health(pid, timeout=min(5,remaining)):
                    result = {'ok':True,'pid':pid,'reused':reused,'mode':mode,'url':self.config['url'],'elapsed_ms':round((time.monotonic()-began)*1000)}
                    self.log.info('application healthy: pid=%s reused=%s elapsed_ms=%s',pid,reused,result['elapsed_ms'])
                    return result
                time.sleep(.2)
            raise LaunchError('Junction did not pass its application health check within '+str(timeout)+' seconds. Edge was not opened. See launcher.log and background-error.log.')

    def stop(self):
        with self.lock():
            pid = self.owner()  # Refuse to touch a foreign listener.
            for label in [self.config['legacy_label'],self.config['session_label']]:
                if self.job(label) is not None:
                    result = self.run(['/bin/launchctl','bootout',self.domain+'/'+label])
                    if result.returncode and self.job(label) is not None:
                        raise LaunchError('macOS could not stop '+label+'. See the launcher log.')
            # An explicitly requested stop can also handle a verified manual
            # instance. Never terminate an unrecognized or newly replaced PID.
            now = self.owner()
            if now and now==pid:
                os.kill(now,15)
            until = time.monotonic()+8
            while time.monotonic()<until:
                if self.owner() is None:
                    self.log.info('Junction stopped; data and LaunchAgent files retained')
                    return {'ok':True,'stopped':True}
                time.sleep(.15)
            raise LaunchError('Junction is still stopping. It was not force-killed.')

    def runtime_check(self):
        self.preflight()
        auth = self.run([self.config['cli_path'],'login','status'],timeout=20)
        version = self.run([self.config['cli_path'],'--version'],timeout=10)
        return {'ok':auth.returncode==0 and 'Logged in using ChatGPT' in auth.stdout+auth.stderr,'cli_version':version.stdout.strip(),'chatgpt_login':auth.returncode==0 and 'Logged in using ChatGPT' in auth.stdout+auth.stderr,'cli_realpath':str(Path(self.config['cli_path']).resolve()),'working_directory':str(self.directory),'path':self.env['PATH']}


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument('--stop',action='store_true')
    parser.add_argument('--health',action='store_true')
    parser.add_argument('--check-runtime',action='store_true')
    args = parser.parse_args()
    controller = None
    try:
        config = json.loads((Path(__file__).resolve().parent / 'production.json').read_text())
        if config.get('backend') == 'vps':
            from vps_launcher import VPSController
            controller = VPSController(config=config)
        else:
            controller = Controller(config=config)
        if args.stop:
            result = controller.stop()
        elif args.check_runtime:
            result = controller.runtime_check()
        elif args.health:
            pid = controller.owner()
            result = {'ok':bool(pid and controller.health(pid)),'pid':pid}
        else:
            result = controller.ensure()
        print(json.dumps(result))
        return 0 if result['ok'] else 1
    except Exception as error:
        if controller:
            controller.log.exception('launcher failed')
        print(json.dumps({'ok':False,'error':str(error),'log':str(controller.logs/'launcher.log') if controller else 'Junction launcher configuration could not be loaded.'}))
        return 1

if __name__ == '__main__':
    sys.exit(main())
