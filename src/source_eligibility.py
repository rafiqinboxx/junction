"""Availability evidence gates new discovery; historical records remain diagnostic."""

def chat_source_status(saved, record):
    availability = record.get('availability', {})
    status = availability.get('status', 'cached_unverified')
    request = saved.get('chat_history_sync', {}).get('active_request_id') or saved.get('chat_history_sync', {}).get('last_read_request_id')
    if status in {'confirmed_deleted', 'explicitly_unavailable'}:
        return status, availability.get('reason') or 'The source is unavailable.'
    if status != 'live_verified' or not availability.get('latest_window_verified'):
        return 'cached_unverified', 'Historical capture; current availability and latest rendered messages have not been verified.'
    if not request or availability.get('request_id') != request or record.get('id') not in saved.get('chat_history_sync',{}).get('latest_ids',[]):
        return 'cached_unverified', 'This conversation was not successfully read in the current source-check coverage.'
    return 'live_verified', 'Current source-check verified rendered messages; older indexed evidence is labelled separately.'


def eligible_chat(saved, record):
    return chat_source_status(saved, record)[0] == 'live_verified'


def current_chat_issue(saved):
    sync=saved.get('chat_history_sync',{})
    if sync.get('issue') or sync.get('active_request_id'):
        return sync.get('issue')
    ids=sync.get('latest_ids',[])
    if ids and any(not eligible_chat(saved,saved.get('automatic_chats',{}).get(ident,{})) for ident in ids):
        return 'Current availability and latest rendered messages were not verified for the saved chat coverage.'
    return None
