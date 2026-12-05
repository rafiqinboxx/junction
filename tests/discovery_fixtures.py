"""Explicit semantic fixtures for lifecycle/rendering tests, not production inference."""
import discovery as d

def reconcile(saved):
    request=d.inputs(saved)
    if not request:return
    known=d.decisions(saved,d.raw_candidates(saved));answer=[]
    for row in request['candidates']:
        previous=known.get(row['id'],{});tid=previous.get('task_id')
        answer.append({'candidate_id':row['id'],'decision':'tracked' if tid else 'new','task_id':tid,'canonical_id':None,'reason':'EXPLICIT SEMANTIC FIXTURE: linked work' if tid else 'EXPLICIT SEMANTIC FIXTURE: distinct new action','update':None})
    d.store(saved,{'decisions':answer},request,'2026-11-28T12:00:00+05:30')

def service(app):
    return lambda job=None:app.change_state(reconcile)


def verified_snapshot(saved, snapshot, at):
    """Explicit rendered-latest boundary evidence for isolated source fixtures."""
    import copy
    from chat_history import apply_snapshot
    packet=copy.deepcopy(snapshot)
    for row in packet.get('conversations',[]):
        row.setdefault('capture_audit',{}).update(latest_window_verified=True,read_basis='explicit_test_fixture')
    return apply_snapshot(saved,packet,at)
