import unittest
import stars
import test_interface as helpers

class Stars(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await helpers.InterfaceTests.asyncSetUp(self)
        self.d.set('star_price',1)
        self.d.set('star_active',1)

    async def confirm(self):
        if self.app.user_data[10]['flow']['type']=='star_verify':
            await self.update(callback='star_yes:'+self.app.user_data[10]['flow']['token'])
        self.assertEqual(self.app.user_data[10]['flow']['type'],'star_review')
        await self.update(callback='star_confirm:'+self.app.user_data[10]['flow']['token'])
    asyncTearDown=helpers.InterfaceTests.asyncTearDown
    update=helpers.InterfaceTests.update
    texts=helpers.InterfaceTests.texts

    async def choose(self,n='۵۰',gift=False):
        await self.update(callback='star_buy')
        await self.update(text=n)
        token=self.app.user_data[10]['flow']['token']
        self.assertNotIn('star_gift:',str(self.api.calls))
        if not gift:
            await self.update(callback='star_self:'+token)
            await self.confirm()

    def key(self):
        return 'star_submit:'+stars.signature(stars.drafts(self.d,10),stars.price(self.d))

    async def test_minimum_and_self(self):
        await self.update(callback='star_buy')
        for n in ('-1','0','۴۹','49.9'):
            await self.update(text=n)
            self.assertEqual(self.app.user_data[10]['flow']['type'],'star_qty')
        self.assertIn('حداقل خرید ۵۰',self.texts())
        await self.update(text='۵۰')
        await self.update(callback='star_self:'+self.app.user_data[10]['flow']['token'])
        await self.confirm()
        await self.update(callback='cart')
        self.assertIn('50 عدد • برای خودم',self.texts())
        self.assertEqual(stars.drafts(self.d,10)[0]['qty'],50)
        self.assertNotIn('checkout:',str(self.api.calls))

    async def test_gift(self):
        self.d.run('UPDATE users SET balance=2000 WHERE id=10')
        await self.choose('۱۲۰۰',True)
        for bad in ['example','@@example','123456','url/name','<b>']:
            await self.update(text=bad)
            self.assertFalse(stars.drafts(self.d,10))
        await self.update(text='@Gift_User')
        await self.confirm()
        await self.update(callback='cart')
        self.assertIn('برای دیگری · @Gift_User',self.texts())
        key=self.key()
        await self.update(callback=key)
        await self.update(callback=key)
        self.assertEqual(self.d.one("SELECT count(*) FROM notifications WHERE event_key='star-new:1' AND recipient=1")[0],1)
        self.assertFalse(self.d.one('SELECT * FROM orders'))
        self.assertEqual(self.d.one('SELECT count(*) FROM ledger')[0],1)
        self.assertEqual(self.s.user(10)['balance'],800)
        await self.update(1,text='/stars_1')
        self.assertIn('گیرنده',self.texts())
        await self.update(2,callback='star_done:1')
        self.assertEqual(self.d.one('SELECT status FROM star_requests')[0],'pending')
        await self.update(1,callback='star_done:1')
        await self.update(1,callback='star_cancelled:1')
        self.assertEqual(self.d.one('SELECT status FROM star_requests')[0],'done')
        await self.update(callback='orders:0')
        self.assertIn('star_mine:0',str(self.api.calls))
        self.api.calls.clear()
        await self.update(11,callback='star_view:1')
        self.assertNotIn('Gift_User',self.texts())

    async def test_edit_and_mixed(self):
        self.s.add_cart(10,1,None,1,'wallet',{})
        await self.choose()
        await self.choose('500',True)
        await self.update(text='@gift_user')
        await self.confirm()
        old=self.key()
        await self.update(callback='star_change:2')
        await self.update(text='49')
        self.assertEqual(stars.drafts(self.d,10)[1]['qty'],500)
        await self.update(text='501')
        await self.update(callback=old)
        self.assertEqual(len(stars.drafts(self.d,10)),2)
        await self.update(11,callback='star_remove:1')
        self.assertEqual(len(stars.drafts(self.d,10)),2)
        await self.update(callback='star_remove:1')
        self.assertEqual(stars.drafts(self.d,10)[0]['gift'],'@gift_user')
        await self.update(callback=self.key())
        self.assertEqual(self.s.user(10)['balance'],499)
        self.assertEqual(self.s.cart_size(10),1)
        self.s.checkout(10,'abc')
        self.assertEqual(self.s.user(10)['balance'],399)
        self.assertEqual(self.d.one('select qty from star_requests')[0],501)

    async def test_edit_permissions(self):
        await self.update(2,callback='star_title')
        await self.update(2,text='bad')
        self.assertEqual(stars.title(self.d),stars.TITLE)
        await self.update(1,callback='star_title')
        await self.update(1,text='استارز ویژه')
        self.assertEqual(stars.title(self.d),'استارز ویژه')
        await self.update(1,callback='star_toggle')
        await self.update(callback='star_buy')
        self.assertIn('ثبت درخواست استارز فعال نیست',self.texts())

    async def test_pricing(self):
        self.d.set('star_price',0)
        self.d.set('star_active',0)
        await self.update(2,callback='star_price')
        await self.update(2,text='۹۹')
        self.assertEqual(stars.price(self.d),0)
        await self.update(1,callback='star_price')
        await self.update(1,text='۰')
        self.assertFalse(stars.enabled(self.d))
        await self.update(1,text='۲٬۵۰۰')
        self.assertEqual(stars.price(self.d),2500)
        await self.update(1,callback='star_toggle')
        self.assertTrue(stars.enabled(self.d))
        await self.choose()
        await self.update(callback='cart')
        self.assertIn('125,000',self.texts())
        await self.update(callback=self.key())
        self.assertEqual(self.s.user(10)['balance'],1000)
        self.assertEqual(len(stars.drafts(self.d,10)),1)
        self.assertFalse(self.d.one('SELECT * FROM star_charges'))

    async def test_changed_price(self):
        await self.choose('50',True)
        await self.update(text='@gift_user')
        await self.update(callback='star_yes:'+self.app.user_data[10]['flow']['token'])
        self.d.set('star_price',2)
        await self.confirm()
        self.assertFalse(stars.drafts(self.d,10))
        await self.confirm()
        key=self.key()
        self.d.set('star_price',3)
        await self.update(callback=key)
        self.assertEqual(self.s.user(10)['balance'],1000)
        await self.update(callback=self.key())
        self.assertEqual(self.s.user(10)['balance'],850)
        self.d.set('star_price',6)
        await self.update(1,callback='star_cancelled:1')
        await self.update(1,callback='star_cancelled:1')
        self.assertEqual(self.s.user(10)['balance'],1000)
        self.assertEqual(self.d.one('SELECT count(*) FROM ledger')[0],2)

    async def test_old_request(self):
        self.d.run("INSERT INTO star_requests(uid,qty,status) VALUES(10,100,'pending')")
        await self.update(1,callback='star_cancelled:1')
        self.assertEqual(self.s.user(10)['balance'],1000)
        self.assertFalse(self.d.one('SELECT * FROM ledger'))

    async def test_edit_recipient(self):
        await self.choose('100',True)
        await self.update(text='@otherperson')
        old=self.app.user_data[10]['flow']['token']
        await self.update(callback='star_no:'+old)
        await self.update(text='@newperson')
        await self.update(callback='star_confirm:'+old)
        self.assertFalse(stars.drafts(self.d,10))
        await self.confirm()
        self.assertEqual(stars.drafts(self.d,10)[0]['gift'],'@newperson')
        self.assertEqual(self.s.user(10)['balance'],1000)

    async def test_full_balance(self):
        self.d.set('star_price',7)
        await self.update(callback='star_buy')
        await self.update(callback='star_max')
        f=self.app.user_data[10]['flow']
        self.assertEqual(f['qty'],142)
        await self.update(callback='star_self:'+f['token'])
        await self.update(callback='star_yes:'+self.app.user_data[10]['flow']['token'])
        key='star_pay:'+self.app.user_data[10]['flow']['token']
        self.assertEqual(self.s.user(10)['balance'],1000)
        await self.update(callback=key)
        await self.update(callback=key)
        self.assertEqual(self.s.user(10)['balance'],6)
        self.assertEqual(self.d.one('SELECT count(*) FROM star_charges')[0],1)

    async def test_direct_and_cart(self):
        await self.choose('55')
        await self.choose('100',True)
        await self.update(text='@friend')
        await self.update(callback='star_yes:'+self.app.user_data[10]['flow']['token'])
        await self.update(callback='star_pay:'+self.app.user_data[10]['flow']['token'])
        self.assertEqual(self.s.user(10)['balance'],900)
        self.assertEqual(stars.drafts(self.d,10)[0]['qty'],55)
        self.assertEqual(self.d.one("SELECT gift FROM star_requests WHERE status='pending'")[0],'@friend')
