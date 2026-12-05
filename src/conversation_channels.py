"""Persist follow-up references per channel while sharing application records."""
import copy
import contextvars
from contextlib import contextmanager

CURRENT = contextvars.ContextVar('junction_conversation_channel', default=None)
KEYS = (
    'conversation_context', 'conversation_pending', 'conversation_turns',
    'conversation_last_receipt', 'task_reference', 'pending_clarification',
    'request_receipts', 'today_undo', 'task_deletion_undo', 'last_manual_task',
    'calendar_receipt',
)


@contextmanager
def use(channel):
    token = CURRENT.set(channel)
    try:
        yield
    finally:
        CURRENT.reset(token)


def view(saved):
    channel = CURRENT.get()
    if channel is None:
        return saved
    context = saved.get('conversation_channels', {}).get(channel, {})
    for key in KEYS:
        saved.pop(key, None)
        if key in context:
            saved[key] = copy.deepcopy(context[key])
    return saved


def apply(saved, fn):
    channel = CURRENT.get()
    if channel is None:
        fn(saved)
        return
    original = {key: saved.pop(key) for key in KEYS if key in saved}
    context = saved.setdefault('conversation_channels', {}).setdefault(channel, {})
    saved.update(copy.deepcopy(context))
    try:
        fn(saved)
        updated = {key: saved.pop(key) for key in KEYS if key in saved}
        saved['conversation_channels'][channel] = updated
    finally:
        for key in KEYS:
            saved.pop(key, None)
        saved.update(original)
