"""All eligible new untracked actions within checked source coverage."""
from datetime import timedelta
import re

from planning import normalize
from verify_results import parse_time
from chat_commitments import chat_proposals
from recommendation_dismissals import is_dismissed
from chat_history import COVERAGE
from understanding import synthetic_record, synthetic_excerpt

CHAT_LIMITATION = "Junction has no supported connection to your personal ChatGPT conversations or their update timestamps."
VERIFICATION_SUBJECT = "[Jarvis verification]"
SOURCE_MAX_AGE = {'ChatGPT recent chats (Edge)': 7200, 'Gmail': 7200, 'Google Calendar': 900}


def recent_priority_mail(saved, observed, since, started):
    """Use observed mail receipt time rather than the time Jarvis stored the task."""
    lower = parse_time(since) if since else started - timedelta(days=1)
    selected = []
    for task in saved.get("tasks", {}).values():
        if task["status"] != "pending" or task["evidence"]["kind"] != "gmail":
            continue
        ident = task["evidence"]["id"]
        mail = observed.get(ident)
        if not mail or not mail["incoming"] or not lower < parse_time(mail["at"]) <= started:
            continue
        consequential = task.get("signal") in {"action_changed", "commitment_changed"} or task.get("urgency") == "high"
        if mail.get("important") or consequential:
            selected.append(ident)
    return selected


def source_check(name, checked, issue, at):
    age = max(0, int((at - parse_time(checked)).total_seconds())) if checked else None
    stale = age is not None and age > SOURCE_MAX_AGE.get(name, 7200)
    if issue:
        status = "cached" if checked else "unavailable"
    else:
        status = "cached" if stale else "refreshed" if checked else "unavailable"
    return {"name": name, "status": status, "last_successful_check": checked,
            "age_seconds": age, 'stale':stale,
            "issue": issue or ('Saved snapshot is older than the planning freshness window; refreshing in the background.' if stale else '')}


def project_directive(text):
    """Parse plan instructions whose effect can be explained and checked locally."""
    match = re.match(r"^(?:please\s+|always\s+)?(prioriti[sz]e|focus on|skip|defer|start with|first action:)\s+(.+)", text.strip(), re.I)
    if not match:
        return "", ""
    verb = normalize(match[1])
    target = match[2].strip(" .\"'")
    if verb not in {"start with", "first action:"}:
        target = re.sub(r"\s+(?:today|this time|for (?:today|this plan))$", "", target, flags=re.I)
    return verb, target


def build_day_plan(saved, at, direction="", *, plan_id=""):
    sync = saved.get("work_sync", {})
    issues = sync.get("issues", {})
    chat_sync = saved.get("chat_history_sync", {})
    from source_eligibility import current_chat_issue
    chat_check = source_check("ChatGPT recent chats (Edge)", chat_sync.get("last_successful_check"),
                              current_chat_issue(saved) or (None if chat_sync.get("last_successful_check") else CHAT_LIMITATION), at)
    chat_check.update(coverage=COVERAGE, count=len(chat_sync.get("latest_ids", [])), account_wide=False)
    checks = [
        chat_check,
        source_check("Gmail", sync.get("gmail_checked_at"), issues.get("gmail"), at),
        source_check("Google Calendar", sync.get("calendar_checked_at"), issues.get("calendar"), at),
        source_check("Tasks and active projects", at.isoformat(), None, at),
    ]
    gmail, calendar = checks[1:3]
    captures = saved.get("captured_chats", {})
    latest = max((chat["last_captured_at"] for chat in captures.values()), default=None)
    checks.insert(1, {"name": "Captured chats", "status": "captured", "count": len(captures),
                      "last_capture": latest, "issue": "Only excerpts you sent to Junction."})
    # Discovery has no queue ranking, size quota or automatic scheduling.
    from discovery import suggestions, raw_candidates, decisions
    audit=[];eligible=suggestions(saved,plan_id=plan_id,audit=audit);rows=[]
    for draft in eligible.values():
        row={'task_id':draft['id'],'proposal_id':draft['id'],'title':draft['title'],
             'project':draft['project'],'first_action':draft.get('first_action') or draft['title'],
             'source':draft['source'],'minutes':draft.get('minutes',25),'preview':True,'proposal_saved':False,
             'proposal_kind':draft.get('proposal_kind','commitment'),'selected':True,
             'why':draft.get('extraction_reason') or 'New actionable work found in the checked sources; not already tracked.'}
        rows.append(row)
    candidates=raw_candidates(saved,plan_id=plan_id);reconciled=decisions(saved,candidates)
    pending=[ident for ident in candidates if ident not in reconciled]
    return {'date':at.date().isoformat(),'partial':True,'calendar_verified':calendar['status']=='refreshed',
            'sources':checks,'priorities':rows,'considered':list(rows),'proposal_audit':audit,
            'discovery_version':1,'reconciliation_pending':pending,
            'reconciliation_status':'pending' if pending else 'complete',
            'prepared_at':saved.get('prepared_context',{}).get('completed_at'),
            'extraction_status':saved.get('context_extraction_status',{}),
            'direction':direction,'direction_applied':False}
