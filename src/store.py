import hashlib
import io
import os
import random
import sqlite3
import sys
import time
from pathlib import Path
from PIL import Image
from media import signature,likely_same

def inspect_image(data):
    if len(data) > 10_000_000:
        raise ValueError('size')
    with Image.open(io.BytesIO(data), formats=('JPEG','PNG','WEBP')) as im:
        w,h=im.size
        if w+h>10000 or max(w,h)>min(w,h)*20 or w*h>16_000_000 or getattr(im,'is_animated',False):
            raise ValueError('format')
        suffix={'JPEG':'jpg','PNG':'png','WEBP':'webp'}[im.format]
        im.verify()
    return suffix,hashlib.sha256(data).hexdigest()

class Catalog:
    def __init__(self,root):
        self.root=Path(root)
        self.files=self.root/'memes'
        self.files.mkdir(parents=True,exist_ok=True)
        self.db=db=sqlite3.connect(self.root/'oracle.sqlite3')
        db.row_factory=sqlite3.Row
        db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS memes(
          id INTEGER PRIMARY KEY AUTOINCREMENT, ext TEXT NOT NULL, digest TEXT NOT NULL,
          active INTEGER NOT NULL DEFAULT 1, source TEXT);
        CREATE UNIQUE INDEX IF NOT EXISTS current_hash ON memes(digest) WHERE active=1;
        CREATE TABLE IF NOT EXISTS visual(mid INTEGER PRIMARY KEY,ratio REAL,pixels BLOB);
        CREATE INDEX IF NOT EXISTS visual_ratio ON visual(ratio);
        CREATE TABLE IF NOT EXISTS telegram_files(uniq TEXT PRIMARY KEY,mid INTEGER);
        CREATE TABLE IF NOT EXISTS users(
          uid INTEGER PRIMARY KEY, first_day TEXT NOT NULL, last_day TEXT NOT NULL, mode TEXT DEFAULT '',
          last_meme INTEGER, last_msg INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS predictions(
          uid INTEGER, day TEXT, mid INTEGER, PRIMARY KEY(uid,day));
        CREATE TABLE IF NOT EXISTS seen(uid INTEGER,mid INTEGER, PRIMARY KEY(uid,mid));
        CREATE TABLE IF NOT EXISTS queue(
          id INTEGER PRIMARY KEY AUTOINCREMENT,uid INTEGER, fid TEXT, uniq TEXT, kind TEXT,
          pos INTEGER, state TEXT DEFAULT 'pending', mid INTEGER, UNIQUE(uid,uniq));
        CREATE INDEX IF NOT EXISTS pending ON queue(state,pos);
        CREATE TABLE IF NOT EXISTS counter(val INTEGER);
        CREATE TABLE IF NOT EXISTS votes(uid INTEGER,mid INTEGER,score INTEGER, PRIMARY KEY(uid,mid));
        CREATE TABLE IF NOT EXISTS shares(mid INTEGER PRIMARY KEY,token TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS share_photos(mid INTEGER PRIMARY KEY,file_id TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS reminders(uid INTEGER PRIMARY KEY,due TEXT,hour INTEGER,daily INTEGER,retry INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS pairs(a INTEGER,b INTEGER,ignored INTEGER DEFAULT 0,PRIMARY KEY(a,b));
        CREATE TABLE IF NOT EXISTS activity(uid INTEGER,kind TEXT,ts INTEGER);
        CREATE INDEX IF NOT EXISTS events_user ON activity(uid,kind,ts);
        CREATE INDEX IF NOT EXISTS events_time ON activity(ts);
        CREATE TABLE IF NOT EXISTS queued_hash(digest TEXT PRIMARY KEY,qid INTEGER);
        INSERT INTO counter SELECT 0 WHERE NOT EXISTS(SELECT 1 FROM counter);
        """)
    def one(self,sql,*params):
        return self.db.execute(sql,params).fetchone()
    def n(self,sql,*params):
        return self.one(sql,*params)[0]
    def path(self,num,ext):
        return self.files/f'{num:06d}.{ext}'
    def active(self,num):
        return self.one('SELECT * FROM memes WHERE id=? AND active=1',num)
    def count(self):
        return self.n('SELECT count(*) FROM memes WHERE active=1')
    def remember_file(self,uniq,mid,photo_id=None):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO telegram_files VALUES(?,?)',(uniq,mid))
            if photo_id:
                self.db.execute('INSERT OR REPLACE INTO share_photos VALUES(?,?)',(mid,photo_id))
    def known_file(self,uniq):
        r=self.one('SELECT mid FROM telegram_files JOIN memes ON memes.id=mid WHERE active=1 AND uniq=?',uniq)
        return r[0] if r else None
    def index(self):
        with self.db:
            for m in list(self.db.execute('SELECT * FROM memes WHERE active=1 AND id NOT IN (SELECT mid FROM visual)')):
                data=self.path(m['id'],m['ext']).read_bytes()
                self.db.execute('INSERT INTO visual VALUES(?,?,?)',(m['id'],*signature(data)))
    def duplicate(self,data):
        exact=self.one('SELECT id FROM memes WHERE active=1 AND digest=?',hashlib.sha256(data).hexdigest())
        if exact: return exact[0]
        ratio,small=signature(data)
        for row in self.db.execute('SELECT mid,ext,ratio,pixels FROM visual JOIN memes ON memes.id=mid WHERE active=1 AND ratio BETWEEN ? AND ?',(ratio*0.993,ratio*1.007)):
            if likely_same(data,ratio,small,row,self.path(row['mid'],row['ext'])):
                return row['mid']
        return None
    def check(self):
        assert self.n('PRAGMA quick_check')=='ok'
        paths=set()
        for m in self.db.execute('SELECT * FROM memes WHERE active=1'):
            path=self.path(m['id'],m['ext'])
            assert inspect_image(path.read_bytes())==(m['ext'],m['digest'])
            paths.add(path)
        assert paths==set(self.files.glob('*'))
        return len(paths)
    def add(self,data,source=None,task=None,similar=None,uniq=None):
        ext,digest=inspect_image(data)
        with self.db as db:
            if task and not self.current(*task):
                raise LookupError()
            old=self.one('SELECT id FROM memes WHERE active=1 AND (digest=? OR id=?)',digest,similar)
            if old:
                mid=old[0]
            else:
                mid=db.execute('INSERT INTO memes(ext,digest,source) VALUES(?,?,?)',(ext,digest,source)).lastrowid
                path=self.path(mid,ext)
                temp=path.with_suffix('.part')
                with temp.open('wb') as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                temp.replace(path)
                db.execute('INSERT INTO visual VALUES(?,?,?)',(mid,*signature(data)))
            if uniq: db.execute('INSERT OR REPLACE INTO telegram_files VALUES(?,?)',(uniq,mid))
            if task:
                db.execute("UPDATE queue SET state=?,mid=?,fid=NULL WHERE id=?",('duplicate' if old else 'accepted',mid,task[0]))
        return mid, bool(old)
    def remove(self,num):
        m=self.active(num)
        if not m: return False
        with self.db as db:
            db.execute('UPDATE memes SET active=0 WHERE id=?',(num,))
            db.execute('DELETE FROM visual WHERE mid=?',(num,))
            db.execute('DELETE FROM telegram_files WHERE mid=?',(num,))
            db.execute('DELETE FROM share_photos WHERE mid=?',(num,))
        self.path(num,m['ext']).unlink(missing_ok=True)
        return True
    def touch(self,uid,day):
        with self.db as db:
            db.execute('INSERT INTO users(uid,first_day,last_day) VALUES(?,?,?) ON CONFLICT(uid) DO UPDATE SET last_day=excluded.last_day',(uid,day,day))
        return self.one('SELECT * FROM users WHERE uid=?',uid)
    def mode(self,uid,value):
        with self.db as db:
            db.execute('UPDATE users SET mode=? WHERE uid=?',(value,uid))
    def remember(self,uid,mid,msgid):
        with self.db as db:
            db.execute('UPDATE users SET last_meme=?,last_msg=? WHERE uid=? AND last_msg<?',(mid,msgid,uid,msgid))
    def issued(self,uid,day):
        return bool(self.one('SELECT 1 FROM predictions WHERE uid=? AND day=?',uid,day))
    def pick(self,uid=None):
        rows=list(self.db.execute('SELECT * FROM memes WHERE active=1'))
        if not rows: return None,False
        if uid is None: return random.choice(rows),False
        seen={r[0] for r in self.db.execute('SELECT mid FROM seen WHERE uid=?',(uid,))}
        pool=[m for m in rows if m['id'] not in seen]
        if pool: return random.choice(pool),False
        last=self.one('SELECT mid FROM predictions WHERE uid=? ORDER BY day DESC LIMIT 1',uid)
        if last and len(rows)>1: rows=[m for m in rows if m['id']!=last[0]]
        return random.choice(rows),True
    def issued_ok(self,uid,day,mid,reset):
        with self.db as db:
            db.execute('INSERT INTO predictions VALUES(?,?,?)',(uid,day,mid))
            if reset: db.execute('DELETE FROM seen WHERE uid=?',(uid,))
            db.execute('INSERT INTO seen VALUES(?,?)',(uid,mid))
    def pending(self):
        return self.n("SELECT count(*) FROM queue WHERE state='pending'")
    def allow(self,uid,kind='message',now=None):
        now=int(time.time() if now is None else now)
        windows=((60,3),(86400,10)) if kind=='upload' else ((10,10),(60,35))
        with self.db as db:
            db.execute('DELETE FROM activity WHERE ts<?',(now-86400,))
            for duration,limit in windows:
                if self.n('SELECT count(*) FROM activity WHERE uid=? AND kind=? AND ts>?',uid,kind,now-duration)>=limit:
                    return False
            db.execute('INSERT INTO activity VALUES(?,?,?)',(uid,kind,now))
        return True
    def cleanup(self):
        with self.db as db:
            db.execute("DELETE FROM queued_hash WHERE qid NOT IN (SELECT id FROM queue WHERE state='pending')")
    def nextpos(self):
        self.db.execute('UPDATE counter SET val=val+1')
        return self.n('SELECT val FROM counter')
    def enqueue(self,uid,file,kind,data=None):
        with self.db as db:
            digest=hashlib.sha256(data).hexdigest() if data else None
            if digest and self.one("SELECT 1 FROM queued_hash JOIN queue ON id=qid WHERE digest=? AND state='pending'",digest):
                return 'Этот мем уже ждёт проверки.'
            if self.one("SELECT 1 FROM queue WHERE uid=? AND uniq=?",uid,file.file_unique_id):
                return 'Этот мем уже был на рассмотрении или ждёт проверки.'
            qid=db.execute('INSERT INTO queue(uid,fid,uniq,kind,pos) VALUES(?,?,?,?,?)',(uid,file.file_id,file.file_unique_id,kind,self.nextpos())).lastrowid
            if digest: db.execute('INSERT OR REPLACE INTO queued_hash VALUES(?,?)',(digest,qid))
    def head(self):
        return self.one("SELECT * FROM queue WHERE state='pending' ORDER BY pos LIMIT 1")
    def current(self,qid,pos):
        h=self.head()
        return h and h['id']==qid and h['pos']==pos
    def decide(self,qid,pos,action):
        if not self.current(qid,pos): return False
        with self.db as db:
            if action=='later':
                db.execute('UPDATE queue SET pos=? WHERE id=?',(self.nextpos(),qid))
            elif action=='no':
                db.execute("UPDATE queue SET state='rejected',fid=NULL WHERE id=?",(qid,))
            else: raise ValueError()
        return True

def scan_library(root):
    cat=Catalog(root)
    try:
        pairs=[]
        rows=list(cat.db.execute('SELECT mid,ext,ratio,pixels,digest FROM visual JOIN memes ON memes.id=mid WHERE active=1 ORDER BY mid'))
        for i,m in enumerate(rows):
            data=cat.path(m['mid'],m['ext'])
            if not data.exists(): continue
            raw=data.read_bytes()
            for j in range(i):
                candidate=rows[j]
                if abs(candidate['ratio']/m['ratio']-1)>.007: continue
                try:
                    if m['digest']==candidate['digest'] or likely_same(raw,m['ratio'],m['pixels'],candidate,cat.path(candidate['mid'],candidate['ext'])):
                        pairs.append((candidate['mid'],m['mid']))
                except FileNotFoundError: continue
        return pairs
    finally:
        cat.db.close()

if __name__=='__main__':
    os.umask(0o077)
    root=Path('/data')
    if sys.argv[1]=='init':
        assert not (root/'oracle.sqlite3').exists()
        seed=Path('/seed')
        files=sorted(seed.iterdir(),key=lambda f:f.name)
        assert all(p.is_file() and not p.is_symlink() for p in files)
        cat=Catalog(root)
        for p in files:
            _,duplicate=cat.add(p.read_bytes(),source=p.name)
            assert not duplicate
        assert cat.check()==len(files)>0
        print('Numbered and verified',len(files))
    elif sys.argv[1]=='check':
        print('Verified files',Catalog(root).check())
