"""Host-owned deployment and watchdog. No remote commands or keys from CI."""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT=Path('/opt/memoracle')
STATE=ROOT/'control'
REPO='https://github.com/Apoznaharev/MemOracle.git'
API='https://api.github.com/repos/Apoznaharev/MemOracle'
COMPOSE=['docker','compose','--project-name','memoracle','-f',str(ROOT/'compose.yaml')]
PROD='memoracle:production'
PREV='memoracle:previous'
MIRROR=STATE/'mirror.git'
BOT='memoracle-bot-1'

def run(*args,out=False,timeout=300):
    return subprocess.run(args,check=True,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE if out else None,
                          timeout=timeout,text=True).stdout

def read(*args):
    return run(*args,out=True).strip()

def mark(name,value):
    tmp=STATE/(name+'.tmp')
    tmp.write_text(value+'\n')
    tmp.replace(STATE/name)

def value(name):
    return (STATE/name).read_text().strip() if (STATE/name).exists() else ''

def approve(sha):
    url=API+'/actions/workflows/main.yml/runs?branch=main&head_sha='+sha+'&per_page=20'
    with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'MemOracle-deployment'}),timeout=15) as response:
        runs=json.load(response)['workflow_runs']
    return any(r['head_sha']==sha and r['head_branch']=='main' and r['status']=='completed'
               and r['conclusion']=='success' and r['event'] in ('push','workflow_dispatch')
               and r['head_repository'] and r['head_repository']['full_name']=='Apoznaharev/MemOracle' for r in runs)

def remote_head():
    sha=read('git','ls-remote','--exit-code',REPO,'refs/heads/main').split()[0]
    if not re.fullmatch('[0-9a-f]{40}',sha): raise ValueError('Invalid revision')
    return sha

def fetch(sha,root):
    if not MIRROR.exists():
        run('git','init','--bare',str(MIRROR))
    git=['git','--git-dir',str(MIRROR)]
    run(*git,'fetch','--no-tags','--depth=1',REPO,'refs/heads/main')
    if read(*git,'rev-parse','FETCH_HEAD')!=sha: raise ValueError('Newer revision published')
    for folder in ['src','tests']:
        base=root/folder
        base.mkdir(mode=0o755)
        base.chmod(0o755)
        for path in read(*git,'ls-tree','-r','--name-only',sha,'--',folder).splitlines():
            if not re.fullmatch(folder+r'/[A-Za-z0-9_-]+\.(py|txt)',path): continue
            dest=root/path
            dest.write_text(run(*git,'show',sha+':'+path,out=True),encoding='utf8')
            dest.chmod(0o644)
    # Only the operator-installed build recipe and Compose configuration run on this host.
    shutil.copyfile(STATE/'Dockerfile',root/'src/Dockerfile')
    if not (root/'tests/test_oracle.py').exists() or not (root/'tests/test_features.py').exists():
        raise RuntimeError('Test suite missing')

def build(sha,root):
    image='memoracle:candidate'
    run('docker','build','--label','org.opencontainers.image.revision='+sha,'-t',image,str(root/'src'),timeout=600)
    run('docker','run','--rm','--read-only','--network','none','--cap-drop','ALL','--security-opt','no-new-privileges',
        '--memory','224m','--pids-limit','48','--tmpfs','/tmp:size=80m,mode=1777',
        '-v',str(root/'tests')+':/app/tests:ro','-e','PYTHONPATH=/app',image,'python','-m','unittest','discover','-s','/app/tests','-v')
    return image

def start():
    run(*COMPOSE,'up','--no-build','--force-recreate','-d','--wait','--wait-timeout','105','bot',timeout=155)

def rollback():
    run('docker','tag',PREV,PROD)
    if (STATE/'previous-src').is_dir():
        shutil.copytree(STATE/'previous-src',ROOT/'src',dirs_exist_ok=True)
    mark('blocked',value('pending') or value('active'))
    mark('active',value('previous'))
    mark('pending','')
    start()

def deploy(force=False):
    sha=remote_head()
    if sha in (value('active'),value('blocked')): return
    if not force and not approve(sha):
        print('Awaiting successful main workflow',sha)
        return
    if shutil.disk_usage(ROOT).free<650*1024**2: raise RuntimeError('Insufficient backup space')
    with tempfile.TemporaryDirectory(dir=STATE) as tmp:
        root=Path(tmp)
        fetch(sha,root)
        image=build(sha,root)
        if sha!=remote_head(): raise RuntimeError('Branch changed during test')
        prev_id=read('docker','inspect','--format','{{.Image}}',BOT)
        run('docker','tag',prev_id,PREV)
        run('docker','tag',prev_id,PROD)
        mark('previous',value('active') or 'v3')
        shutil.copytree(ROOT/'src',STATE/'previous-src',dirs_exist_ok=True)
        mark('pending',sha)
        archive=STATE/('backup-%d.tar'%time.time())
        try:
            run(*COMPOSE,'stop','bot')
            run('tar','-cf',str(archive),'data')
            run('tar','-df',str(archive),'data')
            run('docker','tag',image,PROD)
            shutil.copytree(root/'src',ROOT/'src',dirs_exist_ok=True)
            start()
            run(*COMPOSE,'exec','-T','bot','python','store.py','check')
        except BaseException:
            rollback()
            raise
        mark('active',sha)
        mark('pending','')
        mark('activated',str(int(time.time())))
        mark('failures','0')
        for obsolete in sorted(STATE.glob('backup-*.tar'))[:-3]: obsolete.unlink()
        print('Live',sha)

def watch():
    if value('pending'):
        rollback()
        return
    try:
        status=read('docker','inspect','--format','{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}} {{.RestartCount}}',BOT)
    except subprocess.CalledProcessError:
        run(*COMPOSE,'up','-d','--no-build','bot')
        return
    state,health,restarts=status.split()
    if state=='running' and health=='healthy':
        mark('failures','0')
        return
    if health=='starting' and state=='running' and int(restarts)<3: return
    failures=int(value('failures') or 0)+1
    mark('failures',str(failures))
    if (failures>=3 and time.time()-int(value('activated') or 0)<900
            and value('previous') and value('active')!=value('previous')):
        rollback()
    elif failures<=3 or failures%5==0:
        run(*COMPOSE,'restart','bot')

if __name__=='__main__':
    os.chdir(ROOT)
    os.umask(0o077)
    os.environ['GIT_TERMINAL_PROMPT']='0'
    with (STATE/'service.lock').open('a') as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: sys.exit(0)
        if sys.argv[1]=='watch': watch()
        elif sys.argv[1]=='release': deploy()
        elif sys.argv[1]=='manual': deploy(force=True)
        else: raise SystemExit('Unknown action')
