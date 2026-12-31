import asyncio
import io
import logging
import os
import random
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from PIL import Image
from telegram import Bot, ReplyKeyboardMarkup, InlineKeyboardButton as Key, InlineKeyboardMarkup as Inline
from telegram.error import TelegramError, Conflict, InvalidToken, BadRequest
from store import Catalog
from media import prepare,TooLarge,MAX_DOWNLOAD
from features import Features,LEVEL,REMIND,DUPES,progress,rank

MSK=ZoneInfo("Europe/Moscow")
def today():
    return datetime.now(MSK).date().isoformat()
PHRASES=Path(__file__).with_name('phrases.txt').read_text(encoding='utf-8').splitlines()
assert len(set(PHRASES))==len(PHRASES)==60
DAILY='Предсказание на сегодня'
RANDOM='Случайный мем'
COUNT='Сколько мемов?'
SUGGEST='Предложить мем'
ADMIN='Панель администратора'
STATS='Статистика'
REVIEW='Проверить мемы'
LAST='Удалить последний мем'
BYNUM='Удалить по номеру'
FIND='Найти по номеру'
ADD='Добавить мем'
HOME='Главное меню'
AGAIN='Судьба уже высказалась'
EMPTY='Сейчас в колоде нет мемов.'
RASTER='Пришлите одну статичную картинку в формате JPG, PNG, WebP, BMP, GIF или TIFF. Большие изображения я сожму.'
LARGE='Файл слишком велик для обработки. Отправьте его как фото, чтобы Telegram уменьшил размер.'
COMMANDS={'start':HOME,'menu':HOME,'random':RANDOM,'how_many':COUNT,'today':DAILY,'suggest':SUGGEST,
          'admin':ADMIN,'stats':STATS,'review':REVIEW,'order':COUNT,'shufle':'Перемешать мемы',
          'level':LEVEL,'remind':REMIND,'duplicates':DUPES}
PUBLIC_COMMANDS=('start','today','random','level','remind','suggest')
def key(text,data): return Key(text,callback_data=data)
def keyboard(rows,placeholder='Выберите действие на клавиатуре'):
    return ReplyKeyboardMarkup(rows,resize_keyboard=True,is_persistent=True,input_field_placeholder=placeholder)
def number(mid): return f'№{mid:06d}'
def counter(n): return f'Непроверенные мемы · {n}'
def main_keys(admin):
    buttons=[[DAILY],[RANDOM],[LEVEL,REMIND]]
    if admin: buttons.extend([[ADD],[ADMIN]])
    else: buttons.append([SUGGEST])
    return keyboard(buttons)
def admin_keys(n):
    return keyboard([[STATS,counter(n)],[REVIEW,DUPES],[LAST,BYNUM],[FIND,ADD],[HOME]])
def upload(message):
    if message.photo: return message.photo[-1],'photo'
    doc=message.document
    if doc and (doc.mime_type or '') not in ('image/svg+xml','application/pdf'):
        return doc,'document'
    return None,None

