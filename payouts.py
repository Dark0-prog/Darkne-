"""One submission per paid sale. Reconcile ambiguous outcomes by order_id only."""
import asyncio
import base64
import hashlib
import json
import os
import logging
from decimal import Decimal
import httpx
from db import now
from ton import amount,raw
from shop import ShopError

def configured():
    return all(os.getenv(k,'').strip() for k in ('CRYPTOMUS_MERCHANT_ID','CRYPTOMUS_PAYOUT_KEY'))

async def api(path, data):
    body=json.dumps(data,ensure_ascii=False,separators=(',',':')).encode()
    headers={'merchant':os.environ['CRYPTOMUS_MERCHANT_ID'].strip(),
             'sign':hashlib.md5(base64.b64encode(body)+os.environ['CRYPTOMUS_PAYOUT_KEY'].strip().encode()).hexdigest(),
             'Content-Type':'application/json'}
    async with httpx.AsyncClient(timeout=8) as client:
        response=await client.post('https://api.cryptomus.com/v1/payout'+path,content=body,headers=headers)
        response.raise_for_status()
        result=response.json()
        if result['state']!=0: raise ValueError()
        return result['result']

async def available(nano=None):
    rows=await api('/services',{})
    for r in rows:
        if r['currency'].upper()=='TON' and r['network'].upper()=='TON' and r['is_available'] is True:
            if nano is None:return True
            limit=r.get('limit') or {}
            value=Decimal(amount(nano))
            return (Decimal(limit.get('min_amount') or '0')<=value<=Decimal(limit.get('max_amount') or 'Infinity')
                    and nano%10==0)
    return False

def finish(shop,oid,txid,actor=None):
    db=shop.db
    with db.tx():
        row=db.one("SELECT s.*,o.user_id FROM ton_sales s JOIN orders o ON o.id=s.oid WHERE s.oid=? AND o.status='paid'",oid)
        if not row:raise ShopError('سفارش قابل تحویل نیست.')
        if actor is not None:
            shop.access(actor,row['user_id'])
            if db.one('SELECT 1 FROM wallet_activation WHERE oid=?',oid):shop.owner_only(actor)
            if actor==row['user_id'] and actor!=shop.owner:raise ShopError('تأیید سفارش خودتان مجاز نیست.')
            if row['state']!='manual' and not (actor==shop.owner and row['state']=='unknown'):
                raise ShopError('این سفارش در صف خودکار یا در حال بررسی است.')
        elif row['state'] not in ('submitted','unknown'):raise ShopError('وضعیت ارسال تغییر کرده است.')
        if db.one('SELECT 1 FROM ton_sales WHERE txid=?',txid):raise ShopError('شناسهٔ تراکنش تکراری است.')
        db.run("UPDATE ton_sales SET state='sent',txid=? WHERE oid=?",txid,oid)
        db.run("UPDATE orders SET status='completed' WHERE id=?",oid)
        import reports
        reports.enqueue(db,'order',oid)
        shop.audit(actor or 0,'ton_sent',oid,txid)
        shop.notify(row['user_id'],f'✅ ارسال {amount(row["nano"])} TON برای سفارش #{oid} ثبت شد.\n{txid}',f'ton-sent:{oid}')

def manual(shop,oid,reason):
    d=shop.db
    if not d.run("UPDATE ton_sales SET state='manual' WHERE oid=? AND state IN ('queued','submitted','unknown')",oid).rowcount:return
    uid=d.one('SELECT user_id FROM orders WHERE id=?',oid)['user_id']
    shop.alert(uid,f'تحویل دستی TON لازم است. {reason} /order_{oid}',f'manualsale:{oid}')

async def process(shop):
    d=shop.db
    row=d.one("""SELECT s.* FROM ton_sales s JOIN orders o ON o.id=s.oid
        WHERE o.status='paid' AND s.state IN ('queued','submitted','unknown') AND s.next_check<=?
        ORDER BY s.next_check,s.oid LIMIT 1""",now())
    if not row:return
    oid=row['oid']
    if row['state']=='queued':
        try:
            ok=configured() and d.setting('auto_send')=='1' and await available(row['nano'])
        except Exception:
            ok=False
        if not d.one("SELECT 1 FROM orders WHERE id=? AND status='paid'",oid):return
        customer=d.one('SELECT u.blocked,u.status FROM users u JOIN orders o ON u.id=o.user_id WHERE o.id=?',oid)
        if customer['blocked'] or customer['status']!='approved':
            manual(shop,oid,'وضعیت احراز هویت مشتری تغییر کرده است.')
            return
        if not ok or d.setting('auto_send')!='1':
            manual(shop,oid,'سرویس یا مبلغ قابل استفاده نیست.')
            return
        payload={'amount':amount(row['nano']),'currency':'TON','network':'TON','address':row['destination'],
                 'order_id':row['ref'],'is_subtract':True}
        if row['memo']:payload['memo']=row['memo']
        if not d.run("UPDATE ton_sales SET state='submitted',next_check=? WHERE oid=? AND state='queued'",now()+20,oid).rowcount:return
        path=''
    else:
        payload={'order_id':row['ref']}
        path='/info'
    try:
        answer=await api(path,payload)
        if (answer['order_id']!=row['ref'] or answer['currency'].upper()!='TON'
            or answer['network'].upper()!='TON' or raw(answer['address'])!=raw(row['destination'])
            or Decimal(answer['amount'])!=Decimal(amount(row['nano']))
            or (answer.get('payer_amount') and Decimal(answer['payer_amount'])!=Decimal(amount(row['nano'])))
            or (answer.get('memo') is not None and answer['memo']!=row['memo'])):
            raise ValueError()
        if answer['is_final'] is True and answer['status']=='paid' and answer.get('txid'):
            finish(shop,oid,answer['txid'])
            return
        if answer['is_final'] is True and answer['status'] in ('fail','cancel','system_fail'):
            manual(shop,oid,'سرویس شکست نهایی را اعلام کرد.')
            return
        if row['attempts']>=20:raise ValueError()
        d.run("UPDATE ton_sales SET next_check=?,attempts=attempts+1 WHERE oid=? AND state IN ('submitted','unknown')",now()+30,oid)
    except Exception:
        d.run("UPDATE ton_sales SET state='unknown',next_check=? WHERE oid=? AND state IN ('submitted','unknown')",now()+120,oid)
        shop.notify(shop.owner,f'⚠️ وضعیت ارسال نامشخص است. ارسال مجدد نکنید. پنل سرویس را بررسی کنید. {row["ref"]} /order_{oid}',f'unknownsale:{oid}')

async def worker(shop):
    while True:
        try:await process(shop)
        except Exception as exc:logging.error('Payout worker: %s',type(exc).__name__)
        await asyncio.sleep(4)
