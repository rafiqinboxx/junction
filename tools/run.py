#!/usr/bin/env python3
"""Run a separate Junction workspace. Offline by default; never installs services."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'demo'))


def deny_external(event, args):
    # Applied process-wide before importing the application. Incoming HTTP and
    # local files still work; outbound sockets and child processes cannot run.
    if event in {'socket.gethostbyname', 'socket.gethostbyaddr'} and args[0] not in {'127.0.0.1', 'localhost', '::1'}:
        raise PermissionError('External name resolution is disabled in this local/demo session.')
    if event in {'socket.connect', 'socket.getaddrinfo', 'subprocess.Popen',
                 'os.system', 'os.posix_spawn', 'os.exec', 'os.fork',
                 'socket.sendto', 'socket.sendmsg'}:
        raise PermissionError('External actions are disabled in this local/demo session.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8787)
    parser.add_argument('--data-dir', type=Path)
    parser.add_argument('--config', type=Path, help='Optional profile JSON; see examples/profile.json')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--connected', action='store_true', help='Allow your configured Codex/Google connections and background reads')
    modes.add_argument('--demo', action='store_true', help='Disposable fictional workspace; all external actions blocked')
    args = parser.parse_args()
    if args.demo and args.data_dir:
        parser.error('Demo always uses fresh temporary storage; omit --data-dir.')
    settings = json.loads(args.config.read_text()) if args.config else {}
    display = settings.get('display_name', 'Your workspace')
    if not isinstance(display, str) or not display.strip() or len(display) > 80:
        parser.error('display_name must contain 1–80 characters')
    temporary = tempfile.TemporaryDirectory(prefix='junction-fictional-demo-') if args.demo else None
    directory = Path(temporary.name) if temporary else (args.data_dir or ROOT / '.local/data').expanduser().resolve()
    # Never silently point this release at legacy installed state.
    if 'Application Support/Jarvis' in str(directory) or directory == ROOT / 'data':
        parser.error('Choose a new data directory, separate from an installed Jarvis workspace.')
    os.umask(0o077)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not args.connected:
        sys.addaudithook(deny_external)
    import dashboard as app
    app.DATA = directory
    app.EXTERNAL_DISABLED = not args.connected
    app.PROFILE = {'display_name': 'Avery' if args.demo else display,
                   'storage_label': 'Disposable fictional workspace' if args.demo else 'Saved in this installation',
                   'mode_label': ('Fictional demo · integrations simulated · external actions disabled' if args.demo else
                                  'Connected mode · uses your accounts' if args.connected else
                                  'Local mode · external integrations disabled')}
    if not args.connected:
        def unavailable(*a, **k):
            raise ValueError('External integrations and model interpretation are disabled. Use manual task, project, note and focus controls; reconnect explicitly to use accounts.')
        # Friendly failures at the normal boundaries, plus the process audit
        # guard above for direct transports or a future call path.
        app.execute = unavailable
        app.run_calendar = unavailable
        app.refresh_chat_history = unavailable
        app.refresh_sources = unavailable
        app.sync_work = unavailable
        app.refresh_plan = unavailable
        app.reconcile_discovery = unavailable
    if args.demo:
        from fictional_workspace import seed
        seed(app)
    sys.argv = ['dashboard.py', '--port', str(args.port), '--data-dir', str(directory)]
    if not args.connected:
        sys.argv.append('--no-sync')
    print('Junction mode:', app.PROFILE['mode_label'], flush=True)
    print('Storage:', directory, flush=True)
    try:
        app.main()
    finally:
        if temporary:
            temporary.cleanup()


if __name__ == '__main__':
    main()
