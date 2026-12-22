"""Native mainnet TON wallet top-ups. No custody or signing keys."""
import os
from contextlib import nullcontext
import re
import secrets
import binascii
import base64
import hashlib
from urllib.parse import urlencode

import httpx
from telegram import InlineKeyboardButton
from db import now
from shop import ShopError, number

NANO = 10**9
SCHEMA = """CREATE TABLE IF NOT EXISTS ton_invoices(
 id INTEGER PRIMARY KEY, uid INTEGER NOT NULL REFERENCES users(id),
 toman INTEGER NOT NULL, rate INTEGER NOT NULL, nano INTEGER NOT NULL,
 address TEXT NOT NULL, memo TEXT NOT NULL UNIQUE,
 issued INTEGER NOT NULL, deadline INTEGER NOT NULL,
 txhash TEXT UNIQUE, paid_at INTEGER, checked INTEGER DEFAULT 0)"""


def raw(address):
    if not re.fullmatch(r'[A-Za-z0-9_-]{48}', address):
        raise ShopError('آدرس عمومی شبکه اصلی TON با پیشوند UQ یا EQ لازم است.')
    data = base64.urlsafe_b64decode(address)
    if (data[:2] not in (b'\x11\x00', b'\x51\x00') or
            binascii.crc_hqx(data[:-2], 0) != int.from_bytes(data[-2:], 'big')):
        raise ShopError('آدرس TON معتبر نیست یا مربوط به شبکه آزمایشی است.')
    return '0:' + data[2:-2].hex()


def amount(nano):
    return f'{nano//NANO}.{nano%NANO:09d}'.rstrip('0').rstrip('.')


def link(row):
    return 'https://app.tonkeeper.com/transfer/' + row['address'] + '?' + urlencode(
        {'amount': row['nano'], 'text': row['memo']})


def matches(row, tx):
    """Match the short UTF-8 comment by its exact ordinary, no-ref TON cell hash."""
    msg = tx.get('in_msg') or {}
    desc = tx.get('description') or {}
    body = bytes(4) + row['memo'].encode('ascii')
    digest = hashlib.sha256(bytes([0, len(body)*2])+body).digest()
    address = raw(row['address'])
    try:
        return (tx.get('emulated', False) is False and int(tx['mc_block_seqno']) > 0
                and desc['aborted'] is False and msg['bounced'] is False
                and bool(msg['source']) and tx['account'].lower() == address
                and msg['destination'].lower() == address
                and row['issued'] <= int(tx['now']) < row['deadline']
                and int(msg['value']) == row['nano']
                and base64.b64decode(msg['message_content']['hash'], altchars=b'-_', validate=True) == digest
                and len(base64.b64decode(tx['hash'], altchars=b'-_', validate=True)) == 32)
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


async def lookup(row):
    key = os.getenv('TONCENTER_API_KEY', '').strip()
    params = dict(account=row['address'], start_utime=row['issued'],
                  end_utime=row['deadline'], limit=100, sort='asc')
    async with httpx.AsyncClient(timeout=5, headers={'X-API-Key': key} if key else {}) as client:
        for offset in range(0, 1000, 100):
            res = await client.get('https://toncenter.com/api/v3/transactions',
                                   params=dict(params, offset=offset))
            res.raise_for_status()
            batch = res.json()['transactions']
            if not isinstance(batch, list):
                raise ValueError()
            for tx in batch:
                if matches(row, tx):
                    return tx
            if len(batch) < 100:
                return None
    raise ShopError('تعداد تراکنش‌ها زیاد است. برای بررسی با پشتیبانی تماس بگیرید.')


