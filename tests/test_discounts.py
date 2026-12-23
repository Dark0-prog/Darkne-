"""Discount-code regression tests, driven through real PTB update dispatch."""
import unittest

import test_interface as helpers
import discounts
from db import DB, now, SCHEMA


class Discounts(unittest.IsolatedAsyncioTestCase):
    update = helpers.InterfaceTests.update
    asyncSetUp = helpers.InterfaceTests.asyncSetUp
    asyncTearDown = helpers.InterfaceTests.asyncTearDown
    texts = helpers.InterfaceTests.texts

    def errors(self):
        return [str(p['text']) for _, p in self.api.calls if '⚠️' in str(p.get('text', ''))]

    async def create(self, code='OFF10', kind='percent', value='10', mn='0', mx='0', uses='5', scope='all'):
        await self.update(1, callback='discounts')
        await self.update(1, callback='discount_new')
        await self.update(1, text=code)
        await self.update(1, callback=f'discount_kind:{kind}')
        for text in (value, mn, mx):
            await self.update(1, text=text)
        if uses is None:
            await self.update(1, callback='skip')
        else:
            await self.update(1, text=uses)
        await self.update(1, callback=f'discount_scope:{scope}')
        if scope == 'selected':
            await self.update(1, callback=f'discount_product:{self.pid}')
            await self.update(1, callback='discount_products_done')
        await self.update(1, callback='discount_date_none:start_date')
        await self.update(1, callback='discount_date_none:end_date')
        await self.update(1, callback='discount_save')

    async def buy(self, code, uid=10, qty='2'):
        await self.update(uid, callback=f'add:{self.pid}:0')
        await self.update(uid, text=qty)
        await self.update(uid, callback='discount_apply')
        await self.update(uid, text=code)
        key = self.app.user_data[uid]['checkout_key']
        await self.update(uid, callback='checkout:' + key)
        return self.d.one('SELECT * FROM orders ORDER BY id DESC')

    async def test_percent_code_end_to_end(self):
        await self.create()
        order = await self.buy('off10')
        self.assertEqual((order['subtotal'], order['discount_amount'], order['discount_code']), (200, 20, 'OFF10'))
        self.assertEqual(self.s.user(10)['balance'], 1000 - 180)
        self.assertEqual(self.d.one('SELECT status FROM discount_redemptions')['status'], 'used')

    async def test_fixed_code_limited_to_selected_products(self):
        await self.create('FIX50', 'fixed', '50', scope='selected', uses='2')
        order = await self.buy('fix50', qty='1')
        self.assertEqual((order['discount_amount'], order['wallet_amount']), (50, 50))

    async def test_one_use_per_user_and_capacity(self):
        await self.create('ONCE', uses='1')
        await self.buy('ONCE', qty='1')
        await self.update(10, callback=f'add:{self.pid}:0')
        await self.update(10, text='1')
        self.api.calls.clear()
        await self.update(10, callback='discount_apply')
        await self.update(10, text='ONCE')
        self.assertTrue(any('قبلاً' in e for e in self.errors()))

    async def test_minimum_subtotal_is_enforced(self):
        await self.create('MIN500', mn='500')
        await self.update(10, callback=f'add:{self.pid}:0')
        await self.update(10, text='1')
        await self.update(10, callback='discount_apply')
        await self.update(10, text='MIN500')
        self.assertTrue(any('حداقل خرید' in e for e in self.errors()))
        self.assertIsNone(self.d.one('SELECT 1 FROM cart_discounts'))

    async def test_card_order_reserves_then_releases_on_expiry(self):
        await self.create('CARDY')
        self.d.run("UPDATE categories SET payment='card'")
        await self.buy('CARDY', qty='1')
        self.assertEqual(self.d.one('SELECT status FROM discount_redemptions')['status'], 'reserved')
        self.s.expire(now() + 10_000)
        self.assertEqual(self.d.one('SELECT status FROM discount_redemptions')['status'], 'released')

    async def test_deleted_code_name_can_be_created_again(self):
        await self.create('SAVE5')
        cid = self.d.one("SELECT id FROM discount_codes WHERE code='SAVE5'")['id']
        await self.update(1, callback=f'discount_delete:{cid}')
        self.api.calls.clear()
        await self.create('SAVE5')
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.d.one("SELECT count(*) n FROM discount_codes WHERE code='SAVE5' AND deleted_at IS NULL")['n'], 1)

    async def test_percent_over_100_is_rejected_at_that_step(self):
        await self.update(1, callback='discount_new')
        await self.update(1, text='BIGONE')
        await self.update(1, callback='discount_kind:percent')
        self.api.calls.clear()
        await self.update(1, text='150')
        self.assertTrue(any('۱ تا ۱۰۰' in e for e in self.errors()))
        self.assertEqual(self.app.user_data[1]['flow']['stage'], 'value')

    async def test_unlimited_uses_by_skip_or_zero(self):
        await self.create('UNL1', uses=None)
        await self.create('UNL2', uses='0')
        rows = self.d.all("SELECT code,max_uses FROM discount_codes WHERE code IN ('UNL1','UNL2') ORDER BY code")
        self.assertEqual([(r['code'], r['max_uses']) for r in rows], [('UNL1', None), ('UNL2', None)])

    async def test_product_title_is_html_escaped_in_detail_view(self):
        self.d.run("UPDATE products SET title='Netflix <Premium> & more' WHERE id=?", self.pid)
        await self.create('HTML1', scope='selected')
        cid = self.d.one("SELECT id FROM discount_codes WHERE code='HTML1'")['id']
        self.api.calls.clear()
        await self.update(1, callback=f'discount_view:{cid}')
        self.assertIn('Netflix &lt;Premium&gt; &amp; more', self.texts())

    async def test_stale_wizard_buttons_give_a_clear_message(self):
        self.api.calls.clear()
        await self.update(1, callback='discount_save')
        await self.update(1, callback='discount_kind:percent')
        self.assertEqual(len(self.errors()), 2)
        self.assertTrue(all('منقضی' in e for e in self.errors()))

    def test_code_normalisation(self):
        for raw in ('off۱۰', 'off١٠', ' off10 ', '\u200fOFF10\u200e', 'off10\u00a0'):
            self.assertEqual(discounts.normalize_code(raw), 'OFF10')
        with self.assertRaises(Exception):
            discounts.normalize_code('تخفیف')

    def test_migration_frees_names_of_already_deleted_codes(self):
        import os, sqlite3, tempfile
        path = os.path.join(tempfile.mkdtemp(), 'old.db')
        con = sqlite3.connect(path)
        con.executescript(SCHEMA)
        con.execute("INSERT INTO discount_codes(code,kind,value,active,deleted_at,created_at,updated_at) VALUES('GONE','percent',5,0,1,1,1)")
        con.commit(); con.close()
        db = DB(path)
        self.assertEqual(db.one('SELECT code FROM discount_codes')['code'], 'GONE~1')
        db.run("INSERT INTO discount_codes(code,kind,value,created_at,updated_at) VALUES('GONE','percent',5,1,1)")
        db.close()


if __name__ == '__main__':
    unittest.main()
