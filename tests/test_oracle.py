import asyncio
import io
import tempfile
import unittest
from types import SimpleNamespace as NS
from pathlib import Path
from unittest.mock import AsyncMock
from PIL import Image
from telegram import Update
from telegram.request import BaseRequest
import json
from telegram.error import TelegramError
from oracle import *

def picture(i):
    buf=io.BytesIO()
    Image.new('RGB',(12,12),(i%256,i//256,0)).save(buf,'PNG')
    return buf.getvalue()

def message(uid,text=None,photo=None,group=False):
    return NS(message_id=500,from_user=NS(id=uid,is_bot=False),chat=NS(id=-33 if group else uid,type='group' if group else 'private'),
              text=text,document=None,photo=[NS(file_id=photo,file_unique_id=photo,file_size=400)] if photo else [])
def cb(data,uid=1):
    return NS(data=data,answer=AsyncMock(),edit_message_reply_markup=AsyncMock(),from_user=NS(id=uid),
              message=NS(chat=NS(id=uid,type='private')))

class API:
    def __init__(self):
        self.out=[]
        self.broken=False
        self.delete_message=AsyncMock()
        self.set_message_reaction=AsyncMock()
    async def send_message(self,**kw):
        self.out.append(kw)
    async def send_photo(self,**kw):
        if self.broken: raise TelegramError('test')
        self.out.append(kw)
        n=len(self.out)
        return NS(message_id=n,photo=[NS(file_unique_id=f'sent_unique_{n}',file_id=f'photo_{n}')])
    async def get_file(self,fid):
        return NS(file_size=100,download_as_bytearray=AsyncMock(return_value=picture(int(fid))))

class Transport(BaseRequest):
    calls=[]
    @property
    def read_timeout(self): return 10
    async def initialize(self): pass
    async def shutdown(self): pass
    async def do_request(self,url,method,request_data=None,**kwargs):
        method=url.rsplit('/',1)[-1]
        self.calls.append(method)
        if method=='getMe':
            payload={'id':444,'is_bot':True,'first_name':'Test','username':'MemOracle_bot'}
        elif method=='setMyCommands':
            payload=True
        elif method=='answerInlineQuery':
            result=json.loads(request_data.json_parameters['results'])[0]
            assert result['type']=='photo' and result['photo_file_id']=='cached-photo'
            assert result['caption']=='🔮 Из бота @MemOracle_bot'
            assert result.get('show_caption_above_media') is True
            assert 'input_message_content' not in result
            payload=True
        else:
            if method=='sendPhoto':
                assert request_data.multipart_data
            payload={'message_id':111,'date':1700000000,'chat':{'id':1,'type':'private'}}
        return 200,json.dumps(dict(ok=True,result=payload)).encode()

class Suite(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.api=API()
        self.db=Catalog(self.tmp.name)
        self.day='2026-12-31'
        self.sleep=AsyncMock()
        self.app=Oracle(self.api,self.db,1,self.sleep,lambda:self.day)
        for n in range(1,4): self.db.add(picture(n))
    def tearDown(self):
        self.db.db.close()
        self.tmp.cleanup()
    async def forecast(self,uid):
        await self.app.message(message(uid,DAILY))
        await self.app.jobs[uid]
    async def test_calendar(self):
        await self.app.message(message(2,DAILY))
        await self.app.message(message(2,DAILY))
        self.assertEqual(self.api.out[-1]['text'],AGAIN)
        await self.app.jobs[2]
        self.assertEqual([call.args for call in self.sleep.await_args_list],[(3,)]*3)
        self.assertEqual(len(set(x['text'] for x in self.api.out[-4:-1])),3)
        self.assertIn('photo',self.api.out[-1])
        await self.app.message(message(2,RANDOM))
        await self.app.message(message(2,DAILY))
        self.assertEqual(self.api.out[-1]['text'],AGAIN)
        await self.forecast(3)
        for i in range(1,4):
            self.day=f'2027-01-0{i}'
            await self.forecast(2)
        nums=[r[0] for r in self.db.db.execute('select mid from predictions where uid=2 order by day')]
        self.assertEqual(sorted(nums[:3]),[1,2,3])
        self.assertNotEqual(nums[2],nums[3])
        self.assertEqual(self.db.n('select count(*) from users'),2)
        self.db.db.close()
        self.app.db=self.db=Catalog(self.tmp.name)
        await self.app.message(message(2,DAILY))
        self.assertEqual(self.api.out[-1]['text'],AGAIN)
    async def test_failed_delivery(self):
        self.api.broken=True
        with self.assertLogs(level='ERROR'):
            await self.forecast(2)
        self.assertFalse(self.db.issued(2,self.day))
        self.api.broken=False
        await self.forecast(2)
        self.assertTrue(self.db.issued(2,self.day))
    async def test_queue(self):
        for n in [4,5,6]:
            await self.app.message(message(n,SUGGEST))
            await self.app.message(message(n,photo=str(n)))
        self.assertEqual(self.db.pending(),3)
        self.assertEqual(self.db.count(),3)
        await self.app.message(message(1,REVIEW))
        self.assertEqual(self.api.out[-1]['photo'],picture(4))
        self.assertNotIn('caption',self.api.out[-1])
        await self.app.callback(cb('yes:1:1',2))
        self.assertEqual(self.db.pending(),3)
        await self.app.callback(cb('later:1:1'))
        self.assertEqual(self.api.out[-1]['photo'],picture(5))
        await self.app.callback(cb('yes:2:2'))
        self.assertEqual(self.db.count(),4)
        self.assertEqual(self.api.out[-1]['photo'],picture(6))
        await self.app.callback(cb('no:3:3'))
        self.assertEqual(self.api.out[-1]['photo'],picture(4))
        await self.app.callback(cb('yes:1:1'))
        self.assertEqual(self.db.pending(),1)
        await self.app.callback(cb('yes:1:4'))
        self.assertEqual(self.db.pending(),0)
        self.assertEqual(self.db.check(),5)
        self.assertEqual(self.db.path(4,'png').read_bytes(),picture(5))
        self.assertEqual(self.db.path(5,'png').read_bytes(),picture(4))
    async def test_delete(self):
        await self.app.message(message(1,'2'))
        await self.app.message(message(1,LAST))
        self.assertIn('№000002',str(self.api.out[-1]['reply_markup']))
        self.assertNotIn('caption',self.api.out[-1])
        await self.app.callback(cb('cancel'))
        self.assertEqual(self.db.count(),3)
        await self.app.callback(cb('del:2',3))
        self.assertEqual(self.db.count(),3)
        await self.app.callback(cb('del:2'))
        self.assertFalse(self.db.path(2,'png').exists())
        await self.app.message(message(1,BYNUM))
        await self.app.message(message(1,'000003'))
        self.assertIn('№000003',str(self.api.out[-1]['reply_markup']))
        await self.app.callback(cb('del:3'))
        self.assertEqual(self.db.check(),1)
        await self.forecast(1)
        self.day='2027-01-01'
        await self.forecast(1)
        await self.app.message(message(1,ADD))
        await self.app.message(message(1,photo='8'))
        self.assertTrue(self.db.active(4))
        self.assertEqual(self.db.check(),2)
    async def test_admin(self):
        await self.app.message(message(1,'/start'))
        self.assertIn(ADMIN,str(self.api.out[-1]['reply_markup']))
        await self.app.message(message(2,ADMIN))
        self.api.delete_message.assert_awaited_once()
        self.assertEqual(len(self.api.out),1)
        await self.app.message(message(1,ADMIN,group=True))
        self.assertEqual(len(self.api.out),1)
        await self.app.message(message(2,'/start'))
        await self.app.message(message(1,STATS))
        self.assertIn('за всё время — 1',self.api.out[-1]['text'])
        for keys in [main_keys(True),admin_keys(0)]:
            for row in keys.keyboard:
                for b in row: self.assertRegex(b.text,'^[А-ЯЁ]')
    async def test_owner_direct_and_known(self):
        for command,i in [(None,4),(SUGGEST,5),(ADD,6)]:
            if command: await self.app.message(message(1,command))
            old=len(self.api.out)
            await self.app.message(message(1,photo=str(i)))
            self.assertEqual(self.db.count(),i)
            self.assertEqual(len(self.api.out),old)
            self.assertEqual(self.db.pending(),0)
            await self.app.message(message(1,photo=str(i)))
            self.assertEqual(self.api.out[-1]['text'],number(i))
            self.assertEqual(self.db.count(),i)
        self.assertEqual(self.api.set_message_reaction.await_count,3)
        await self.app.message(message(1,photo='2'))
        self.assertEqual(self.api.out[-1]['text'],number(2))
        self.assertEqual(self.db.count(),6)
        self.db.remove(2)
        await self.app.message(message(1,photo='2'))
        self.assertEqual(self.db.known_file('2'),7)
        await self.app.message(message(1,RANDOM))
        self.assertNotIn('caption',self.api.out[-1])
        await self.forecast(1)
        self.assertNotIn('caption',self.api.out[-1])
    async def test_private_only(self):
        await self.app.message(message(2,'text'))
        await self.app.message(message(2,photo='4'))
        self.assertEqual(self.db.pending(),0)
        self.assertEqual(self.api.delete_message.await_count,2)
        self.assertFalse(self.api.out)
        await self.app.message(message(2,'text',group=True))
        await self.app.message(message(2,SUGGEST))
        await self.app.message(message(2,'text'))
        await self.app.message(message(2,photo='4'))
        self.assertEqual(self.db.pending(),1)
        self.assertEqual(self.api.delete_message.await_count,2)
        await self.app.message(message(2,photo='5'))
        self.assertEqual(self.api.delete_message.await_count,3)
        self.assertEqual(self.db.pending(),1)
    async def test_image_types(self):
        for data in (b'<svg/>',b'%PDF-1.4',b'not jpeg',picture(5)[:20]):
            with self.assertRaises(ValueError): prepare(data)
        for fmt in ['BMP','TIFF','GIF','WEBP']:
            b=io.BytesIO()
            Image.new('RGB',(128,128),'red').save(b,fmt)
            with Image.open(io.BytesIO(prepare(b.getvalue()))) as im:
                self.assertEqual(im.format,'JPEG')
        anim=io.BytesIO()
        Image.new('RGB',(16,16),'blue').save(anim,'GIF',save_all=True,append_images=[Image.new('RGB',(16,16),'red')])
        with self.assertRaises(ValueError): prepare(anim.getvalue())
        await self.app.message(message(2,SUGGEST))
        self.api.get_file=AsyncMock(return_value=NS(file_size=12,download_as_bytearray=AsyncMock(return_value=b'<svg/>')))
        await self.app.message(message(2,photo='999'))
        self.assertEqual(self.db.pending(),0)
        self.assertEqual(self.db.count(),3)
        self.assertEqual(self.api.out[-1]['text'],RASTER)
    async def test_compression(self):
        buf=io.BytesIO()
        with Image.new('RGB',(3000,1400),'green') as im: im.save(buf,'PNG',compress_level=0)
        data=buf.getvalue()
        self.assertGreater(len(data),10_000_000)
        self.api.get_file=AsyncMock(return_value=NS(file_size=len(data),download_as_bytearray=AsyncMock(return_value=data)))
        await self.app.message(message(1,photo='9'))
        self.assertEqual(self.db.count(),4)
        file=self.db.path(4,'jpg')
        self.assertLess(file.stat().st_size,10_000_000)
        with Image.open(file) as im: self.assertEqual(im.width,2560)
        buf=io.BytesIO()
        with Image.new('RGB',(7000,50),'red') as im: im.save(buf,'JPEG')
        with Image.open(io.BytesIO(prepare(buf.getvalue()))) as im:
            self.assertLessEqual(im.width,im.height*20)
        msg=message(1,photo='10')
        msg.photo[-1].file_size=21_000_000
        await self.app.message(msg)
        self.assertEqual(self.api.out[-1]['text'],LARGE)
    async def test_recompressed_images(self):
        from PIL import ImageDraw
        base=Image.new('RGB',(720,540),'white')
        draw=ImageDraw.Draw(base)
        draw.rectangle((0,40,390,510),fill='green')
        draw.text((60,70),'TEST',fill='white',font_size=55)
        def as_jpeg(quality):
            buf=io.BytesIO()
            base.save(buf,'JPEG',quality=quality)
            return buf.getvalue()
        self.db.add(as_jpeg(97))
        self.assertEqual(self.db.duplicate(as_jpeg(81)),4)
        draw.text((60,170),'different caption',fill='white',font_size=30)
        self.assertIsNone(self.db.duplicate(as_jpeg(81)))
    async def test_full_cycle(self):
        for n in range(4,657):
            self.db.add(picture(n))
        used=set()
        for i in range(656):
            m,reset=self.db.pick(2)
            self.assertFalse(reset)
            self.assertNotIn(m['id'],used)
            used.add(m['id'])
            self.db.issued_ok(2,str(i).zfill(4),m['id'],reset)
        self.assertTrue(self.db.pick(2)[1])
        self.assertFalse(self.db.pick(3)[1])
        self.db.add(picture(657))
        self.assertEqual(self.db.pick(2)[0]['id'],657)
    async def test_serialization(self):
        transport=Transport()
        async with Bot('123456:test',request=transport) as bot:
            await bot.set_my_commands([(k,COMMANDS[k]) for k in PUBLIC_COMMANDS])
            app=Oracle(bot,self.db,1,self.sleep,lambda:self.day)
            self.db.remember_file('cached-unique',1,'cached-photo')
            payload={'update_id':11,'inline_query':{'id':'1234','from':{'id':1,'is_bot':False,'first_name':'Test'},
                     'query':app.share_query(1,False),'offset':''}}
            await app.inline_photo(Update.de_json(payload,bot).inline_query)
            self.assertIn('answerInlineQuery',transport.calls)
            await app.message(message(1,'/start'))
            await app.message(message(1,DAILY))
            await app.jobs[1]
            await app.message(message(1,LAST))
            self.assertEqual(transport.calls.count('sendPhoto'),2)
            self.assertEqual(transport.calls.count('sendMessage'),4)
    async def test_real_payload(self):
        bot=Bot('123456:test')
        for cmd in ('/start',RANDOM,DAILY):
            payload={'update_id':100,'message':{'message_id':55,'date':1700000000,'chat':{'id':2,'type':'private'},
              'from':{'id':2,'is_bot':False,'first_name':'Test'},'text':cmd}}
            await self.app.message(Update.de_json(payload,bot).message)
        await self.app.jobs[2]
        self.assertIn('photo',self.api.out[-1])

if __name__=='__main__': unittest.main(verbosity=2)
