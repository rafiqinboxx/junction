#!/usr/bin/env python3
"""Single-owner WhatsApp checkpoint: durable transport around the real Talk engine.

n8n's native WhatsApp Trigger authenticates Meta's signature. This private service
then authenticates n8n, checks both numbers, commits the inbox before returning,
and uses the same SQLite database for messages, channel context and task records.
No dashboard, source refresh, production data or Google writes are enabled here.
"""
import argparse
import copy
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import dashboard as app
import conversation_channels as channels
from whatsapp_format import format_reply

BUSY = 'Another conversational action is pending. Your draft is retained; wait for its result.'


def oppi_command(text):
    """Only the existing standalone aliases; never words within a request."""
    normalized=re.sub(r'\s+',' ',text.strip()).lower()
    return bool(re.fullmatch(r'status\??|(?:pending|any updates)\s*\?*',normalized))

class Conflict(ValueError):
    pass


def digest(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


class Store:
    def __init__(self, settings, clock=time.time):
        self.settings = settings
        self.clock = clock
        self.processing = threading.Lock()

    def configuration(self):
        data = self.settings() if callable(self.settings) else self.settings
        if not isinstance(data.get('service_token'), str) or len(data['service_token']) < 32:
            raise ValueError('Private service token is not configured.')
        return data

    def init(self):
        app.init_store()
        with app.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS wa_sessions (
                    id TEXT PRIMARY KEY, sender TEXT NOT NULL, phone_id TEXT NOT NULL,
                    last_user_at REAL NOT NULL, updated_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS wa_messages (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id TEXT NOT NULL UNIQUE, request_id TEXT NOT NULL UNIQUE,
                    session_id TEXT NOT NULL, sender TEXT NOT NULL, phone_id TEXT NOT NULL,
                    text TEXT NOT NULL, content_hash TEXT NOT NULL, payload TEXT NOT NULL,
                    received_at REAL NOT NULL, phase TEXT NOT NULL DEFAULT 'queued',
                    result TEXT, reply TEXT, action_status TEXT,
                    send_state TEXT NOT NULL DEFAULT 'not_ready',
                    attempt_id TEXT, send_started REAL, provider_id TEXT,
                    send_error TEXT, duplicate_count INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS wa_delivery_events (
                    event_key TEXT PRIMARY KEY, provider_id TEXT NOT NULL,
                    status TEXT NOT NULL, provider_timestamp TEXT NOT NULL,
                    observed_at REAL NOT NULL, errors TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS wa_routes (
                    message_id TEXT PRIMARY KEY, content_hash TEXT NOT NULL,
                    route TEXT NOT NULL, observed_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS wa_retired (
                    message_id TEXT PRIMARY KEY, provider_id TEXT UNIQUE);
                CREATE TABLE IF NOT EXISTS wa_reply_ids (
                    provider_id TEXT PRIMARY KEY, message_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS wa_origins (
                    provider_id TEXT PRIMARY KEY, service TEXT NOT NULL,
                    sender TEXT NOT NULL, phone_id TEXT NOT NULL,
                    source TEXT NOT NULL, observed_at REAL NOT NULL);
            ''')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(wa_messages)')}
            for name in ['reply_to', 'context_snapshot']:
                if name not in columns:
                    db.execute('ALTER TABLE wa_messages ADD COLUMN ' + name + ' TEXT')
            db.execute('INSERT OR IGNORE INTO wa_reply_ids SELECT provider_id,message_id FROM wa_messages WHERE provider_id IS NOT NULL')
            # Stable request IDs let Talk resume checkpointed local work after a
            # crash. An uncertain outbound send must never be repeated blindly.
            db.execute("UPDATE wa_messages SET phase='queued' WHERE phase='processing'")
            db.execute("UPDATE wa_messages SET send_state='uncertain',send_error='Process stopped during send; reconcile before retry' WHERE send_state='sending'")

    def route(self, event):
        """One stable decision per provider message; Oppi keeps its own ledger.

        Known quoted IDs take precedence over text. In default mode ordinary
        text uses the same persistent Junction session; exact Oppi aliases stay
        on the original Oppi path. Origin evidence comes from n8n's two stored
        Oppi provider-ID ledgers, never from visible message branding.
        """
        config = self.configuration()
        sender, phone = str(config.get('allowed_sender', '')), str(config.get('phone_number_id', ''))
        if not re.fullmatch(r'\d{8,15}', sender) or not re.fullmatch(r'\d+', phone):
            raise ValueError('The authorised account/number pair is not configured.')
        if not isinstance(event, dict) or str((event.get('metadata') or {}).get('phone_number_id', '')) != phone:
            return {'route': 'ignored', 'oppi_event': None}
        opposite, owned = [], []
        accepted = duplicates = 0
        with app.LOCK:
            for message in event.get('messages') or []:
                if not isinstance(message, dict) or str(message.get('from', '')) != sender:
                    continue
                ident = message.get('id')
                if not isinstance(ident, str) or not 1 <= len(ident) <= 512:
                    continue
                text = (message.get('text') or {}).get('body', '')
                if not isinstance(text, str):
                    continue
                quote = str((message.get('context') or {}).get('id') or '')
                prefix = re.match(r'^\s*junction\s*:\s*', text, re.I)
                default_junction=config.get('default_handler')=='junction'
                fingerprint = digest(sender, phone, message.get('type'), text, quote)
                with app.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    # Cutovers retain only transport IDs from the disposable
                    # pilot, never its records or conversational references.
                    if db.execute('SELECT 1 FROM wa_retired WHERE message_id=?', (ident,)).fetchone():
                        duplicates += 1
                        continue
                    retired = bool(quote and db.execute('SELECT 1 FROM wa_retired WHERE provider_id=?', (quote,)).fetchone())
                    prior = db.execute('SELECT * FROM wa_routes WHERE message_id=?', (ident,)).fetchone()
                    if prior and prior['content_hash'] != fingerprint:
                        raise Conflict('A routed message ID was reused with different content.')
                    parent = db.execute('SELECT result FROM wa_messages WHERE (provider_id=? OR message_id IN (SELECT message_id FROM wa_reply_ids WHERE provider_id=?)) AND sender=? AND phone_id=?', (quote, quote, sender, phone)).fetchone() if quote else None
                    evidence=next((x for x in event.get('_oppi_quotes',[]) if isinstance(x,dict) and x.get('provider_id')==quote
                                   and x.get('source') in ['oppi_interactive','oppi_scheduled']),None) if quote else None
                    if evidence:
                        if parent or retired:raise Conflict('Provider ID belongs to both service ledgers; no action dispatched.')
                        db.execute('INSERT OR IGNORE INTO wa_origins VALUES (?,?,?,?,?,?)',
                                   (quote,'oppi',sender,phone,evidence['source'],self.clock()))
                    origin=db.execute('SELECT service FROM wa_origins WHERE provider_id=? AND sender=? AND phone_id=?',
                                      (quote,sender,phone)).fetchone() if quote else None
                    retired = retired or bool(parent and json.loads(parent['result'] or '{}').get('retired'))
                    existing = db.execute('SELECT 1 FROM wa_messages WHERE message_id=?', (ident,)).fetchone()
                    handled_by_oppi=ident in event.get('_oppi_inbound_ids',[])
                    if handled_by_oppi and existing:raise Conflict('Inbound ID belongs to both service ledgers; no action repeated.')
                    if prior:route=prior['route']
                    elif handled_by_oppi:route='oppi'
                    elif origin and origin['service']=='oppi':route='oppi'
                    elif parent or existing or retired:route='junction'
                    elif event.get('_oppi_quote_lookup_failed') and default_junction:route='quote_clarification'
                    elif quote and default_junction:route='quote_clarification'
                    elif prefix:route='junction'
                    elif config.get('oppi_enabled', True) and oppi_command(text):route='oppi'
                    else:route='junction' if default_junction else 'oppi'
                    if not prior:
                        db.execute('INSERT INTO wa_routes VALUES (?,?,?,?)', (ident, fingerprint, route, self.clock()))
                if route == 'oppi':
                    opposite.append(message)
                else:
                    owned.append(message)
                    reply = self.ingest({'metadata': event['metadata'], 'messages': [message]},
                                        routed_text=text[prefix.end():] if prefix else text)
                    accepted += reply['accepted']
                    duplicates += reply['duplicates']
                    if retired and reply['accepted']:
                        with app.db() as db:
                            db.execute("UPDATE wa_messages SET phase='complete',result=?,reply=?,action_status='complete',send_state='pending',context_snapshot='{}' WHERE message_id=? AND phase='queued'",
                                       (json.dumps({'retired': True}), format_reply({'status':'complete','reply':'That reply belongs to the finished disposable pilot. Start a new message with Junction: to use your live workspace.'}), ident))
                    elif route=='quote_clarification' and reply['accepted']:
                        failed=bool(event.get('_oppi_quote_lookup_failed'))
                        result={'status':'failed' if failed else 'clarification',
                                'reply':"I couldn't check the message history safely. Please try again shortly." if failed else
                                        "I can't identify that quoted message. Please name the task or event and the action you want."}
                        with app.db() as db:
                            db.execute("UPDATE wa_messages SET phase='complete',result=?,reply=?,action_status=?,send_state='pending',context_snapshot='{}' WHERE message_id=? AND phase='queued'",
                                       (json.dumps(result),format_reply(result),result['status'],ident))
            if event.get('statuses'):
                self.ingest({'metadata': event['metadata'], 'statuses': event['statuses']})
        # Oppi's original delivery-audit branch remains directly connected to
        # its Settings node. Only its command branch passes through this router.
        opposite_event = {**event, 'messages': opposite} if opposite else None
        # Standalone Oppi commands also open the provider's 24-hour service window.
        if opposite:
            valid=[]
            for m in opposite:
                try:
                    timestamp=int(m.get('timestamp',''))
                    if self.clock()-86400<=timestamp<=self.clock()+300:valid.append(timestamp)
                except (ValueError,TypeError):pass
            if valid:
                session='whatsapp:'+digest(phone,sender)[:40]
                with app.db() as db:
                    db.execute('INSERT INTO wa_sessions VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET last_user_at=MAX(last_user_at,excluded.last_user_at),updated_at=excluded.updated_at',
                               (session,sender,phone,max(valid),self.clock()))
        return {'route': 'oppi' if opposite else ('junction' if owned else 'receipt'),
                'oppi_event': opposite_event, 'accepted': accepted, 'duplicates': duplicates}

    def ingest(self, event, routed_text=None):
        config = self.configuration()
        sender, phone = str(config.get('allowed_sender', '')), str(config.get('phone_number_id', ''))
        if not re.fullmatch(r'\d{8,15}', sender) or not re.fullmatch(r'\d+', phone):
            raise ValueError('Junction test number and authorised sender are not configured.')
        if not isinstance(event, dict):
            raise ValueError('Expected a WhatsApp event.')
        if str((event.get('metadata') or {}).get('phone_number_id', '')) != phone:
            return {'accepted': 0, 'duplicates': 0, 'ignored': 'receiving_number'}
        accepted = duplicates = receipts = 0
        at = self.clock()
        with app.LOCK, app.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for status in event.get('statuses') or []:
                if not isinstance(status, dict) or str(status.get('recipient_id')) != sender:
                    continue
                provider, state = status.get('id'), status.get('status')
                if not provider or state not in ['sent', 'delivered', 'read', 'failed']:
                    continue
                # A delivery receipt can arrive before the send-result callback
                # stores its provider ID. Preserve it without dispatching work.
                stamp = str(status.get('timestamp', ''))
                db.execute('INSERT OR IGNORE INTO wa_delivery_events VALUES (?,?,?,?,?,?)',
                           (digest(provider, state, stamp), provider, state, stamp, at,
                            json.dumps(status.get('errors') or [])))
                receipts += 1
            for message in event.get('messages') or []:
                if not isinstance(message, dict) or str(message.get('from', '')) != sender:
                    continue
                if message.get('type') != 'text':
                    continue
                text = (message.get('text') or {}).get('body')
                ident = message.get('id')
                if not isinstance(ident, str) or not 1 <= len(ident) <= 512:
                    continue
                if not isinstance(text, str) or not text.strip() or len(text) > 4000:
                    continue
                quote = str((message.get('context') or {}).get('id') or '')
                fingerprint = digest(sender, phone, text, quote)
                previous = db.execute('SELECT content_hash FROM wa_messages WHERE message_id=?', (ident,)).fetchone()
                if previous:
                    if previous['content_hash'] != fingerprint:
                        raise Conflict('A stored message ID was reused with different content.')
                    db.execute('UPDATE wa_messages SET duplicate_count=duplicate_count+1 WHERE message_id=?', (ident,))
                    duplicates += 1
                    continue
                try:
                    timestamp = int(message.get('timestamp', ''))
                except (ValueError, TypeError):
                    continue
                if timestamp > at + 300 or timestamp < at - 86400:
                    continue
                session = 'whatsapp:' + digest(phone, sender)[:40]
                request = digest('whatsapp', phone, ident)
                packet = {'metadata': {'phone_number_id': phone}, 'messages': [message]}
                db.execute('''INSERT INTO wa_sessions VALUES (?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET last_user_at=MAX(last_user_at,excluded.last_user_at),updated_at=excluded.updated_at''',
                           (session, sender, phone, timestamp, at))
                db.execute('''INSERT INTO wa_messages
                    (message_id,request_id,session_id,sender,phone_id,text,content_hash,payload,received_at,reply_to)
                    VALUES (?,?,?,?,?,?,?,?,?,?)''',
                           (ident, request, session, sender, phone, routed_text if routed_text is not None else text,
                            fingerprint, json.dumps(packet), at, quote or None))
                accepted += 1
        return {'accepted': accepted, 'duplicates': duplicates, 'receipts': receipts}

    def process_next(self):
        if not self.processing.acquire(blocking=False):
            return False
        try:
            with app.LOCK, app.db() as db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute("SELECT * FROM wa_messages WHERE phase='queued' ORDER BY seq LIMIT 1").fetchone()
                if row is None:
                    return False
                message = dict(row)
                db.execute("UPDATE wa_messages SET phase='processing' WHERE message_id=?", (message['message_id'],))
            finished_job_status = None
            try:
                # Quoting an older Junction reply anchors "it/that" to that
                # reply's saved references, even if another task was discussed.
                # Recovery of an already registered request keeps its own journal.
                if message.get('reply_to') and app.get_job(message['request_id']) is None:
                    with app.db() as db:
                        parent = db.execute('SELECT context_snapshot FROM wa_messages WHERE (provider_id=? OR message_id IN (SELECT message_id FROM wa_reply_ids WHERE provider_id=?)) AND session_id=?',
                                            (message['reply_to'], message['reply_to'], message['session_id'])).fetchone()
                    if parent and parent['context_snapshot']:
                        snapshot = json.loads(parent['context_snapshot'])
                        with channels.use(message['session_id']):
                            def restore(saved):
                                for key in ['conversation_context', 'conversation_pending', 'task_reference',
                                            'today_undo', 'task_deletion_undo', 'conversation_last_receipt']:
                                    saved.pop(key, None)
                                    if key in snapshot:
                                        saved[key] = copy.deepcopy(snapshot[key])
                            app.change_state(restore)
                try:
                    _, result = app.route_result(message['text'], message['request_id'], channel_id=message['session_id'])
                except ValueError as error:
                    # This exact guard fires before request registration or any
                    # action. Keep the durable inbox queued while desktop Talk
                    # finishes; other failures must never be retried blindly.
                    if str(error) != BUSY or app.get_job(message['request_id']) is not None:
                        raise
                    with app.LOCK, app.db() as db:
                        db.execute("UPDATE wa_messages SET phase='queued' WHERE message_id=?", (message['message_id'],))
                    return False
                deadline = self.clock() + 330
                while result.get('job'):
                    job = app.get_job(result['job']['id'])
                    if not job or job.get('channel_id') != message['session_id']:
                        raise ValueError('The saved request does not belong to this WhatsApp conversation.')
                    if job['status'] != 'running':
                        finished_job_status = job['status']
                        result = job.get('result') or {'status': job['status'], 'reply': job.get('error', 'The request did not finish.')}
                        break
                    if self.clock() > deadline:
                        raise TimeoutError('Talk is still processing. Saved actions must be checked before retrying.')
                    time.sleep(0.25)
                reply = result.get('reply') or 'The request finished without a verified reply.'
                action_status = result.get('status', 'unknown')
            except (ValueError, OSError, RuntimeError, SystemExit) as error:
                # Keep the message ID permanently reserved, even when execution
                # failed. A transport retry is never a new user instruction.
                result = {'status': 'failed', 'reply': str(error)}
                reply, action_status = result['reply'], 'failed'
            except Exception:
                result = {'status': 'review', 'reply': 'This request needs review. Saved actions will not be repeated automatically.'}
                reply, action_status = result['reply'], 'review'
            result.pop('work', None)
            with channels.use(message['session_id']):
                state = app.state()
                presentation={**result, 'status':result.get('status') or finished_job_status or action_status}
                try:
                    reply = format_reply(presentation, state)
                except (ValueError, TypeError, KeyError):
                    # A presentation error cannot strand a committed action.
                    heading='Result' if presentation['status']=='complete' else 'Needs attention'
                    reply='*Junction 🧭*\n\n*'+heading+'*\n'+str(result.get('reply') or reply)
                snapshot = {key: state[key] for key in ['conversation_context', 'conversation_pending', 'task_reference',
                            'today_undo', 'task_deletion_undo', 'conversation_last_receipt'] if key in state}
            with app.LOCK, app.db() as db:
                db.execute("UPDATE wa_messages SET phase='complete',result=?,reply=?,action_status=?,send_state='pending',context_snapshot=? WHERE message_id=?",
                           (json.dumps(result), reply, action_status, json.dumps(snapshot), message['message_id']))
            return True
        finally:
            self.processing.release()

    def claim_reply(self):
        at = self.clock()
        config = self.configuration()
        with app.LOCK, app.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE wa_messages SET send_state='review',send_error='Sender/receiving-number configuration changed' WHERE send_state='pending' AND (sender!=? OR phone_id!=?)",
                       (str(config.get('allowed_sender','')), str(config.get('phone_number_id',''))))
            db.execute("UPDATE wa_messages SET send_state='uncertain',send_error='Send lease expired; reconcile before retry' WHERE send_state='sending' AND send_started<?", (at - 120,))
            db.execute("UPDATE wa_messages SET send_state='expired' WHERE send_state='pending' AND session_id IN (SELECT id FROM wa_sessions WHERE last_user_at<?)", (at - 86400,))
            row = db.execute("SELECT * FROM wa_messages WHERE send_state='pending' ORDER BY seq LIMIT 1").fetchone()
            if row is None:
                return {'delivery': None}
            token = secrets.token_urlsafe(24)
            db.execute("UPDATE wa_messages SET send_state='sending',attempt_id=?,send_started=?,send_error=NULL WHERE message_id=?", (token, at, row['message_id']))
            return {'delivery': {'message_id': row['message_id'], 'attempt_id': token,
                                 'phone_number_id': row['phone_id'], 'recipient': row['sender'], 'reply': row['reply']}}

    def save_send_result(self, result):
        message, attempt = result.get('message_id'), result.get('attempt_id')
        state, provider = result.get('outcome'), result.get('provider_id')
        if state not in ['accepted', 'rejected', 'uncertain'] or state == 'accepted' and (not isinstance(provider, str) or not provider):
            raise ValueError('Expected a verified provider ID or explicit failed/uncertain send outcome.')
        with app.LOCK, app.db() as db:
            db.execute('BEGIN IMMEDIATE')
            prior = db.execute('SELECT * FROM wa_messages WHERE message_id=?', (message,)).fetchone()
            if not prior or not isinstance(attempt, str) or not hmac.compare_digest(prior['attempt_id'] or '', attempt):
                raise Conflict('No matching reply attempt.')
            if prior['send_state'] == state and prior['provider_id'] == provider:
                return {'saved': True, 'duplicate': True}
            if prior['send_state'] not in ['sending', 'uncertain']:
                raise Conflict('This reply attempt already has a different saved outcome.')
            if prior['send_state'] == 'uncertain' and state != 'accepted':
                return {'saved': True, 'outcome': 'uncertain'}
            db.execute('UPDATE wa_messages SET send_state=?,provider_id=?,send_error=? WHERE message_id=?',
                       (state, provider, str(result.get('error') or '')[:1000], message))
            if state == 'accepted':
                db.execute('INSERT OR IGNORE INTO wa_reply_ids VALUES (?,?)', (provider, message))
        return {'saved': True, 'outcome': state}

    def retry_busy(self, ident):
        """Operator recovery for the former pre-registration busy response only."""
        with app.LOCK, app.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM wa_messages WHERE message_id=?', (ident,)).fetchone()
            if (not row or row['phase'] != 'complete' or row['action_status'] != 'failed'
                    or json.loads(row['result'] or '{}').get('reply') != BUSY
                    or db.execute('SELECT 1 FROM jobs WHERE id=?', (row['request_id'],)).fetchone()):
                raise Conflict('Recovery requires a verified busy rejection before request registration.')
            if row['send_state'] in ['pending', 'sending', 'uncertain']:
                raise Conflict('Reconcile the former reply before recovering the action.')
            db.execute("UPDATE wa_messages SET phase='queued',result=NULL,reply=NULL,action_status=NULL,send_state='not_ready',attempt_id=NULL,send_error=NULL WHERE message_id=?", (ident,))
        return {'queued': True, 'same_request_id': True}

    def status(self):
        with app.db() as db:
            messages = [dict(row) for row in db.execute('''SELECT message_id,request_id,session_id,
                phase,action_status,send_state,duplicate_count,provider_id,reply_to,send_error FROM wa_messages ORDER BY seq''')]
            events = [dict(row) for row in db.execute('SELECT provider_id,status,provider_timestamp FROM wa_delivery_events WHERE provider_id IN (SELECT provider_id FROM wa_messages) ORDER BY observed_at')]
        state = app.state()
        return {'messages': messages, 'delivery_events': events,
                'tasks': [{'id': t['id'], 'title': t['title'], 'status': t['status'], 'project_id': t.get('project_id')} for t in state.get('tasks', {}).values()],
                'projects': [{'id': p['id'], 'name': p['name']} for p in state.get('projects', {}).values()],
                'channel_count': len(state.get('conversation_channels', {})),
                'reminders':list(state.get('notification_reminders',{}).values()),
                'meeting_reminder_settings':state.get('meeting_reminder_settings',{}),
                'reminder_calendar_status':{k:v for k,v in state.get('reminder_calendar',{}).items() if k!='events'}}


def checkpoint_policy():
    app.CONVERSATION_TOOL_PREFIXES = ('task.', 'project.')
    real_execute, real_legacy = app.execute, app.legacy_route_result

    def execute(mode, *args, **kwargs):
        if mode != 'interpret':
            raise ValueError('This checkpoint supports task/project interpretation only.')
        return real_execute(mode, *args, **kwargs)

    def legacy(text, request_id):
        route = app.classify(app.state(), text, app.current_time())
        if route['system'] not in ['tasks', 'projects']:
            raise ValueError('This WhatsApp checkpoint supports task and project actions only.')
        return real_legacy(text, request_id)

    app.execute, app.legacy_route_result = execute, legacy


class Handler(BaseHTTPRequestHandler):
    server_version = 'JunctionCheckpoint/1'

    def log_message(self, *args):
        pass  # No message text, account identifiers or authentication in access logs.

    def send_json(self, code, value):
        body = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def authorised(self):
        token = self.server.store.configuration()['service_token']
        return hmac.compare_digest(self.headers.get('X-Junction-Service-Token', ''), token)

    def do_GET(self):
        if self.path == '/health':
            config = self.server.store.configuration()
            return self.send_json(200, {'status': 'ready' if config.get('phone_number_id') and config.get('allowed_sender') else 'awaiting_meta_setup', 'disposable': config.get('disposable', True), 'dataset_id': config.get('dataset_id')})
        if not self.authorised():
            return self.send_json(403, {'error': 'Unauthorised'})
        if self.path == '/status':
            return self.send_json(200, self.server.store.status())
        return self.send_json(404, {'error': 'Not found'})

    def do_POST(self):
        if not self.authorised():
            return self.send_json(403, {'error': 'Unauthorised'})
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 262144 or self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                raise ValueError('Expected a bounded JSON request.')
            value = json.loads(self.rfile.read(size))
            if self.path == '/route':
                response = self.server.store.route(value)
                self.server.wake.set()
            elif self.path == '/outbox/claim':
                response = self.server.store.claim_reply()
            elif self.path == '/outbox/result':
                response = self.server.store.save_send_result(value)
            elif self.path == '/reminders/claim':
                response = self.server.store.reminders.claim(value)
            elif self.path == '/reminders/result':
                response = self.server.store.reminders.result(value)
            elif self.path == '/reminders/recheck':
                response = self.server.store.reminders.recheck(value)
            elif self.path == '/retry-busy':
                response = self.server.store.retry_busy(value.get('message_id'))
                self.server.wake.set()
            else:
                return self.send_json(404, {'error': 'Not found'})
            return self.send_json(200, response)
        except Conflict as error:
            return self.send_json(409, {'error': str(error)})
        except (ValueError, TypeError, KeyError) as error:
            return self.send_json(400, {'error': str(error)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, required=True)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--bind', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8789)
    args = parser.parse_args()
    marker = args.data_dir / '.junction-whatsapp-disposable'
    if (args.data_dir / 'jarvis.sqlite3').exists() and not marker.exists():
        raise SystemExit('Refusing a database not marked as this disposable WhatsApp checkpoint.')
    args.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker.touch(mode=0o600, exist_ok=True)
    app.DATA = args.data_dir
    store = Store(lambda: json.loads(args.config.read_text()))
    store.configuration()
    store.init()
    checkpoint_policy()
    stop, wake = threading.Event(), threading.Event()

    def work():
        while not stop.is_set():
            try:
                if store.process_next():
                    continue
            except Exception as error:
                print('Checkpoint worker needs review: ' + type(error).__name__, flush=True)
            wake.wait(1)
            wake.clear()

    server = ThreadingHTTPServer((args.bind, args.port), Handler)
    server.store, server.wake = store, wake
    worker = threading.Thread(target=work, name='whatsapp-inbox', daemon=True)
    worker.start()

    def shutdown(*_):
        stop.set()
        wake.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    print('Junction WhatsApp checkpoint ready; disposable database; task/project actions only.', flush=True)
    try:
        server.serve_forever()
    finally:
        stop.set()
        wake.set()
        worker.join(5)
        server.server_close()


if __name__ == '__main__':
    main()
