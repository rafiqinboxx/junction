#!/usr/bin/env python3
"""Credential-free source-package checks; does not scan generated private state."""
from pathlib import Path
import hashlib
import json
import re
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
IGNORED = {'.git','.local','data','results','private','__pycache__','.venv','node_modules'}
BINARY = {'.ttf','.png','.ico','.icns'}


def files():
    return sorted(p for p in ROOT.rglob('*') if p.is_file() and not any(part in IGNORED for part in p.relative_to(ROOT).parts))


def check():
    problems=[]
    secret_patterns = [r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----',
                       r'\bgh[pousr]_[A-Za-z0-9]{20,}', r'\bsk-[A-Za-z0-9_-]{24,}',
                       r'\bEA[A-Z][A-Za-z0-9]{60,}',
                       r'eyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}']
    for p in files():
        rel=str(p.relative_to(ROOT))
        if p.is_symlink():problems.append(rel+': symlink')
        if p.suffix in {'.sqlite','.sqlite3','.db','.log','.jsonl','.gz','.zip','.woff2','.pyc'}:
            problems.append(rel+': excluded artifact type')
        if p.suffix in BINARY:continue
        try:s=p.read_text()
        except UnicodeError:
            problems.append(rel+': unexpected binary');continue
        if any(re.search(pattern,s) for pattern in secret_patterns):problems.append(rel+': secret-like value; inspect locally')
        if re.search(r'/(?:Users|home)/(?!node(?:/|\b)|example(?:/|\b))[^\s\x22\x27]+',s):problems.append(rel+': private home path')
        for email in re.findall(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}',s):
            if '@2x.' in email:continue
            domain=email.rsplit('@',1)[1]
            if domain not in {'example.test','example.com','your-vps.example'}:problems.append(rel+': non-example email')
        if p.suffix=='.json':
            try:json.loads(s)
            except ValueError:problems.append(rel+': invalid JSON')
    # Runtime static assets must all be distributed and redistributable.
    for css in [ROOT/'dashboard/studio.css']:
        for target in re.findall(r"url\(['\"]?([^)'\"]+)",css.read_text()):
            if not (css.parent/target).is_file():problems.append(str(css.relative_to(ROOT))+': missing '+target)
    for name in ['inbound.json','replies.json','reminders.json']:
        w=json.loads((ROOT/'n8n'/name).read_text())
        if w.get('active') is not False:problems.append(name+': must import inactive')
        if any(k in w for k in ['pinData','staticData','id','versionId','activeVersionId']):problems.append(name+': account/execution metadata')
        names={n['name'] for n in w['nodes']}
        for n in w['nodes']:
            for c in n.get('credentials',{}).values():
                if not c.get('id','').startswith('REPLACE_'):problems.append(name+': non-placeholder credential reference')
        for key,connection in w['connections'].items():
            if key not in names:problems.append(name+': missing connection source')
            for branch in connection.get('main',[]):
                for edge in branch:
                    if edge['node'] not in names:problems.append(name+': missing connection destination')
        if any(n['type'].endswith('.dataTable') for n in w['nodes']):problems.append(name+': standalone import depends on shared table')
        for n in w['nodes']:
            if n['name'] in {'Send Junction reply','Send reminder'} and n.get('retryOnFail'):
                problems.append(name+': unsafe automatic send retry')
    return problems


def inventory():
    return [{'path':str(p.relative_to(ROOT)), 'bytes':p.stat().st_size,
             'sha256':hashlib.sha256(p.read_bytes()).hexdigest()}
            for p in files() if p.name != 'FILE_INVENTORY.json']


if __name__=='__main__':
    issues=check()
    print(json.dumps({'selected_files':len(files()),'issues':issues,'status':'passed' if not issues else 'failed'},indent=2))
    raise SystemExit(bool(issues))
