"""Fictional screenshot fixture built with the real local services; no providers."""
from datetime import timedelta
from workday import change_task
from projects import create_project


def seed(app):
    app.init_store()
    at = app.current_time()
    def fill(s):
        s['notes'] = []
        field, _ = create_project(s, 'Field Notes', at)
        field['description'] = 'A fictional guide to observing everyday public spaces.'
        workshop, _ = create_project(s, 'Community Workshop', at)
        workshop['description'] = 'A fictional neighborhood session about shared gardens.'
        titles = [('Outline the observation guide', field, 'today'),
                  ('Compare three sketch layouts', field, 'today'),
                  ('Prepare the workshop agenda', workshop, 'today'),
                  ('Review the fictional participant questions', workshop, 'tomorrow'),
                  ('Choose a cover illustration', field, 'backlog')]
        first = None
        for title, project, bucket in titles:
            change_task(s, {'action':'add','title':title,'project':project['name'],'bucket':bucket}, at)
            ident = s['last_manual_task']
            s['tasks'][ident]['project_id'] = project['id']
            first = first or ident
        change_task(s, {'action':'start','task_id':first,'duration_minutes':25}, at)
        s['captures'] = [{'id':'fictional-note','text':'Fictional workshop notes\nBring blank cards, pencils and a map. Ask which shared spaces feel welcoming.',
                          'at':at.isoformat(),'origin':'user','scratchpad':True}]
        start, end = at + timedelta(hours=1), at + timedelta(hours=1,minutes=30)
        event = {'event_id':'fictional-event','calendar_id':'fictional@example.test',
                 'title':'Simulated · workshop planning','start':start.isoformat(),'end':end.isoformat(),
                 'checked_at':at.isoformat(),'status':'confirmed','response_status':'accepted','url':''}
        s['work_sync'] = {'agenda_checked_at':at.isoformat(),
                          'agenda':{'start':at.isoformat(),'end':(at+timedelta(days=1)).isoformat(),'events':[event]},
                          'issues':{'gmail':'Simulated fixture; no mailbox connected.',
                                    'calendar':'Simulated fixture; no Google account connected.'}}
        s['day_recommendation'] = {'id':'fictional-plan','research_version':1,'date':at.date().isoformat(),'generated_at':at.isoformat(),
            'summary':'Simulated findings for this fictional workspace.',
            'priorities':[{'id':'fictional-suggestion','task_id':'fictional-suggestion','proposal_id':'fictional-suggestion','research_run_id':'fictional-plan',
                           'title':'Review the fictional venue checklist','first_action':'List the tables and materials needed.',
                           'why':'Simulated email asks for a workshop materials list.','project':'Community Workshop',
                           'preview':True,'source':{'name':'Simulated Gmail','timestamp':at.isoformat(),'title':'Fictional venue checklist','quote':'Please list the materials for our practice session.'}}],
            'sources':[{'name':'Simulated Gmail','status':'cached','issue':'Fictional fixture; no account connected.'},
                       {'name':'Simulated ChatGPT','status':'cached','issue':'Fictional fixture; reader is disabled.'}],
            'coverage_gaps':['All demo integrations are simulated. No live source acquisition or external actions.']}
    app.change_state(fill)
