import unittest
from unittest.mock import patch
import test_interface as helpers
from test_exchange import address
from shop import ShopError
import payouts, referrals

class Options(unittest.IsolatedAsyncioTestCase):
    update=helpers.InterfaceTests.update
    asyncTearDown=helpers.InterfaceTests.asyncTearDown
    texts=helpers.InterfaceTests.texts

    async def asyncSetUp(self):
        await helpers.InterfaceTests.asyncSetUp(self)
        self.d.set('ton_rate',1000)
        self.d.set('sell_enabled',1)
        self.d.set('auto_send',1)
        self.d.run('UPDATE users SET balance=100000 WHERE id=10')

    async def test_welcome(self):
        await self.update(1,callback='setting:welcome')
        await self.update(1,text='سلام {name} <دوست>')
        await self.update(text='/start')
        self.assertIn('سلام 10 &lt;دوست&gt;',self.texts())
        await self.update(10,callback='setting:welcome')
        await self.update(10,text='bad')
        self.assertEqual(self.d.setting('welcome'),'سلام {name} <دوست>')

    async def test_count(self):
        await self.update(1,callback='refenable')
        await self.update(51,text='/start ref_10')
        await self.update(51,text='/start ref_10')
        self.assertIn('هنوز',referrals.summary(self.d,10))
        self.s.submit_profile(51,{})
        self.s.review_profile(1,51,True)
        self.assertIn('1 نفر',referrals.summary(self.d,10))
        self.assertEqual(self.d.one("SELECT count(*) FROM notifications WHERE event_key='invite:51'")[0],1)
        await self.update(1,callback='refpanel')
        self.assertIn('🥇 @username_10',self.texts())
        self.d.run('UPDATE users SET blocked=1 WHERE id=51')
        self.assertIn('هنوز',referrals.summary(self.d,10))
        self.assertEqual(self.s.user(10)['balance'],100000)

    async def start_order(self):
        await self.update(callback='ex_buy')
        await self.update(callback='wa_request')
        self.assertTrue(self.d.one("SELECT 1 FROM notifications WHERE recipient=1 AND text LIKE '%@username_10%'"))
        await self.update(text='۵')
        return self.app.user_data[10]['flow']['ref']

    async def test_manual(self):
        await self.update(1,callback='wa_usd')
        await self.update(1,text='۱۰۰۰۰۰')
        await self.update(1,callback='wa_cent')
        await self.update(1,text='۱۱')
        ref=await self.start_order()
        await self.update(callback='ex_wallet:'+ref)
        await self.update(callback='ex_wallet:'+ref)
        self.assertEqual(self.s.user(10)['balance'],84000,self.texts())
        with self.assertRaises(ShopError):payouts.finish(self.s,1,'a'*64,1)
        await self.update(11,callback='wa_address:1')
        self.assertNotIn('flow',self.app.user_data[11])
        await self.update(callback='wa_address:1')
        await self.update(text=address)
        await self.update(text='0042')
        token=self.app.user_data[10]['flow']['token']
        await self.update(callback='wa_confirm:'+token)
        await self.update(callback='wa_confirm:'+token)
        sale=self.d.one('SELECT * FROM ton_sales')
        self.assertEqual((sale['destination'],sale['memo'],sale['state']),(address,'0042','manual'))
        with patch('payouts.api') as api:
            await payouts.process(self.s)
            api.assert_not_called()
        self.s.assign(1,10,2)
        with self.assertRaises(ShopError):payouts.finish(self.s,1,'a'*64,2)
        self.d.set('sales_channel',-100123)
        self.d.set('sales_enabled',1)
        await self.update(1,callback='ex_sent:1')
        await self.update(1,text='a'*64)
        self.assertEqual(self.d.one('SELECT status FROM orders')[0],'completed')
        self.assertIn('فعال‌سازی ولت', self.d.one('SELECT body FROM sales_reports')[0])

    async def test_card(self):
        await self.update(1,callback='wa_toman')
        await self.update(1,text='۲۰۰۰')
        ref=await self.start_order()
        await self.update(callback='ex_card:'+ref)
        self.assertEqual(self.d.one('SELECT card_amount FROM orders')[0],7000)
        self.s.submit_order_receipt(10,1,dict(kind='photo',unique_id='bank1'))
        self.s.approve_order(1,1)
        await self.update(callback='wa_address:1')
        await self.update(text=address)
        await self.update(callback='wa_skip:1')
        await self.update(callback='wa_confirm:'+self.app.user_data[10]['flow']['token'])
        self.assertEqual(self.d.one('SELECT memo FROM ton_sales')[0],'')
        self.s.refund(1,1,'wallet',7000,'test')
        with self.assertRaises(ShopError):payouts.finish(self.s,1,'b'*64,1)

    async def test_price_change(self):
        await self.update(1,callback='wa_toman')
        await self.update(1,text='۲۰۰۰')
        ref=await self.start_order()
        self.d.set('activation_price',3000)
        await self.update(callback='ex_wallet:'+ref)
        self.assertFalse(self.d.one('SELECT * FROM orders'))
        self.assertEqual(self.s.user(10)['balance'],100000)

    async def test_leaderboard(self):
        self.d.set('ref_on',1)
        for parent in range(100,111):
            self.s.touch(parent,'friend',f'friend_{parent}')
            for i in range(parent-99):
                child=parent*100+i
                self.s.touch(child,inviter=parent)
                self.d.run("update users set status='approved' where id=?",child)
        await self.update(1,callback='refpanel')
        self.assertIn('🥇 @friend_110',self.texts())
        self.assertIn('🥈 @friend_109',self.texts())
        self.assertIn('🥉 @friend_108',self.texts())
        await self.update(1,callback='refpage:1')
        self.assertIn('11. @friend_100',self.texts())
        self.api.calls.clear()
        await self.update(2,callback='refpanel')
        self.assertNotIn('@friend_110',self.texts())

    async def test_no_username(self):
        await self.update(1,callback='wa_toman')
        await self.update(1,text='۲۰۰۰')
        await self.update(callback='ex_buy')
        old=self.s.touch
        with patch.object(self.s,'touch',side_effect=lambda uid,*a:old(uid,'guest','')):
            await self.update(callback='wa_request')
        self.assertIn('نام کاربری عمومی انتخاب',self.texts())
        self.assertIsNone(self.d.one('SELECT * FROM orders'))

    async def test_owner_only(self):
        for actor in (2,10):
            await self.update(actor,callback='wa_toman')
            await self.update(actor,text='۱۰۰')
            self.assertFalse(self.d.setting('activation_unit'))

    async def test_optional_wallet(self):
        self.d.set('activation_price',20000)
        self.d.set('activation_unit','toman')
        for press in (True,False):
            await self.update(callback='ex_buy')
            if press:await self.update(callback='ex_existing')
            await self.update(text=address)
            await self.update(text='1')
            await self.update(callback='ex_none')
            ref=self.app.user_data[10]['flow']['ref']
            await self.update(callback='ex_wallet:'+ref)
        self.assertEqual(self.s.user(10)['balance'],98000)
        self.assertEqual(self.d.one('SELECT count(*) FROM orders')[0],2)
        self.assertFalse(self.d.one('SELECT * FROM wallet_activation'))
        self.assertFalse(self.d.one("SELECT 1 FROM notifications WHERE event_key LIKE 'wa-%'"))
