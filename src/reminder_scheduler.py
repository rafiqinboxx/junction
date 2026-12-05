"""Durable reminder outbox on the existing SQLite/WhatsApp transport.

A verified provider acceptance is never resent. Ambiguous sends remain uncertain
until delivery receipts or an operator reconcile them. Only known rejections can
retry, with backoff. Source reads occur outside the SQLite writer transaction.
"""
import copy
import datetime as dt
import json
import secrets
import threading
import time
from pathlib import Path
from reminders import IST, ACTIVE, defaults, normalize_event, eligible, reconcile, notification_key, task_cleanup, event_key, auto_id
from whatsapp_format import HEADER, slot


class CalendarReader:
    def __init__(self, root): self.root=root;self.primary=None
    def call(self, name, args):
        from calendar_transport import connection
        conn=connection(self.root)
        with conn.lock:
            conn.start();result=conn.call('google_calendar.'+name,args)
        body=result.get('structuredContent') or {}
        if result.get('isError'):
            message=json.dumps(result.get('content',[]))
            if name=='read_event' and ('404' in message or '410' in message):return {'id':args['event_id'],'status':'cancelled'}
            raise ValueError('Calendar reminder read failed: '+message[:400])
        return body
    def calendar(self):
        if self.primary:return self.primary
        token=None;seen=set()
        while True:
            page=self.call('list_calendars',{'max_results':250,**({'next_page_token':token} if token else {})})
            primary=next((x['id'] for x in page.get('calendars',[]) if x.get('primary')),None)
            if primary:self.primary=primary;return primary
            token=page.get('next_page_token')
            if not token or token in seen:raise ValueError('Primary Google Calendar could not be identified.')
            seen.add(token)
    def event(self, calendar, ident):
        raw=self.call('read_event',{'calendar_id':calendar,'event_id':ident})
        if raw.get('id')!=ident:raise ValueError('Calendar event ID did not match its readback.')
        return normalize_event(raw,calendar)
    def events(self, start, end):
        calendar=self.calendar();token=None;seen=set();events=[]
        while True:
            page=self.call('search_events',{'calendar_id':calendar,'time_min':start.isoformat(),'time_max':end.isoformat(),
                'timezone_str':'Asia/Kolkata','max_results':250,**({'next_page_token':token} if token else {})})
            for raw in page.get('events',[]):
                if not raw.get('id'):raise ValueError('Calendar search returned an event without an ID.')
                # Full reads carry the owner's response, cancellation and all-day fields.
                events.append(self.event(calendar,raw['id']))
            token=page.get('next_page_token')
            if not token:return calendar,events
            if token in seen:raise ValueError('Calendar reminder pagination repeated a token.')
            seen.add(token)


