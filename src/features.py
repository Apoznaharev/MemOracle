import asyncio
import logging
import re
import secrets
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from telegram import InlineKeyboardButton as K, InlineKeyboardMarkup as KB
from telegram import InlineQueryResultCachedPhoto
from telegram.error import Forbidden, TelegramError

MSK = ZoneInfo("Europe/Moscow")
LEVEL = 'Уровень просветления'
REMIND = 'Напомнить завтра'
DUPES = 'Найти дубликаты'
SHARE = 'Поделиться предсказанием'
SHARE_MEME = 'Поделиться мемом'
RANKS = [(0,'В поисках знака'),(1,'Заблудшая душа'),(7,'Начинающий эзотерик'),
         (30,'Адепт мемологии'),(60,'Магистр случайностей'),(100,'Почётный шаман'),
         (180,'Хранитель древних мемов'),(365,'Человек, познавший истину')]

def button(text,data):
    return K(text,callback_data=data)

def rank(n):
    return next(name for threshold,name in reversed(RANKS) if n>=threshold)

def progress(n):
    upcoming=next(((a,b) for a,b in RANKS if a>n),None)
    text=f'🔮 {rank(n)}\nПолучено предсказаний — {n}.'
    if upcoming:
        text+=f'\nСледующий уровень — «{upcoming[1]}». Осталось получить {upcoming[0]-n}.'
    else:
        text+='\nЭто высшая ступень просветления.'
    return text

def pretty(n):
    return f'{n:,}'.replace(',',' ')

def summaries(total,predictions):
    short=f'🔮 Мем-Оракул · Выдано предсказаний — {pretty(predictions)}. Узнай свой мем на сегодня! @metpoz'
    detail=(f'🔮 Выдано предсказаний — {pretty(predictions)}.\nПользователей — {pretty(total)}.\n\n'
            'Раз в день я вытаскиваю для вас мем из колоды. Нажмите «Старт», чтобы узнать свою судьбу на сегодня.\n\n'
            'По понедельникам гадаем на неделю в канале @metpoz.')
    return short,detail

