"""WhatsApp presentation only. Receipts, actions and routing remain unchanged."""
from datetime import datetime, timezone, timedelta
import re

HEADER = '*Junction 🧭*'
IST = timezone(timedelta(hours=5, minutes=30))
LABELS = {
    'task.create':'Task added', 'task.create_many':'Tasks added', 'task.update':'Task updated',
    'task.complete':'Task completed', 'task.restore':'Task restored', 'task.delete':'Task deleted',
    'task.delete_scope':'Tasks updated', 'task.assign':'Task assigned', 'task.reschedule':'Task rescheduled',
    'task.select':'Task selected', 'task.prioritize':'Task prioritized', 'task.start':'Focus started',
    'task.pause':'Focus paused', 'task.reorder':'Task order updated', 'task.context':'Task context updated',
    'task.search':'Task found', 'project.create':'Project created', 'project.update':'Project updated',
    'project.delete':'Project archived', 'project.restore':'Project restored',
    'project.prioritize':'Project prioritized', 'project.search':'Project found',
    'calendar.create':'Event created', 'calendar.book_task':'Time booked', 'calendar.rename':'Event renamed',
    'calendar.move':'Event moved', 'calendar.remove':'Event removed', 'calendar.cancel':'Event cancelled',
    'calendar.decline':'Invitation declined', 'calendar.search':'Event found',
    'calendar.find_time':'Time suggested', 'calendar.remind':'Reminder saved',
    'note.create':'Note added', 'note.update':'Note updated', 'note.delete':'Note deleted',
    'note.restore':'Note restored', 'note.search':'Note found', 'planner.request':'Day plan',
}


def day(value):
    d=datetime.fromisoformat(value[:10])
    return f'{d.day} {d:%b %Y}'


def clock(value, period=True):
    return f'{value.hour % 12 or 12}:{value:%M}'+(f' {value:%p}'.lower() if period else '')


def slot(start, end=None):
    a=datetime.fromisoformat(start.replace('Z','+00:00')).astimezone(IST)
    if not end:return f'{day(a.isoformat())} · {clock(a)} IST'
    b=datetime.fromisoformat(end.replace('Z','+00:00')).astimezone(IST)
    if a.date()!=b.date():return f'{day(a.isoformat())}, {clock(a)} – {day(b.isoformat())}, {clock(b)} IST'
    same_period=(a.hour<12)==(b.hour<12)
    return f'{day(a.isoformat())} · {clock(a, not same_period)}–{clock(b)} IST'


def clean(text, success=False):
    text=str(text or '').replace('**','*').strip()
    text=re.sub(r'^\s*\d+\.\s*','',text,flags=re.M)
    if success:
        for sentence in ['Google read-back verified.', 'Title and unchanged event fields verified by readback.',
                         'No task was deleted.', 'Over to you.']:
            text=text.replace(sentence,'')
    def stamp(match):
        try:return slot(match[0])
        except ValueError:return match[0]
    text=re.sub(r'\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)',stamp,text)
    def date_only(match):
        try:return day(match[0])
        except ValueError:return match[0]
    text=re.sub(r'(?<![\w/])\d{4}-\d\d-\d\d(?![\w/])',date_only,text)
    return re.sub(r'\n{3,}','\n\n',text).strip()


def outcome_text(outcome, saved):
    tool=outcome.get('tool','');label=LABELS.get(tool,'Update')
    refs=outcome.get('entities') or []
    names=list(dict.fromkeys(r.get('title','') for r in refs if r.get('title')))
    if tool.endswith('.search') and len(names)>1:
        label={'task.search':'Tasks found','project.search':'Projects found','calendar.search':'Events found','note.search':'Notes found'}.get(tool,label)
    lines=[f'*{label}*']
    if tool.startswith('reminder.'):
        return '*Reminder settings*\n'+clean(outcome.get('reply'),True) if not outcome.get('reminder') else (
            '*'+outcome['reply'].split('\n')[0]+'*\n'+outcome['reminder']['title']+'\n'+slot(outcome['reminder']['due_at']))
    block=outcome.get('calendar_block') or outcome.get('suggested_slot')
    if block and block.get('start'):
        title=block.get('title') or (names[0] if names else None)
        if title:lines.append(title)
        lines.append(slot(block['start'],block.get('end')))
        if block.get('visibility')=='private' and tool in ['calendar.create','calendar.book_task']:
            lines.append('Private · No guests')
        return '\n'.join(lines)
    if names and tool in LABELS and tool not in ['task.delete_scope','planner.request']:
        tasks=saved.get('tasks',{})
        for ref in refs:
            if not ref.get('title'):continue
            lines.append(('• ' if len(names)>1 else '')+ref['title'])
            task=tasks.get(ref.get('id'),{}) if ref.get('kind')=='task' else {}
            if tool.endswith('.search') and task:
                detail=[task.get('status','pending').capitalize(),task.get('project','Personal')]
                lines.append(' · '.join(detail))
            elif task.get('project_id') and task.get('project'):
                lines.append('Project: '+task['project'])
        if tool in ['task.create','task.create_many','task.reschedule']:
            dates=list(dict.fromkeys(re.findall(r'\b\d{4}-\d\d-\d\d\b',outcome.get('reply',''))))
            lines.extend(day(d) for d in dates)
        return '\n'.join(lines)
    text=clean(outcome.get('reply'),True)
    return '\n'.join(lines+[text])


def format_reply(result, saved=None):
    saved=saved or {};status=result.get('status','unknown')
    if result.get('scope_status') in ['discrepancy','unverified'] or result.get('series_preservation_verified') is False:
        status='partial'
    if status not in ['complete','ready','success']:
        label={'partial':'Partially completed','clarification':'One detail needed',
               'confirmation':'Confirmation needed','review':'Needs attention','failed':'Could not complete'}.get(status,'Needs attention')
        # Preserve every failure/scope/partial-result detail; presentation must
        # never turn an uncertain write or partial result into a success claim.
        body=f'*{label}*\n'+clean(result.get('reply') or 'The result could not be confirmed.')
    elif result.get('outcomes'):
        body='\n\n'.join(outcome_text(o,saved) if o.get('status','complete')=='complete'
                         else '*Needs attention*\n'+clean(o.get('reply')) for o in result['outcomes'])
    else:
        body='*Update*\n'+clean(result.get('reply') or 'Done.',True)
    reply=HEADER+'\n\n'+body
    if len(reply)>4000:reply=reply[:3900]+'\n\nFull details are saved in Junction.'
    return reply
