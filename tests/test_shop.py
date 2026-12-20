from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from db import DB, now
from shop import Shop, ShopError, national_valid, number


class ShopTests(unittest.TestCase):
    def test_self_review_legacy_assignment(self):
        with self.assertRaises(ShopError):
            self.s.assign(1,2,2)
        self.d.run("UPDATE users SET admin_id=2,status='pending' WHERE id=2")
        with self.assertRaises(ShopError):
            self.s.review_profile(2,2,True)
        self.s.review_profile(1,2,True)

    def test_owner_restart(self):
        shop=Shop(self.d,99)
        shop.ensure_owner()
        shop.touch(99,'Example','example')
        shop.ensure_owner()
        self.assertEqual(shop.user(99)['username'],'example')
        self.assertEqual(shop.user(99)['name'],'Example')

    def test_resubmit_alert(self):
        self.s.assign(1,10,2)
        oid=self.make_card()
        self.s.submit_order_receipt(10,oid,self.receipt())
        self.d.run("UPDATE notifications SET status='sent'")
        self.s.reject_order(1,oid,'x')
        self.s.submit_order_receipt(10,oid,self.receipt('new'))
        rows=self.d.all("SELECT recipient FROM notifications WHERE event_key LIKE 'receipt:%' AND status='pending'")
        self.assertCountEqual([r[0] for r in rows],[1,2])

    def test_review_reminder(self):
        oid=self.make_card()
        self.s.submit_order_receipt(10,oid,self.receipt())
        start=self.d.one('SELECT created_at FROM receipt_history')[0]
        def count():
            return self.d.one("SELECT count(*) FROM notifications WHERE event_key LIKE 'review-reminder:%'")[0]
        self.s.remind_reviews(start+3599)
        self.assertEqual(count(),0)
        self.s.remind_reviews(start+3600)
        self.s.remind_reviews(start+7200)
        self.assertEqual(count(),1)
        self.s.reject_order(1,oid,'x')
        self.s.submit_order_receipt(10,oid,self.receipt('new'))
        self.s.approve_order(1,oid)
        self.s.remind_reviews(start+10800)
        self.assertEqual(count(),1)

    def test_mixed_deadline_notice(self):
        from shop import receipt_deadline
        oid=self.make_card()
        end=now()+1600
        self.d.run('INSERT INTO ton_parts(oid,code,total) VALUES(?,123,100)',oid)
        self.d.run('UPDATE orders SET expires_at=? WHERE id=?',end,oid)
        self.s.submit_order_receipt(10,oid,self.receipt())
        self.s.reject_order(1,oid,'x')
        self.assertEqual(self.d.one('SELECT expires_at FROM orders')[0],end)
        self.assertIn(receipt_deadline(end),self.d.one("SELECT text FROM notifications WHERE event_key LIKE 'reject-order:%'")[0])

    def setUp(self):
        self.d=DB(':memory:')
        self.s=Shop(self.d,1,[2,3])
        for uid in (1,2,3,10,11): self.s.touch(uid,str(uid),'tester_'+str(uid))
        self.d.run("UPDATE users SET status='approved',balance=1000 WHERE id IN (10,11)")
        self.d.set('store_open','1')
        self.d.set('card_number','6037990000000000')
        self.cat=self.d.run("INSERT INTO categories(title,payment) VALUES('دسته','card')").lastrowid
        self.pid=self.product('آ',price=100,payment='wallet',stock=5)

    def tearDown(self): self.d.close()

    def product(self,title,price=100,payment='card',stock=None,delivery='manual',category=None):
        return self.d.run('INSERT INTO products(category_id,title,price,payment,stock,delivery,active) VALUES(?,?,?,?,?,?,1)',category or self.cat,title,price,payment,stock,delivery).lastrowid

    def add(self,pid=None,uid=10,method='wallet',qty=1,vid=None,answers=None):
        self.s.add_cart(uid,pid or self.pid,vid,qty,method,answers or {})

    def receipt(self,unique='receipt1'):
        return {'kind':'photo','file_id':'file_'+unique,'unique_id':unique,'text':''}

    def make_card(self):
        pid=self.product('کارت')
        self.add(pid,method='card')
        return self.s.checkout(10,'card-key')

    def test_money_parsing(self):
        self.assertEqual(number('۱۲٬۳۴۵'),12345)
        self.assertEqual(number('١٢٣'),123)
        for text in ('3.5','200 دلار','1e9'):
            with self.assertRaises(ShopError): number(text)

    def test_national_code_validation(self):
        self.assertFalse(national_valid('1111111111'))
        self.assertFalse(national_valid('12345'))
        # A synthetic checksum-valid value, not evidence of an actual identity.
        self.assertTrue(national_valid('0013547895'))

    def test_nested_payment_and_explicit_override(self):
        child=self.d.run("INSERT INTO categories(parent_id,title) VALUES(?,'زیر')",self.cat).lastrowid
        pid=self.product('ب',payment='inherit',category=child)
        self.assertEqual(self.s.payment(self.s.active_product(pid)),'card')
        self.d.run("UPDATE categories SET payment='wallet' WHERE id=?",child)
        self.assertEqual(self.s.payment(self.s.active_product(pid)),'wallet')
        self.d.run("UPDATE products SET payment='choice' WHERE id=?",pid)
        self.assertEqual(self.s.payment(self.s.active_product(pid)),'choice')

    def test_ancestor_deactivation_blocks_buy(self):
        self.d.run('UPDATE categories SET active=0 WHERE id=?',self.cat)
        with self.assertRaises(ShopError): self.add()

    def test_unlimited_manual_stock(self):
        pid=self.product('بدون شمارش',payment='wallet')
        self.add(pid,qty=100)
        self.d.run('UPDATE users SET balance=100000 WHERE id=10')
        self.s.checkout(10,'unlimited')
        self.assertIsNone(self.d.one('SELECT stock FROM products WHERE id=?',pid)['stock'])

    def test_optional_and_required_fields(self):
        required=self.d.run("INSERT INTO fields(product_id,label,kind) VALUES(?,'ایمیل','text')",self.pid).lastrowid
        self.d.run("INSERT INTO fields(product_id,label,kind,required) VALUES(?,'اختیاری','photo',0)",self.pid)
        with self.assertRaises(ShopError): self.add()
        self.add(answers={str(required):'a@example.com'})
        oid=self.s.checkout(10,'fields')
        answers=json.loads(self.d.one('SELECT answers FROM order_lines WHERE order_id=?',oid)['answers'])
        self.assertEqual(answers,[{'label':'ایمیل','value':'a@example.com'}])

    def test_phone_cannot_be_typed_or_belong_to_someone_else(self):
        fid=self.d.run("INSERT INTO fields(label,kind) VALUES('تلفن','phone')").lastrowid
        for value in ('09120000000',{'user_id':11,'phone':'09120000000'}):
            with self.assertRaises(ShopError): self.s.validate_answer(self.d.one('SELECT * FROM fields WHERE id=?',fid),value,10)
        self.d.run("UPDATE users SET status='draft' WHERE id=10")
        self.s.submit_profile(10,{str(fid):{'user_id':10,'phone':'09120000000'}})
        self.assertEqual(self.s.user(10)['phone'],'09120000000')

    def test_profile_review_assigned_only_and_correction(self):
        self.d.run("UPDATE users SET status='draft' WHERE id=10")
        self.s.assign(1,10,2)
        self.s.submit_profile(10,{})
        with self.assertRaises(ShopError): self.s.review_profile(3,10,True)
        self.s.review_profile(2,10,False,'اصلاح عکس')
        self.assertEqual(self.s.user(10)['status'],'rejected')
        self.s.submit_profile(10,{})
        self.s.review_profile(1,10,True)
        self.assertEqual(self.s.user(10)['status'],'approved')

    def test_pending_profile_cannot_checkout(self):
        self.add()
        self.d.run("UPDATE users SET status='pending' WHERE id=10")
        with self.assertRaises(ShopError): self.s.checkout(10,'pending')
        self.assertEqual(self.s.user(10)['balance'],1000)

    def test_blocked_cannot_checkout(self):
        self.add()
        self.d.run('UPDATE users SET blocked=1 WHERE id=10')
        with self.assertRaises(ShopError): self.s.checkout(10,'blocked')

    def test_checkout_is_idempotent(self):
        self.add(qty=2)
        oid=self.s.checkout(10,'key')
        self.assertEqual(self.s.checkout(10,'key'),oid)
        self.assertEqual(self.s.user(10)['balance'],800)
        self.assertEqual(self.d.one('SELECT stock FROM products WHERE id=?',self.pid)['stock'],3)
        self.assertEqual(self.d.one('SELECT count(*) n FROM ledger')['n'],1)

    def test_stale_price_preview_requires_reconfirmation(self):
        self.add()
        fingerprint=self.s.cart_fingerprint(10)
        self.d.run('UPDATE products SET price=200 WHERE id=?',self.pid)
        with self.assertRaises(ShopError): self.s.checkout(10,'stale',expected_fingerprint=fingerprint)
        self.assertEqual(self.s.user(10)['balance'],1000)

    def test_key_cannot_be_replayed_by_another_user(self):
        self.add()
        self.s.checkout(10,'secret')
        with self.assertRaises(ShopError): self.s.checkout(11,'secret')

    def test_not_enough_wallet_requires_deposit_no_partial_checkout(self):
        self.add(qty=2)
        self.d.run('UPDATE users SET balance=50 WHERE id=10')
        with self.assertRaises(ShopError): self.s.checkout(10,'low')
        self.assertEqual(self.d.one('SELECT count(*) n FROM orders')['n'],0)
        self.assertEqual(self.d.one('SELECT count(*) n FROM cart')['n'],1)
        self.assertEqual(self.d.one('SELECT stock FROM products WHERE id=?',self.pid)['stock'],5)

    def test_stock_failure_rolls_back_wallet_and_all_items(self):
        self.add()
        other=self.product('دیگر',stock=1,payment='wallet')
        self.add(other)
        self.d.run('UPDATE products SET stock=0 WHERE id=?',other)
        with self.assertRaises(ShopError): self.s.checkout(10,'no-stock')
        self.assertEqual(self.s.user(10)['balance'],1000)
        self.assertEqual(self.d.one('SELECT stock FROM products WHERE id=?',self.pid)['stock'],5)
        self.assertEqual(self.d.one('SELECT count(*) n FROM orders')['n'],0)

    def test_mixed_order_waits_for_receipt(self):
        auto=self.product('خودکار',delivery='auto',payment='wallet')
        self.s.add_inventory(1,auto,None,{'kind':'text','text':'CODE-1'})
        self.add(auto)
        self.add(self.product('بانکی'),method='card')
        oid=self.s.checkout(10,'mixed')
        self.assertEqual(self.d.one('SELECT status FROM orders WHERE id=?',oid)['status'],'awaiting_receipt')
        self.assertEqual(self.d.one('SELECT count(*) n FROM deliveries')['n'],0)
        self.assertEqual(self.s.user(10)['balance'],900)
        self.s.submit_order_receipt(10,oid,self.receipt())
        self.s.approve_order(1,oid)
        self.assertEqual(self.d.one('SELECT count(*) n FROM deliveries')['n'],1)
        with self.assertRaises(ShopError): self.s.approve_order(1,oid)

    def test_expiry_restores_wallet_stock_codes_once(self):
        auto=self.product('خودکار',delivery='auto',payment='wallet',stock=1)
        self.s.add_inventory(1,auto,None,{'kind':'text','text':'CODE-1'})
        self.add(auto)
        self.add(self.product('بانکی'),method='card')
        t=now()
        oid=self.s.checkout(10,'expiry',timestamp=t)
        self.s.expire(t+599)
        self.assertEqual(self.s.user(10)['balance'],900)
        self.s.expire(t+600)
        self.s.expire(t+900)
        self.assertEqual(self.s.user(10)['balance'],1000)
        self.assertEqual(self.d.one('SELECT stock FROM products WHERE id=?',auto)['stock'],1)
        self.assertEqual(self.d.one('SELECT status FROM inventory')['status'],'available')
        self.assertEqual(self.d.one('SELECT status FROM orders WHERE id=?',oid)['status'],'expired')

    def test_receipt_submission_stops_expiry(self):
        oid=self.make_card()
        self.s.submit_order_receipt(10,oid,self.receipt())
        self.s.expire(now()+1000)
        self.assertEqual(self.d.one('SELECT status FROM orders WHERE id=?',oid)['status'],'review')

    def test_late_receipt_never_delivers_and_notifies_only_owner(self):
        oid=self.make_card()
        self.s.assign(1,10,2)
        self.s.expire(now()+1000)
        self.s.submit_order_receipt(10,oid,self.receipt('late'))
        self.assertEqual(self.d.one('SELECT status FROM orders WHERE id=?',oid)['status'],'expired')
        with self.assertRaises(ShopError): self.s.approve_order(1,oid)
        notices=self.d.all("SELECT recipient FROM notifications WHERE event_key=?",f'late:{oid}')
        self.assertEqual([x['recipient'] for x in notices],[1])

    def test_rejected_receipt_allows_resubmit_with_new_deadline(self):
        oid=self.make_card()
        self.s.submit_order_receipt(10,oid,self.receipt())
        self.s.reject_order(1,oid,'ناخوانا')
        self.assertEqual(self.d.one('SELECT status FROM orders WHERE id=?',oid)['status'],'awaiting_receipt')
        self.s.submit_order_receipt(10,oid,self.receipt('clear'))
        self.s.approve_order(1,oid)

    def test_duplicate_receipt_across_topup_and_order(self):
        did=self.s.new_deposit(10,1000)
        self.s.submit_deposit(10,did,self.receipt())
        oid=self.make_card()
        with self.assertRaises(ShopError): self.s.submit_order_receipt(10,oid,self.receipt())

    def test_topup_review_and_repeat_approval(self):
        self.s.assign(1,10,2)
        did=self.s.new_deposit(10,3000)
        self.s.submit_deposit(10,did,self.receipt())
        with self.assertRaises(ShopError): self.s.review_deposit(3,did,True)
        self.s.review_deposit(2,did,True)
        self.assertEqual(self.s.user(10)['balance'],4000)
        with self.assertRaises(ShopError): self.s.review_deposit(2,did,True)

    def test_order_notification_only_owner_and_assignee(self):
        self.s.assign(1,10,2)
        self.add()
        oid=self.s.checkout(10,'notify')
        recipients={r['recipient'] for r in self.d.all('SELECT recipient FROM notifications WHERE event_key LIKE ?',f'order:{oid}:%')}
        self.assertEqual(recipients,{1,2})

    def test_variant_price_and_stock_independent(self):
        vid=self.d.run("INSERT INTO variants(product_id,title,price,stock) VALUES(?,'ریجن',250,2)",self.pid).lastrowid
        with self.assertRaises(ShopError): self.add()
        self.add(vid=vid,qty=2)
        oid=self.s.checkout(10,'variant')
        self.assertEqual(self.s.user(10)['balance'],500)
        self.assertEqual(self.d.one('SELECT stock FROM variants WHERE id=?',vid)['stock'],0)
        self.assertEqual(self.d.one('SELECT stock FROM products WHERE id=?',self.pid)['stock'],5)
        self.assertEqual(self.d.one('SELECT wallet_amount FROM orders WHERE id=?',oid)['wallet_amount'],500)

    def test_auto_inventory_cannot_be_resold(self):
        pid=self.product('کد',payment='wallet',delivery='auto')
        self.s.add_inventory(1,pid,None,{'kind':'text','text':'UNIQUE-CODE'})
        with self.assertRaises(ShopError): self.s.add_inventory(1,self.pid,None,{'kind':'text','text':'UNIQUE-CODE'})
        self.add(pid)
        oid=self.s.checkout(10,'auto')
        delivery=self.d.one('SELECT * FROM deliveries')
        self.s.delivery_sent(delivery['id'],99)
        self.assertEqual(self.d.one('SELECT status FROM orders WHERE id=?',oid)['status'],'completed')
        self.s.refund(1,oid,'wallet',100,'تصمیم مالک')
        self.assertEqual(self.d.one('SELECT status FROM inventory')['status'],'delivered')
        self.assertEqual(self.s.user(10)['balance'],1000)

    def test_ton_never_rewards(self):
        import exchange, payouts, base64, binascii
        data=bytes([17])+bytes(33)
        address=base64.urlsafe_b64encode(data+binascii.crc_hqx(data,0).to_bytes(2,'big')).decode()
        self.d.set('ref_on',1)
        self.d.set('ref_rate',250)
        self.d.set('sell_enabled',1)
        self.s.touch(55,inviter=11)
        self.d.run("UPDATE users SET status='approved',balance=1000 WHERE id=55")
        oid=exchange.purchase(self.s,55,dict(ref='sale1',until=now()+60,address=address,
            rate=1000,nano=1000000000,method='wallet',memo=''))
        self.d.set('ref_on',0)
        self.d.set('ref_rate',500)
        payouts.finish(self.s,oid,'tx-test',1)
        self.assertEqual(self.s.user(11)['balance'],1000)

    def test_referrals_never_change_balance(self):
        self.d.set('ref_on',1)
        self.d.set('ref_rate',500)
        self.s.touch(55,inviter=11)
        self.d.run("UPDATE users SET status='approved',balance=1000 WHERE id=55")
        for i in range(2):
            self.add(uid=55)
            oid=self.s.checkout(55,str(i))
            self.assertEqual(self.s.user(11)['balance'],1000)
            lid=self.d.one('SELECT id FROM order_lines WHERE order_id=?',oid)['id']
            self.s.manual_delivery(1,lid,{'kind':'text','text':'x'})
            self.s.delivery_sent(self.d.one('SELECT id FROM deliveries WHERE line_id=?',lid)['id'],1)
            self.assertFalse(self.d.one("SELECT * FROM ledger WHERE user_id=11"))
            self.assertEqual(self.s.user(11)['balance'],1000)
        self.s.refund(1,oid,'wallet',40,'partial')
        self.assertEqual(self.s.user(11)['balance'],1000)

    def test_admin_can_only_deliver_assigned_order(self):
        self.s.assign(1,10,2)
        self.add()
        oid=self.s.checkout(10,'manual')
        lid=self.d.one('SELECT id FROM order_lines WHERE order_id=?',oid)['id']
        with self.assertRaises(ShopError): self.s.manual_delivery(3,lid,{'kind':'text','text':'x'})
        self.s.manual_delivery(2,lid,{'kind':'text','text':'x'})
        with self.assertRaises(ShopError): self.s.manual_delivery(2,lid,{'kind':'text','text':'duplicate'})
        self.s.delivery_sent(self.d.one('SELECT id FROM deliveries')['id'],1)
        self.assertEqual(self.d.one('SELECT status FROM orders WHERE id=?',oid)['status'],'completed')

    def test_cannot_deliver_manual_before_all_payment(self):
        self.add()
        self.add(self.product('کارت'),method='card')
        oid=self.s.checkout(10,'hold-manual')
        lid=self.d.one('SELECT id FROM order_lines WHERE order_id=?',oid)['id']
        with self.assertRaises(ShopError): self.s.manual_delivery(1,lid,{'kind':'text','text':'x'})

    def test_refund_owner_only_restores_unsent_stock(self):
        self.add()
        oid=self.s.checkout(10,'refund')
        with self.assertRaises(ShopError): self.s.refund(2,oid,'wallet',100,'test')
        self.s.refund(1,oid,'wallet',100,'لغو')
        self.assertEqual(self.s.user(10)['balance'],1000)
        self.assertEqual(self.d.one('SELECT stock FROM products WHERE id=?',self.pid)['stock'],5)
        with self.assertRaises(ShopError): self.s.refund(1,oid,'wallet',100,'دوباره')

    def test_refund_does_not_restore_delivered_manual_stock(self):
        self.add(qty=2)
        oid=self.s.checkout(10,'delivered-refund')
        lid=self.d.one('SELECT id FROM order_lines WHERE order_id=?',oid)['id']
        self.s.manual_delivery(1,lid,{'kind':'text','text':'two codes'})
        self.s.delivery_sent(self.d.one('SELECT id FROM deliveries')['id'],1)
        self.s.refund(1,oid,'wallet',200,'مالک')
        self.assertEqual(self.d.one('SELECT stock FROM products WHERE id=?',self.pid)['stock'],3)

    def test_uncertain_delivery_blocks_refund(self):
        self.add()
        oid=self.s.checkout(10,'uncertain')
        lid=self.d.one('SELECT id FROM order_lines WHERE order_id=?',oid)['id']
        self.s.manual_delivery(1,lid,{'kind':'text','text':'x'})
        self.d.run("UPDATE deliveries SET status='uncertain'")
        with self.assertRaises(ShopError): self.s.refund(1,oid,'wallet',100,'test')

    def test_expired_late_refund_cannot_credit_wallet_twice(self):
        self.add()
        self.add(self.product('کارت'),method='card')
        oid=self.s.checkout(10,'late-refund')
        self.s.expire(now()+1000)
        self.s.submit_order_receipt(10,oid,self.receipt())
        self.s.refund(1,oid,'wallet',100,'واریز دیرهنگام بررسی شد')
        self.assertEqual(self.s.user(10)['balance'],1100)

    def test_wallet_adjustment_owner_only_and_idempotent(self):
        with self.assertRaises(ShopError): self.s.change_wallet(2,10,10,'key','x')
        self.s.change_wallet(1,10,100,'key','x')
        self.s.change_wallet(1,10,100,'key','x')
        self.assertEqual(self.s.user(10)['balance'],1100)
        with self.assertRaises(ShopError): self.s.change_wallet(1,10,-2000,'other','x')

    def test_document_purge_is_owner_only(self):
        fid=self.d.run("INSERT INTO fields(label,kind) VALUES('مدرک','photo')").lastrowid
        self.d.run('INSERT INTO profiles VALUES(?,?,?)',10,fid,'{}')
        with self.assertRaises(ShopError): self.s.purge_documents(2,10)
        self.s.purge_documents(1,10)
        self.assertEqual(self.d.one('SELECT count(*) n FROM profiles')['n'],0)
        self.assertEqual(self.s.user(10)['status'],'draft')

    def test_broadcast_owner_only_and_blocks_excluded(self):
        self.d.run('UPDATE users SET blocked=1 WHERE id=11')
        with self.assertRaises(ShopError): self.s.create_broadcast(2,{'kind':'text','text':'hi'})
        bid=self.s.create_broadcast(1,{'kind':'text','text':'hi'})
        targets={r['user_id'] for r in self.d.all('SELECT user_id FROM broadcast_targets WHERE broadcast_id=?',bid)}
        self.assertNotIn(11,targets)
        self.assertIn(10,targets)


