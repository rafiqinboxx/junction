"""Launchd-managed SSH tunnel; the desktop never starts a local DB writer."""
import json
import os
from pathlib import Path
import time
import urllib.request
from junction_launcher import Controller, LaunchError


class VPSController(Controller):
    def is_production_process(self, pid):
        result = self.run(['/bin/ps', '-ww', '-p', str(pid), '-o', 'uid=,command='])
        row = result.stdout.strip().split(None, 1)
        if result.returncode or len(row) != 2 or row[0] != str(os.getuid()):
            return False
        if row[1] != ' '.join(self.config['tunnel_arguments']):
            return False
        binds = self.run(['/usr/sbin/lsof','-nP','-a','-p',str(pid),'-iTCP:'+str(self.port),'-sTCP:LISTEN','-Fn'])
        return [line[1:] for line in binds.stdout.splitlines() if line.startswith('n')] == ['127.0.0.1:'+str(self.port)]

    def preflight(self):
        if not Path(self.config['tunnel_arguments'][0]).is_file():
            raise LaunchError('The system SSH client is missing.')

    def job(self, label):
        result = self.run(['/bin/launchctl','print',self.domain+'/'+label])
        if result.returncode:
            return None
        if (' '.join(self.config['tunnel_arguments'][1:]) not in result.stdout.replace('\n', ' ') and
                self.config['ssh_host'] not in result.stdout):
            raise LaunchError('The tunnel service name belongs to an unrecognized job. Nothing was changed.')
        if '/usr/bin/ssh' not in result.stdout:
            raise LaunchError('The tunnel service is not SSH. Nothing was changed.')
        return result.stdout

    def start_job(self):
        self.preflight()
        label = self.config['session_label']
        if self.job(label) is None:
            result = self.run(['/bin/launchctl','bootstrap',self.domain,self.config['tunnel_plist']])
            if result.returncode:
                raise LaunchError('macOS could not load the private Junction SSH tunnel. See launcher.log.')
        result = self.run(['/bin/launchctl','kickstart',self.domain+'/'+label])
        if result.returncode:
            raise LaunchError('macOS could not start the Junction SSH tunnel.')
        return 'private VPS through SSH'

    def health(self, pid, timeout=5):
        began = time.monotonic()
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(self.config['url']+'/api/instance',timeout=timeout) as response:
                instance = json.loads(response.read(4096))
            if instance.get('dataset_id') != self.config['dataset_id'] or instance.get('disposable') is not False:
                return False
            remaining = timeout-(time.monotonic()-began)
            return remaining > 0 and super().health(pid, timeout=remaining)
        except (OSError, ValueError, TimeoutError):
            return False

    def stop(self):
        with self.lock():
            pid = self.owner()
            label = self.config['session_label']
            if self.job(label) is not None:
                result = self.run(['/bin/launchctl','bootout',self.domain+'/'+label])
                if result.returncode and self.job(label) is not None:
                    raise LaunchError('macOS could not close the Junction SSH tunnel.')
            until = time.monotonic()+8
            while time.monotonic() < until:
                if self.owner() is None:
                    return {'ok': True, 'stopped': True, 'backend_still_running': True}
                time.sleep(.15)
            raise LaunchError('The Junction tunnel is still closing; it was not force-killed.')

    def runtime_check(self):
        pid = self.owner()
        return {'ok': bool(pid and self.health(pid)), 'backend': 'vps', 'local_database_writer': False}