class Ton:
    def __init__(self, shop):
        self.s = shop
        self.db = shop.db
        self.db.run(SCHEMA)

    def config(self, live_rate=None):
        address = os.getenv('TON_ADDRESS', '').strip()
        raw(address)
        if self.db.setting('ton_mode')=='auto':
            if live_rate is None: return address,None
            rate=live_rate
        else:
            rate = number(self.db.setting('ton_rate', '0'))
        if not 1 <= rate <= 10**10:
            raise ShopError('نرخ شارژ TON فعال نیست.')
        return address, rate

    def issue(self, uid, toman, live_rate=None, product=False, exact=None):
        user = self.s.user(uid)
        if not user or user['blocked'] or user['status'] != 'approved':
            raise ShopError('ابتدا ثبت‌نام باید تأیید شود.')
        if not 1 <= toman <= 2**63-1 or (not product and exact is None and not 1000 <= toman <= 10**10):
            raise ShopError('مبلغ باید بین ۱۰۰۰ تا ۱۰ میلیارد تومان باشد.')
        addr, rate = self.config(live_rate)
        if live_rate is not None:rate=live_rate
        if rate is None: raise ShopError('نرخ بازار هنوز دریافت نشده است.')
        nano = exact if exact is not None else (toman*NANO+rate-1)//rate
        if nano >= 2**63:
            raise ShopError('مبلغ بسیار بزرگ است.')
        t = now()
        with (nullcontext() if self.db.conn.in_transaction else self.db.tx()):
            code = 1000000+secrets.randbelow(9000000)
            while self.db.one('SELECT 1 FROM ton_invoices WHERE id=?',code):
                code = 1000000+secrets.randbelow(9000000)
            memo = f'ST{code}'+secrets.token_hex(5).upper()
            self.db.run('INSERT INTO ton_invoices(id,uid,toman,rate,nano,address,memo,issued,deadline) VALUES(?,?,?,?,?,?,?,?,?)',
                        code,uid,toman,rate,nano,addr,memo,t,t+1800)
            return self.get(uid,code)

    def get(self,uid,code):
        row = self.db.one('SELECT * FROM ton_invoices WHERE uid=? AND id=?',uid,code)
        if not row:
            raise ShopError('فاکتور پیدا نشد.')
        return row

    def credit(self,uid,code,tx):
        with self.db.tx():
            row = self.get(uid,code)
            if row['txhash']:
                return row
            if not matches(row,tx):
                raise ShopError('تراکنش مطابق فاکتور نیست.')
            digest = base64.urlsafe_b64decode(tx['hash']).hex()
            if self.db.one('SELECT 1 FROM ton_invoices WHERE txhash=?',digest):
                raise ShopError('این واریز قبلاً ثبت شده است.')
            self.db.run('UPDATE ton_invoices SET txhash=?,paid_at=? WHERE id=?',digest,int(tx['now']),code)
            part=self.db.one('SELECT * FROM ton_parts WHERE code=?',code)
            if part:
                oid=part['oid']
                order=self.db.one('SELECT * FROM orders WHERE id=?',oid)
                if order['status'] in ('awaiting_receipt','review'):
                    self.db.run('UPDATE ton_parts SET received=1 WHERE oid=?',oid)
                    if not order['card_amount'] or part['bank_ok']:
                        self.db.run("UPDATE orders SET status='paid',reason='' WHERE id=?",oid)
                        import discounts
                        discounts.mark_used(self.db, oid)
                        self.s.queue_auto(oid)
                    self.s.alert(uid,f'✅ پرداخت TON سفارش /order_{oid}',f'ton-order:{oid}')
                    return self.get(uid,code)
            self.s.wallet(uid,row['toman'],f'ton:{code}',f'شارژ TON فاکتور {code}')
            self.s.alert(uid,f'✅ شارژ TON مشتری {uid}، فاکتور {code}، مبلغ {row["toman"]:,} تومان\n{digest}',f'ton:{code}')
            return self.get(uid,code)

    async def check(self,uid,code):
        import asyncio
        row = self.get(uid,code)
        if row['txhash']:
            return row
        if now()-row['checked'] < 10:
            raise ShopError('برای بررسی دوباره ۱۰ ثانیه صبر کنید.')
        self.db.run('UPDATE ton_invoices SET checked=? WHERE id=?',now(),code)
        try:
            tx = await asyncio.wait_for(lookup(row),timeout=7)
        except (ImportError, httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError):
            raise ShopError('بررسی شبکه فعلاً ممکن نیست. دوباره پرداخت نکنید. کمی بعد از کیف پول فاکتور را بررسی کنید.') from None
        return self.credit(uid,code,tx) if tx else row

    async def display(self,ui,u,row,checked=False):
        from ui import b
        code = row['id']
        left = row['deadline'] - now()
        title = f'💎 <b>فاکتور شارژ با TON</b>\nکد پیگیری <code>{code}</code>\nمبلغ شارژ {row["toman"]:,} تومان'
        rows = []
        part=self.db.one('SELECT t.*,o.status FROM ton_parts t JOIN orders o ON o.id=t.oid WHERE t.code=?',code)
        if part:
            title=f'💎 پرداخت سفارش #{part["oid"]} • شناسه {code}\nسهم TON معادل {row["toman"]:,} تومان'
            rows.append([b('📦 مشاهدهٔ سفارش',f'order:{part["oid"]}')])
            if part['status'] not in ('awaiting_receipt','review'):left=0
        if row['txhash'] and part and part['received'] and part['status']!='expired':
            title+=f'\n✅ پرداخت TON ثبت شد. وضعیت تحویل را در سفارش ببینید.\n<code>{row["txhash"]}</code>'
        elif row['txhash']:
            title += f'\n✅ واریز تأیید و کیف پول شارژ شد.\nشناسه تراکنش\n<code>{row["txhash"]}</code>'
        else:
            if checked:
                title += '\n\n🔎 هنوز واریز منطبق پیدا نشد. اگر پرداخت کرده‌اید دوباره واریز نکنید.'
            if left > 0 and (not part or part['status'] in ('awaiting_receipt','review')):
                title += (f'\n\n⏳ مهلت ۳۰ دقیقه • باقی‌مانده هنگام نمایش {left//60}:{left%60:02d}'
                          f'\nنرخ هر TON برابر {row["rate"]:,} تومان'
                          f'\n\n🌟 مبلغ دقیق به TON\n<code>{amount(row["nano"])}</code>'
                          f'\nممو (کامنت)\n<code>{row["memo"]}</code>'
                          f'\nشبکه اصلی TON • آدرس مقصد\n<code>{row["address"]}</code>'
                          '\n\nمبلغ و ممو باید دقیقاً مطابق فاکتور باشند. کارمزد را جدا بپردازید. فقط TON بفرستید.'
                          '\n\nTonkeeper مبلغ، ممو و آدرس را وارد می‌کند. قبل از تأیید هر سه را بررسی کنید.'
                          '\nپس از انتقال، Payment Check را بزنید.')
                rows.append([InlineKeyboardButton('💎 پرداخت با Tonkeeper',url=link(row),style='primary')])
            else:
                title += '\n⌛ مهلت تمام شد. واریز جدید انجام ندهید. واریز به‌موقع را همچنان می‌توانید بررسی کنید.'
            rows += [[b('🔎 Payment Check',f'ton_check:{code}','success')],[b('📖 راهنمای پرداخت ارزی',f'ton_help:{code}')]]
        rows.append([b('↩️ بازگشت به کیف پول' ,'wallet')])
        await ui.show(u,title,rows)