class Features:
    def counts(self):
        return (self.db.n('SELECT count(*) FROM users WHERE uid<>?',self.admin),
                self.db.n('SELECT count(*) FROM predictions'))

    def level_info(self,uid):
        return progress(self.db.n('SELECT count(*) FROM predictions WHERE uid=?',uid))

    def share_query(self,mid,daily=True):
        db=self.db.db
        with db:
            db.execute('INSERT OR IGNORE INTO shares(mid,token) VALUES(?,?)',(mid,secrets.token_urlsafe(15)))
        token=self.db.n('SELECT token FROM shares WHERE mid=?',mid)
        kind='p' if daily else 'm'
        return f'{kind}_{token}'

    async def inline_photo(self,query):
        # Only a share button's opaque ID can resolve an image. Never log the user's query.
        match=re.fullmatch(r'([pm])_([A-Za-z0-9_-]{20})',query.query.strip())
        results=[]
        if match and not query.offset:
            row=self.db.one("""SELECT sp.file_id FROM shares s
                               JOIN share_photos sp ON sp.mid=s.mid JOIN memes m ON m.id=s.mid
                               WHERE s.token=? AND m.active=1""",match[2])
            if row:
                title='Предсказание на сегодня' if match[1]=='p' else 'Случайный мем'
                results.append(InlineQueryResultCachedPhoto(
                    id=match[0],photo_file_id=row[0],title=title,
                    caption='🔮 Из бота @MemOracle_bot',show_caption_above_media=True))
        await query.answer(results,cache_time=0,is_personal=True)

    def photo_keys(self,mid,daily=False,private=True):
        rows=[[button('👍',f'vote:{mid}:up'),button('👎',f'vote:{mid}:down')]]
        rows.append([K(SHARE if daily else SHARE_MEME,switch_inline_query=self.share_query(mid,daily))])
        if daily and private:
            rows.append([button(REMIND,'clock'),button(LEVEL,'level')])
        return KB(rows)

    async def shared(self,uid,token,daily=True):
        item=self.db.one('SELECT mid FROM shares WHERE token=?',token)
        if not item or not self.db.active(item[0]):
            return await self.say(uid,'Этого мема уже нет в колоде. Нажмите /start, чтобы открыть меню.')
        mid=item[0]
        await self.show(uid,self.db.active(mid),uid==self.admin,keys=self.photo_keys(mid,daily=daily,private=False))
        text=('Это предсказание вам прислали. Своё можно получить отдельно.' if daily else
              'Вам прислали мем. Хотите ещё один? Нажмите «Случайный мем».')
        await self.say(uid,text,self.home(uid))

    def clock_panel(self,uid,daily=False):
        r=self.db.one('SELECT * FROM reminders WHERE uid=?',uid)
        text='Выберите время на завтра по Москве. Напомню один раз.'
        if daily: text='Выберите время для ежедневного напоминания по Москве. Начну завтра.'
        if r:
            when='каждый день' if r['daily'] else datetime.fromisoformat(r['due']).strftime('%d.%m')
            text=f"Сейчас напоминание включено — {when} в {r['hour']:02d}:00.\n\n"+text
        rows=[[button(f'{h:02d}:00',f'time:{int(daily)}:{h}') for h in (9,13,19)]]
        rows.append([button('Только завтра' if daily else 'Напоминать каждый день','clock' if daily else 'clockday')])
        if r: rows.append([button('Отключить напоминания','off')])
        return self.say(uid,text,KB(rows))

    async def public_callback(self,q,data):
        uid=q.from_user.id
        chat=q.message.chat
        private=chat.type=='private' and uid==chat.id
        answer=''
        act=None
        if match:=re.fullmatch(r'vote:(\d{1,12}):(up|down)',data):
            mid=int(match[1])
            val=1 if match[2]=='up' else -1
            if not self.db.active(mid):
                answer='Мема больше нет в колоде.'
            else:
                self.db.touch(uid,self.clock())
                previous=self.db.one('SELECT score FROM votes WHERE uid=? AND mid=?',uid,mid)
                with self.db.db as db:
                    db.execute('INSERT OR REPLACE INTO votes VALUES(?,?,?)',(uid,mid,val))
                answer=('Оценка сохранена' if not previous else
                        'Вы уже так оценили этот мем' if previous[0]==val else 'Оценка изменена')
        elif not private:
            return False
        elif data in ('clock','clockday','level','off','predict','reopen'):
            act=data
        elif match:=re.fullmatch(r'time:([01]):(9|13|19)',data):
            daily,h=int(match[1]),int(match[2])
            tomorrow=(datetime.fromisoformat(self.clock())+timedelta(days=1)).date().isoformat()
            with self.db.db as db:
                db.execute('INSERT OR REPLACE INTO reminders(uid,due,hour,daily) VALUES(?,?,?,?)',(uid,tomorrow,h,daily))
            act='set'
        else:
            return False
        try: await q.answer(answer)
        except TelegramError: pass
        if act:
            self.db.touch(uid,self.clock())
            self.db.mode(uid,'')
        if act=='set':
            when='каждый день, начиная с завтрашнего дня,' if daily else 'завтра'
            await self.say(uid,f'Напомню {when} в {h:02d}:00 по Москве.',
                           KB([[button('Изменить время','clock'),button('Отключить','off')]]))
        elif act in ('clock','clockday'): await self.clock_panel(uid,act=='clockday')
        elif act=='level': await self.say(uid,self.level_info(uid),self.home(uid))
        elif act=='predict': await self.request_daily(uid,uid,self.clock(),uid==self.admin)
        elif act=='reopen':
            previous=self.db.one('SELECT mid FROM predictions WHERE uid=? AND day=?',uid,self.clock())
            if previous and self.db.active(previous[0]):
                await self.show(uid,self.db.active(previous[0]),uid==self.admin,keys=self.photo_keys(previous[0],True))
            else:
                await self.say(uid,'Предсказание уже недоступно.',self.home(uid))
        elif act=='off':
            with self.db.db as db: db.execute('DELETE FROM reminders WHERE uid=?',(uid,))
            await self.say(uid,'Напоминания отключены.',self.home(uid))
        return True

    async def deliver_due(self,now):
        day=now.date().isoformat()
        with self.db.db as db:
            db.execute('DELETE FROM reminders WHERE daily=0 AND due<?',(day,))
            db.execute('UPDATE reminders SET due=? WHERE daily=1 AND due<?',(day,day))
        rows=list(db.execute('SELECT * FROM reminders WHERE due=? AND hour<=? AND retry<=? LIMIT 25',
                             (day,now.hour,int(now.timestamp()))))
        for r in rows:
            uid=r['uid']
            if not self.db.one('SELECT 1 FROM reminders WHERE uid=? AND due=? AND hour=?',uid,day,r['hour']):
                continue
            tomorrow=(now.date()+timedelta(days=1)).isoformat()
            if not self.db.issued(uid,day) and uid not in self.jobs:
                # Claim before delivery so a restart cannot trigger an immediate resend.
                with db: db.execute('UPDATE reminders SET retry=? WHERE uid=?',(int(now.timestamp())+600,uid))
                try:
                    rows2=[[button('Предсказание на сегодня','predict')]]
                    if r['daily']: rows2.append([button('Отключить напоминания','off')])
                    await self.say(uid,'🔮 Оракул уже тасует колоду. Узнаем, что вас ждёт сегодня?',KB(rows2))
                except Forbidden:
                    with db: db.execute('DELETE FROM reminders WHERE uid=? AND due=?',(uid,day))
                    continue
                except TelegramError:
                    logging.warning('Reminder temporarily unavailable')
                    continue
                await asyncio.sleep(.07)
            with db:
                if r['daily']: db.execute('UPDATE reminders SET due=?,retry=0 WHERE uid=? AND due=?',(tomorrow,uid,day))
                else: db.execute('DELETE FROM reminders WHERE uid=? AND due=?',(uid,day))

    async def sync_profile(self):
        short,detail=summaries(*self.counts())
        for getter,setter,field,value in [
            (self.bot.get_my_short_description,self.bot.set_my_short_description,'short_description',short),
            (self.bot.get_my_description,self.bot.set_my_description,'description',detail)]:
            current=await getter()
            if getattr(current,field)!=value:
                await setter(**{field:value})

    async def background(self):
        profile_at=scan_at=0
        while True:
            try:
                now=datetime.now(MSK)
                await self.deliver_due(now)
                if time.monotonic()>=profile_at:
                    profile_at=time.monotonic()+600
                    await self.sync_profile()
                    profile_at=time.monotonic()+3600
                if time.monotonic()>=scan_at:
                    scan_at=time.monotonic()+86400
                    await self.scan()
            except Exception as e: logging.warning('Background %s',type(e).__name__)
            await asyncio.sleep(25)

    async def scan(self):
        if getattr(self,'scanning',False): return
        self.scanning=True
        try:
            from store import scan_library
            pairs=await asyncio.to_thread(scan_library,self.db.root)
            with self.db.db as db:
                db.executemany('INSERT OR IGNORE INTO pairs(a,b) VALUES(?,?)',pairs)
        finally: self.scanning=False

    async def pair_card(self):
        row=self.db.one("""SELECT a,b FROM pairs JOIN memes x ON x.id=a JOIN memes y ON y.id=b
                           WHERE ignored=0 AND x.active=1 AND y.active=1 ORDER BY a,b LIMIT 1""")
        if not row:
            return await self.say(self.admin,'Похожих пар на проверке нет.' if not getattr(self,'scanning',False)
                                  else 'Проверка ещё идёт. Загляните сюда через минуту.')
        a,b=row
        await self.say(self.admin,f'Сравните мемы №{a:06d} и №{b:06d}. Они появятся в этом порядке.')
        await self.show(self.admin,self.db.active(a),True)
        await self.show(self.admin,self.db.active(b),True)
        await self.say(self.admin,'Как поступить с этой парой?',KB([
            [button(f'Удалить №{a:06d}',f'choose:{a}'),button(f'Удалить №{b:06d}',f'choose:{b}')],
            [button('Оставить оба',f'keep:{a}:{b}')]]))