class Oracle(Features):
    def __init__(self,bot,db,admin,sleep=asyncio.sleep,clock=today):
        self.bot,self.db,self.admin=bot,db,admin
        self.sleep,self.clock=sleep,clock
        self.jobs={}
        self.deck=[]
    def home(self,uid):
        return main_keys(uid==self.admin)
    async def request_daily(self,uid,chat,day,owner):
        if uid in self.jobs: return await self.say(chat,AGAIN)
        previous=self.db.one('SELECT mid FROM predictions WHERE uid=? AND day=?',uid,day)
        if previous:
            # Keep the original refusal, but make pre-upgrade predictions shareable.
            mid=previous['mid']
            keys=None
            if chat==uid and self.db.active(mid):
                if self.db.one('SELECT 1 FROM share_photos WHERE mid=?',mid):
                    keys=self.photo_keys(mid,True)
                else:
                    # Old draws have no reusable Telegram photo ID. Reopen the same draw on demand.
                    keys=Inline([[key('Открыть и поделиться предсказанием','reopen')]])
            return await self.say(chat,AGAIN,keys)
        if not self.db.count(): return await self.say(chat,EMPTY)
        self.jobs[uid]=asyncio.create_task(self.predict(uid,chat,day,owner))
    async def say(self,chat,text,keys=None,**kwargs):
        return await self.bot.send_message(chat_id=chat,text=text,reply_markup=keys,**kwargs)
    async def show(self,chat,m,owner=False,keys=None):
        if not m or not self.db.active(m['id']):
            await self.say(chat,'Мем не найден.')
            return False
        mid=m['id']
        path=self.db.path(mid,m['ext'])
        data=path.read_bytes()
        name=path.name
        if m['ext']=='webp':
            with Image.open(io.BytesIO(data)) as im:
                buf=io.BytesIO()
                im.convert('RGB').save(buf,'JPEG',quality=95)
                data,name=buf.getvalue(),path.stem+'.jpg'
        sent=await self.bot.send_photo(chat_id=chat,photo=data,filename=name,reply_markup=keys)
        if getattr(sent,'photo',None):
            photo=sent.photo[-1]
            self.db.remember_file(photo.file_unique_id,mid,photo.file_id)
        if owner: self.db.remember(self.admin,mid,sent.message_id)
        return True
    async def predict(self,uid,chat,day,owner):
        try:
            for phrase in random.sample(PHRASES,3):
                await self.say(chat,phrase+'…')
                await self.sleep(3)
            m,reset=self.db.pick(uid)
            if not m: return await self.say(chat,EMPTY)
            if await self.show(chat,m,owner,keys=self.photo_keys(m['id'],True,uid==chat)):
                self.db.issued_ok(uid,day,m['id'],reset)
        except Exception as e:
            logging.error('Prediction error %s',type(e).__name__)
            try: await self.say(chat,'Не удалось получить предсказание. Попробуйте ещё раз.')
            except TelegramError: pass
        finally:
            self.jobs.pop(uid,None)
    async def download(self,fid):
        try:
            file=await self.bot.get_file(fid)
        except BadRequest as e:
            if 'too big' in str(e).lower(): raise TooLarge() from None
            raise
        if file.file_size and file.file_size>MAX_DOWNLOAD: raise TooLarge()
        data=bytes(await file.download_as_bytearray())
        return await asyncio.to_thread(prepare,data)
    async def review(self):
        h=self.db.head()
        if not h: return await self.say(self.admin,'Все мемы проверены.',admin_keys(0))
        suffix=f":{h['id']}:{h['pos']}"
        buttons=Inline([[key('Принять','yes'+suffix),key('Отклонить','no'+suffix)],
                        [key('Отложить решение','later'+suffix)]])
        try:
            data=await self.download(h['fid'])
            await self.bot.send_photo(chat_id=self.admin,photo=data,reply_markup=buttons)
        except (ValueError,OSError,TelegramError):
            await self.say(self.admin,'Не удалось открыть изображение. Попробуйте ещё раз или отложите решение.',buttons)
    async def confirm(self,mid):
        return await self.show(self.admin,self.db.active(mid),True,
            Inline([[key('Удалить '+number(mid),f'del:{mid}'),key('Отмена','cancel')]]))
    async def callback(self,q):
        if not q.message: return
        if q.from_user.id!=self.admin and not self.db.allow(q.from_user.id):
            return
        data=q.data or ''
        if await self.public_callback(q,data): return
        if not q.message or q.from_user.id!=self.admin or q.message.chat.id!=self.admin or q.message.chat.type!='private':
            try: await q.answer('Только для администратора.')
            except TelegramError: pass
            return
        try: await q.answer()
        except TelegramError: pass
        data=q.data or ''
        if data=='review': return await self.review()
        if match:=re.fullmatch(r'choose:(\d{1,12})',data):
            return await self.confirm(int(match[1]))
        if match:=re.fullmatch(r'keep:(\d{1,12}):(\d{1,12})',data):
            with self.db.db as db:
                db.execute('UPDATE pairs SET ignored=1 WHERE a=? AND b=?',(int(match[1]),int(match[2])))
            return await self.pair_card()
        next_card=False
        if data=='cancel': result='Удаление отменено.'
        elif re.fullmatch(r'del:\d{1,12}',data):
            mid=int(data.split(':')[1])
            result=f'Мем {number(mid)} удалён.' if self.db.remove(mid) else 'Этот мем уже удалён.'
            self.deck=[]
        elif re.fullmatch(r'(yes|no|later):\d{1,12}:\d{1,12}',data):
            action,qid,pos=data.split(':')
            task=int(qid),int(pos)
            if not self.db.current(*task):
                return await self.say(self.admin,'Очередь уже изменилась. Нажмите «Проверить мемы».',admin_keys(self.db.pending()))
            if action=='yes':
                try:
                    row=self.db.head()
                    file=await self.download(row['fid'])
                    mid,old=self.db.add(file,task=task,similar=self.db.duplicate(file),uniq=row['uniq'])
                except (ValueError,OSError,Image.DecompressionBombError):
                    return await self.say(self.admin,'Не удалось прочитать изображение. Можно отклонить его или отложить решение.')
                self.deck=[]
                result=f'Такой мем уже есть в базе под номером {mid}.' if old else f'Принят мем {number(mid)}.'
            elif action=='no':
                self.db.decide(*task,action)
                result='Мем отклонён.'
            else:
                self.db.decide(*task,action)
                result='Решение отложено. Мем в конце очереди.'
            next_card=self.db.pending()>0 and (action!='later' or self.db.pending()>1)
        else: return
        try: await q.edit_message_reply_markup(reply_markup=None)
        except TelegramError: pass
        n=self.db.pending()
        await self.say(self.admin,result+'\n'+counter(n),admin_keys(n))
        if next_card: await self.review()
    async def message(self,msg):
        if not msg.from_user or msg.from_user.is_bot: return
        uid,chat=msg.from_user.id,msg.chat.id
        private=msg.chat.type=='private' and uid==chat
        owner=private and uid==self.admin
        text=(msg.text or '').strip()
        if text.startswith('/'):
            text=COMMANDS.get(text.split()[0][1:].split('@')[0].lower(),text)
        if not private and text not in (RANDOM,COUNT,DAILY,HOME): return
        db=self.db
        day=self.clock()
        if not owner and not db.allow(uid): return
        user=db.touch(uid,day)
        if private and (shared:=re.fullmatch(r'/start(?:@\w+)? ([pm])_([A-Za-z0-9_-]{20})',(msg.text or '').strip())):
            db.mode(uid,'')
            return await self.shared(uid,shared[2],daily=shared[1]=='p')
        if private and not owner and text not in (HOME,DAILY,RANDOM,COUNT,SUGGEST,LEVEL,REMIND,'Отмена') and user['mode']!='suggest':
            # Never moderate groups, previous chat history or the owner's private chat.
            try:
                if not getattr(msg,'date',None) or (datetime.now(MSK)-msg.date).total_seconds()<120:
                    await self.bot.delete_message(chat_id=chat,message_id=msg.message_id)
            except TelegramError:
                logging.warning('Could not remove an unrelated private message')
            return
        if text in (HOME,'Отмена'):
            if private: db.mode(uid,'')
            return await self.say(chat,'Я Мем-Оракул. Раз в день я предсказываю будущее по мему. А случайные мемы можно смотреть сколько угодно.\n\nЗа новым предсказанием приходите после полуночи по Москве.\n\nКанал оракула — https://t.me/metpoz',
                                  main_keys(owner) if private else None,disable_web_page_preview=True)
        if text in (DAILY,RANDOM,COUNT,SUGGEST,ADMIN,STATS,REVIEW,LAST,BYNUM,FIND,ADD,LEVEL,REMIND,DUPES) or text.startswith('Непроверенные мемы'):
            if private: db.mode(uid,'')
        if text==DAILY:
            return await self.request_daily(uid,chat,day,owner)
        if text==LEVEL:
            return await self.say(uid,self.level_info(uid),main_keys(owner))
        if text==REMIND:
            return await self.clock_panel(uid)
        if text==RANDOM:
            if not self.deck:
                self.deck=[r[0] for r in db.db.execute('SELECT id FROM memes WHERE active=1')]
                random.shuffle(self.deck)
            if not self.deck: return await self.say(chat,EMPTY)
            mid=self.deck.pop()
            return await self.show(chat,db.active(mid),owner,keys=self.photo_keys(mid))
        if text==COUNT:
            total,issued=self.counts()
            return await self.say(chat,f'Мемов в колоде — {db.count()}\nПользователей — {total}\nВыдано предсказаний — {issued}',main_keys(owner) if private else None)
        if text==SUGGEST or (owner and text==ADD):
            db.mode(uid,'add' if owner else 'suggest')
            return await self.say(chat,('Мем сразу попадёт в коллекцию.' if owner else 'Мем попадёт к оракулу на проверку.')+
                                  '\n'+RASTER,admin_keys(db.pending()) if owner else keyboard([['Отмена']],'Прикрепите изображение'))
        file,kind=upload(msg)
        if file and (owner or user['mode']=='suggest'):
            if not owner and not db.allow(uid,'upload'):
                db.mode(uid,'')
                return await self.say(uid,'Лимит загрузок — 3 в минуту и 10 за 24 часа. Попробуйте позже.',main_keys(False))
            existing=db.known_file(file.file_unique_id)
            try:
                if not existing:
                    if file.file_size and file.file_size>MAX_DOWNLOAD: raise TooLarge()
                    data=await self.download(file.file_id)
                    existing=db.duplicate(data)
            except TooLarge:
                return await self.say(chat,LARGE)
            except (ValueError,OSError,Image.DecompressionBombError):
                return await self.say(chat,RASTER)
            if existing:
                db.remember_file(file.file_unique_id,existing)
                db.mode(uid,'')
                if owner:
                    db.remember(uid,existing,msg.message_id)
                    return await self.say(chat,number(existing))
                return await self.say(chat,'Такой мем уже есть в коллекции.',main_keys(False))
            if owner:
                mid,old=db.add(data,uniq=file.file_unique_id)
                db.remember(uid,mid,msg.message_id)
                db.mode(uid,'')
                self.deck=[]
                if old: return await self.say(chat,number(mid))
                try: await self.bot.set_message_reaction(chat_id=chat,message_id=msg.message_id,reaction=['👍'])
                except TelegramError: pass
                return
            reason=db.enqueue(uid,file,kind,data)
            db.mode(uid,'')
            await self.say(chat,reason or 'Мем отправлен на проверку.',main_keys(owner))
            if not reason:
                try:
                    await self.say(self.admin,counter(db.pending()),Inline([[key(REVIEW,'review')]]))
                except TelegramError: logging.warning('Admin notification unavailable')
            return
        if owner:
            keys=admin_keys(db.pending())
            if not text:
                return await self.say(chat,RASTER,keys)
            if text==ADMIN:
                return await self.say(chat,ADMIN+'\n'+counter(db.pending()),keys)
            if text==DUPES:
                await self.say(chat,'Ищу похожие мемы. Это может занять несколько секунд.',keys)
                await self.scan()
                return await self.pair_card()
            if text==STATS:
                total=db.n('SELECT count(*) FROM users WHERE uid<>?',uid)
                active=db.n('SELECT count(*) FROM users WHERE uid<>? AND last_day=?',uid,day)
                start=db.n('SELECT min(first_day) FROM users')
                positive,negative=[db.n('SELECT count(*) FROM votes JOIN memes ON id=mid WHERE active=1 AND score=?',score) for score in (1,-1)]
                top=db.one('SELECT mid,sum(score) AS s FROM votes JOIN memes ON id=mid WHERE active=1 GROUP BY mid HAVING s>0 ORDER BY s DESC,mid LIMIT 1')
                best=f'\nЛучший по оценкам — {number(top[0])}' if top else ''
                return await self.say(chat,f'Пользователей за всё время — {total}\nСегодня — {active}\nБез администратора. Учёт с {start}.\n\nВыдано предсказаний — {self.counts()[1]}\nМемов в колоде — {db.count()}\n{counter(db.pending())}\nОценки — 👍 {positive}    👎 {negative}{best}',keys)
            if text==REVIEW or text.startswith('Непроверенные мемы'):
                db.mode(uid,'')
                return await self.review()
            if text==LAST:
                mid=user['last_meme']
                if mid and db.active(mid): return await self.confirm(mid)
                return await self.say(chat,'Последнего мема нет или он уже удалён. Выберите мем по номеру.',keys)
            if text in (BYNUM,FIND):
                db.mode(uid,'delete' if text==BYNUM else 'find')
                return await self.say(chat,'Введите номер мема.',keyboard([['Отмена']],'Введите номер мема'))
            if re.fullmatch(r'№?\s*\d{1,12}',text):
                mid=int(text.lstrip('№').strip())
                db.mode(uid,'')
                if user['mode']=='delete': return await self.confirm(mid)
                return await self.show(chat,db.active(mid),True,keys=keys)
            if text=='Перемешать мемы':
                self.deck=[]
                return await self.say(chat,'Колода перемешана. Номера мемов сохранены.',keys)
            if user['mode'] in ('delete','find'):
                return await self.say(chat,'Введите номер цифрами или нажмите «Отмена».')
        if user['mode'] in ('suggest','add'):
            return await self.say(chat,RASTER+' Чтобы выйти, нажмите «Отмена».')
        return await self.say(chat,'Выберите действие в меню.',main_keys(owner))

