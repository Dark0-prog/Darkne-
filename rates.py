"""Public market data only. Integer toman, fail closed when no fresh quote exists."""
import asyncio
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import httpx
from db import now
from shop import ShopError

def latest(data, symbol):
    if data['success'] is not True:
        raise ValueError()
    trades = []
    for trade in data['result']['latestTrades']:
        if trade['symbol'] != symbol:
            continue
        stamp = datetime.fromisoformat(trade['timestamp'])
        if stamp.tzinfo is None:
            continue
        price = Decimal(str(trade['price']))
        if price.is_finite() and 0 < price <= 10**10:
            trades.append((int(stamp.timestamp()),price))
    t,p = max(trades,key=lambda item:item[0])
    if not 0 <= now()-t <= 300:
        raise ValueError()
    return t,p

async def fetch(client, symbol):
    resp = await client.get('https://api.wallex.ir/v1/trades',params={'symbol':symbol})
    resp.raise_for_status()
    return latest(resp.json(),symbol)

ERRORS=(ImportError,ValueError,TypeError,KeyError,OverflowError,InvalidOperation,httpx.HTTPError,TimeoutError)

async def market():
    async with httpx.AsyncClient(timeout=3) as client:
        try:
            t,price = await fetch(client,'TONTMN')
            source='TONTMN'
        except ERRORS:
            (t,a),(u,b)=await asyncio.gather(fetch(client,'TONUSDT'),fetch(client,'USDTTMN'))
            t,price,source=min(t,u),a*b,'TONUSDT × USDTTMN'
    rate=int(price.to_integral_value(rounding=ROUND_HALF_UP))
    if not 1<=rate<=10**10 or not 0<=now()-t<=300:
        raise ValueError()
    return rate,t,source

async def quote(db, force=False):
    if not force and 0<=now()-int(db.setting('last_fetch','0'))<60 and 0<=now()-int(db.setting('market_time','0'))<=300:
        return int(db.setting('market_rate')),db.setting('market_source')
    try:
        rate,t,source=await asyncio.wait_for(market(),7)
    except ERRORS:
        raise ShopError('نرخ تازهٔ TON از والکس دریافت نشد. فاکتور جدید صادر نشد. کمی بعد دوباره تلاش کنید یا با پشتیبانی تماس بگیرید.') from None
    with db.tx():
        for key,value in [('last_fetch',now()),('market_time',t),('market_rate',rate),('market_source',source)]:
            db.set(key,value)
    return rate,source
