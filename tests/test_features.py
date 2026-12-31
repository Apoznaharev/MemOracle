import asyncio
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from oracle import *
from features import RANKS,summaries
from test_oracle import API,cb,message,picture

class FeaturesTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.api=API()
        self.db=Catalog(self.tmp.name)
        self.day='2026-12-31'
        self.app=Oracle(self.api,self.db,1,AsyncMock(),lambda:self.day)
        for n in range(1,4): self.db.add(picture(n))

    def tearDown(self):
        self.db.db.close()
        self.tmp.cleanup()

    async def test_daily_without_share_button_and_legacy_link(self):
        await self.app.message(message(2,DAILY))
        await self.app.jobs[2]
        sent=self.api.out[-1]
        buttons=sent['reply_markup'].inline_keyboard
        self.assertEqual([[b.text for b in row] for row in buttons],[['👍','👎'],[REMIND,LEVEL]])
        self.assertEqual(self.db.n('SELECT count(*) FROM shares'),0)
        self.assertNotIn('caption',sent)
        token=self.app.share_query(self.db.n('SELECT mid FROM predictions'))
        self.assertTrue(token.startswith('p_'))
        start='/start '+token
        self.db.db.close()
        self.app.db=self.db=Catalog(self.tmp.name)
        q=NS(query=token,offset='',answer=AsyncMock())
        await self.app.inline_photo(q)
        result=q.answer.await_args.args[0][0]
        self.assertEqual(result.photo_file_id,'photo_4')
        self.assertEqual(result.caption,'🔮 Из бота @MemOracle_bot')
        self.assertIsNone(result.input_message_content)
        self.assertEqual(self.app.counts(),(1,1))
        await self.app.message(message(3,start))
        self.assertEqual(sent['photo'],self.api.out[-2]['photo'])
        self.assertFalse(self.db.issued(3,self.day))
        self.assertEqual(self.app.counts(),(2,1))
        self.db.remove(self.db.n('select mid from predictions'))
        await self.app.message(message(3,start))
        self.assertIn('уже нет',self.api.out[-1]['text'])

    async def test_existing_prediction_without_share_or_reroll(self):
        self.db.issued_ok(2,self.day,1,False)
        await self.app.message(message(2,DAILY))
        self.assertEqual(self.api.out[-1]['text'],AGAIN)
        self.assertNotIn('reopen',str(self.api.out[-1]['reply_markup']))
        self.assertNotIn('Поделиться',str(self.api.out[-1]['reply_markup']))
        await self.app.callback(cb('reopen',2))
        self.assertEqual(self.api.out[-1]['photo'],picture(1))
        self.assertNotIn('Поделиться',str(self.api.out[-1]['reply_markup']))
        self.assertEqual(self.db.n('SELECT count(*) FROM shares'),0)
        self.assertEqual(self.db.n('SELECT count(*) FROM predictions'),1)
        self.assertFalse(self.app.jobs)
        await self.app.message(message(2,DAILY,group=True))
        self.assertIsNone(self.api.out[-1]['reply_markup'])

    async def test_removed_count_button(self):
        self.assertNotIn('how_many',PUBLIC_COMMANDS)
        for owner in (True,False):
            keyboard=main_keys(owner)
            self.assertNotIn(COUNT,str(keyboard))
            self.assertIn(RANDOM,str(keyboard))
        await self.app.message(message(1,STATS))
        self.assertIn('Мемов в колоде — 3',self.api.out[-1]['text'])

    async def test_random_ratings_only_and_legacy_link(self):
        await self.app.message(message(2,RANDOM))
        sent=self.api.out[-1]
        keys=sent['reply_markup'].inline_keyboard
        self.assertEqual([[b.text for b in row] for row in keys],[['👍','👎']])
        self.assertEqual(self.db.n('SELECT count(*) FROM shares'),0)
        token=self.app.share_query(self.db.n('SELECT mid FROM share_photos'),False)
        self.assertTrue(token.startswith('m_'))
        q=NS(query=token,offset='',answer=AsyncMock())
        await self.app.inline_photo(q)
        result=q.answer.await_args.args[0][0]
        self.assertEqual(result.type,'photo')
        self.assertEqual(result.photo_file_id,'photo_1')
        self.assertIn('@MemOracle_bot',result.caption)
        self.assertNotIn('https',result.caption)
        self.assertFalse(result.input_message_content)
        await self.app.message(message(3,'/start '+token))
        self.assertEqual(self.api.out[-2]['photo'],sent['photo'])
        self.assertEqual(self.api.out[-2]['reply_markup'].inline_keyboard,keys)
        self.assertIn('Вам прислали мем',self.api.out[-1]['text'])
        self.assertEqual(self.db.n('SELECT count(*) FROM predictions'),0)
        self.db.remove(self.db.n('SELECT mid FROM shares'))
        await self.app.inline_photo(q)
        self.assertEqual(q.answer.await_args.args[0],[])
        await self.app.message(message(3,'/start '+token))
        self.assertIn('уже нет',self.api.out[-1]['text'])

    async def test_unknown_inline_queries_do_not_list_catalog(self):
        for text in ('', '123', 'm_'+'x'*20, 'something unrelated'):
            q=NS(query=text,offset='',answer=AsyncMock())
            await self.app.inline_photo(q)
            q.answer.assert_awaited_once_with([],cache_time=0,is_personal=True)

    async def test_vote_and_stats(self):
        await self.app.message(message(5,RANDOM))
        data=self.api.out[-1]['reply_markup'].inline_keyboard[0][0].callback_data
        for cmd in (data,data,data.replace('up','down')):
            await self.app.callback(cb(cmd,5))
        self.assertEqual(self.db.n('SELECT sum(score) FROM votes'),-1)
        await self.app.callback(cb(data,3))
        await self.app.callback(cb(data,4))
        await self.app.message(message(1,STATS))
        self.assertIn('👍 2',self.api.out[-1]['text'])
        self.assertIn('Лучший',self.api.out[-1]['text'])
        self.assertEqual(self.app.counts(),(3,0))

    async def test_clock(self):
        await self.app.message(message(5,REMIND))
        self.assertEqual(self.db.n('SELECT count(*) FROM reminders'),0)
        await self.app.callback(cb('time:0:13',5))
        self.assertEqual(self.db.n('SELECT due FROM reminders'),'2027-01-01')
        self.db.db.close()
        self.app.db=self.db=Catalog(self.tmp.name)
        await self.app.deliver_due(datetime(2027,1,1,12,59,tzinfo=MSK))
        before=len(self.api.out)
        for _ in range(2): await self.app.deliver_due(datetime(2027,1,1,13,0,tzinfo=MSK))
        self.assertEqual(len(self.api.out),before+1)
        self.assertEqual(self.db.n('SELECT count(*) FROM reminders'),0)
        self.assertEqual(self.api.out[-1]['chat_id'],5)
        self.assertIn('predict',str(self.api.out[-1]['reply_markup']))

    async def test_clock_daily_and_off(self):
        await self.app.callback(cb('time:1:9',5))
        self.db.issued_ok(5,'2027-01-01',1,False)
        await self.app.deliver_due(datetime(2027,1,1,9,tzinfo=MSK))
        self.assertEqual(self.db.n('SELECT due FROM reminders'),'2027-01-02')
        self.assertEqual(len(self.api.out),1)
        await self.app.callback(cb('off',5))
        self.assertEqual(self.db.n('SELECT count(*) FROM reminders'),0)

    async def test_ranks_and_profile(self):
        for n,label in RANKS: self.assertEqual(rank(n),label)
        self.assertEqual(rank(6),RANKS[1][1])
        self.assertEqual(rank(999),RANKS[-1][1])
        await self.app.message(message(9,LEVEL))
        self.db.issued_ok(9,self.day,1,False)
        await self.app.callback(cb('level',9))
        self.assertIn('Заблудшая душа',self.api.out[-1]['text'])
        short,detail=summaries(1,1)
        self.assertLessEqual(len(short),120)
        self.assertLessEqual(len(detail),512)
        for field in ('description','short_description'):
            setattr(self.api,'get_my_'+field,AsyncMock(return_value=NS(**{field:''})))
            setattr(self.api,'set_my_'+field,AsyncMock())
        await self.app.sync_profile()
        self.api.set_my_description.assert_awaited_once_with(description=detail)
        self.api.set_my_short_description.assert_awaited_once_with(short_description=short)
        self.api.get_my_description.return_value.description=detail
        self.api.get_my_short_description.return_value.short_description=short
        await self.app.sync_profile()
        self.assertEqual(self.api.set_my_description.await_count,1)

    async def test_duplicate_scan(self):
        self.db.add(picture(1)+b'extra bytes')
        await self.app.scan()
        await self.app.pair_card()
        self.assertIn('keep:1:4',str(self.api.out[-1]['reply_markup']))
        await self.app.callback(cb('keep:1:4',2))
        self.assertEqual(self.db.n('SELECT ignored FROM pairs'),0)
        await self.app.callback(cb('keep:1:4',1))
        await self.app.scan()
        self.assertEqual(self.db.n('SELECT ignored FROM pairs'),1)
        self.assertEqual(self.db.count(),4)

    async def test_limits_and_queue(self):
        for i in range(10):
            self.assertTrue(self.db.allow(2,'upload',i*65))
        self.assertFalse(self.db.allow(2,'upload',1000))
        self.assertTrue(self.db.allow(2,'upload',86401))
        for i in range(10): self.assertTrue(self.db.allow(3,'message',i))
        self.assertFalse(self.db.allow(3,'message',9))
        for i in range(4):
            await self.app.message(message(4,SUGGEST))
            await self.app.message(message(4,photo=str(i+5)))
        self.assertEqual(self.db.pending(),3)
        self.assertIn('Лимит',self.api.out[-1]['text'])
        await self.app.message(message(6,SUGGEST))
        await self.app.message(message(6,photo='5'))
        self.assertEqual(self.db.pending(),3)
        self.assertIn('уже ждёт',self.api.out[-1]['text'])
