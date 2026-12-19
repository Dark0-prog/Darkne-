import unittest
from types import SimpleNamespace
from db import DB
from shop import Shop, ShopError
import premium

class PremiumCore(unittest.TestCase):
    def setUp(self):
        self.d=DB(':memory:'); self.s=Shop(self.d,1)
        self.s.touch(10,'Customer','customer'); self.s.touch(1,'Owner')
        self.d.run("UPDATE users SET status='approved',balance=1000 WHERE id=10")
        self.d.set('store_open',1); self.d.set('premium_active',1)
        for n in premium.PLANS:self.d.set('premium_price_'+str(n),n*10)
        self.ui=SimpleNamespace(d=self.d,s=self.s)
    def tearDown(self):self.d.conn.close()
    def test_plans(self):
        for n in premium.PLANS:self.assertEqual(premium.cost(n,premium.price(self.d,n)),n*10)
        with self.assertRaises(ShopError):premium.quantity(2)
    def test_direct(self):
        self.assertEqual(premium.submit(self.ui,10,None,dict(qty=12,unit=120,gift='@friend')),120)
        self.assertEqual(self.s.user(10)['balance'],880)
        self.assertEqual(self.d.one('SELECT paid FROM premium_charges')[0],120)
    def test_cart_and_replay(self):
        self.d.run('INSERT INTO premium_requests(uid,qty) VALUES(10,3)')
        self.d.run('INSERT INTO star_requests(uid,qty) VALUES(10,50)')
        self.assertEqual(self.s.cart_size(10),2)
        key=premium.signature(premium.drafts(self.d,10),premium.prices(self.d))
        self.d.set('premium_price_3',40)
        with self.assertRaises(ShopError):premium.submit(self.ui,10,key)
        key=premium.signature(premium.drafts(self.d,10),premium.prices(self.d))
        self.assertEqual(premium.submit(self.ui,10,key),40)
        with self.assertRaises(ShopError):premium.submit(self.ui,10,key)
        self.assertEqual(self.s.cart_size(10),1)
    def test_disabled_and_insufficient(self):
        self.d.set('premium_price_1',0)
        with self.assertRaises(ShopError):premium.submit(self.ui,10,None,dict(qty=1,unit=0,gift=''))
        self.d.set('premium_price_1',2000)
        with self.assertRaises(ShopError):premium.submit(self.ui,10,None,dict(qty=1,unit=2000,gift=''))
        self.assertFalse(self.d.one('SELECT * FROM premium_requests'))
        self.assertEqual(self.s.user(10)['balance'],1000)