async def run():
    os.umask(0o077)
    logging.basicConfig(level=logging.WARNING,format='%(levelname)s %(message)s')
    logging.getLogger('httpx').disabled=True
    logging.getLogger('telegram').setLevel(logging.CRITICAL)
    db=Catalog('/data')
    db.index()
    admin=int(os.environ['ORACLE_ID'])
    assert admin>0 and db.n('PRAGMA quick_check')=='ok'
    async with Bot(os.environ['TOKEN']) as bot:
        assert bot.username.lower()=='memoracle_bot'
        assert not (await bot.get_webhook_info()).url
        app=Oracle(bot,db,admin)
        await bot.set_my_commands([(k,COMMANDS[k]) for k in PUBLIC_COMMANDS])
        maintenance=asyncio.create_task(app.background())
        print('Ready @'+bot.username,'catalog',db.count())
        offset=None
        while True:
            try:
                batch=await bot.get_updates(offset=offset,timeout=15,allowed_updates=['message','callback_query','inline_query'])
                Path('/tmp/last-poll').touch()
            except (InvalidToken,Conflict):
                raise
            except TelegramError as exc:
                logging.warning('Polling %s',type(exc).__name__)
                await asyncio.sleep(4)
                continue
            for update in batch:
                offset=update.update_id+1
                try:
                    if update.inline_query: await app.inline_photo(update.inline_query)
                    elif update.callback_query: await app.callback(update.callback_query)
                    elif update.message: await app.message(update.message)
                except Exception as exc:
                    logging.error('Update %s',type(exc).__name__)
                    try:
                        if update.effective_chat and update.effective_chat.type=='private':
                            await app.say(update.effective_chat.id,'Не удалось выполнить действие. Попробуйте ещё раз.')
                    except TelegramError: pass
                Path('/tmp/last-poll').touch()

if __name__=='__main__':
    try: asyncio.run(run())
    except Exception as e:
        print('Stopped',type(e).__name__)
        raise SystemExit(1)
