"""Local Shop — standalone Telegram storefront, single polling process on Railway."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re

from dotenv import load_dotenv
from telegram import BotCommand, ReplyKeyboardMarkup, Update
from telegram.error import BadRequest, Conflict, Forbidden, RetryAfter, TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from db import DB, now
from instance_lock import single_poller
from shop import Shop, ShopError
from ui import HOME, SUPPORT, UI, b, esc, send_payload

load_dotenv()
log=logging.getLogger('localshop')


def ids(raw):
    result=[]
    for token in re.split(r'[,;\s]+',raw.strip()):
        if token:
            value=int(token)
            if value<=0: raise ValueError('ADMIN_IDS must contain positive Telegram user IDs')
            result.append(value)
    return list(dict.fromkeys(result))


class Runtime:
    def __init__(self,shop):
        self.s,self.d=shop,shop.db
        self.ui=UI(shop)
        self.task=None
        self.payout_task=None
        self.report_task=None

    async def gate(self,u,ctx):
        if not u.effective_chat or u.effective_chat.type!='private' or not u.effective_user:
            return False
        person=u.effective_user
        start = re.fullmatch(r'/start(?:@\w+)?\s+ref_([0-9]{1,18})', u.message.text or '') if u.message else None
        self.s.touch(person.id,person.full_name,person.username,int(start[1]) if start else None)
        self.s.expire()
        query = u.callback_query
        checking = query and query.data == 'check_member'
        if query and not checking:
            try: await query.answer()
            except BadRequest: pass
        is_support=(u.callback_query and u.callback_query.data=='support') or (u.message and u.message.text==SUPPORT)
        if is_support: return True
        user=self.s.user(person.id)
        if user['blocked'] and person.id!=self.s.owner:
            if checking:
                await self.membership_feedback(query, '⛔ دسترسی شما مسدود شده است.')
            await self.ui.show(u,'⛔ دسترسی شما مسدود شده است. برای پیگیری با پشتیبانی تماس بگیرید.')
            return False
        if self.s.staff(person.id):
            if checking:
                await self.membership_feedback(query, 'خوش آمدید 👋', alert=False)
            return True
        missing=[]
        channels=self.d.all('SELECT * FROM channels')
        stamp=tuple(c['id'] for c in channels)
        home=(u.callback_query and u.callback_query.data=='home') or (u.message and u.message.text in (HOME,'منوی اصلی','/menu',self.fixed_title()))
        if home and ctx.user_data.get('joined')==stamp and now()-ctx.user_data.get('joined_at',0)<30:
            return True
        ctx.user_data.pop('joined',None)
        for channel in channels:
            try:
                member=await ctx.bot.get_chat_member(channel['id'],person.id)
                if member.status not in ('member','administrator','creator') and not (member.status=='restricted' and getattr(member,'is_member',False)):
                    missing.append(channel)
            except Exception:
                if checking:
                    await self.membership_feedback(query, '⚠️ بررسی عضویت فعلاً ممکن نیست. لطفاً دوباره تلاش کنید.')
                log.warning('membership check unavailable channel=%s',channel['id'])
                await self.ui.show(u,'⚠️ بررسی عضویت فعلاً ممکن نیست؛ با پشتیبانی تماس بگیرید یا دوباره امتحان کنید.',[[b('🔄 تلاش دوباره','check_member')]])
                return False
        if missing:
            from telegram import InlineKeyboardButton
            rows=[[InlineKeyboardButton('📢 '+c['title'],url=c['url'],style='success')] for c in missing]
            rows.append([b('✅ عضو شدم؛ بررسی کن','check_member')])
            prompt = '📢 برای استفاده از فروشگاه، ابتدا عضو کانال‌های زیر شوید.'
            if checking:
                count = str(len(missing)).translate(str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹'))
                prompt = f'⚠️ هنوز عضو {count} کانال نیستید. لطفاً در کانال‌های زیر عضو شوید و دوباره «عضو شدم» را بزنید.'
                await self.membership_feedback(query, prompt)
            await self.ui.show(u,prompt,rows)
            return False
        if checking:
            welcome = '✅ عضویت شما تأیید شد. به فروشگاه خوش آمدید! 🌷' if channels else 'به فروشگاه خوش آمدید! 🌷'
            await self.membership_feedback(query, welcome, alert=False)
        ctx.user_data.update(joined=stamp,joined_at=now())
        return True

    @staticmethod
    async def membership_feedback(query, text, alert=True):
        try:
            await query.answer(text=text, show_alert=alert)
        except TelegramError:
            # Slow channel checks can outlive Telegram's callback window.
            with contextlib.suppress(TelegramError):
                await query.message.reply_text(text)

    def fixed_title(self):
        from appearance import theme
        return theme(self.d).get('b:fixed',{}).get('title',HOME)

    async def handle(self,u:Update,ctx:ContextTypes.DEFAULT_TYPE):
        try:
            if not await self.gate(u,ctx): return
            if u.callback_query: return await self.ui.callback(u,ctx)
            text=u.effective_message.text or ''
            if text==SUPPORT:
                return await self.ui.support_prompt(u)
            if text in (HOME,'منوی اصلی',self.fixed_title(),'/menu'):
                return await self.ui.home(u,ctx)
            if re.fullmatch(r'/start(?:@\w+)?\s+\S+',text) or text in ('/start','/menu','/cancel') or re.fullmatch(r'/(start|menu|cancel)@\w+',text):
                await u.effective_message.reply_text('از منو استفاده کنید. در تمام مراحل می‌توانید به پشتیبانی مراجعه کنید.',reply_markup=ReplyKeyboardMarkup([[HOME]],resize_keyboard=True,is_persistent=True))
                return await self.ui.home(u,ctx)
            deep=re.fullmatch(r'/(case|order|deposit|stars|premium)_(\d+)(?:@\w+)?',text)
            if deep:
                kind,rid=deep[1],int(deep[2])
                if kind=='premium':
                    import premium
                    return await premium.view(self.ui,u,rid)
                if kind=='stars':
                    import stars
                    return await stars.view(self.ui,u,rid)
                if kind=='case': return await self.ui.case(u,rid)
                if kind=='order': return await self.ui.order(u,rid)
                return await self.ui.deposit_view(u,rid)
            return await self.ui.input(u,ctx)
        except ShopError as exc:
            await self.ui.show(u,'⚠️ '+esc(exc))
        except (Forbidden,BadRequest):
            log.warning('Telegram rejected an operation; uid=%s',u.effective_user.id if u.effective_user else None)
            if u.effective_message:
                with contextlib.suppress(Exception):
                    await self.ui.show(u,'⚠️ تلگرام این عملیات را نپذیرفت. نوع فایل، دسترسی ربات به کانال یا آیدی را بررسی کنید و دوباره تلاش کنید.')
        except Exception:
            # Do not log request objects, documents, gift codes, bank receipts or bot tokens.
            log.exception('Handler failed uid=%s',u.effective_user.id if u.effective_user else None)
            if u.effective_message:
                with contextlib.suppress(Exception):
                    await self.ui.show(u,'⚠️ انجام عملیات با مشکل مواجه شد. وضعیت سفارش را بررسی کنید و با پشتیبانی تماس بگیرید.')

    async def startup(self,app):
        import reports
        for row in self.d.all("SELECT seq FROM sales_reports WHERE state='sending'"):
            reports.uncertain(self.s,row['seq'])
        # A crash while sending cannot prove whether Telegram delivered the message.
        with self.d.tx():
            self.d.run("UPDATE deliveries SET status='uncertain' WHERE status='sending'")
            self.d.run("UPDATE notifications SET status='pending' WHERE status='sending'")
            self.d.run("UPDATE broadcast_targets SET status='failed' WHERE status='sending'")
            for row in self.d.all("SELECT id FROM deliveries WHERE status='uncertain'"):
                self.s.notify(self.s.owner,f'⚠️ وضعیت ارسال #{row["id"]} نامشخص است؛ از گزارش مالک، سفارش مربوطه را بررسی کنید.',f'uncertain-start:{row["id"]}')
        await app.bot.set_my_commands([BotCommand('start','منوی اصلی'),BotCommand('menu','نمایش منو'),BotCommand('cancel','خروج از مرحلهٔ جاری')])
        self.report_task=asyncio.create_task(reports.worker(self.s,app.bot),name="sales-reports")
        import payouts
        self.payout_task=asyncio.create_task(payouts.worker(self.s),name='ton-payouts')
        self.task=asyncio.create_task(self.worker(app.bot),name='shop-worker')

    async def stop(self,app):
        if self.report_task:
            self.report_task.cancel()
            with contextlib.suppress(asyncio.CancelledError): await self.report_task
        if self.payout_task:
            self.payout_task.cancel()
            with contextlib.suppress(asyncio.CancelledError): await self.payout_task
        if self.task:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError): await self.task

    async def shutdown(self,app):
        self.d.close()

    async def worker(self,bot):
        import json
        next_review_check = 0
        while True:
            try:
                self.s.expire()
                current = now()
                if current >= next_review_check:
                    next_review_check = current + 60
                    self.s.remind_reviews(current)
                delivery=self.d.one("SELECT d.*,l.order_id,o.user_id,l.title FROM deliveries d JOIN order_lines l ON l.id=d.line_id JOIN orders o ON o.id=l.order_id WHERE d.status='pending' AND o.status='paid' ORDER BY d.id LIMIT 1")
                if delivery:
                    did=delivery['id']
                    self.d.run("UPDATE deliveries SET status='sending' WHERE id=? AND status='pending'",did)
                    try:
                        msg=await send_payload(bot,delivery['user_id'],json.loads(delivery['payload']),prefix=f'🎁 تحویل سفارش #{delivery["order_id"]} — {delivery["title"]}')
                        self.s.delivery_sent(did,msg.message_id)
                    except RetryAfter as exc:
                        self.d.run("UPDATE deliveries SET status='pending' WHERE id=?",did)
                        delay=exc.retry_after.total_seconds() if hasattr(exc.retry_after,'total_seconds') else exc.retry_after
                        await asyncio.sleep(min(float(delay)+1,60))
                    except Exception:
                        self.d.run("UPDATE deliveries SET status='uncertain' WHERE id=?",did)
                        self.s.notify(self.s.owner,f'⚠️ ارسال #{did} سفارش #{delivery["order_id"]} نامشخص است. /order_{delivery["order_id"]}',f'uncertain:{did}')
                notice=self.d.one("SELECT * FROM notifications WHERE status='pending' AND next_attempt<=? ORDER BY id LIMIT 1",now())
                if notice:
                    self.d.run("UPDATE notifications SET status='sending' WHERE id=?",notice['id'])
                    try:
                        await bot.send_message(notice['recipient'],esc(notice['text']),parse_mode='HTML')
                        self.d.run("UPDATE notifications SET status='sent' WHERE id=?",notice['id'])
                    except Forbidden:
                        self.d.run("UPDATE notifications SET status='failed' WHERE id=?",notice['id'])
                    except Exception:
                        tries=notice['attempts']+1
                        self.d.run('UPDATE notifications SET status=?,attempts=?,next_attempt=? WHERE id=?', 'failed' if tries>=10 else 'pending',tries,now()+min(2**tries*5,3600),notice['id'])
                target=self.d.one("SELECT t.*,b.payload FROM broadcast_targets t JOIN broadcasts b ON b.id=t.broadcast_id JOIN users u ON u.id=t.user_id WHERE t.status='pending' AND u.blocked=0 ORDER BY t.broadcast_id,t.user_id LIMIT 1")
                if target:
                    bid,uid=target['broadcast_id'],target['user_id']
                    self.d.run("UPDATE broadcast_targets SET status='sending' WHERE broadcast_id=? AND user_id=?",bid,uid)
                    try:
                        await send_payload(bot,uid,json.loads(target['payload']))
                        self.d.run("UPDATE broadcast_targets SET status='sent' WHERE broadcast_id=? AND user_id=?",bid,uid)
                    except RetryAfter as exc:
                        self.d.run("UPDATE broadcast_targets SET status='pending' WHERE broadcast_id=? AND user_id=?",bid,uid)
                        delay=exc.retry_after.total_seconds() if hasattr(exc.retry_after,'total_seconds') else exc.retry_after
                        await asyncio.sleep(min(float(delay)+1,60))
                    except Exception:
                        self.d.run("UPDATE broadcast_targets SET status='failed' WHERE broadcast_id=? AND user_id=?",bid,uid)
                await asyncio.sleep(0.15 if delivery or notice or target else 3)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception('Background worker failed')
                await asyncio.sleep(3)


def build_app(token,shop,request=None):
    rt=Runtime(shop)
    from appearance import StyledBot
    kw=dict(request=request,get_updates_request=request) if request is not None else {}
    app=(Application.builder().bot(StyledBot(shop.db,token=token,**kw)).concurrent_updates(False)
         .post_init(rt.startup).post_stop(rt.stop).post_shutdown(rt.shutdown).build())
    app.bot_data['runtime']=rt
    app.add_handler(CallbackQueryHandler(rt.handle))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE,rt.handle))
    async def error(update,ctx):
        if isinstance(ctx.error,Conflict):
            log.error('Another process is polling with this Telegram token. Keep exactly one replica/service.')
        else:
            log.error('Telegram update processing error: %s',type(ctx.error).__name__)
    app.add_error_handler(error)
    return app


def main():
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.getLogger('httpcore').setLevel(logging.WARNING)
    token=os.getenv('TELEGRAM_BOT_TOKEN','').strip()
    owner=int(os.getenv('OWNER_ID','0') or '0')
    if not token or owner<=0:
        raise SystemExit('TELEGRAM_BOT_TOKEN و OWNER_ID را در Variables تنظیم کنید.')
    path=os.getenv('DB_PATH','data/localshop.db')
    if os.name=='posix': os.umask(0o077)
    with single_poller(path):
        db=DB(path)
        shop=Shop(db,owner,ids(os.getenv('ADMIN_IDS','')))
        shop.ensure_owner()
        build_app(token,shop).run_polling(allowed_updates=['message','callback_query'],drop_pending_updates=False)


if __name__=='__main__':
    main()
