"""Private sales feed. Enqueue inside the transaction that completes a sale."""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from html import escape

import jdatetime
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError

from db import now
from shop import ShopError


def enqueue(d, kind, rid):
    if d.setting('sales_enabled') != '1' or not d.setting('sales_channel'):
        return
    if kind == 'order':
        row = d.one("SELECT * FROM orders WHERE id=? AND status='completed'", rid)
        if not row:
            return
        uid = row['user_id']
        sale = d.one('SELECT nano FROM ton_sales WHERE oid=?', rid)
        if sale:
            from ton import amount
            activation = d.one('SELECT 1 FROM wallet_activation WHERE oid=?', rid)
            label = 'فعال‌سازی ولت' if activation else 'خرید TON'
            items = [f"{label} • {amount(sale['nano'])} TON"]
        else:
            lines = d.all('SELECT title,qty FROM order_lines WHERE order_id=? ORDER BY id', rid)
            items = [f"{' '.join(x['title'].split())[:100]} × {x['qty']}" for x in lines]
        part = d.one('SELECT total FROM ton_parts WHERE oid=?', rid)
        payments = [('کیف پول', row['wallet_amount']), ('کارت', row['card_amount']),
                    ('TON', part['total'] if part else 0)]
        total = sum(v for _, v in payments)
        method = ' + '.join(k for k, v in payments if v) or 'رایگان'
        title = 'سفارش'
    elif kind in ('star', 'premium'):
        row = d.one(f"""SELECT r.uid,r.qty,c.paid FROM {kind}_requests r
                        LEFT JOIN {kind}_charges c ON r.id=c.rid
                        WHERE r.id=? AND r.status='done'""", rid)
        if not row:
            return
        uid, qty, total = row
        title = 'استارز' if kind == 'star' else 'پریمیوم'
        items = [f'{qty:,} استارز' if kind == 'star' else f'پریمیوم {qty} ماهه']
        method = 'کیف پول' if total is not None else 'ثبت نشده'
    else:
        raise ValueError(kind)
    customer = d.one('SELECT name,username FROM users WHERE id=?', uid)
    name = ' '.join(customer['name'].split()) or 'بدون نام'
    username = '@' + customer['username'] if customer['username'] else 'بدون نام کاربری'
    local = datetime.fromtimestamp(now(), timezone(timedelta(hours=3, minutes=30)))
    stamp = jdatetime.datetime.fromgregorian(datetime=local).strftime('%Y/%m/%d • %H:%M:%S')
    price = f'{total:,} تومان' if total is not None else 'ثبت نشده'
    discount_note = ''
    if kind == 'order' and row['discount_amount']:
        discount_note = (f'\n🏷 قیمت قبل از تخفیف: {row["subtotal"]:,} تومان'
                        f'\n🎟 کد تخفیف {row["discount_code"]}: {row["discount_amount"]:,} تومان')
    text = (f'✅ فروش تکمیل شد | {title} #{rid}\n👤 {name} • {username}\n\n'
            + '\n'.join('▫️ ' + item for item in items)
            + discount_note
            + f'\n\n💰 مبلغ واقعی پرداخت‌شده: {price}\n💳 پرداخت‌: {method}\n🗓 {stamp} به وقت تهران')
    d.run('INSERT OR IGNORE INTO sales_reports(kind,rid,body) VALUES(?,?,?)', kind, rid, text)


def uncertain(shop, seq):
    shop.db.run("UPDATE sales_reports SET state='uncertain' WHERE seq=?", seq)
    shop.notify(shop.owner, f'⚠️ ارسال گزارش فروش {seq} نامشخص است. کانال و پنل گزارش فروش را بررسی کنید.',
                f'sales-unknown:{seq}:{now()}')


async def send_next(shop, bot):
    d = shop.db
    if d.setting('sales_enabled') != '1':
        return
    row = d.one('SELECT * FROM sales_reports ORDER BY seq LIMIT 1')
    if not row or row['state'] != 'pending' or row['retry_at'] > now():
        return
    seq = row['seq']
    cid = int(d.setting('sales_channel'))
    try:
        await verify(bot, cid, shop.owner)
    except ShopError:
        d.run("UPDATE sales_reports SET retry_at=? WHERE seq=?", now()+120, seq)
        shop.notify(shop.owner, '⚠️ کانال گزارش فروش یا دسترسی آن تأیید نشد. پنل را بررسی کنید.',
                    f'sales-verify:{seq}:{cid}')
        return
    if d.setting('sales_enabled') != '1' or d.setting('sales_channel') != str(cid):
        return
    if not d.run("UPDATE sales_reports SET state='sending' WHERE seq=? AND state='pending'", seq).rowcount:
        return
    try:
        await bot.send_message(cid, row['body'], disable_web_page_preview=True)
    except RetryAfter as exc:
        delay = exc.retry_after
        seconds = delay.total_seconds() if hasattr(delay, 'total_seconds') else delay
        d.run("UPDATE sales_reports SET state='pending',retry_at=? WHERE seq=?", now()+int(seconds)+1, seq)
    except (Forbidden, BadRequest):
        d.run("UPDATE sales_reports SET state='pending',retry_at=? WHERE seq=?", now()+120, seq)
        shop.notify(shop.owner, '⚠️ گزارش فروش ارسال نشد. دسترسی ارسال پست در کانال را بررسی کنید.',
                    f'sales-denied:{seq}:{cid}')
    except Exception:
        uncertain(shop, seq)
    else:
        d.run('DELETE FROM sales_reports WHERE seq=?', seq)


