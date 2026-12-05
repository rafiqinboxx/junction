#!/usr/bin/env python3
"""One private VPS process for desktop Junction, Edge reader and WhatsApp."""
import argparse
import fcntl
import json
import signal
import threading
import time
from pathlib import Path
from http.server import ThreadingHTTPServer
import dashboard as app
from whatsapp_checkpoint import Store, Handler as TransportHandler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, required=True)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--no-sync', action='store_true')
    args = parser.parse_args()
    settings = json.loads(args.config.read_text())
    if any('REPLACE_' in str(value) for value in settings.values()):
        raise SystemExit('Replace every example setting with your own configuration before starting.')
    if settings.get('disposable') is not False or not settings.get('dataset_id'):
        raise SystemExit('An explicit live dataset configuration is required.')
    if (args.data_dir / '.junction-whatsapp-disposable').exists():
        raise SystemExit('A disposable pilot directory cannot become a live workspace.')
    args.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Also prevents two instances from sharing a database by mistake.
    lease = (args.data_dir / '.writer.lock').open('a')
    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    app.PROFILE = {"display_name":settings.get("display_name", "Your workspace"), "storage_label":"Saved on this server", "mode_label":"Connected server · uses your accounts"}
    app.DATA = args.data_dir
    app.DASHBOARD_READY = threading.Event()
    store = Store(settings)
    store.configuration()
    store.init()
    from reminder_scheduler import Scheduler
    reminders=Scheduler(store)
    reminders.init()
    app.REMINDER_SCHEDULER=reminders
    store.reminders=reminders
    stop, wake = threading.Event(), threading.Event()

    class DesktopHandler(app.Handler):
        def do_GET(self):
            if self.path == '/api/instance' and self.trusted_host():
                return self.send(200, {'dataset_id': settings['dataset_id'], 'backend': 'vps',
                                      'disposable': False, 'reader_connected': bool(app.CHAT_BRIDGE.last_poll and time.monotonic()-app.CHAT_BRIDGE.last_poll < 180),
                                      'database': str(app.DATA / 'jarvis.sqlite3')})
            return super().do_GET()

    desktop = ThreadingHTTPServer(('0.0.0.0', 8787), DesktopHandler)
    transport = ThreadingHTTPServer(('0.0.0.0', 8789), TransportHandler)
    transport.store, transport.wake = store, wake

    def work():
        while not stop.is_set():
            try:
                if store.process_next():
                    continue
            except Exception as error:
                print('WhatsApp worker needs review: ' + type(error).__name__, flush=True)
            wake.wait(1)
            wake.clear()

    def shutdown(*_):
        stop.set()
        wake.set()
        for server in (desktop, transport):
            threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    threading.Thread(target=work, name='whatsapp-inbox', daemon=True).start()
    threading.Thread(target=app.rollover_loop, args=(stop,), daemon=True).start()
    if settings.get('reminders_enabled'):
        threading.Thread(target=reminders.loop,args=(stop,),name='reminder-scheduler',daemon=True).start()
    if not args.no_sync:
        threading.Thread(target=app.sync_loop, daemon=True).start()
    threading.Thread(target=transport.serve_forever, daemon=True).start()
    print('Junction live backend ready; desktop and WhatsApp share one database.', flush=True)
    try:
        desktop.serve_forever()
    finally:
        stop.set()
        wake.set()
        desktop.server_close()
        transport.server_close()


if __name__ == '__main__':
    main()
