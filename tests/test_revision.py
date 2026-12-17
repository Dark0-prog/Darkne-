import unittest
from unittest.mock import AsyncMock, patch, MagicMock
from telegram import InlineKeyboardButton
from db import DB, now
from shop import Shop
from appearance import decorate
import rates

class Revision(unittest.IsolatedAsyncioTestCase):
    async def test_source_failover(self):
        with patch('rates.wallex',AsyncMock(side_effect=TimeoutError)), patch('rates.nobitex',AsyncMock(return_value=(230000,now(),'TONIRT'))):
            self.assertEqual((await rates.market())[0],230000)

    async def test_fresh_rials(self):
        with patch('rates.httpx.AsyncClient') as client:
            response=MagicMock()
            response.json.return_value={'status':'ok','trades':[{'time':now()*1000,'price':'2268000'}]}
            client.return_value.__aenter__.return_value.get=AsyncMock(return_value=response)
            self.assertEqual((await rates.nobitex())[0],226800)
            response.json.return_value['trades'][0]['time']-=600000
            with self.assertRaises(ValueError):await rates.nobitex()

    def test_titles(self):
        x=decorate(InlineKeyboardButton('🛍 فروشگاه',callback_data='browse:0'),{'b:browse:0':{'title':'ویترین','id':'123'}})
        self.assertEqual((x.text,x.icon_custom_emoji_id,x.callback_data),('ویترین','123','browse:0'))

    def test_parallel_orders(self):
        db=DB(':memory:')
        self.addCleanup(db.close)
        shop=Shop(db,1)
        shop.touch(10)
        db.run("UPDATE users SET status='approved'")
        db.set('store_open','1')
        db.set('card_number','1')
        db.run("INSERT INTO categories(title) VALUES('group')")
        db.run("INSERT INTO products(category_id,title,price,stock,active) VALUES(1,'item',10,3,1)")
        t=now()
        for i in range(2):
            shop.add_cart(10,1,None,1,'card',{})
            shop.checkout(10,str(i),timestamp=t+i*100)
        shop.expire(t+600)
        self.assertEqual([x['status'] for x in db.all('SELECT * FROM orders ORDER BY id')],['expired','awaiting_receipt'])
        self.assertEqual(db.one('SELECT stock FROM products')['stock'],2)
