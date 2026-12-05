"""A dismissal hides work in one plan. Audit history never ranks future plans."""
import copy


def current_plan_id(saved):
    return (saved.get('day_recommendation') or {}).get('id')


def entries(saved, plan_id=None):
    ident = current_plan_id(saved) if plan_id is None else plan_id
    return saved.get('recommendation_dismissals', {}).get(ident, {}) if ident else {}


def is_dismissed(saved, *, proposal_id=None, task_id=None, plan_id=None):
    rows = entries(saved, plan_id)
    return bool((proposal_id and 'proposal:'+proposal_id in rows) or (task_id and 'task:'+task_id in rows))


def record(saved, plan_id, *, proposal_id=None, task_id=None, title='', at='', evidence=None, action='dismiss'):
    if not plan_id:raise ValueError('Generate a day plan before dismissing its suggestions.')
    event={'plan_id':plan_id,'proposal_id':proposal_id,'task_id':task_id,'title':title,'at':at,
           'action':action,'scope':'plan_only','evidence':copy.deepcopy(evidence)}
    rows=saved.setdefault('recommendation_dismissals',{}).setdefault(plan_id,{})
    for kind,ident in [('proposal',proposal_id),('task',task_id)]:
        if not ident:continue
        key=kind+':'+ident
        if action=='dismiss':rows[key]=copy.deepcopy(event)
        else:rows.pop(key,None)
    saved.setdefault('recommendation_dismissal_history',[]).append(event)


def decorate(saved, plan):
    if not plan:return plan
    value=copy.deepcopy(plan)
    if value.get('research_version'):
        from research import decorate as decorate_research
        from planning import current_time
        return decorate_research(saved,value,current_time())
    if not value.get('discovery_version'):
        from day_plan import build_day_plan
        from planning import current_time
        value.update(build_day_plan(saved,current_time(),value.get('direction',''),plan_id=value.get('id','')))
    if value.get('discovery_version'):
        from discovery import suggestions, raw_candidates, decisions
        available=suggestions(saved,plan_id=value.get('id',''))
        value['priorities']=[row for row in value.get('priorities',[]) if row.get('proposal_id') in available or is_dismissed(saved,proposal_id=row.get('proposal_id'),plan_id=value.get('id',''))]
        candidates=raw_candidates(saved,plan_id=value.get('id',''));resolved=decisions(saved,candidates)
        value['reconciliation_pending']=[ident for ident in candidates if ident not in resolved]
        value['reconciliation_status']='pending' if value['reconciliation_pending'] else 'complete'
        if value['reconciliation_pending'] and value['reconciliation_pending']!=plan.get('reconciliation_pending'):
            value['outcome']={**value.get('outcome',{}),'summary':'New-work reconciliation is incomplete. Your saved tasks remain intact.'}
    for row in value.get('priorities',[]):
        if is_dismissed(saved,proposal_id=row.get('proposal_id'),task_id=row.get('task_id'),plan_id=value.get('id','')):row['dismissed']=True
        else:row.pop('dismissed',None)
    return value


def migrate(saved):
    """Bind legacy suppression to existing plan IDs once; retain all old audit fields."""
    if saved.get('recommendation_dismissal_policy')==1:return
    for plan in [saved.get('day_recommendation'),saved.get('prepared_plan')]:
        if not plan or not plan.get('id'):continue
        rows=saved.setdefault('recommendation_dismissals',{}).setdefault(plan['id'],{})
        def old(kind,ident):
            rows.setdefault(kind+':'+ident,{'plan_id':plan['id'],kind+'_id':ident,'action':'dismiss','scope':'plan_only','origin':'legacy_audit_migration'})
        for ident,edit in saved.get('chat_proposal_state',{}).items():
            if edit.get('dismissed'):old('proposal',ident)
        for ident in saved.get('plan_dismissals',{}).get(plan.get('date'),[]):old('task',ident)
        for row in plan.get('priorities',[]):
            if row.get('dismissed'):old('proposal' if row.get('proposal_id') else 'task',row.get('proposal_id') or row['task_id'])
    saved['recommendation_dismissal_policy']=1
