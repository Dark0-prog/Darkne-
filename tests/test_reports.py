import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from telegram.error import TimedOut, RetryAfter
from test_interface import InterfaceTests as Base
import reports
from shop import ShopError


class Reports(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = Base.asyncSetUp
    asyncTearDown = Base.asyncTearDown
    update = Base.update

    def enable(self):
        self.d.set('sales_channel', -100123)
        self.d.set('sales_enabled',1)

    def queue(self):
        return self.d.all('SELECT * FROM sales_reports ORDER BY seq')

    async def special(self, kind, status='done'):
        qty = 100 if kind=='star' else 3
        rid = self.d.run(f"INSERT INTO {kind}_requests(uid,qty,status,submitted) VALUES(10,?,'pending',1)",qty).lastrowid
        self.d.run(f'INSERT INTO {kind}_charges(rid,unit,paid) VALUES(?,2,?)',rid,qty*2)
        await self.update(1,callback=f'{kind}_{status}:{rid}')

    async def test_complete_order_only(self):
        self.enable()
        for _ in range(2):
            self.s.add_cart(10,self.pid,None,1,'wallet',{})
        oid=self.s.checkout(10,'sale')
        for lid in (1,2):
            self.s.manual_delivery(1,lid,{'kind':'text','text':'hidden-code'})
        self.s.delivery_sent(1,11)
        self.assertFalse(self.queue())
        self.s.delivery_sent(2,12)
        self.s.refund(1,oid,'wallet',200,'test')
        self.assertEqual(len(self.queue()),1)
        body=self.queue()[0]['body']
        for text in ['@username_10','محصول','200 تومان','تهران']:
            self.assertIn(text,body)
        self.assertNotIn('hidden-code',body)

    async def test_disabled_cancelled_deposit(self):
        await self.special('star')
        self.enable()
        await self.special('premium','cancelled')
        did=self.s.new_deposit(10,1000)
        self.s.submit_deposit(10,did,dict(unique_id='photo',kind='photo'))
        self.s.review_deposit(1,did,True)
        self.assertFalse(self.queue())

    async def test_order_and_retry(self):
        self.enable()
        await self.special('premium')
        await self.special('star')
        self.assertEqual([r['kind'] for r in self.queue()],['premium','star'])
        bot=NS(send_message=AsyncMock(side_effect=[RetryAfter(3),None,None]))
        with patch('reports.verify',new=AsyncMock()):
            await reports.send_next(self.s,bot)
            await reports.send_next(self.s,bot)
            self.assertEqual(bot.send_message.await_count,1)
            self.d.run('UPDATE sales_reports SET retry_at=0')
            await reports.send_next(self.s,bot)
            await reports.send_next(self.s,bot)
        self.assertFalse(self.queue())
        self.assertIn('پریمیوم',bot.send_message.await_args_list[1].args[1])
        self.assertIn('استارز',bot.send_message.await_args_list[2].args[1])

    async def test_ambiguous(self):
        self.enable()
        await self.special('star')
        bot=NS(send_message=AsyncMock(side_effect=TimedOut()))
        with patch('reports.verify',new=AsyncMock()):
            await reports.send_next(self.s,bot)
            await reports.send_next(self.s,bot)
        bot.send_message.assert_awaited_once()
        self.assertEqual(self.queue()[0]['state'],'uncertain')
        await self.update(2,callback='sales_sent:1')
        self.assertTrue(self.queue())
        await self.update(1,callback='sales_sent:1')
        self.assertFalse(self.queue())

    async def test_panel(self):
        with patch('reports.verify',new=AsyncMock(return_value=NS(id=-100123,title='کانال'))):
            await self.update(1,callback='sales_set')
            await self.update(1,text='-100123')
            self.assertEqual(self.d.setting('sales_enabled'),'0')
            await self.update(1,callback='sales_test:-100123')
            self.assertTrue(any(e=='sendMessage' and int(p['chat_id'])==-100123 for e,p in self.api.calls))
            await self.update(1,callback='sales_on:-100123')
            self.assertEqual(self.d.setting('sales_enabled'),'1')
            await self.update(1,callback='sales_off')
            self.assertEqual(self.d.setting('sales_enabled'),'0')

    async def test_permissions(self):
        chat=NS(id=-100123,type='channel',username=None)
        admin=NS(status='administrator',can_post_messages=True)
        bot=NS(id=99,get_chat=AsyncMock(return_value=chat),
               get_chat_member=AsyncMock(side_effect=[admin,NS(status='creator'),admin,admin]))
        self.assertIs(await reports.verify(bot,chat.id,1),chat)
        with self.assertRaises(ShopError): await reports.verify(bot,chat.id,1)
        chat.username='public'
        with self.assertRaises(ShopError): await reports.verify(bot,chat.id,1)

del Base

class Restart(unittest.IsolatedAsyncioTestCase):
    async def test_disk_restart(self):
        from tempfile import TemporaryDirectory
        from db import DB
        from shop import Shop
        from bot import Runtime
        with TemporaryDirectory() as folder:
            path=folder+'/shop.db'
            d=DB(path)
            d.set('sales_channel',-100123)
            d.set('sales_enabled',1)
            d.run("INSERT INTO sales_reports(kind,rid,body,state) VALUES('order',5,'first','sending'),('star',1,'second','pending')")
            d.close()
            d=DB(path)
            try:
                runtime=Runtime(Shop(d,1))
                runtime.s.ensure_owner()
                app=NS(bot=NS(set_my_commands=AsyncMock(),send_message=AsyncMock()))
                with patch('bot.asyncio.create_task',side_effect=lambda coro,**kwargs: coro.close()):
                    await runtime.startup(app)
                self.assertEqual([tuple(r) for r in d.all('SELECT body,state FROM sales_reports ORDER BY seq')],
                                 [('first','uncertain'),('second','pending')])
                await reports.send_next(runtime.s,app.bot)
                app.bot.send_message.assert_not_awaited()
            finally:
                d.close()
