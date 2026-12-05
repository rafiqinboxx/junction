"""Disposable saved-state checks; note controls cannot run models or create tasks."""
import copy
import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import dashboard as app
import discovery
from workday import change_task
from planning import planning_notes, sync_context, notes_requested
from day_plan import build_day_plan
from recommendation_dismissals import decorate
from test_planning import AT, candidate


class ScratchpadNotes(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.patches=[patch.object(app,'DATA',Path(self.tmp.name)),patch.object(app,'current_time',return_value=AT),
                      patch.object(app,'now',return_value=AT.isoformat()),
                      patch.object(app,'execute',side_effect=AssertionError('No model')),
                      patch.object(app,'run_calendar',side_effect=AssertionError('No Calendar')),
                      patch.object(app,'refresh_chat_history',side_effect=AssertionError('No acquisition')),
                      patch.object(app,'sync_work',side_effect=AssertionError('No source scan'))]
        for p in self.patches:p.start()
        app.init_store()

    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.tmp.cleanup()

    def save(self,**data):
        return app.manual_commit('note',{'request_id':uuid.uuid4().hex,**data})

    def note(self,ident):
        return next(n for n in app.state()['captures'] if n['id']==ident)

    def test_create_edit_delete_undo_reload_are_plain_note_writes(self):
        app.change_state(lambda s:change_task(s,{'action':'add','title':'Keep tracked work'},AT))
        tid=app.state()['last_manual_task']
        app.change_state(lambda s:change_task(s,{'action':'start','task_id':tid},AT))
        before=app.state()
        saved=self.save(action='create',text='A thought about a possible future action.')
        ident=saved['note_id'];app.init_store();note=self.note(ident)
        self.save(action='edit',id=ident,kind='capture',revision=note['at'],text='Changed thought\nSecond line.')
        app.init_store();self.assertEqual(self.note(ident)['text'],'Changed thought\nSecond line.')
        deleted=self.save(action='delete',id=ident,kind='capture')
        self.assertNotIn(ident,[n['id'] for n in deleted['work']['local_notes']])
        self.save(action='undo',**deleted['note_undo']);app.init_store()
        self.assertNotIn('deleted_at',self.note(ident))
        for key in ['tasks','focus','paused_focus','today_order','today_choice','projects']:
            self.assertEqual(app.state().get(key),before.get(key),key)

    def test_linked_task_and_legacy_note_metadata_are_preserved(self):
        app.change_state(lambda s:change_task(s,{'action':'add','title':'Previously linked work'},AT))
        tid=app.state()['last_manual_task']
        app.change_state(lambda s:s['notes'].append({'id':'old-note','origin':'user','title':'Legacy title','text':'Saved body',
                                                    'task_id':tid,'project_id':'saved-link','updated_at':AT.isoformat()}))
        task=copy.deepcopy(app.state()['tasks'][tid])
        self.save(action='edit',id='old-note',kind='project_note',revision=AT.isoformat(),text='Revised body only')
        deleted=self.save(action='delete',id='old-note',kind='project_note');self.save(action='undo',**deleted['note_undo'])
        note=next(n for n in app.state()['notes'] if n['id']=='old-note')
        self.assertEqual((note['task_id'],note['project_id'],note['title']),(tid,'saved-link','Legacy title'))
        self.assertEqual(app.state()['tasks'][tid],task)

    def test_failed_edit_is_atomic_and_retry_creates_no_duplicate(self):
        data={'request_id':uuid.uuid4().hex,'action':'create','text':'Keep this draft'}
        result=app.manual_commit('note',data);ident=result['note_id']
        self.assertTrue(app.manual_commit('note',data)['cached'])
        self.assertEqual(len(app.state()['captures']),1)
        before=app.state()
        with self.assertRaisesRegex(ValueError,'changed in another tab'):
            self.save(action='edit',id=ident,kind='capture',revision='old',text='Unsaved edit')
        self.assertEqual(app.state(),before)
        with self.assertRaises(ValueError):app.manual_commit('note',{**data,'text':'Different text'})
        self.assertEqual(app.state(),before)

    def test_implicit_and_explicit_old_conversion_actions_cannot_create_a_task(self):
        ident=self.save(action='create',text='I will review the draft.')['note_id']
        before=app.state()
        for data in [{'action':'convert'},{'action':'edit','revision':'stale','text':'Edited note'}]:
            with self.assertRaises(ValueError):self.save(id=ident,kind='capture',**data)
        self.assertEqual(app.state(),before)

    def test_scratchpad_excluded_by_default_including_legacy_and_deleted_notes(self):
        ident=self.save(action='create',text='I will follow up with the client.')['note_id']
        app.change_state(lambda s:s['notes'].extend([
            {'id':'legacy','origin':'user','title':'Legacy note','text':'I will write a brief.','updated_at':AT.isoformat()},
            {'id':'project-context','title':'Project guidance','text':'Keep the existing contract.','updated_at':AT.isoformat()},
            {'id':'deleted-context','title':'Old context','text':'Old instructions.','deleted_at':AT.isoformat(),'updated_at':AT.isoformat()}]))
        saved=app.state();before=copy.deepcopy(saved)
        self.assertEqual([n['id'] for n in sync_context(saved,AT)['project_notes']],['project-context'])
        self.assertEqual({n['id'] for n in planning_notes(saved,include_scratchpad=True)},{ident,'legacy','project-context'})
        self.assertEqual(saved,before)

    def source(self,ident):
        note=self.note(ident)
        return {'kind':'note','id':ident,'title':'Scratchpad note','at':note.get('updated_at') or note['at'],'text':note['text']}

    def test_old_cached_note_suggestion_is_not_reintroduced(self):
        ident=self.save(action='create',text='I will review the brief.')['note_id']
        saved=app.state();proof=self.source(ident)
        # Explicitly seeded old candidate, representing the previous policy.
        discovery.collect_sources(saved,[candidate(proof,title='Review the brief')],{}, {ident:proof},AT.isoformat(),note_plan_id='old-plan')
        stored=copy.deepcopy(saved['source_action_candidates'])
        self.assertFalse(discovery.raw_candidates(saved,plan_id='new-plan'))
        self.assertFalse(build_day_plan(saved,AT,plan_id='new-plan')['priorities'])
        self.assertEqual(saved['source_action_candidates'],stored)
        old=build_day_plan(saved,AT,plan_id='old-plan')
        saved['day_recommendation']={**old,'id':'old-plan'}
        # Removing the opt-in binding models a cached plan from before this repair.
        for row in saved['source_action_candidates'].values():row.pop('scratchpad_plan_id')
        self.assertFalse(decorate(saved,saved['day_recommendation'])['priorities'])

    def test_explicit_note_use_is_scoped_to_one_plan_and_remains_grounded(self):
        ident=self.save(action='create',text='I will review the brief.')['note_id']
        saved=app.state();proof=self.source(ident);row=candidate(proof,title='Review the brief')
        self.assertTrue(discovery.collect_sources(saved,[row],{}, {ident:proof},AT.isoformat()))
        self.assertFalse(saved.get('source_action_candidates'))
        discovery.collect_sources(saved,[row],{}, {ident:proof},AT.isoformat(),note_plan_id='requested-plan')
        self.assertEqual(len(build_day_plan(saved,AT,plan_id='requested-plan')['priorities']),1)
        self.assertFalse(build_day_plan(saved,AT,plan_id='automatic-next-plan')['priorities'])
        saved['captures'][0]['text']='An unrelated observation.'
        self.assertFalse(discovery.raw_candidates(saved,plan_id='requested-plan'))

    def test_explicit_note_request_does_not_become_a_background_preference(self):
        self.assertTrue(notes_requested('Plan my day: use my scratchpad notes.'))
        self.assertTrue(notes_requested('Plan my day from my saved notes.'))
        self.assertFalse(notes_requested('Plan my day.'))
        self.assertFalse(notes_requested("Plan my day, don't use my notes."))
        self.assertFalse(notes_requested('I saved a note about travel.'))

    def test_scoped_reconciliation_with_existing_tasks_is_complete(self):
        ident=self.save(action='create',text='I will review the brief.')['note_id']
        saved=app.state();change_task(saved,{'action':'add','title':'Different tracked work'},AT)
        proof=self.source(ident);discovery.collect_sources(saved,[candidate(proof,title='Review the brief')],{}, {ident:proof},AT.isoformat(),note_plan_id='explicit')
        request=discovery.inputs(saved,plan_id='explicit');self.assertEqual(len(request['candidates']),1)
        pid=request['candidates'][0]['id']
        discovery.store(saved,{'decisions':[{'candidate_id':pid,'decision':'new','task_id':None,'canonical_id':None,'reason':'Distinct explicit fixture','update':None}]},request,AT.isoformat())
        self.assertEqual(len(build_day_plan(saved,AT,plan_id='explicit')['priorities']),1)
        self.assertFalse(build_day_plan(saved,AT,plan_id='next')['priorities'])
