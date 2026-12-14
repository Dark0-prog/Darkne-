from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bot import Runtime
from db import DB
from instance_lock import single_poller
from shop import Shop, ShopError


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.d=DB(':memory:')
        self.s=Shop(self.d,1)
        self.s.touch(10,'مشتری')
        self.d.run("UPDATE users SET status='approved',balance=1000 WHERE id=10")
        self.d.set('store_open','1')
        cid=self.d.run("INSERT INTO categories(title) VALUES('دسته')").lastrowid
        self.pid=self.d.run("INSERT INTO products(category_id,title,price,payment,delivery,active) VALUES(?,'کد',100,'wallet','auto',1)",cid).lastrowid
        self.s.add_inventory(1,self.pid,None,{'kind':'text','text':'CODE'})
        self.s.add_cart(10,self.pid,None,1,'wallet',{})
        self.oid=self.s.checkout(10,'key')
        self.rt=Runtime(self.s)

    async def asyncTearDown(self): self.d.close()

    async def cycle(self,bot):
        with patch('bot.asyncio.sleep',side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError): await self.rt.worker(bot)

    async def test_auto_delivery_marks_code_and_order_completed(self):
        bot=SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=7)))
        await self.cycle(bot)
        self.assertEqual(self.d.one('SELECT status FROM deliveries')['status'],'sent')
        self.assertEqual(self.d.one('SELECT status FROM inventory')['status'],'delivered')
        self.assertEqual(self.d.one('SELECT status FROM orders')['status'],'completed')
        self.assertIn('CODE',bot.send_message.call_args_list[0].args[1])

    async def test_uncertain_send_does_not_repeat_or_refund(self):
        bot=SimpleNamespace(send_message=AsyncMock(side_effect=TimeoutError('uncertain')))
        await self.cycle(bot)
        self.assertEqual(self.d.one('SELECT status FROM deliveries')['status'],'uncertain')
        self.assertEqual(self.d.one('SELECT status FROM inventory')['status'],'reserved')
        before=bot.send_message.call_count
        await self.cycle(bot)
        # Notification retries are separate; no delivery with the gift code is reattempted.
        attempts=[call for call in bot.send_message.call_args_list if len(call.args)>1 and 'CODE' in call.args[1]]
        self.assertEqual(len(attempts),1)
        with self.assertRaises(ShopError): self.s.refund(1,self.oid,'wallet',100,'x')

    async def test_shutdown_interruption_requires_review_on_restart(self):
        self.d.run("UPDATE deliveries SET status='sending'")
        app=SimpleNamespace(bot=SimpleNamespace(set_my_commands=AsyncMock()))
        # Avoid executing the background loop; inspect restart reconciliation.
        with patch('bot.asyncio.create_task',side_effect=lambda coro,**kwargs: (coro.close(),None)[1]):
            await self.rt.startup(app)
        self.assertEqual(self.d.one('SELECT status FROM deliveries')['status'],'uncertain')
        self.assertTrue(self.d.one("SELECT 1 FROM notifications WHERE event_key LIKE 'uncertain-start:%'"))

    async def test_owner_can_refund_reviewed_transfer_without_triggering_delivery(self):
        # Separate card order, not the already-paid wallet order.
        self.d.run("UPDATE products SET payment='card',delivery='manual' WHERE id=?",self.pid)
        self.d.set('card_number','6037990000000000')
        self.s.add_cart(10,self.pid,None,1,'card',{})
        oid=self.s.checkout(10,'card')
        self.s.submit_order_receipt(10,oid,{'kind':'photo','file_id':'f','unique_id':'receipt'})
        self.s.refund(1,oid,'bank',100,'واریز بررسی و خارج از ربات برگشت داده شد')
        self.assertEqual(self.d.one('SELECT status FROM orders WHERE id=?',oid)['status'],'refunded')
        self.assertFalse(self.d.one('SELECT 1 FROM deliveries d JOIN order_lines l ON l.id=d.line_id WHERE l.order_id=?',oid))


class DeploymentTests(unittest.TestCase):
    def test_only_one_poller_can_use_volume(self):
        with tempfile.TemporaryDirectory() as temp:
            path=str(Path(temp)/'shop.db')
            code='import sys\nfrom instance_lock import single_poller\nwith single_poller(sys.argv[1]): pass'
            with single_poller(path):
                process=subprocess.run([sys.executable,'-c',code,path],capture_output=True,text=True)
                self.assertNotEqual(process.returncode,0)
            process=subprocess.run([sys.executable,'-c',code,path],capture_output=True,text=True)
            self.assertEqual(process.returncode,0,process.stderr)

    def test_single_replica_no_overlap(self):
        with open('railway.toml','rb') as f: settings=tomllib.load(f)['deploy']
        self.assertEqual(settings['numReplicas'],1)
        self.assertEqual(settings['overlapSeconds'],0)
        self.assertEqual(settings['startCommand'],'python bot.py')


if __name__=='__main__': unittest.main()