async def worker(shop, bot):
    while True:
        try:
            await send_next(shop, bot)
        except Exception:
            logging.exception('Sales report worker failed')
        await asyncio.sleep(2)


async def verify(bot, cid, owner):
    try:
        chat = await bot.get_chat(cid)
        if chat.type != 'channel' or chat.username:
            raise ShopError('برای حفظ اطلاعات مشتری، یک کانال خصوصی انتخاب کنید.')
        member = await bot.get_chat_member(chat.id, bot.id)
        if member.status != 'administrator' or not member.can_post_messages:
            raise ShopError('ربات را با اجازهٔ ارسال پست، ادمین کانال کنید.')
        if (await bot.get_chat_member(chat.id, owner)).status != 'creator':
            raise ShopError('باید مالک کانال باشید.')
        return chat
    except TelegramError as exc:
        raise ShopError('بررسی کانال ممکن نشد. شناسه و دسترسی ربات را بررسی کنید.') from exc


async def panel(ui, u, ctx, action, args=()):
    from ui import b
    uid = u.effective_user.id
    ui.s.owner_only(uid)
    d = ui.d
    ctx.user_data.pop('flow', None)
    cid = d.setting('sales_channel')
    note = ''
    if action == 'sales_set':
        return await ui.ask(u, ctx, 'ربات را در کانال خصوصی خودتان با اجازهٔ ارسال پست ادمین کنید. سپس یک پست از کانال فوروارد کنید یا شناسهٔ عددی آن را با ‎-100 بفرستید. تغییر کانال، ارسال را متوقف می‌کند. پس از فعال‌سازی، صف قبلی هم به مقصد جدید می‌رود.', {'type':'sales_input'})
    if action == 'sales_off':
        d.set('sales_enabled', 0)
    if action in ('sales_on','sales_check','sales_test'):
        if not cid or list(args) != [cid]:
            raise ShopError('صفحهٔ تنظیمات کانال را دوباره باز کنید.')
        await verify(ctx.bot, int(cid), uid)
        if action == 'sales_test':
            await ctx.bot.send_message(int(cid), '✅ پیام آزمایشی کانال گزارش فروش')
            note = 'پیام آزمایشی ارسال شد.'
        elif action == 'sales_on':
            d.set('sales_enabled', 1)
        else:
            note = '✅ دسترسی ارسال پست تأیید شد.'
    if action in ('sales_retry','sales_sent'):
        seq = int(args[0])
        if action == 'sales_retry':
            d.run("UPDATE sales_reports SET state='pending' WHERE seq=? AND state='uncertain'",seq)
        else:
            d.run("DELETE FROM sales_reports WHERE seq=? AND state='uncertain'",seq)
    active = d.setting('sales_enabled') == '1'
    count = d.one('SELECT count(*) FROM sales_reports')[0]
    title = escape(d.setting('sales_title','تنظیم نشده'))
    status = 'فعال' if active else 'خاموش'
    text = (f'📊 کانال گزارش فروش\n{title} {cid}\nوضعیت‌: {status} | صف ارسال‌: {count}\n'
            'فقط خریدهای تکمیل‌شده هنگام فعال بودن ثبت می‌شوند. خاموش کردن، ارسال صف را هم متوقف می‌کند. '
            'نام و نام کاربری خریدار در پست درج می‌شود. کانال را خصوصی نگه دارید.\n' + note)
    rows = [[b('تغییر کانال' if cid else 'تنظیم کانال','sales_set')]]
    if cid:
        rows += [[b('غیرفعال کردن','sales_off') if active else b('فعال کردن','sales_on:'+cid)],
                 [b('بررسی دسترسی','sales_check:'+cid),b('پیام آزمایشی','sales_test:'+cid)]]
    head = d.one('SELECT * FROM sales_reports ORDER BY seq LIMIT 1')
    if head and head['state']=='uncertain':
        text += '\n⚠️ ابتدا کانال را برای این گزارش بررسی کنید.\n' + escape(head['body'])
        rows += [[b('قبلاً منتشر شده',f"sales_sent:{head['seq']}"),b('ارسال مجدد',f"sales_retry:{head['seq']}")]]
    rows.append([b('پنل مالک','owner')])
    await ui.show(u,text,rows)


async def configure(ui,u,ctx,text):
    uid = u.effective_user.id
    ui.s.owner_only(uid)
    origin = getattr(u.effective_message,'forward_origin',None)
    channel = getattr(origin,'chat',None)
    if channel:
        cid = channel.id
    elif text.startswith('-100') and text[1:].isdecimal() and len(text)<=20:
        cid = int(text)
    else:
        raise ShopError('شناسهٔ عددی کانال یا پست فورواردشده از کانال را بفرستید.')
    chat = await verify(ctx.bot,cid,uid)
    d = ui.d
    with d.tx():
        if d.one("SELECT 1 FROM sales_reports WHERE state!='pending'"):
            raise ShopError('ابتدا وضعیت ارسال فعلی را در پنل گزارش فروش بررسی کنید.')
        d.set('sales_enabled',0)
        d.set('sales_channel',chat.id)
        d.set('sales_title',chat.title or str(chat.id))
    await panel(ui,u,ctx,'sales')
