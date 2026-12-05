#!/usr/bin/env python3
"""Fresh-home acceptance of local and fictional modes. No connected accounts."""
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid

ROOT=Path(__file__).resolve().parents[1]


def port():
    with socket.socket() as s:
        s.bind(('127.0.0.1',0)); return s.getsockname()[1]


def request(number,path,body=None,token=None):
    c=http.client.HTTPConnection('127.0.0.1',number,timeout=5)
    headers={'Content-Type':'application/json'}
    if token:headers['X-Jarvis-Token']=token
    try:
        c.request('POST' if body is not None else 'GET',path,json.dumps(body) if body is not None else None,headers)
        r=c.getresponse();data=r.read();return r.status,json.loads(data) if 'json' in r.getheader('Content-Type','') else data
    finally:c.close()


@contextmanager
def server(home,storage=None,demo=False):
    number=port()
    cmd=[sys.executable,'-B',str(ROOT/'tools/run.py'),'--port',str(number)]
    cmd += ['--demo'] if demo else ['--data-dir',str(storage)]
    env={'HOME':str(home),'PATH':str(Path(sys.executable).parent)+':/usr/bin:/bin',
         'PYTHONDONTWRITEBYTECODE':'1','PYTHONNOUSERSITE':'1'}
    if 'SYSTEMROOT' in os.environ:env['SYSTEMROOT']=os.environ['SYSTEMROOT']
    with tempfile.TemporaryFile(mode='w+') as log:
        p=subprocess.Popen(cmd,cwd=home,env=env,stdout=log,stderr=log)
        try:
            deadline=time.monotonic()+12
            while True:
                if p.poll() is not None:
                    log.seek(0);raise AssertionError('Server failed: '+log.read()[-3000:])
                try:
                    status,data=request(number,'/api/work')
                    if status==200:break
                except OSError:pass
                if time.monotonic()>deadline:raise AssertionError('Local startup timed out')
                time.sleep(.05)
            yield number,data
        finally:
            if p.poll() is None:
                p.send_signal(signal.SIGINT)
                try:p.wait(timeout=6)
                except subprocess.TimeoutExpired:p.kill();p.wait()


def save(number,token,path,**data):
    code,value=request(number,path,{'request_id':uuid.uuid4().hex,**data},token)
    assert code==200,(code,value)
    return value


def verify():
    checks=[]
    with tempfile.TemporaryDirectory(prefix='junction-release-acceptance-') as folder:
        root=Path(folder);home=root/'empty-home';home.mkdir();storage=root/'new-parent/fresh-data'
        with server(home,storage) as (number,data):
            assert data['work']['tasks']=={} and data['work']['projects']=={}
            token=data['csrf'];checks.append('fresh empty HOME, local startup without accounts')
            for path in ['/','/studio.js','/studio.css','/studio-live.css','/junction-icon.svg','/favicon.ico','/fonts/source-sans-3-400.ttf','/fonts/source-sans-3-500.ttf','/fonts/source-sans-3-600.ttf']:
                code,body=request(number,path);assert code==200 and body,path
            checks.append('current frontend, approved icon and all font weights served')
            project=save(number,token,'/api/workday/project-create',name='Fictional acceptance project',text='Disposable fixture')
            value=save(number,token,'/api/workday/task',action='add',title='Fictional acceptance task',project_id=project['project_id'])
            tid=next(iter(value['work']['tasks']))
            save(number,token,'/api/workday/task',action='start',task_id=tid,duration_minutes=25)
            code,work=request(number,'/api/work');sid=work['work']['day']['focus_session_id']
            extension={'request_id':uuid.uuid4().hex,'action':'extend','task_id':tid,'session_id':sid,'additional_minutes':5}
            code,value=request(number,'/api/workday/task',extension,token);assert code==200 and value['work']['day']['focus_duration_seconds']==1800
            code,value=request(number,'/api/workday/task',extension,token);assert code==200 and value['cached']
            save(number,token,'/api/workday/task',action='pause',task_id=tid)
            save(number,token,'/api/workday/capture',action='create',text='Fictional acceptance note')
            code,_=request(number,'/api/chat-history/bootstrap');assert code==403
            checks.append('manual project/task/note/focus writes, extension retry deduplication and reader blocking')
        with server(home,storage) as (number,data):
            assert data['work']['tasks'][tid]['title']=='Fictional acceptance task'
            assert data['work']['day']['focus_duration_seconds']==1800
            assert data['work']['local_notes']
            checks.append('local state and extended focus survive process restart')
        with server(home,demo=True) as (number,data):
            work=data['work'];assert work['profile']['display_name']=='Avery'
            assert 'simulated' in work['profile']['mode_label'] and len(work['tasks'])==5
            assert work['calendar_events'][0]['title'].startswith('Simulated')
            assert len(work['day_recommendation']['priorities'])==1
            assert 'fictional' in work['day_recommendation']['priorities'][0]['title']
            code,_=request(number,'/api/chat-history/bootstrap');assert code==403
            code,result=request(number,'/api/workday/command',{'text':'Move the simulated event in Google Calendar','request_id':uuid.uuid4().hex},data['csrf'])
            # Inspect any async job; a disabled provider must never become success.
            if result.get('job'):
                deadline=time.monotonic()+5
                while result['job'].get('status')=='running' and time.monotonic()<deadline:
                    time.sleep(.05);_,result=request(number,'/api/jobs/'+result['job']['id'])
                assert result['job']['status']!='running'
                assert result['job']['status'] in {'failed','partial','complete'}
                outcome=result['job'].get('result',{})
                assert not outcome.get('calendar_block')
            checks.append('fictional demo boot, five tasks, visible simulated suggestion/schedule and blocked external request')
        assert not (home/'.codex').exists()
    # Exercise the process-wide guard directly in a separate child. It must
    # reject even direct socket calls and a subprocess outside app wrappers.
    guard="""import importlib.util,socket,subprocess,sys
s=importlib.util.spec_from_file_location('junction_run',sys.argv[1]);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);sys.addaudithook(m.deny_external)
for call in [lambda:socket.create_connection(('127.0.0.1',9),timeout=.1),lambda:subprocess.run([sys.executable,'-c','pass'])]:
 try:call()
 except PermissionError:pass
 else:raise AssertionError('Guard permitted external boundary')
print('guard passed')
"""
    subprocess.run([sys.executable,'-B','-c',guard,str(ROOT/'tools/run.py')],check=True,capture_output=True,text=True)
    checks.append('process guard blocks direct outbound sockets and child processes')
    return checks


if __name__=='__main__':
    print(json.dumps({'status':'passed','checks':verify(),'connected_accounts_used':False},indent=2))