class PersistenceTests(unittest.TestCase):
    def test_rejects_old_bot_database_without_altering_it(self):
        with tempfile.TemporaryDirectory() as temp:
            path=str(Path(temp)/'old.db')
            conn=sqlite3.connect(path)
            conn.execute('CREATE TABLE users(id INTEGER PRIMARY KEY,name TEXT,balance INTEGER)')
            conn.execute("INSERT INTO users VALUES(10,'قدیمی',123)")
            conn.commit()
            conn.close()
            with self.assertRaises(RuntimeError): DB(path)
            conn=sqlite3.connect(path)
            self.assertEqual(conn.execute('SELECT balance FROM users WHERE id=10').fetchone()[0],123)
            self.assertFalse(conn.execute("SELECT 1 FROM sqlite_master WHERE name='cart'").fetchone())
            conn.close()

    def test_restart_preserves_data_and_deactivated_admin(self):
        with tempfile.TemporaryDirectory() as temp:
            path=str(Path(temp)/'shop.db')
            d=DB(path)
            s=Shop(d,1,[2])
            s.touch(10,'مشتری')
            d.run('UPDATE users SET balance=500 WHERE id=10')
            d.run('UPDATE admins SET active=0 WHERE id=2')
            d.set('shop_name','فروشگاه من')
            d.close()
            d=DB(path)
            s=Shop(d,1,[2])
            self.assertFalse(s.staff(2))
            self.assertEqual(s.user(10)['balance'],500)
            self.assertEqual(d.setting('shop_name'),'فروشگاه من')
            d.close()

    def test_two_connections_competing_for_last_stock(self):
        with tempfile.TemporaryDirectory() as temp:
            path=str(Path(temp)/'shop.db')
            d=DB(path)
            s=Shop(d,1)
            d.set('store_open','1')
            cid=d.run("INSERT INTO categories(title) VALUES('test')").lastrowid
            pid=d.run("INSERT INTO products(category_id,title,price,payment,stock,active) VALUES(?,'last',10,'wallet',1,1)",cid).lastrowid
            for uid in (10,11):
                s.touch(uid)
                d.run("UPDATE users SET balance=100,status='approved' WHERE id=?",uid)
                s.add_cart(uid,pid,None,1,'wallet',{})
            d.close()
            barrier=threading.Barrier(2)
            results=[]
            def checkout(uid):
                conn=DB(path)
                shop=Shop(conn,1)
                barrier.wait(timeout=10)
                try:
                    shop.checkout(uid,str(uid))
                    results.append('ok')
                except ShopError: results.append('stock')
                finally: conn.close()
            threads=[threading.Thread(target=checkout,args=(uid,)) for uid in (10,11)]
            for t in threads: t.start()
            for t in threads: t.join(timeout=15)
            self.assertCountEqual(results,['ok','stock'])
            d=DB(path)
            self.assertEqual(d.one('SELECT stock FROM products')['stock'],0)
            self.assertEqual(d.one('SELECT sum(balance) n FROM users')['n'],190)
            d.close()


if __name__=='__main__': unittest.main()
