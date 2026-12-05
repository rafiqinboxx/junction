"""Read-only home projections. Audit records and Calendar actions stay untouched."""
import base64
from urllib.parse import urlsplit, parse_qs
from verify_results import parse_time

# Synthetic regression IDs only; no private Google IDs are distributed.
QA_EVENT_IDS = frozenset({'c1969e612c215438a7b4f9ffdbbeb6f8',
                         '17506d11174b5a75810e605da72c31f1',
                         '07ac73bb437e5e4eaa90353498255c84',
                         'b758a35e66ca500a9830ca8424e8f4f5',
                         'f21cbaf9a5ed55ce84498bdefbb26037',
                         '4853b8b474395820a063abdfdaef8482',
                         'f36e17e1f8cf5e12aeff2e033a1187c7',
                         '19d554f879685ebc9624ecf1c39e9ad2',
                         'c1a8af9745c0503ab0111651cbf75c88',
                         '79d85eb76ff55e2693744a9cf20c4851',
                         '56f19cfd5f2c549eb9a85d7e6d2251f8',
                         '56f19cfd5f2c549eb9a85d7e6d2251f8_20261128T182000Z',
                         '56f19cfd5f2c549eb9a85d7e6d2251f8_20261129T182000Z',
                         '56f19cfd5f2c549eb9a85d7e6d2251f8_20261130T182000Z',
                         'db8480d749f25afa8a5e71538d080528',
                         'ef7fd264838357d29c01c316e11887d3',
                         '8c62d9f9ec305c77be68c899030ac82e',
                         'e211b55e4df9547ea0b8bb7dfd9159d8',
                         'e87871d934475b6aa46fa11440c08391',
                         '4c05bac65e1252a3a18c45ad897d3fad',
                         '8c62d9f9ec305c77be68c899030ac82e_20261128T171000Z',
                         '8c62d9f9ec305c77be68c899030ac82e_20261129T171000Z',
                         '8c62d9f9ec305c77be68c899030ac82e_20261130T171000Z',
                         '4c05bac65e1252a3a18c45ad897d3fad_20261128T173000Z',
                         '4c05bac65e1252a3a18c45ad897d3fad_20261129T173000Z',
                         '4c05bac65e1252a3a18c45ad897d3fad_20261130T173000Z'})

def is_qa_event(row):
    if row.get('event_id') in QA_EVENT_IDS:
        return True
    try:
        url = urlsplit(row.get('url') or '')
        if url.hostname not in {'www.google.com', 'calendar.google.com'}:
            return False
        encoded = parse_qs(url.query).get('eid', [''])[0]
        decoded = base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)).decode()
        return decoded.split(' ', 1)[0] in QA_EVENT_IDS
    except (ValueError, UnicodeError):
        return False

def recent_activity(updates, changes, limit=3):
    rows = [row for row in updates if not is_qa_event(row)]
    if not rows:
        rows = [row for row in changes if not is_qa_event(row)]
    return rows[:limit]

def coming_up(events, at):
    rows = []
    for row in events:
        if is_qa_event(row) or row.get('cancelled') or row.get('status') == 'cancelled' or row.get('response_status') == 'declined':
            continue
        try:
            start, end = parse_time(row['start']), parse_time(row['end'])
            start = start.replace(tzinfo=at.tzinfo) if start.tzinfo is None else start
            end = end.replace(tzinfo=at.tzinfo) if end.tzinfo is None else end
            if end > at:
                rows.append((start, row))
        except (KeyError, TypeError, ValueError):
            continue
    return [row for _, row in sorted(rows, key=lambda pair: pair[0])[:1]]