class Scheduler:
    def __init__(self, store, reader=None, clock=time.time):
        import dashboard as app
        self.app=app;self.store=store;self.clock=clock;self.reader=reader or CalendarReader(app.ROOT)
        self.poll_lock=threading.Lock();self.next_poll=0
    def init(self):
        with self.app.db() as db:
            columns={x['name'] for x in db.execute('pragma table_info(wa_messages)')}
            for name,spec in [('alert_key','TEXT'),('next_attempt_at','REAL NOT NULL DEFAULT 0'),('send_attempts','INTEGER NOT NULL DEFAULT 0'),('permit_at','REAL')]:
                if name not in columns:db.execute('ALTER TABLE wa_messages ADD COLUMN '+name+' '+spec)
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS wa_alert_unique ON wa_messages(alert_key) WHERE alert_key IS NOT NULL')
        self.app.change_state(lambda s:defaults(s))
    def discover(self, target):
        from conversation import date_value
        at=self.now();day=date_value(target.get('date') or at.date().isoformat(),at)
        start=dt.datetime.combine(dt.date.fromisoformat(day),dt.time(),IST)
        calendar,events=self.reader.events(start,start+dt.timedelta(days=1))
        def save(s):
            existing={(e['calendar_id'],e['event_id']):e for e in s.get('reminder_calendar',{}).get('events',[])}
            existing.update({(calendar,e['event_id']):e for e in events})
            reconcile(s,list(existing.values()),calendar,at)
        self.app.change_state(save)
    def now(self):return dt.datetime.fromtimestamp(self.clock(),IST)
    def tick(self, force=False):
        if not self.poll_lock.acquire(blocking=False):return
        try:
            at=self.now()
            if force or self.clock()>=self.next_poll:
                self.next_poll=self.clock()+60
                try:
                    calendar,events=self.reader.events(at-dt.timedelta(days=1),at+dt.timedelta(days=8))
                    # A cancelled/deleted event can disappear from search results.
                    # Read retained linked IDs before reconciling the full poll.
                    seen={(calendar,e['event_id']) for e in events}
                    for r in self.app.state().get('notification_reminders',{}).values():
                        pair=(r.get('calendar_id'),r.get('event_id'))
                        if pair[0]==calendar and pair[1] and pair not in seen and r['status'] in ACTIVE:
                            events.append(self.reader.event(*pair));seen.add(pair)
                    self.app.change_state(lambda s:reconcile(s,events,calendar,at))
                except (ValueError,OSError,RuntimeError) as error:
                    self.app.change_state(lambda s:s.setdefault('reminder_calendar',{}).update(error=str(error)[:500],attempted_at=at.isoformat()))
            self.queue_due()
            self.audit_deliveries()
        finally:self.poll_lock.release()
    def queue_due(self):
        app=self.app;at=self.now();cfg=self.store.configuration()
        if not cfg.get('reminders_enabled'):return
        sender,phone=cfg['allowed_sender'],cfg['phone_number_id']
        from whatsapp_checkpoint import digest
        session='whatsapp:'+digest(phone,sender)[:40]
        with app.LOCK,app.db() as db:
            db.execute('BEGIN IMMEDIATE');s=json.loads(db.execute('SELECT content FROM state WHERE id=1').fetchone()[0]);task_cleanup(s,at)
            rows=s.get('notification_reminders',{})
            # Explicit event reminders win a same-event/same-time collision.
            for r in sorted(rows.values(),key=lambda r:r.get('mode')=='automatic'):
                if r['status'] not in ACTIVE or dt.datetime.fromisoformat(r['due_at'])>at:continue
                late=(at-dt.datetime.fromisoformat(r['due_at'])).total_seconds()
                if late>86400 or r.get('mode')=='automatic' and dt.datetime.fromisoformat(r['event_start'])<=at:
                    r.update(status='missed',reason='Delivery time missed; alert is no longer timely. Ask to reschedule it.');continue
                key=notification_key(r);ident='reminder:'+key
                existing=db.execute('SELECT payload,send_state,message_id FROM wa_messages WHERE alert_key=?',(key,)).fetchone()
                if existing:
                    original=json.loads(existing['payload'])
                    if existing['send_state']=='cancelled':
                        packet={'reminder_id':r['id'],'revision':r['revision'],'due_at':r['due_at']}
                        snapshot={'conversation_context':{'last_entity':{'kind':'reminder','id':r['id'],'title':r['title']},'last_reminder_ids':[r['id']]}}
                        db.execute("UPDATE wa_messages SET send_state='alert_pending',payload=?,context_snapshot=?,attempt_id=NULL,send_error=NULL,next_attempt_at=0 WHERE message_id=?",(json.dumps(packet),json.dumps(snapshot),existing['message_id']))
                        r['status']='queued'
                    elif original['reminder_id']!=r['id']:r.update(status='deduplicated',reason='Same event/time is covered by reminder '+original['reminder_id'])
                    continue
                result={'status':'complete','outcomes':[{'tool':'reminder.alert','status':'complete','entities':[{'kind':'reminder','id':r['id'],'title':r['title']}]}]}
                snapshot={'conversation_context':{'last_entity':{'kind':'reminder','id':r['id'],'title':r['title']},'last_reminder_ids':[r['id']]}}
                packet={'reminder_id':r['id'],'revision':r['revision'],'due_at':r['due_at']}
                db.execute('''INSERT INTO wa_messages (message_id,request_id,session_id,sender,phone_id,text,content_hash,payload,received_at,phase,result,reply,action_status,send_state,context_snapshot,alert_key)
                    VALUES (?,?,?,?,?,?,?,?,?,'complete',?,?,'complete','alert_pending',?,?)''',
                    (ident,ident,session,sender,phone,'',key,json.dumps(packet),self.clock(),json.dumps(result),'',json.dumps(snapshot),key))
                r.update(status='queued',notification_key=key)
            db.execute('UPDATE state SET content=? WHERE id=1',(json.dumps(s),))
    def validate_event(self, row):
        if not row.get('event_id'):return None
        return self.reader.event(row['calendar_id'],row['event_id'])
    def claim(self, activity=None):
        app=self.app;cfg=self.store.configuration();at=self.now()
        if not cfg.get('reminders_enabled'):return {'delivery':None}
        # Explicit schedules must not wait behind a slow full Calendar poll.
        self.queue_due()
        # The shared number's existing Oppi ledger is read by n8n. Preserve its
        # actual inbound activity without changing Oppi's command/routing path.
        if isinstance(activity,dict) and activity.get('sender')==cfg['allowed_sender'] and activity.get('phone_id')==cfg['phone_number_id']:
            stamp=activity.get('last_user_at')
            if isinstance(stamp,(float,int)) and self.clock()-86400<=stamp<=self.clock()+300:
                from whatsapp_checkpoint import digest
                session='whatsapp:'+digest(cfg['phone_number_id'],cfg['allowed_sender'])[:40]
                with app.db() as db:
                    db.execute('INSERT INTO wa_sessions VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET last_user_at=MAX(last_user_at,excluded.last_user_at),updated_at=excluded.updated_at',
                               (session,cfg['allowed_sender'],cfg['phone_number_id'],stamp,self.clock()))
        with app.db() as db:
            candidate=db.execute("SELECT * FROM wa_messages WHERE alert_key IS NOT NULL AND send_state IN ('alert_pending','blocked','retry') AND next_attempt_at<=? ORDER BY received_at LIMIT 1",(self.clock(),)).fetchone()
        if not candidate:return {'delivery':None}
        candidate=dict(candidate);packet=json.loads(candidate['payload']);saved=app.state();r=saved.get('notification_reminders',{}).get(packet['reminder_id'])
        event=None;error=None
        if r and r.get('event_id'):
            try:event=self.validate_event(r)
            except (ValueError,OSError,RuntimeError) as exc:error=str(exc)[:500]
        with app.LOCK,app.db() as db:
            db.execute('BEGIN IMMEDIATE');current=db.execute('SELECT * FROM wa_messages WHERE message_id=?',(candidate['message_id'],)).fetchone()
            if current['send_state'] not in ['alert_pending','blocked','retry']:return {'delivery':None}
            s=json.loads(db.execute('SELECT content FROM state WHERE id=1').fetchone()[0]);task_cleanup(s,at)
            r=s.get('notification_reminders',{}).get(packet['reminder_id'])
            def hold(state,reason,delay=0):
                db.execute('UPDATE wa_messages SET send_state=?,send_error=?,next_attempt_at=? WHERE message_id=?',(state,reason,self.clock()+delay,candidate['message_id']))
                if r and r['status'] not in ['cancelled','disabled']:r.update(status='missed' if state=='missed' else 'blocked' if state=='blocked' else r['status'],reason=reason)
                db.execute('UPDATE state SET content=? WHERE id=1',(json.dumps(s),));return {'delivery':None}
            if not r or r['status'] not in ACTIVE or r['revision']!=packet['revision'] or r['due_at']!=packet['due_at']:
                return hold('cancelled','Schedule cancelled or changed')
            if candidate['sender']!=cfg['allowed_sender'] or candidate['phone_id']!=cfg['phone_number_id']:
                return hold('blocked','Authorised account/receiving number changed',300)
            if error:return hold('blocked','Latest Calendar state could not be verified: '+error,60)
            if event:
                if r['mode']=='automatic':r['title']=event['title']
                if not eligible(event,r['calendar_id']):
                    r.update(status='cancelled',reason='Event cancelled, declined, unanswered invitation or all-day');return hold('cancelled',r['reason'])
                if r['mode']=='automatic':
                    override=s.get('event_reminder_overrides',{}).get(event_key(r['calendar_id'],r['event_id']),{})
                    if not defaults(s)['enabled'] or not override.get('enabled',True):
                        r['status']='cancelled';return hold('cancelled','Automatic reminder disabled')
                    due=(dt.datetime.fromisoformat(event['start'].replace('Z','+00:00'))-dt.timedelta(minutes=override.get('minutes',defaults(s)['minutes']))).astimezone(IST).isoformat()
                    if due!=r['due_at'] or event['start']!=r['event_start']:
                        r.update(due_at=due,event_start=event['start'],title=event['title'],revision=r['revision']+1,status='scheduled')
                        return hold('cancelled','Event start changed; replacement schedule saved')
                else:r.update(event_start=event['start'])
            due=dt.datetime.fromisoformat(r['due_at']);late=(at-due).total_seconds()
            if late<0:return hold('alert_pending','Not due yet',max(1,-late))
            if late>86400 or r.get('mode')=='automatic' and dt.datetime.fromisoformat(r['event_start'])<=at:
                r['status']='missed';return hold('missed','Missed reminder; delivery would now be stale')
            # A previous accepted event/time suppresses an explicit/automatic duplicate.
            other=db.execute("SELECT 1 FROM wa_messages WHERE alert_key=? AND message_id!=? AND send_state IN ('accepted','sending','uncertain')",(candidate['alert_key'],candidate['message_id'])).fetchone()
            if other:return hold('cancelled','Same event/time was already accepted')
            stamp=slot(r['due_at']);details=('Meeting starts '+slot(r['event_start'])) if r.get('event_start') else 'Requested by you in Junction.'
            if late>60:details='Delayed delivery. '+details
            body=HEADER+'\n\n*'+('Delayed reminder' if late>60 else 'Reminder')+'*\n'+r['title']+'\n\n'+stamp+'\n'+details
            token=secrets.token_urlsafe(24)
            db.execute("UPDATE wa_messages SET send_state='sending',attempt_id=?,send_started=?,permit_at=NULL,send_attempts=send_attempts+1,reply=?,send_error=NULL WHERE message_id=?",(token,self.clock(),body,candidate['message_id']))
            r.update(status='queued');r.pop('reason',None)
            db.execute('UPDATE state SET content=? WHERE id=1',(json.dumps(s),))
            # Use every authorised inbound timestamp, including standalone Oppi commands.
            latest=db.execute('SELECT max(last_user_at) FROM wa_sessions WHERE sender=? AND phone_id=?',(cfg['allowed_sender'],cfg['phone_number_id'])).fetchone()[0]
            closed=not latest or self.clock()-latest>=86340
            return {'delivery':{'message_id':candidate['message_id'],'attempt_id':token,'recipient':cfg['allowed_sender'],'phone_number_id':cfg['phone_number_id'],
                'reply':body,'needs_template':closed,'template_name':'junction_reminder_v1','template_language':'en_US','template_parameters':[r['title'],stamp,details]}}
    def recheck(self, request):
        """One send permit per attempt, after n8n's template lookup and latest reads."""
        app=self.app;cfg=self.store.configuration();ident=request.get('message_id');token=request.get('attempt_id')
        with app.db() as db:row=db.execute('SELECT * FROM wa_messages WHERE message_id=? AND alert_key IS NOT NULL',(ident,)).fetchone()
        if not row or not isinstance(token,str) or not secrets.compare_digest(row['attempt_id'] or '',token):raise ValueError('Reminder send permit mismatch.')
        packet=json.loads(row['payload']);saved=app.state();reminder=saved.get('notification_reminders',{}).get(packet['reminder_id'])
        event=None;error=None
        if reminder and reminder.get('event_id'):
            try:event=self.validate_event(reminder)
            except (ValueError,OSError,RuntimeError) as exc:error=str(exc)[:500]
        at=self.now()
        with app.LOCK,app.db() as db:
            db.execute('BEGIN IMMEDIATE');row=db.execute('SELECT * FROM wa_messages WHERE message_id=?',(ident,)).fetchone()
            if row['attempt_id']!=token or row['send_state']!='sending' or row['permit_at'] is not None:return {'send':False}
            s=json.loads(db.execute('SELECT content FROM state WHERE id=1').fetchone()[0]);task_cleanup(s,at)
            r=s.get('notification_reminders',{}).get(packet['reminder_id'])
            def stop(state,reason,delay=0):
                db.execute('UPDATE wa_messages SET send_state=?,send_error=?,next_attempt_at=? WHERE message_id=?',(state,reason,self.clock()+delay,ident))
                if r and r['revision']==packet['revision'] and r['status'] not in ['cancelled','disabled']:
                    r.update(status='blocked' if state=='blocked' else 'missed' if state=='missed' else 'cancelled',reason=reason)
                db.execute('UPDATE state SET content=? WHERE id=1',(json.dumps(s),));return {'send':False}
            if not cfg.get('reminders_enabled') or not r or r['revision']!=packet['revision'] or r['status'] not in ACTIVE or r['due_at']!=packet['due_at']:
                return stop('cancelled','Schedule changed before send')
            if cfg['allowed_sender']!=row['sender'] or cfg['phone_number_id']!=row['phone_id']:return stop('blocked','Authorised account changed',300)
            if error:return stop('blocked','Final Calendar recheck failed: '+error,60)
            if event:
                if not eligible(event,r['calendar_id']):return stop('cancelled','Event cancelled, declined or no longer timed before send')
                if event['start']!=r.get('event_start') or r['mode']=='automatic' and event['title']!=r['title']:
                    r.update(status='scheduled',revision=r['revision']+1,event_start=event['start'])
                    if r['mode']=='automatic':
                        from reminders import effective_minutes
                        r.update(title=event['title'],due_at=(dt.datetime.fromisoformat(event['start'].replace('Z','+00:00'))-dt.timedelta(minutes=effective_minutes(s,r))).astimezone(IST).isoformat())
                    return stop('cancelled','Event changed; refreshed schedule retained')
                if r['mode']=='automatic' and (not defaults(s)['enabled'] or not s.get('event_reminder_overrides',{}).get(event_key(r['calendar_id'],r['event_id']),{}).get('enabled',True)):
                    return stop('cancelled','Automatic reminders disabled before send')
            if (at-dt.datetime.fromisoformat(r['due_at'])).total_seconds()>86400 or r['mode']=='automatic' and dt.datetime.fromisoformat(r['event_start'])<=at:
                return stop('missed','Reminder is no longer timely before send')
            outgoing=request.get('payload') or {}
            if outgoing.get('to')!=cfg['allowed_sender'] or outgoing.get('messaging_product')!='whatsapp' or outgoing.get('type') not in ['text','template']:raise ValueError('Invalid reminder send payload.')
            latest=db.execute('SELECT max(last_user_at) FROM wa_sessions WHERE sender=? AND phone_id=?',(cfg['allowed_sender'],cfg['phone_number_id'])).fetchone()[0]
            if outgoing['type']=='text' and (not latest or self.clock()-latest>=86400):return stop('blocked','Messaging window closed before send; approved template required',1)
            db.execute('UPDATE wa_messages SET permit_at=? WHERE message_id=?',(self.clock(),ident))
            db.execute('UPDATE state SET content=? WHERE id=1',(json.dumps(s),))
            return {'send':True,'payload':outgoing}
    def result(self, result):
        app=self.app;message=result.get('message_id');outcome=result.get('outcome');provider=result.get('provider_id')
        if outcome not in ['accepted','rejected','uncertain','retry','blocked']:raise ValueError('Invalid reminder send outcome.')
        if outcome=='accepted' and not provider:raise ValueError('Provider acceptance ID missing.')
        with app.LOCK,app.db() as db:
            db.execute('BEGIN IMMEDIATE');row=db.execute('SELECT * FROM wa_messages WHERE message_id=? AND alert_key IS NOT NULL',(message,)).fetchone()
            if not row or not secrets.compare_digest(row['attempt_id'] or '',result.get('attempt_id') or ''):raise ValueError('Reminder attempt mismatch.')
            if row['send_state']==outcome and row['provider_id']==provider:return {'saved':True,'duplicate':True}
            if row['send_state'] not in ['sending','uncertain']:raise ValueError('Reminder attempt already has an outcome.')
            if row['send_state']=='uncertain' and outcome!='accepted':return {'saved':True,'outcome':'uncertain'}
            if outcome=='retry' and row['send_attempts']>=8:outcome='rejected'
            delay=300 if outcome=='blocked' else min(1800,30*2**min(row['send_attempts'],6)) if outcome=='retry' else 0
            error=str(result.get('error') or '')[:1000]
            db.execute('UPDATE wa_messages SET send_state=?,provider_id=?,send_error=?,next_attempt_at=? WHERE message_id=?',(outcome,provider,error,self.clock()+delay,message))
            if outcome=='accepted':db.execute('INSERT OR IGNORE INTO wa_reply_ids VALUES (?,?)',(provider,message))
            s=json.loads(db.execute('SELECT content FROM state WHERE id=1').fetchone()[0]);packet=json.loads(row['payload']);r=s.get('notification_reminders',{}).get(packet['reminder_id'])
            if r and r['revision']==packet['revision']:
                r.update(status={'accepted':'accepted','retry':'retry','blocked':'blocked','rejected':'failed','uncertain':'uncertain'}[outcome],reason=error,provider_id=provider)
                if outcome=='accepted':
                    later=db.execute('SELECT 1 FROM wa_messages WHERE session_id=? AND alert_key IS NULL AND received_at>? LIMIT 1',(row['session_id'],row['send_started'])).fetchone()
                    if not later:
                        context=s.setdefault('conversation_channels',{}).setdefault(row['session_id'],{})
                        context['conversation_context']=json.loads(row['context_snapshot'])['conversation_context']
            db.execute('UPDATE state SET content=? WHERE id=1',(json.dumps(s),))
        return {'saved':True,'outcome':outcome}
    def audit_deliveries(self):
        app=self.app
        with app.LOCK,app.db() as db:
            db.execute('BEGIN IMMEDIATE');s=json.loads(db.execute('SELECT content FROM state WHERE id=1').fetchone()[0]);changed=False
            for row in db.execute("SELECT * FROM wa_messages WHERE alert_key IS NOT NULL AND send_state IN ('sending','uncertain','accepted')").fetchall():
                packet=json.loads(row['payload']);r=s.get('notification_reminders',{}).get(packet['reminder_id'])
                if row['send_state']=='uncertain' and r and r['revision']==packet['revision'] and r['status'] in ACTIVE:
                    r.update(status='uncertain',reason='Provider acceptance unknown; no automatic resend.');changed=True
                if row['send_state']=='sending' and row['send_started']<self.clock()-120:
                    db.execute("UPDATE wa_messages SET send_state='uncertain',send_error='Send stopped without an acceptance ID; review required' WHERE message_id=?",(row['message_id'],))
                    if r and r['revision']==packet['revision']:r.update(status='uncertain',reason='Send outcome unknown; no automatic resend.');changed=True
                if row['provider_id']:
                    receipts=db.execute('SELECT * FROM wa_delivery_events WHERE provider_id=? ORDER BY observed_at',(row['provider_id'],)).fetchall()
                    if r and r['revision']==packet['revision'] and receipts:
                        status='delivered' if any(x['status'] in ['delivered','read'] for x in receipts) else 'failed' if any(x['status']=='failed' for x in receipts) else 'accepted'
                        if status in ['delivered','failed']:
                            r.update(status=status,reason='' if status=='delivered' else 'WhatsApp reported delivery failure: '+receipts[-1]['errors']);changed=True
                            failed=next((x for x in reversed(receipts) if x['status']=='failed'),None)
                            errors=json.loads(failed['errors']) if failed else []
                            if status=='failed' and row['send_attempts']<8 and any(x.get('code') in [130429,131056,131048,131000,131016] for x in errors):
                                db.execute("UPDATE wa_messages SET send_state='retry',provider_id=NULL,next_attempt_at=?,send_error='Provider confirmed a temporary delivery failure' WHERE message_id=?",(self.clock()+min(1800,30*2**min(row['send_attempts'],6)),row['message_id']))
                                r.update(status='retry',reason='WhatsApp confirmed temporary delivery failure; retry scheduled.')
            if changed:db.execute('UPDATE state SET content=? WHERE id=1',(json.dumps(s),))
    def loop(self, stop):
        while not stop.is_set():
            try:self.tick()
            except Exception as error:
                # Durable status for operator/Talk; never log message contents or credentials.
                self.app.change_state(lambda s:s.setdefault('reminder_calendar',{}).update(scheduler_error=type(error).__name__,attempted_at=self.now().isoformat()))
            stop.wait(5)
