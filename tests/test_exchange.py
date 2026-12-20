import os,base64,binascii,unittest,tempfile,sqlite3
from unittest.mock import patch
import test_interface as helpers
import exchange,payouts,ton
from db import now,DB,SCHEMA
from shop import ShopError
data=b'\x51\0'+bytes(32)
address=base64.urlsafe_b64encode(data+binascii.crc_hqx(data,0).to_bytes(2,'big')).decode()

class Sales(unittest.IsolatedAsyncioTestCase):
    update=helpers.InterfaceTests.update
    asyncTearDown=helpers.InterfaceTests.asyncTearDown
    texts=helpers.InterfaceTests.texts
    async def asyncSetUp(self):
        await helpers.InterfaceTests.asyncSetUp(self)
        env=patch.dict(os.environ,TON_ADDRESS=address)
        env.start()
        self.addCleanup(env.stop)
        self.d.set('ton_rate',1000)
        self.d.set('sell_enabled',1)
        self.d.set('pay_categories_1','choice')
    def sale(self):
        return exchange.purchase(self.s,10,dict(address=address,nano=100000000,memo='42',ref='test1',method='wallet',rate=1000,until=now()+120))
    async def test_ui(self):
        await self.update(1,callback='ex_sell_bp')
        await self.update(1,text='۲٫۵')
        self.assertEqual(self.d.setting('sell_bp'),'250')
        await self.update(callback='ex_buy')
        for x in [address,'۰٫۱','42']:await self.update(text=x)
        ref=self.app.user_data[10]['flow']['ref']
        await self.update(callback='ex_wallet:'+ref)
        self.assertEqual(self.s.user(10)['balance'],897,self.texts())
        self.assertEqual(self.d.one('select * from ton_sales')['memo'],'42')
        self.d.set('sales_channel',-100123)
        self.d.set('sales_enabled',1)
        payouts.finish(self.s,1,'a'*64,1)
        self.assertEqual(self.status(),'completed')
        self.assertIn('خرید TON', self.d.one('SELECT body FROM sales_reports')[0])
    def status(self):return self.d.one('select * from orders')['status']
    async def test_topups(self):
        for x in ['1','۰٫۱']:
            await self.update(callback='ton_start')
            await self.update(text=x)
        self.assertEqual([r[0] for r in self.d.all('select nano from ton_invoices order by nano')],[100000000,1000000000],self.texts())
        with self.assertRaises(ShopError):exchange.units('0.099999999')
    async def test_direct(self):
        await self.update(1,callback='payset:products:1:ton')
        self.assertEqual(self.s.payment(self.s.active_product(1)),'ton')
        await self.update(callback='add:1:0')
        await self.update(text='1')
        await self.update(callback='cart')
        await self.update(callback='checkout:'+self.app.user_data[10]['checkout_key'])
        self.assertIn('فاکتور و بررسی TON',str(self.api.calls))
        self.credit()
        self.assertEqual(self.status(),'paid')
    def mixed(self):
        for m in ['card','wallet','ton']:self.s.add_cart(10,1,None,1,m,{})
        self.s.checkout(10,'key',ton_rate=1000)
    def bank(self):
        self.s.submit_order_receipt(10,1,dict(unique_id='xyz',kind='photo'))
        self.s.approve_order(1,1)
    def credit(self):
        inv=self.d.one('select * from ton_invoices')
        with patch('ton.matches',return_value=True):
            ton.Ton(self.s).credit(10,inv['id'],dict(hash=base64.b64encode(bytes(32)),now=now()))
    async def test_bank_first(self):
        self.mixed()
        self.bank()
        self.assertEqual(self.status(),'awaiting_receipt')
        self.credit()
        self.assertEqual(self.status(),'paid')
    async def test_ton_first(self):
        self.mixed()
        self.credit()
        self.bank()
        self.assertEqual(self.status(),'paid')
        self.assertEqual(self.s.user(10)['balance'],900)
    async def test_expire(self):
        self.mixed()
        self.credit()
        self.s.expire(now()+1900)
        self.s.expire(now()+1900)
        self.assertEqual(self.s.user(10)['balance'],1100)
    async def test_timeout(self):
        self.d.set('auto_send',1)
        with patch('payouts.configured',return_value=True),patch('payouts.available',return_value=True),patch('payouts.api',side_effect=TimeoutError) as api:
            self.sale()
            await payouts.process(self.s)
            self.d.run('update ton_sales set next_check=0')
            await payouts.process(self.s)
            self.assertEqual([c.args[0] for c in api.await_args_list],['','/info'])
            self.assertEqual(self.d.one('select state from ton_sales')[0],'unknown')
    async def test_send(self):
        self.d.set('auto_send',1)
        answer=dict(order_id='test1',currency='TON',network='TON',amount='0.1',address=address,memo='42',status='paid',is_final=True,txid='a'*64)
        with patch('payouts.configured',return_value=True),patch('payouts.available',return_value=True),patch('payouts.api',return_value=answer) as api:
            self.sale()
            await payouts.process(self.s)
            await payouts.process(self.s)
            self.assertEqual(api.await_count,1)
            self.assertEqual(self.status(),'completed')
    async def test_rate(self):
        self.d.set('ton_mode','auto')
        with patch('rates.quote',side_effect=ShopError('offline')):
            with self.assertRaises(ShopError):await exchange.rate(self.d)
            self.d.set('fallback',1)
            self.d.set('pay_bp',-200)
            self.assertEqual((await exchange.rate(self.d))[0],980)
    async def test_upgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=tmp+'/test.db'
            conn=sqlite3.connect(path)
            conn.executescript(SCHEMA.replace("'wallet','card','ton'","'wallet','card'"))
            conn.close()
            db=DB(path)
            self.assertIn("'ton'",db.one("select sql from sqlite_master where name='cart'")[0])
            db.close()
