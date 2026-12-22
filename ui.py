"""Persian Telegram interface: customer storefront, operational staff and owner setup."""
from __future__ import annotations

import exchange
import stars
import premium
import richtext
from ton import amount as ton_amount, NANO
import html
import io
import json
import logging
import re
import secrets
import sqlite3

from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from db import dumps, now
from shop import ShopError, number, receipt_deadline

log = logging.getLogger(__name__)
HOME = '🏠 منوی اصلی'
SUPPORT = '💬 پشتیبانی'
PAYMENTS = {'ton':'فقط TON','inherit':'پیروی از دستهٔ بالاتر', 'card':'فقط کارت‌به‌کارت', 'wallet':'فقط کیف پول', 'choice':'انتخاب مشتری'}
STATUS = {'draft':'ثبت‌نام تکمیل نشده', 'pending':'در انتظار بررسی', 'approved':'تأییدشده', 'rejected':'نیازمند اصلاح',
          'awaiting_receipt':'منتظر پرداخت', 'review':'بررسی رسید', 'paid':'آمادهٔ تحویل', 'completed':'تحویل کامل',
          'expired':'مهلت تمام شده', 'refunded':'بسته/تسویه‌شده', 'cancelled':'لغوشده'}
KINDS = {'text':'متن', 'number':'عدد', 'phone':'اشتراک شمارهٔ تلگرام', 'photo':'عکس', 'document':'فایل', 'national':'کد ملی'}
INVENTORY_STATUS={'available':'آماده','reserved':'رزروشده','delivered':'تحویل‌شده','retired':'خارج از فروش'}
OUTCOME={'pending':'منتظر بررسی','approved':'تأییدشده','rejected':'ردشده','late':'دیرهنگام','sent':'ارسال‌شده','sending':'در حال ارسال','failed':'ناموفق'}
ACTION_LABELS={'assign':'واگذاری پرونده','profile_approved':'تأیید ثبت‌نام','profile_rejected':'رد ثبت‌نام',
               'approve_order':'تأیید پرداخت سفارش','reject_receipt':'رد رسید سفارش','deposit_approved':'تأیید شارژ','deposit_rejected':'رد شارژ',
               'inventory_add':'افزودن موجودی خودکار','manual_delivery':'تحویل دستی','refund_wallet':'بازپرداخت کیف پول','refund_bank':'ثبت بازپرداخت بانکی',
               'wallet_adjust':'اصلاح کیف پول','purge_profile':'پاک‌کردن مدارک','broadcast':'پیام همگانی','backup':'دریافت بکاپ',
               'admin_toggle':'تغییر وضعیت ادمین','admin_add':'افزودن ادمین','block_toggle':'تغییر مسدودی','activate_product':'فعال‌سازی محصول',
               'delivery_resolve':'تعیین تکلیف ارسال'}
for _table,_label in {'categories':'دسته','products':'محصول','variants':'گزینهٔ محصول','fields':'سؤال فرم'}.items():
    ACTION_LABELS['edit_'+_table]='ویرایش '+_label
    ACTION_LABELS['toggle_'+_table]='تغییر وضعیت '+_label
EDIT_LABELS = {'title':'عنوان','label':'عنوان سؤال','description':'توضیحات','photo':'عکس','price':'قیمت به تومان',
               'display_price':'عنوان نمایشی قیمت','stock':'موجودی','position':'ترتیب نمایش','parent_id':'دستهٔ بالاتر','category_id':'دستهٔ محصول'}


def esc(value):
    return html.escape(str(value))


def money(value):
    return f'{value:,} تومان'


def b(label, data, color='primary'):
    return Button(label[:60], callback_data=data, style=color)


def chunks(items, size=2):
    return [items[i:i+size] for i in range(0,len(items),size)]


def payload(message):
    if message.photo:
        f = message.photo[-1]
        return {'kind':'photo', 'file_id':f.file_id, 'unique_id':f.file_unique_id, 'text':message.caption or ''}
    if message.document:
        f = message.document
        return {'kind':'document', 'file_id':f.file_id, 'unique_id':f.file_unique_id, 'text':message.caption or ''}
    if message.text:
        return {'kind':'text', 'text':message.text}
    raise ShopError('لطفاً متن، عکس یا فایل بفرستید.')


async def send_payload(bot, chat_id, data, prefix=''):
    text = data.get('text','')
    if data.get('custom'):
        from telegram import MessageEntity
        from telegram.error import BadRequest
        if prefix: await bot.send_message(chat_id,prefix)
        entities=[MessageEntity.de_json(e,bot) for e in data['custom']]
        try:
            if data['kind']=='text': return await bot.send_message(chat_id,text,entities=entities)
            send=bot.send_photo if data['kind']=='photo' else bot.send_document
            return await send(chat_id,data['file_id'],caption=text,caption_entities=entities)
        except BadRequest:
            prefix=''
    if data['kind'] == 'text':
        combined=(prefix+'\n'+text).strip()
        return await bot.send_message(chat_id, combined if len(combined)<=4096 else text)
    caption = (prefix+'\n'+text).strip()
    # Telegram media captions are shorter than ordinary messages.
    if len(caption)>1024:
        caption=text
    if len(caption)>1024: raise ShopError('کپشن عکس/فایل باید حداکثر ۱۰۲۴ نویسه باشد.')
    if data['kind'] == 'photo':
        return await bot.send_photo(chat_id, data['file_id'], caption=caption or None)
    return await bot.send_document(chat_id, data['file_id'], caption=caption or None)


class UI:
    def __init__(self, shop):
        from ton import Ton
        self.ton = Ton(shop)
        self.s = shop
        self.d = shop.db

    def support_name(self, uid):
        value = self.s.support(uid).strip().lstrip('@')
        if value.isascii() and value.isdigit() and len(value)<=16:
            contact = self.s.user(int(value))
            value = contact['username'] if contact else ''
        if re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{3,31}',value):
            return value
        return ''

    async def support_prompt(self,u):
        name=self.support_name(u.effective_user.id)
        if name:
            text=f'برای گفت‌وگو با @{name} دکمهٔ سبز پشتیبانی را بزنید.'
        else:
            text='نام کاربری عمومی پشتیبان در دسترس نیست.'
            if u.effective_user.id==self.s.owner:
                text+=' در پنل مالک ← تنظیمات فروشگاه، نام کاربری عمومی پشتیبان را جایگزین شناسهٔ عددی کنید.'
        return await self.show(u,text,support_missing=not name)

    async def show(self, u, text, rows=None, photo=None, support_missing=False, compact=False):
        rows = list(rows or [])
        if not compact: rows = [part for row in rows for part in ([[button] for button in row] if len(row)>1 and sum(len(button.text) for button in row)>36 else [row])]
        uid = u.effective_user.id
        support = self.support_name(uid)
        foot = [b(HOME,'home')]
        if support:
            foot.append(Button(SUPPORT,url='https://t.me/'+support,style='success'))
        elif not support_missing:
            foot.append(b(SUPPORT,'support','success'))
        rows.append(foot)
        markup = InlineKeyboardMarkup(rows)
        # Split on whole lines to preserve escaped HTML and avoid Telegram's message limit.
        if len(text)>3900:
            pages=[]
            current=''
            for line in text.splitlines(keepends=True):
                if len(current)+len(line)>3900 and current:
                    pages.append(current)
                    current=''
                current+=line
            if current: pages.append(current)
            for page in pages[:-1]:
                await u.effective_message.reply_text(page,parse_mode='HTML',disable_web_page_preview=True)
            text=pages[-1]
        if photo:
            if len(text) > 1000:
                await u.effective_message.reply_photo(photo)
            else:
                await u.effective_message.reply_photo(photo,caption=text,parse_mode='HTML',reply_markup=markup)
                return
        if u.callback_query and not photo and not u.effective_message.photo:
            if u.effective_message.text==text and u.effective_message.reply_markup==markup:
                return
            try:
                await u.callback_query.edit_message_text(text,parse_mode='HTML',reply_markup=markup,disable_web_page_preview=True)
                return
            except Exception as exc:
                if "message is not modified" in str(exc).lower(): return
                pass
        await u.effective_message.reply_text(text,parse_mode='HTML',reply_markup=markup,disable_web_page_preview=True)

    async def ask(self, u, ctx, prompt, flow, optional=False, phone=False):
        ctx.user_data['flow'] = flow
        rows = [[b('↪️ رد کردن این گزینه','skip')]] if optional else []
        rows.append([b('✖️ انصراف','home','danger')])
        await self.show(u,prompt,rows)
        if phone:
            await u.effective_message.reply_text('شمارهٔ حساب تلگرام خودتان را با دکمهٔ زیر ارسال کنید.',reply_markup=ReplyKeyboardMarkup(
                [[KeyboardButton('📱 اشتراک شمارهٔ من',request_contact=True)],[HOME]],resize_keyboard=True))

    async def home(self, u, ctx, page=0):
        uid = u.effective_user.id
        ctx.user_data.pop('flow',None)
        user = self.s.user(uid)
        rows = [[b('🛍 فروشگاه','browse:0'),b('🧺 سبد خرید','cart')],
                [b('📦 سفارش‌های من','orders:0'),b('👛 کیف پول','wallet')],
                [b('🪪 ثبت‌نام و احراز هویت','register'),b('📜 قوانین فروشگاه','rules')]]
        if premium.enabled(self.d):
            rows.append([b('💎 '+premium.title(self.d),'premium_buy','success')])
        if stars.enabled(self.d):
            rows.append([b('⭐ '+stars.title(self.d),'star_buy','success')])
        if self.d.setting('ref_on')=='1':
            rows.append([b('👥 دعوت از دوستان','invite')])
        if self.d.setting('sell_enabled')=='1':
            rows.append([b('💎 خرید TON از فروشگاه','ex_buy','success')])
        if self.s.staff(uid):
            rows.append([b('🧑‍💼 میز کار ادمین','work','success')])
        if uid == self.s.owner:
            rows.append([b('👑 پنل مالک','owner','success')])
            if self.d.setting('store_open') != '1':
                rows.insert(0,[b('🛠 راه‌اندازی فروشگاه','setup:0','success')])
        status = STATUS.get(user['status'],user['status'])
        welcome=richtext.render(self.d,'setting:welcome',self.d.setting('welcome','خوش آمدید {name}')).replace('{name}',esc(user['name']))
        await self.show(u,f'🛍 <b>{richtext.render(self.d,"setting:shop_name",self.d.setting("shop_name","فروشگاه"))}</b>\n\n{welcome}\nوضعیت ثبت‌نام: {status}\nموجودی: {money(user["balance"])}',rows)

    async def browse(self, u, cid, page=0):
        parent = cid or None
        cat = self.d.one('SELECT * FROM categories WHERE id=? AND active=1',cid) if cid else None
        if cid and not cat:
            raise ShopError('دسته فعال نیست.')
        if cid:
            # Validate ancestor visibility even for a forged callback.
            ancestor, seen = cat, set()
            while ancestor:
                if ancestor['id'] in seen or not ancestor['active']:
                    raise ShopError('دسته فعال نیست.')
                seen.add(ancestor['id'])
                ancestor = self.d.one('SELECT * FROM categories WHERE id=?',ancestor['parent_id']) if ancestor['parent_id'] else None
        categories = self.d.all('SELECT * FROM categories WHERE parent_id IS ? AND active=1 ORDER BY position,id',parent)
        products = self.d.all('SELECT * FROM products WHERE category_id=? AND active=1 ORDER BY position,id',cid) if cid else []
        items = [b('📁 '+c['title'],f'browse:{c["id"]}') for c in categories]
        items += [b('🎁 '+p['title'],f'product:{p["id"]}') for p in products]
        if not cid and premium.enabled(self.d):items.insert(0,b('💎 '+premium.title(self.d),'premium_buy'))
        if not cid and stars.enabled(self.d):items.insert(0,b('⭐ '+stars.title(self.d),'star_buy'))
        start = page*10
        rows = chunks(items[start:start+10])
        nav=[]
        if page: nav.append(b('⬅️ قبلی',f'browse:{cid}:{page-1}'))
        if len(items)>start+10: nav.append(b('بعدی ➡️',f'browse:{cid}:{page+1}'))
        if nav: rows.append(nav)
        if cid: rows.append([b('↩️ دستهٔ بالاتر',f'browse:{cat["parent_id"] or 0}')])
        await self.show(u,'🛍 '+esc(cat['title'] if cat else 'دسته‌بندی محصولات')+('\nهنوز محصولی در این بخش قرار نگرفته است.' if not items else ''),rows)

    async def product(self,u,pid,vid=None):
        p=self.s.active_product(pid)
        variants=self.d.all('SELECT * FROM variants WHERE product_id=? AND active=1 ORDER BY id',pid)
        v=self.d.one('SELECT * FROM variants WHERE id=? AND product_id=? AND active=1',vid,pid) if vid else None
        if vid and not v: raise ShopError('گزینه فعال نیست.')
        price=v['price'] if v else p['price']
        text=f'🎁 <b>{richtext.render(self.d,"products:%s:title"%pid,p["title"])}</b>\n{richtext.render(self.d,"products:%s:description"%pid,p["description"])}'
        if v: text+=f'\nگزینه: {esc(v["title"])}'
        if not variants or v:
            text+=f'\n\n💰 مبلغ پرداخت: <b>{money(price)}</b>'
            if p['display_price']: text+=f'\nعنوان قیمت: {esc(p["display_price"])}'
            stock=self.s.available(p,v)
            if stock is not None: text+=f'\n📦 موجودی قابل خرید: {stock}'
        text+=f'\nروش پرداخت: {PAYMENTS[self.s.payment(p)]}'
        text+='\nتحویل: '+('خودکار پس از تکمیل پرداخت سفارش' if p['delivery']=='auto' else 'توسط مسئول سفارش')
        rows=[]
        if variants and not v:
            rows=[[b(f'{x["title"]} · {money(x["price"])}',f'product:{pid}:{x["id"]}')] for x in variants]
        else: rows=[[b('➕ انتخاب تعداد و افزودن به سبد',f'add:{pid}:{vid or 0}','success')]]
        rows.append([b('↩️ دستهٔ محصول',f'browse:{p["category_id"]}')])
        await self.show(u,text,rows,photo=p['photo'] or None)

    async def registration(self,u,ctx):
        user=self.s.user(u.effective_user.id)
        if user['status'] in ('approved','pending'):
            await self.show(u,'🪪 وضعیت ثبت‌نام: '+STATUS[user['status']])
            return
        if not self.d.setting('registration_ready'):
            raise ShopError('فرم ثبت‌نام هنوز توسط مالک آماده نشده است.')
        answers={str(r['field_id']):json.loads(r['value']) for r in self.d.all('SELECT * FROM profiles WHERE user_id=?',user['id'])}
        flow={'type':'profile','index':0,'answers':answers}
        await self.next_field(u,ctx,flow)

    async def next_field(self,u,ctx,flow):
        fields=self.s.fields(flow.get('pid'))
        index=flow['index']
        if index>=len(fields):
            if flow['type']=='profile':
                ctx.user_data['flow']=dict(flow,stage='confirm')
                rows=[[b('✅ ارسال ثبت‌نام برای بررسی','profile_submit','success')]]
                await self.show(u,'اطلاعات فرم تکمیل شد. برای ارسال به مسئول پرونده تأیید کنید.',rows)
            else:
                p=self.s.active_product(flow['pid'])
                payment=self.s.payment(p)
                if payment=='choice':
                    ctx.user_data['flow']=dict(flow,stage='payment')
                    choices=[[b('👛 کیف پول','method:wallet'),b('💳 کارت‌به‌کارت','method:card')]]
                    try:
                        self.ton.config()
                        choices.append([b('💎 TON','method:ton')])
                    except ShopError: pass
                    await self.show(u,'روش پرداخت این قلم را انتخاب کنید.',choices)
                else:
                    await self.finish_cart(u,ctx,flow,payment)
            return
        f=fields[index]
        flow['field_id']=f['id']
        previous=flow['answers'].get(str(f['id']))
        note='\nقبلی: '+esc(previous) if isinstance(previous,str) else ''
        await self.ask(u,ctx,f'📝 {esc(f["label"])}\nنوع: {KINDS[f["kind"]]} — {"اجباری" if f["required"] else "اختیاری"}{note}',flow,optional=not f['required'],phone=f['kind']=='phone')

    async def finish_cart(self,u,ctx,flow,method):
        if method=='ton':self.ton.config()
        self.s.add_cart(u.effective_user.id,flow['pid'],flow['vid'],flow['qty'],method,flow['answers'])
        ctx.user_data.pop('flow',None)
        await self.show(u,'✅ محصول به سبد اضافه شد. موجودی هنگام ثبت نهایی رزرو می‌شود.',[[b('🧺 مشاهدهٔ سبد','cart'),b('🛍 ادامهٔ خرید','browse:0')]])

    async def cart(self,u,ctx):
        uid=u.effective_user.id
        raw=self.d.all('SELECT c.*,p.title FROM cart c JOIN products p ON p.id=c.product_id WHERE user_id=? ORDER BY c.id',uid)
        rows=[]
        text='🧺 <b>سبد خرید</b>\n'
        requests=stars.drafts(self.d,uid)
        text+=stars.section(self.d,requests,rows)
        premium_items=premium.drafts(self.d,uid)
        text+=premium.section(self.d,premium_items,rows)
        for item in raw:
            rows.append([b('✏️ تغییر تعداد',f'cart_qty:{item["id"]}'),b(f'❌ حذف {item["title"]} × {item["qty"]}',f'cart_remove:{item["id"]}','danger')])
        if raw:
            try:
                lines,totals=self.s.cart_quote(uid)
                for line in lines:
                    p,v,c=line['product'],line['variant'],line['cart']
                    title=p['title']+((' / '+v['title']) if v else '')
                    text+=f'\n• {esc(title)} × {c["qty"]}: {money(line["price"]*c["qty"])} ({PAYMENTS[c["method"]].removeprefix("فقط ")})'
                display_totals = dict(totals)
                selected = __import__('discounts').get_selected_code(self.d,uid)
                if selected:
                    try:
                        preview = __import__('discounts').calculate(self.d,uid,lines)
                        if preview:
                            for line in lines:
                                display_totals[line['cart']['method']] -= preview['allocations'].get(line['cart']['id'],0)
                            text+=f'\n\nجمع قبل از تخفیف: {money(sum(totals.values()))}\n🎟 کد تخفیف: <b>{esc(selected["code"])}</b>\nمبلغ تخفیف: {money(preview["discount"])}\nجمع نهایی: {money(sum(display_totals.values()))}'
                            rows.append([b('❌ حذف کد تخفیف','discount_remove','danger')])
                    except ShopError as coupon_error:
                        text+=f'\n\n⚠️ کد تخفیف قابل استفاده نیست: {esc(coupon_error)}'
                        rows.append([b('❌ حذف کد تخفیف','discount_remove','danger')])
                else:
                    rows.append([b('🎟 اعمال کد تخفیف','discount_apply')])
                text+=f'\n\n👛 کسر از کیف پول: {money(display_totals["wallet"])}\n💳 مبلغ واریز: {money(display_totals["card"])}'
                if display_totals['ton']:
                    price,_=await exchange.rate(self.d)
                    nano=(display_totals['ton']*NANO+price-1)//price
                    text+=f'\n💎 {ton_amount(nano)} TON معادل {money(display_totals["ton"])} با نرخ {money(price)}\nاعتبار پیش‌فاکتور یک دقیقه است.'
                minutes=30 if display_totals['ton'] else 10
                text+=f'\n\nبا ثبت نهایی، موجودی {minutes} دقیقه رزرو و سهم کیف پول کسر می‌شود. تحویل همهٔ اقلام تا تکمیل پرداخت منتظر می‌ماند. پس از ثبت نهایی، لغو فقط با تصمیم مالک است.'
                key=secrets.token_hex(12)
                ctx.user_data['ton_quote']=(key,price,now()+60) if display_totals['ton'] else None
                ctx.user_data['checkout_key']=key
                ctx.user_data['checkout_fingerprint']=self.s.cart_fingerprint(uid)
                rows.append([b('✅ ثبت سایر محصولات' if requests or premium_items else '✅ ثبت نهایی سفارش',f'checkout:{key}','success')])
            except ShopError as e:
                text+='\n'+esc(e)
        elif not requests and not premium_items: text+='\nسبد شما خالی است.'
        rows.append([b('🛍 ادامهٔ خرید','browse:0')])
        await self.show(u,text,rows)

    def scoped_user(self,actor,uid):
        if actor!=uid: self.s.access(actor,uid)
        return self.s.user(uid)

    async def order(self,u,oid):
        actor=u.effective_user.id
        order=self.d.one('SELECT * FROM orders WHERE id=?',oid)
        if not order: raise ShopError('سفارش پیدا نشد.')
        self.scoped_user(actor,order['user_id'])
        staff=actor!=order['user_id'] and self.s.staff(actor)
        owner=actor==self.s.owner
        text=f'📦 <b>سفارش #{oid}</b>\nمشتری: {order["user_id"]}\nوضعیت: {STATUS[order["status"]]}\n👛 سهم کیف پول: {money(order["wallet_amount"])}\n💳 سهم کارت‌به‌کارت: {money(order["card_amount"])}'
        if order['discount_amount']:
            text+=f'\nقیمت قبل از تخفیف: {money(order["subtotal"])}\n🎟 کد تخفیف {esc(order["discount_code"])}: {money(order["discount_amount"])}'
        if order['reason']: text+='\nتوضیح: '+esc(order['reason'])
        rows=[]
        sale=self.d.one('SELECT * FROM ton_sales WHERE oid=?',oid)
        part=self.d.one('SELECT * FROM ton_parts WHERE oid=?',oid)
        if sale:
            wa=self.d.one('SELECT * FROM wallet_activation WHERE oid=?',oid)
            text+=exchange.detail(sale,wa)
            if wa and order['status']=='paid' and sale['state']=='activation' and actor==order['user_id']:
                rows.append([b('ثبت آدرس ولت و ممو',f'wa_address:{oid}','success')])
            if staff or owner:text+='\nشناسه سرویس <code>'+esc(sale['ref'])+'</code>'
            if sale['txid']:text+='\nشناسه انتقال <code>'+esc(sale['txid'])+'</code>'
            if order['status']=='paid':
                state=sale['state']
                text+='\n'+{'activation':'پس از هماهنگی با مالک، آدرس و مموی ولت را ثبت کنید.','manual':'منتظر ارسال دستی','queued':'در صف انتقال','submitted':'در حال انتقال','unknown':'در حال استعلام، دوباره ارسال نکنید.'}[state]
                if ((owner or (staff and not wa)) and state=='manual') or (owner and state=='unknown'):
                    rows.append([b('ثبت هش انتقال انجام‌شده',f'ex_sent:{oid}')])
        if part:
            text+='\n💎 سهم TON '+money(part['total'])+(' ✅' if part['received'] else '')
            if part['bank_ok']: text+='\n✅ رسید بانکی تأیید شد.'
            if actor==order['user_id']:
                rows.append([b('💎 فاکتور و بررسی TON',f'ton_view:{part["code"]}')])
        for line in self.d.all('SELECT * FROM order_lines WHERE order_id=?',oid):
            text+=f'\n\n• {esc(line["title"])} × {line["qty"]} — {money(line["price"]*line["qty"])}\n'+('✅ تحویل شد' if line['fulfilled'] else '⏳ منتظر تحویل')
            if staff or owner:
                rows.append([b('📝 اطلاعات '+line['title'],f'lineinfo:{line["id"]}')])
                if order['status']=='paid' and line['delivery']=='manual' and not line['fulfilled']:
                    rows.append([b('📤 تحویل '+line['title'],f'deliver:{line["id"]}','success')])
        if order['status']=='awaiting_receipt' and order['card_amount'] and not (part and part['bank_ok']):
            text+=f'\n\n⏱ مهلت ارسال رسید: {receipt_deadline(order["expires_at"])}\nشماره کارت: <code>{esc(self.d.setting("card_number"))}</code>\nبه نام: {esc(self.d.setting("card_holder"))}\nمبلغ دقیق واریز: {money(order["card_amount"])}'
            if actor==order['user_id']: rows.append([b('🧾 ارسال رسید پرداخت',f'receipt:{oid}','success')])
        if order['status']=='expired' and order['card_amount'] and not order['receipt'] and actor==order['user_id']:
            rows.append([b('⚠️ واریز کرده‌ام؛ ارسال رسید دیرهنگام',f'receipt:{oid}')])
        if staff or owner:
            rows.append([b('👤 پروندهٔ مشتری',f'case:{order["user_id"]}')])
            if order['receipt']: rows.append([b('🧾 دیدن رسید',f'see_receipt:o:{oid}')])
            if order['status']=='review' and not (part and part['bank_ok']): rows.append([b('✅ تأیید پرداخت',f'approve_order:{oid}','success'),b('❌ رد رسید',f'reject_order:{oid}','danger')])
        if owner and order['status'] not in ('refunded','cancelled'):
            rows.append([b('↩️ لغو / تسویه و بازپرداخت',f'refund:{oid}','danger')])
        if owner:
            for d in self.d.all("SELECT d.* FROM deliveries d JOIN order_lines l ON l.id=d.line_id WHERE l.order_id=? AND d.status='uncertain'",oid):
                rows.append([b(f'⚠️ تعیین تکلیف ارسال #{d["id"]}',f'uncertain:{d["id"]}','danger')])
        await self.show(u,text,rows)

    async def orders(self,u,page=0,uid=None):
        actor=u.effective_user.id
        uid=uid or actor
        self.scoped_user(actor,uid)
        orders=self.d.all('SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 11 OFFSET ?',uid,page*10)
        rows=[[b(f'#{o["id"]} · {STATUS[o["status"]]}',f'order:{o["id"]}')] for o in orders[:10]]
        nav=[]
        has_stars=actor==uid and self.d.one("SELECT 1 FROM star_requests WHERE uid=? AND status!='cart'",uid)
        has_premium=actor==uid and self.d.one("SELECT 1 FROM premium_requests WHERE uid=? AND status!='cart'",uid)
        if has_premium:rows.insert(0,[b('💎 درخواست‌های پرمیوم من','premium_mine:0')])
        if has_stars:rows.insert(0,[b('⭐ درخواست‌های استارز من','star_mine:0')])
        if page: nav.append(b('⬅️ قبلی',f'orders:{page-1}:{uid}'))
        if len(orders)>10: nav.append(b('بعدی ➡️',f'orders:{page+1}:{uid}'))
        if nav: rows.append(nav)
        await self.show(u,'📦 سفارش‌ها'+(' — هنوز سفارشی ندارید.' if not orders and not has_stars and not has_premium else ''),rows)

    async def wallet_view(self,u):
        uid=u.effective_user.id
        text=f'👛 موجودی کیف پول: <b>{money(self.s.user(uid)["balance"])}</b>\n\nآخرین گردش‌ها:'
        for r in self.d.all('SELECT * FROM ledger WHERE user_id=? ORDER BY id DESC LIMIT 10',uid):
            text+=f'\n{r["amount"]:+,} تومان · {esc(r["note"])}'
        rows=[[b('➕ شارژ با کارت‌به‌کارت','topup','success')]]
        try:
            self.ton.config()
            rows.append([b('💎 شارژ با TON','ton_start','success')])
        except ShopError:
            pass
        for inv in self.d.all('SELECT i.*,p.oid FROM ton_invoices i LEFT JOIN ton_parts p ON i.id=p.code WHERE uid=? ORDER BY issued DESC LIMIT 5',uid):
            status='✅' if inv['txhash'] else ('⌛' if inv['deadline']<=now() else '🔎')
            rows.append([b(f'{status} {"سفارش" if inv["oid"] else "شارژ"} #{inv["id"]} · {ton_amount(inv["nano"])} TON',f'ton_view:{inv["id"]}')])
        if self.d.one('SELECT 1 FROM ton_invoices WHERE uid=?',uid):
            rows.append([b('🗃 همهٔ فاکتورهای TON','ton_list:0')])
        for dep in self.d.all('SELECT * FROM deposits WHERE user_id=? ORDER BY id DESC LIMIT 5',uid):
            if dep['status']=='draft': rows.append([b(f'ارسال رسید شارژ #{dep["id"]} · {money(dep["amount"])}',f'dep_receipt:{dep["id"]}')])
            else: text+=f'\nشارژ #{dep["id"]}: {STATUS.get(dep["status"],dep["status"])} '+esc(dep['reason'])
        await self.show(u,text,rows)

    async def case(self,u,uid):
        actor=u.effective_user.id
        user=self.s.access(actor,uid)
        owner=actor==self.s.owner
        text=f'👤 <b>{esc(user["name"])}</b>\nشناسه: <code>{uid}</code>\nآیدی: @{esc(user["username"])}\nثبت‌نام: {STATUS[user["status"]]}\nمسئول: {user["admin_id"] or "مالک"}\nکیف پول: {money(user["balance"])}\nمسدود: {"بله" if user["blocked"] else "خیر"}'
        if owner:
            import referrals
            text+='\n👥 '+referrals.summary(self.d,uid,owner=True)
        if user['reason']: text+='\nتوضیح: '+esc(user['reason'])
        rows=[[b('🪪 مشاهدهٔ اطلاعات و مدارک',f'profile_view:{uid}')],
              [b('🗃 سوابق فرم‌ها',f'profile_history:{uid}:0'),b('🧾 بایگانی رسیدها',f'receipts:{uid}:0')],
              [b('📦 سفارش‌ها',f'orders:0:{uid}')]]
        if user['username']: rows.append([Button('💬 گفت‌وگو با مشتری',url='https://t.me/'+user['username'])])
        if user['status']=='pending': rows.append([b('✅ تأیید ثبت‌نام',f'profile_ok:{uid}','success'),b('❌ رد برای اصلاح',f'profile_no:{uid}','danger')])
        if owner:
            rows.extend([[b('👥 تعیین مسئول',f'assign:{uid}'),b('👛 اصلاح کیف پول',f'adjust:{uid}')],
                         [b('🔓 رفع مسدودی' if user['blocked'] else '⛔ مسدودکردن',f'block:{uid}','danger')],
                         [b('🗑 پاک‌کردن مدارک ثبت‌نام',f'purge:{uid}','danger')]])
        await self.show(u,text,rows)

    async def work(self,u):
        actor=u.effective_user.id
        if not self.s.staff(actor): raise ShopError('دسترسی ندارید.')
        where,args=('',[]) if actor==self.s.owner else (' AND u.admin_id=?',[actor])
        rows=[[b('👥 پرونده‌های مشتریان','cases:0'),b('🔎 جست‌وجوی مشتری','search_users')]]
        for user in self.d.all("SELECT u.* FROM users u WHERE u.status='pending'"+where+' ORDER BY u.id LIMIT 10',*args):
            rows.append([b(f'🪪 ثبت‌نام {user["id"]}',f'case:{user["id"]}')])
        for order in self.d.all("SELECT o.* FROM orders o JOIN users u ON u.id=o.user_id WHERE o.status IN ('review','paid')"+where+' ORDER BY o.id LIMIT 15',*args):
            rows.append([b(f'📦 #{order["id"]} · {STATUS[order["status"]]}',f'order:{order["id"]}')])
        for dep in self.d.all("SELECT d.* FROM deposits d JOIN users u ON u.id=d.user_id WHERE d.status='pending'"+where+' ORDER BY d.id LIMIT 15',*args):
            rows.append([b(f'💳 شارژ #{dep["id"]}',f'deposit:{dep["id"]}')])
        await self.show(u,'🧑‍💼 میز کار — فقط پرونده‌های مجاز شما نمایش داده می‌شوند.\nبرای همهٔ سفارش‌ها وارد پروندهٔ مشتری شوید.',rows)

    async def cases(self,u,page=0,query=None,filter_name='all'):
        actor=u.effective_user.id
        if not self.s.staff(actor): raise ShopError('دسترسی ندارید.')
        where,args=('1=1',[]) if actor==self.s.owner else ('admin_id=?',[actor])
        filters={'all':('','همه'), 'pending':(" AND status='pending'",'منتظر بررسی'),
                 'approved':(" AND status='approved'",'تأییدشده'), 'rejected':(" AND status='rejected'",'نیازمند اصلاح'),
                 'unassigned':(' AND admin_id IS NULL','با مسئولیت مالک'), 'blocked':(' AND blocked=1','مسدود')}
        if filter_name not in filters: raise ShopError('فیلتر معتبر نیست.')
        where+=filters[filter_name][0]
        if query:
            where+=' AND (CAST(id AS TEXT)=? OR name LIKE ? OR username LIKE ?)'
            args += [query,'%'+query+'%','%'+query+'%']
        users=self.d.all('SELECT * FROM users WHERE '+where+' ORDER BY id LIMIT 11 OFFSET ?',*args,page*10)
        rows=chunks([b(label,f'cases:0:{key}') for key,(_,label) in filters.items()]) if not query else []
        rows += [[b(f'{x["name"][:20]} · {x["id"]} · {STATUS[x["status"]]}',f'case:{x["id"]}')] for x in users[:10]]
        if not query:
            nav=[]
            if page: nav.append(b('⬅️ قبلی',f'cases:{page-1}:{filter_name}'))
            if len(users)>10: nav.append(b('بعدی ➡️',f'cases:{page+1}:{filter_name}'))
            if nav: rows.append(nav)
        await self.show(u,'👥 پرونده‌های مشتریان'+(' — موردی پیدا نشد.' if not users else ''),rows)

    async def owner_menu(self,u):
        self.s.owner_only(u.effective_user.id)
        await self.show(u,'👑 پنل مالک',[
            [b('⭐ مدیریت استارز تلگرام','star_panel')],
            [b('💎 مدیریت پرمیوم تلگرام','premium_panel')],
            [b('👥 مدیریت دعوت‌ها','refpanel')],
            [b('🎨 شخصی‌سازی ظاهر ربات','look','success')],
            [b('🛠 راه‌اندازی / مرور تنظیمات','setup:0'),b('⚙️ تنظیمات فروشگاه','settings')],
            [b('🗂 دسته‌بندی و محصولات','manage_cat:0')],[b('🪪 فرم ثبت‌نام','fields:0')],
            [b('👥 مشتریان','cases:0'),b('🧑‍💼 ادمین‌ها','admins')],
            [b('🎟 مدیریت کدهای تخفیف','discounts','success')],
            [b('📊 کانال گزارش فروش','sales')],
            [b('📢 کانال‌های اجباری','channels'),b('📣 پیام همگانی','broadcast')],
            [b('📊 گزارش و بایگانی','report'),b('💾 دریافت بکاپ','backup')]])

    async def setup(self,u,index):
        self.s.owner_only(u.effective_user.id)
        steps=[('نام و اطلاعات فروشگاه','settings'),('کانال عضویت اجباری','channels'),('فرم ثبت‌نام مشتری','fields:0'),
               ('ادمین‌ها و راه ارتباطی','admins'),('دسته‌ها و محصولات','manage_cat:0'),('بررسی و فعال‌سازی فروشگاه','launch')]
        if index>=len(steps): index=0
        title,target=steps[index]
        await self.show(u,f'🛠 راه‌اندازی — مرحلهٔ {index+1} از {len(steps)}\n\n{title}\nتنظیمات ذخیره می‌شوند و همیشه قابل ویرایش‌اند. پس از تنظیم این بخش، با «مرحلهٔ بعد» ادامه دهید.',[
            [b('✏️ تنظیم این بخش',target,'success')],
            [b('مرحلهٔ بعد / بعداً تنظیم می‌کنم',f'setup:{index+1}')],
            [b('↩️ مرحلهٔ قبل',f'setup:{max(0,index-1)}')]])

    async def settings(self,u):
        self.s.owner_only(u.effective_user.id)
        labels={'shop_name':'نام فروشگاه','welcome':'پیام خوش‌آمدگویی','support_username':'آیدی پشتیبانی عمومی / مالک','card_number':'شماره کارت واحد فروشگاه',
                'card_holder':'نام صاحب حساب','rules':'قوانین و توضیحات فروشگاه'}
        text='⚙️ تنظیمات\n'
        rows=[]
        for key,label in labels.items():
            text+=f'\n{label}: {esc(self.d.setting(key) or "تنظیم نشده")}'
            rows.append([b('✏️ '+label,'setting:'+key)])
        rows.append([b('💎 فروش، سود و ارسال TON','ex_panel')])
        rows.append([b('💎 نرخ و فعال‌سازی TON','market_rate')])
        rows += [[b('💳 روش پرداخت پیش‌فرض','default_payment')],[b('🟢 فعال‌سازی فروشگاه' if self.d.setting('store_open')!='1' else '⏸ توقف ثبت سفارش','launch')],
                 [b('🛠 ادامهٔ راه‌اندازی','setup:1')]]
        await self.show(u,text,rows)

    async def manage_cat(self,u,cid=0,page=0):
        self.s.owner_only(u.effective_user.id)
        cat=self.d.one('SELECT * FROM categories WHERE id=?',cid) if cid else None
        if cid and not cat: raise ShopError('دسته پیدا نشد.')
        rows=[]
        entries=[]
        for c in self.d.all('SELECT * FROM categories WHERE parent_id IS ? ORDER BY position,id',cid or None):
            entries.append(b(('📁 ' if c['active'] else '⏸ ')+c['title'],f'manage_cat:{c["id"]}'))
        if cid:
            for p in self.d.all('SELECT * FROM products WHERE category_id=? ORDER BY position,id',cid):
                entries.append(b(('🎁 ' if p['active'] else '⏸ ')+p['title'],f'manage_product:{p["id"]}'))
        rows+=chunks(entries[page*10:page*10+10])
        nav=[]
        if page: nav.append(b('⬅️ قبلی',f'manage_cat:{cid}:{page-1}'))
        if len(entries)>page*10+10: nav.append(b('بعدی ➡️',f'manage_cat:{cid}:{page+1}'))
        if nav: rows.append(nav)
        rows.append([b('➕ دسته / زیردسته',f'new_category:{cid}','success')])
        text='🗂 مدیریت '+esc(cat['title'] if cat else 'دسته‌های اصلی')
        if cid:
            text+=f'\nروش پرداخت: {PAYMENTS[self.s.payment_option("categories",cat)]}\nترتیب: {cat["position"]}\nشناسهٔ دسته: {cid}\nفعال: {"بله" if cat["active"] else "خیر"}'
            rows.extend([[b('➕ محصول جدید',f'new_product:{cid}','success')],
                         [b('✏️ عنوان',f'edit:categories:{cid}:title'),b('↕️ ترتیب',f'edit:categories:{cid}:position')],
                         [b('💳 روش پرداخت',f'payment:categories:{cid}'),b('⏸ فعال / غیرفعال',f'toggle:categories:{cid}')],
                         [b('📂 تغییر دستهٔ بالاتر',f'edit:categories:{cid}:parent_id')],
                         [b('↩️ بالاتر',f'manage_cat:{cat["parent_id"] or 0}')]])
        rows.append([b('🛠 ادامهٔ راه‌اندازی','setup:5')])
        await self.show(u,text,rows)

    async def manage_product(self,u,pid):
        self.s.owner_only(u.effective_user.id)
        p=self.d.one('SELECT * FROM products WHERE id=?',pid)
        if not p: raise ShopError('محصول پیدا نشد.')
        text=f'🎁 <b>{esc(p["title"])}</b>\nشناسه: {pid}\n{esc(p["description"])}\nمبلغ محاسباتی: {money(p["price"])}\nعنوان قیمت: {esc(p["display_price"])}\nموجودی پایه: {p["stock"] if p["stock"] is not None else "بدون شمارش"}\nروش پرداخت: {PAYMENTS[self.s.payment_option("products",p)]}\nتحویل: {"خودکار" if p["delivery"]=="auto" else "دستی"}\nفعال: {"بله" if p["active"] else "خیر"}\nترتیب: {p["position"]}'
        pairs=[('title','عنوان'),('description','توضیحات'),('photo','عکس'),('price','مبلغ تومان'),('display_price','عنوان نمایشی قیمت'),('stock','موجودی پایه'),('position','ترتیب'),('category_id','انتقال به دسته')]
        rows=chunks([b('✏️ '+label,f'edit:products:{pid}:{key}') for key,label in pairs])
        rows += [[b('💳 روش پرداخت',f'payment:products:{pid}'),b('📤 روش تحویل',f'delivery_mode:{pid}')],
                 [b('🎛 گزینه‌ها / گونه‌های محصول',f'variants:{pid}'),b('📝 فرم محصول',f'fields:{pid}')],
                 [b('🔐 موجودی تحویل خودکار',f'inventory:{pid}:0'),b('⏸ فعال / غیرفعال',f'toggle:products:{pid}')],
                 [b('↩️ دسته',f'manage_cat:{p["category_id"]}')]]
        await self.show(u,text,rows)

    async def field_list(self,u,pid):
        self.s.owner_only(u.effective_user.id)
        rows=[]
        for f in self.d.all('SELECT * FROM fields WHERE product_id IS ? ORDER BY position,id',pid or None):
            rows.append([b(f'{"✅" if f["active"] else "⏸"} {f["label"]} · {"اجباری" if f["required"] else "اختیاری"}',f'field:{f["id"]}')])
        rows.append([b('➕ افزودن فیلد',f'new_field:{pid}','success')])
        if not pid:
            rows.append([b('✅ تأیید آماده‌بودن فرم ثبت‌نام','form_ready','success')])
            rows.append([b('🛠 ادامهٔ راه‌اندازی','setup:3')])
        else: rows.append([b('↩️ محصول',f'manage_product:{pid}')])
        await self.show(u,'📝 فرم '+('ثبت‌نام' if not pid else 'اطلاعات موردنیاز محصول')+'\nفقط فیلدهای فعال از مشتری پرسیده می‌شوند. ترتیب با عدد کوچک‌تر جلوتر است. شماره تلفن فقط از اشتراک شمارهٔ حساب خود مشتری پذیرفته می‌شود.',rows)

    async def variants(self,u,pid):
        self.s.owner_only(u.effective_user.id)
        rows=[]
        for v in self.d.all('SELECT * FROM variants WHERE product_id=? ORDER BY id',pid):
            rows.append([b(f'{"✅" if v["active"] else "⏸"} {v["title"]} · {money(v["price"])}',f'variant:{v["id"]}')])
        rows += [[b('➕ گزینهٔ قیمت‌دار جدید',f'new_variant:{pid}','success')],[b('↩️ محصول',f'manage_product:{pid}')]]
        await self.show(u,'🎛 گزینه‌های محصول\nمثلاً «آمریکا / ۱۰ دلار». هر گزینه قیمت محاسباتی تومان و موجودی مستقل دارد. با وجود گزینهٔ فعال، مشتری یکی را انتخاب می‌کند؛ موجودی پایهٔ محصول برای گزینه‌ها استفاده نمی‌شود.',rows)

    async def inventory(self,u,pid,vid=0):
        self.s.owner_only(u.effective_user.id)
        rows=[]
        variants=self.d.all('SELECT * FROM variants WHERE product_id=? ORDER BY id',pid)
        for v in variants:
            rows.append([b(('👉 ' if v['id']==vid else '')+v['title'],f'inventory:{pid}:{v["id"]}')])
        counts={x['status']:x['n'] for x in self.d.all('SELECT status,count(*) n FROM inventory WHERE product_id=? AND variant_id IS ? GROUP BY status',pid,vid or None)}
        text=f'🔐 موجودی تحویل خودکار — {"پایه" if not vid else "گزینهٔ "+str(vid)}\nآماده: {counts.get("available",0)}\nرزروشده: {counts.get("reserved",0)}\nتحویل‌شده: {counts.get("delivered",0)}\n\nهر پیام متن، عکس یا فایل = یک واحد قابل تحویل. برای کدهای متنی، ورود گروهیِ هر خط یک کد هم وجود دارد. کدها فقط برای مالک نمایش داده می‌شوند.'
        rows += [[b('➕ افزودن یک واحد',f'add_unit:{pid}:{vid}','success'),b('📋 کدهای گروهی',f'bulk_units:{pid}:{vid}')],
                 [b('🗃 دیدن و غیرفعال‌کردن موجودی',f'units:{pid}:{vid}:0')],
                 [b('↩️ محصول',f'manage_product:{pid}')]]
        await self.show(u,text,rows)

    async def admins(self,u):
        self.s.owner_only(u.effective_user.id)
        rows=[[b('➕ افزودن ادمین','new_admin','success')]]
        text='🧑‍💼 مالک همهٔ دسترسی‌ها را دارد. ادمین‌ها فقط به پرونده‌های واگذارشده دسترسی دارند.\nادمین باید ابتدا ربات را /start کند. شناسه‌های ADMIN_IDS فقط بار اول به فهرست اضافه می‌شوند؛ حذف داخل ربات با ری‌استارت برنمی‌گردد.'
        for a in self.d.all('SELECT * FROM admins ORDER BY id'):
            rows.append([b(f'{"✅" if a["active"] else "⏸"} {a["id"]} @{a["username"]}',f'admin:{a["id"]}')])
        rows.append([b('🛠 ادامهٔ راه‌اندازی','setup:4')])
        await self.show(u,text,rows)

    async def channels(self,u):
        self.s.owner_only(u.effective_user.id)
        rows=[[b('➕ افزودن کانال','new_channel','success')]]
        for c in self.d.all('SELECT * FROM channels'):
            rows.append([b('🗑 حذف '+c['title'],f'delete_channel:{c["id"]}','danger')])
        rows.append([b('🛠 ادامهٔ راه‌اندازی','setup:2')])
        await self.show(u,'📢 عضویت اجباری\nربات باید در کانال ادمین باشد تا عضویت را بررسی کند. دسترسی به فروشگاه پیش از عضویت بسته است؛ پشتیبانی در دسترس می‌ماند. حداقل یک کانال برای فعال‌سازی فروشگاه لازم است.',rows)

    async def callback(self,u,ctx):
        data=u.callback_query.data or ''
        parts=data.split(':')
        action,args=parts[0],parts[1:]
        uid=u.effective_user.id
        integer=lambda i=0: number(args[i])
        if action.startswith('premium_'):return await premium.callback(self,u,ctx,action,args)
        if action.startswith('star_'):return await stars.callback(self,u,ctx,action,args)
        if action.startswith('wa_'):
            import activation
            return await activation.callback(self,u,ctx,action,args)
        if action.startswith('ex_'): return await exchange.callback(self,u,ctx,action,args)
        if action=='discounts' or action.startswith('discount_'):
            import discounts
            if action=='discount_apply':
                return await self.ask(u,ctx,'کد تخفیف را وارد کنید:',{'type':'discount_apply'})
            if action=='discount_remove':
                discounts.remove_from_cart(self.d,uid)
                return await self.cart(u,ctx)
            if action in ('discounts','discount_new','discount_view','discount_toggle','discount_delete','discount_edit'):
                return await discounts.panel(self,u,ctx,action,args)
            return await discounts.callback(self,u,ctx,action,args)
        if action=='invite':
            import referrals
            if self.d.setting('ref_on')!='1': raise ShopError('دعوت فعلاً غیرفعال است.')
            link=f'https://t.me/{ctx.bot.username}?start=ref_{uid}'
            from urllib.parse import quote
            return await self.show(u,f'👥 دعوت از دوستان\n\n{link}\n\n'+referrals.summary(self.d,uid),
                [[Button('📨 اشتراک‌گذاری لینک',url='https://t.me/share/url?url='+quote(link,safe=''))]])
        if action=='home': return await self.home(u,ctx, max(0,int(args[0])) if args and args[0].isdigit() else 0)
        if action=='support':
            return await self.support_prompt(u)
        if action=='rules': return await self.show(u,'📜 '+richtext.render(self.d,'setting:rules',self.d.setting('rules','هنوز توضیحی ثبت نشده است.')))
        if action=='check_member': return await self.home(u,ctx)
        if action=='browse': return await self.browse(u,integer(),integer(1) if len(args)>1 else 0)
        if action=='product': return await self.product(u,integer(),integer(1) if len(args)>1 else None)
        if action=='register': return await self.registration(u,ctx)
        if action=='skip': return await self.input(u,ctx,skip=True)
        if action=='profile_submit':
            flow=ctx.user_data.get('flow',{})
            if flow.get('type')!='profile' or flow.get('stage')!='confirm': raise ShopError('فرم را دوباره باز کنید.')
            self.s.submit_profile(uid,flow['answers'])
            ctx.user_data.pop('flow',None)
            return await self.show(u,'✅ ثبت‌نام برای بررسی ارسال شد. نتیجه در همین ربات اطلاع داده می‌شود.')
        if action=='add':
            pid,vid=integer(),integer(1) or None
            self.s.quote(pid,vid)
            return await self.ask(u,ctx,'تعداد را وارد کنید (۱ تا ۱۰۰):',{'type':'qty','pid':pid,'vid':vid})
        if action=='method':
            flow=ctx.user_data.get('flow',{})
            if flow.get('type')!='item' or flow.get('stage')!='payment': raise ShopError('محصول را دوباره انتخاب کنید.')
            return await self.finish_cart(u,ctx,flow,args[0])
        if action=='cart': return await self.cart(u,ctx)
        if action=='cart_qty':
            return await self.ask(u,ctx,'تعداد جدید را از ۱ تا ۱۰۰ وارد کنید.',{'type':'cart_qty','id':integer()})
        if action=='cart_remove':
            self.d.run('DELETE FROM cart WHERE id=? AND user_id=?',integer(),uid)
            return await self.cart(u,ctx)
        if action=='checkout':
            # Existing request keys are safe to replay; new ones must originate in this user's cart preview.
            prior=self.d.one('SELECT id FROM orders WHERE request_key=? AND user_id=?',args[0],uid)
            if not prior and ctx.user_data.get('checkout_key')!=args[0]: raise ShopError('سبد را دوباره باز کنید.')
            q=ctx.user_data.get('ton_quote')
            if not prior and q and (q[0]!=args[0] or now()>=q[2]):raise ShopError('برای نرخ تازه سبد را باز کنید.')
            oid=self.s.checkout(uid,args[0],ton_rate=q[1] if q else None,expected_fingerprint=None if prior else ctx.user_data.get('checkout_fingerprint'))
            ctx.user_data.pop('checkout_key',None)
            return await self.order(u,oid)
        if action=='order': return await self.order(u,integer())
        if action=='orders': return await self.orders(u,integer(),integer(1) if len(args)>1 else None)
        if action=='receipt':
            order=self.d.one('SELECT * FROM orders WHERE id=? AND user_id=?',integer(),uid)
            if not order or order['status'] not in ('awaiting_receipt','expired'): raise ShopError('امکان ارسال رسید وجود ندارد.')
            return await self.ask(u,ctx,'عکس یا فایل رسید را ارسال کنید. رسید دیرهنگام فقط برای تصمیم مالک ثبت می‌شود.',{'type':'order_receipt','id':integer()})
        if action=='wallet': return await self.wallet_view(u)
        if action=='ton_list':
            page=integer()
            invoices=self.d.all('SELECT i.*,p.oid FROM ton_invoices i LEFT JOIN ton_parts p ON i.id=p.code WHERE uid=? ORDER BY issued DESC LIMIT 11 OFFSET ?',uid,page*10)
            rows=[[b(f'💎 {"سفارش" if r["oid"] else "شارژ"} {r["id"]} · {ton_amount(r["nano"])} TON',f'ton_view:{r["id"]}')] for r in invoices[:10]]
            if page: rows.append([b('قبلی',f'ton_list:{page-1}')])
            if len(invoices)>10: rows.append([b('بعدی',f'ton_list:{page+1}')])
            return await self.show(u,'🗃 فاکتورهای TON',rows)
        if action=='ton_start':
            self.ton.config()
            if self.s.user(uid)['status']!='approved': raise ShopError('ابتدا ثبت‌نام را تکمیل کنید.')
            price,_=await exchange.rate(self.d)
            return await self.ask(u,ctx,f'💎 نرخ هر TON برابر {price:,} تومان است. مقدار شارژ را به TON وارد کنید. حداقل ۰٫۱ TON است. هر فاکتور ۳۰ دقیقه اعتبار و مموی جداگانه دارد.',{'type':'ton_amount'})
        if action in ('ton_view','ton_check','ton_help'):
            inv=self.ton.get(uid,integer())
            if action=='ton_help':
                return await self.show(u,'📖 در Tonkeeper فقط TON بومی شبکه اصلی را با ممو و مبلغ دقیق ارسال کنید. از کامنت رمزگذاری‌شده استفاده نکنید. پس از انتقال Payment Check را بزنید. اگر واریز با تأخیر، مبلغ متفاوت یا بدون ممو بوده، کد فاکتور و هش تراکنش را به پشتیبان بدهید. دوباره واریز نکنید.',[[b('↩️ فاکتور',f'ton_view:{integer()}')]])
            if action=='ton_check': inv=await self.ton.check(uid,integer())
            return await self.ton.display(self,u,inv,action=='ton_check')
        if action=='topup': return await self.ask(u,ctx,'مبلغ شارژ را به تومان وارد کنید:',{'type':'topup'})
        if action=='dep_receipt':
            dep=self.d.one("SELECT * FROM deposits WHERE id=? AND user_id=? AND status='draft'",integer(),uid)
            if not dep: raise ShopError('درخواست شارژ معتبر نیست.')
            return await self.ask(u,ctx,f'💳 مبلغ: {money(dep["amount"])}\nکارت: <code>{esc(self.d.setting("card_number"))}</code>\nبه نام: {esc(self.d.setting("card_holder"))}\nپس از واریز، عکس یا فایل رسید را بفرستید.',{'type':'deposit_receipt','id':integer()})
        if action=='work': return await self.work(u)
        if action=='case': return await self.case(u,integer())
        if action=='cases': return await self.cases(u,integer(),filter_name=args[1] if len(args)>1 else 'all')
        if action=='search_users':
            if not self.s.staff(uid): raise ShopError('دسترسی ندارید.')
            return await self.ask(u,ctx,'شناسهٔ عددی، نام یا آیدی مشتری را وارد کنید:',{'type':'search_users'})
        if action=='profile_view':
            target=integer()
            self.s.access(uid,target)
            fields=self.d.all('SELECT p.*,f.label FROM profiles p JOIN fields f ON f.id=p.field_id WHERE user_id=? ORDER BY f.position,f.id',target)
            await self.show(u,f'🪪 مدارک و اطلاعات مشتری {target}',[[b('↩️ پرونده',f'case:{target}')]])
            for f in fields:
                value=json.loads(f['value'])
                if isinstance(value,dict) and value.get('kind') in ('photo','document'):
                    await send_payload(ctx.bot,uid,value,prefix=f['label'])
                else:
                    text=value.get('phone','') if isinstance(value,dict) else value
                    await u.effective_message.reply_text(f'{f["label"]}: {text}')
            return
        if action in ('profile_history','receipts'):
            target,page=integer(),integer(1)
            self.s.access(uid,target)
            table='profile_versions' if action=='profile_history' else 'receipt_history'
            entries=self.d.all(f'SELECT * FROM {table} WHERE user_id=? ORDER BY id DESC LIMIT 11 OFFSET ?',target,page*10)
            rows=[]
            for entry in entries[:10]:
                label=f'فرم ثبت‌نام #{entry["id"]}' if action=='profile_history' else f'{"سفارش" if entry["kind"]=="order" else "شارژ"} #{entry["object_id"]} · {OUTCOME[entry["outcome"]]}'
                rows.append([b(label,f'archive:{table}:{entry["id"]}')])
            if page: rows.append([b('⬅️ قبلی',f'{action}:{target}:{page-1}')])
            if len(entries)>10: rows.append([b('بعدی ➡️',f'{action}:{target}:{page+1}')])
            rows.append([b('↩️ پرونده',f'case:{target}')])
            return await self.show(u,'🗃 بایگانی مشتری',rows)
        if action=='archive':
            table=args[0]
            if table not in ('profile_versions','receipt_history'): raise ShopError('بایگانی معتبر نیست.')
            entry=self.d.one(f'SELECT * FROM {table} WHERE id=?',integer(1))
            if not entry: raise ShopError('مورد پیدا نشد.')
            self.s.access(uid,entry['user_id'])
            if table=='receipt_history':
                await send_payload(ctx.bot,uid,json.loads(entry['payload']),prefix=f'رسید بایگانی #{entry["id"]}')
            else:
                for answer in json.loads(entry['data']):
                    value=answer['value']
                    if isinstance(value,dict) and value.get('kind') in ('photo','document'): await send_payload(ctx.bot,uid,value,prefix=answer['label'])
                    else: await u.effective_message.reply_text(answer['label']+': '+str(value.get('phone','') if isinstance(value,dict) else value))
            return
        if action=='profile_ok':
            self.s.review_profile(uid,integer(),True)
            return await self.case(u,integer())
        if action=='profile_no':
            self.s.access(uid,integer())
            return await self.ask(u,ctx,'دلیل رد و راه اصلاح ثبت‌نام را بنویسید:',{'type':'profile_no','id':integer()})
        if action in ('approve_order','reject_order'):
            order=self.d.one('SELECT * FROM orders WHERE id=?',integer())
            if not order: raise ShopError('سفارش پیدا نشد.')
            self.s.access(uid,order['user_id'])
            if action=='approve_order':
                self.s.approve_order(uid,integer())
                return await self.order(u,integer())
            return await self.ask(u,ctx,'دلیل رد رسید را بنویسید:',{'type':'reject_order','id':integer()})
        if action=='see_receipt':
            table='orders' if args[0]=='o' else 'deposits'
            row=self.d.one(f'SELECT * FROM {table} WHERE id=?',integer(1))
            if not row: raise ShopError('رسید پیدا نشد.')
            self.s.access(uid,row['user_id'])
            if not row['receipt']: raise ShopError('رسیدی ثبت نشده است.')
            await send_payload(ctx.bot,uid,json.loads(row['receipt']),prefix=f'رسید #{row["id"]}')
            return
        if action=='deposit': return await self.deposit_view(u,integer())
        if action=='dep_ok':
            self.s.review_deposit(uid,integer(),True)
            return await self.deposit_view(u,integer())
        if action=='dep_no':
            dep=self.d.one('SELECT * FROM deposits WHERE id=?',integer())
            if not dep: raise ShopError('درخواست پیدا نشد.')
            self.s.access(uid,dep['user_id'])
            return await self.ask(u,ctx,'دلیل رد رسید شارژ را بنویسید:',{'type':'dep_no','id':integer()})
        if action in ('lineinfo','deliver'):
            line=self.d.one('SELECT l.*,o.user_id FROM order_lines l JOIN orders o ON o.id=l.order_id WHERE l.id=?',integer())
            if not line: raise ShopError('قلم پیدا نشد.')
            self.s.access(uid,line['user_id'])
            if action=='deliver':
                return await self.ask(u,ctx,f'محتوای تحویل «{esc(line["title"])}» برای تمام {line["qty"]} واحد را در یک پیام متن، عکس یا فایل بفرستید. در مرحلهٔ بعد پیش‌نمایش و تأیید خواهید داشت.',{'type':'manual_payload','id':integer()})
            await self.show(u,'📝 اطلاعات قلم سفارش',[[b('↩️ سفارش',f'order:{line["order_id"]}')]])
            for answer in json.loads(line['answers']):
                value=answer['value']
                if isinstance(value,dict) and value.get('kind') in ('photo','document'): await send_payload(ctx.bot,uid,value,prefix=answer['label'])
                else: await u.effective_message.reply_text(answer['label']+': '+str(value.get('phone','') if isinstance(value,dict) else value))
            return
        if action=='manual_confirm':
            flow=ctx.user_data.get('flow',{})
            if flow.get('type')!='manual_confirm': raise ShopError('پیش‌نمایش تحویل را دوباره بسازید.')
            self.s.manual_delivery(uid,flow['id'],flow['payload'])
            ctx.user_data.pop('flow',None)
            return await self.show(u,'✅ تحویل در صف ارسال قرار گرفت. وضعیت را از سفارش پیگیری کنید.')
        # All remaining routes are owner-only, regardless of hidden menu buttons.
        self.s.owner_only(uid)
        if action in ('refpanel','refenable','refstop','refpage'):
            import referrals
            ctx.user_data.pop('flow',None)
            if action in ('refenable','refstop'):
                self.d.set('ref_on',int(action=='refenable'))
                self.s.audit(uid,action)
            return await referrals.panel(self,u,integer() if action=='refpage' else 0)
        if action.startswith('look'):
            import appearance
            return await appearance.menu(self,u,ctx,action,args)
        if action=='market_rate':
            auto=self.d.setting('ton_mode')=='auto'
            mode='خودکار' if auto else 'دستی'
            last=self.d.setting('market_rate' if auto else 'ton_rate','0')
            return await self.show(u,f'💎 حالت {mode}، آخرین نرخ ثبت‌شده {last} تومان\nنرخ خودکار از نوبیتکس یا والکس هنگام صدور فاکتور دریافت می‌شود. رفتار هنگام قطعی در تنظیمات فروش و سود قابل تغییر است. برای توقف، نرخ دستی صفر را ثبت کنید.',[[b('بررسی نرخ خودکار','market_test')],[b('تنظیم دستی یا توقف','ton_rate')],[b('بازگشت','settings')]])
        if action in ('market_test','market_on'):
            import rates
            rate,source=await rates.quote(self.d,True)
            if action=='market_on':
                self.d.set('ton_mode','auto')
                ctx.user_data.pop('flow',None)
                return await self.show(u,f'✅ نرخ خودکار فعال شد. هر TON برابر {money(rate)}',[[b('تنظیمات','settings')]])
            return await self.show(u,f'منبع • {source}\nقیمت هر TON برابر {money(rate)}\nنرخ هر فاکتور برای ۳۰ دقیقه ثابت می‌ماند.',[[b('فعال‌سازی نرخ خودکار','market_on','success')],[b('انصراف','market_rate')]])
        if action=='ton_rate':
            import os
            address=esc(os.getenv('TON_ADDRESS','')[:60])
            return await self.ask(u,ctx,f'💎 آدرس دریافت در Railway (TON_ADDRESS)\n<code>{address or "تنظیم نشده"}</code>\nنرخ فعلی {self.d.setting("ton_rate","0")} تومان\nقیمت یک TON به تومان را وارد کنید. صفر برای توقف صدور فاکتور جدید. فاکتورهای قبلی محفوظ‌اند.',{'type':'ton_rate'})
        if action=='ton_save':
            flow=ctx.user_data.get('flow',{})
            if flow.get('type')!='ton_save': raise ShopError('نرخ را دوباره وارد کنید.')
            self.d.set('ton_mode','manual')
            self.d.set('ton_rate',flow['rate'])
            ctx.user_data.pop('flow',None)
            return await self.settings(u)
        if action=='sales' or action.startswith('sales_'):
            import reports
            return await reports.panel(self,u,ctx,action,args)
        if action=='owner': return await self.owner_menu(u)
        if action=='setup': return await self.setup(u,integer())
        if action=='catalog_toggle':
            self.s.owner_only(u.effective_user.id)
            return await self.settings(u)
        if action=='settings': return await self.settings(u)
        if action=='setting':
            key=args[0]
            if key not in ('shop_name','support_username','card_number','card_holder','rules','welcome'): raise ShopError('تنظیم معتبر نیست.')
            if key=='welcome':
                return await self.ask(u,ctx,'پیام خوش‌آمدگویی را بنویسید. برای نمایش نام مشتری از {name} استفاده کنید. برای بازگرداندن متن اولیه /default بفرستید.',{'type':'setting','key':key})
            if key=='support_username':
                return await self.ask(u,ctx,'نام کاربری عمومی پشتیبان را مثل @ShopSupport یا https://t.me/ShopSupport بفرستید. شناسهٔ عددی برای این قسمت مناسب نیست.',{'type':'setting','key':key})
            return await self.ask(u,ctx,'مقدار جدید را بنویسید. آیدی بدون @، شماره کارت ۱۶ رقمی و متن قوانین حداکثر ۲۰۰۰ نویسه باشد.',{'type':'setting','key':key})
        if action=='default_payment':
            return await self.show(u,'روش پرداخت پیش‌فرض ریشهٔ فروشگاه',[[b(v,'default_set:'+k)] for k,v in PAYMENTS.items() if k!='inherit'])
        if action=='default_set':
            if args[0] not in ('card','wallet','choice','ton'): raise ShopError('روش نامعتبر است.')
            self.d.set('default_payment',args[0])
            return await self.settings(u)
        if action=='launch':
            if self.d.setting('store_open')=='1':
                self.d.set('store_open','0')
                return await self.show(u,'⏸ ثبت سفارش جدید متوقف شد. سفارش‌ها و پرداخت‌های قبلی قابل رسیدگی‌اند.',[[b('⚙️ تنظیمات','settings')]])
            missing=[]
            for key,label in [('shop_name','نام فروشگاه'),('card_number','شماره کارت'),('card_holder','نام صاحب حساب'),('support_username','آیدی پشتیبانی'),('registration_ready','تأیید فرم ثبت‌نام')]:
                if not self.d.setting(key): missing.append(label)
            if not self.d.one('SELECT 1 FROM channels'): missing.append('کانال عضویت اجباری')
            if missing: raise ShopError('برای فعال‌سازی تکمیل کنید: '+ '، '.join(missing))
            self.d.set('store_open','1')
            return await self.show(u,'✅ فروشگاه فعال شد. محصولات فعال برای خرید آماده‌اند.',[[b('👑 پنل مالک','owner')]])
        if action=='manage_cat': return await self.manage_cat(u,integer(),integer(1) if len(args)>1 else 0)
        if action=='new_category': return await self.ask(u,ctx,'عنوان دستهٔ جدید را بنویسید:',{'type':'new_category','parent':integer() or None})
        if action=='new_product': return await self.ask(u,ctx,'عنوان محصول را بنویسید. محصول ابتدا غیرفعال ایجاد می‌شود تا تنظیماتش را کامل کنید.',{'type':'new_product','category':integer()})
        if action=='manage_product': return await self.manage_product(u,integer())
        if action=='edit': return await self.edit_prompt(u,ctx,args[0],integer(1),args[2])
        if action=='toggle':
            table=args[0]
            if table not in ('categories','products','variants','fields'): raise ShopError('بخش معتبر نیست.')
            if table=='products':
                product=self.d.one('SELECT * FROM products WHERE id=?',integer(1))
                if product and not product['active']:
                    return await self.show(u,f'محصول «{esc(product["title"])}» فعال شود؟\nقیمت پایه: {money(product["price"])}\nاگر گزینهٔ قیمت‌دار دارد، قیمت همان گزینه ملاک خواهد بود.\nقیمت صفر یعنی خرید رایگان؛ مبلغ محاسباتی را حتماً بررسی کنید.',[[b('✅ تأیید فعال‌سازی',f'activate_product:{integer(1)}','success')],[b('↩️ محصول',f'manage_product:{integer(1)}')]])
            self.d.run(f'UPDATE {table} SET active=1-active WHERE id=?',integer(1))
            self.s.audit(uid,'toggle_'+table,integer(1))
            return await self.after_edit(u,table,integer(1))
        if action=='activate_product':
            self.d.run('UPDATE products SET active=1 WHERE id=?',integer())
            self.s.audit(uid,'activate_product',integer())
            return await self.manage_product(u,integer())
        if action=='payment':
            table=args[0]
            if table not in ('categories','products'): raise ShopError('بخش معتبر نیست.')
            return await self.show(u,'روش پرداخت را انتخاب کنید. تنظیم مستقل محصول بر دسته اولویت دارد؛ گزینهٔ «پیروی» از نزدیک‌ترین دسته با تنظیم مستقل استفاده می‌کند.',[[b(v,f'payset:{table}:{integer(1)}:{k}')] for k,v in PAYMENTS.items()])
        if action=='payset':
            table=args[0]
            if table not in ('categories','products') or args[2] not in PAYMENTS: raise ShopError('تنظیم معتبر نیست.')
            self.d.set(f'pay_{table}_{integer(1)}',args[2])
            return await self.after_edit(u,table,integer(1))
        if action=='delivery_mode':
            return await self.show(u,'روش تحویل محصول\nدر سفارش‌های قبلی روش ثبت‌شده تغییر نمی‌کند.',[[b('👤 دستی توسط مسئول سفارش',f'delivery_set:{integer()}:manual')],[b('🔐 خودکار از موجودی ازقبل ثبت‌شده',f'delivery_set:{integer()}:auto')]])
        if action=='delivery_set':
            if args[1] not in ('manual','auto'): raise ShopError('روش معتبر نیست.')
            self.d.run('UPDATE products SET delivery=? WHERE id=?',args[1],integer())
            return await self.manage_product(u,integer())
        if action=='variants': return await self.variants(u,integer())
        if action=='new_variant': return await self.ask(u,ctx,'عنوان گزینه (مثل آمریکا / ۱۰ دلار) را بنویسید:',{'type':'new_variant','pid':integer()})
        if action=='variant':
            v=self.d.one('SELECT * FROM variants WHERE id=?',integer())
            if not v: raise ShopError('گزینه پیدا نشد.')
            rows=[[b('✏️ عنوان',f'edit:variants:{v["id"]}:title'),b('💰 قیمت تومان',f'edit:variants:{v["id"]}:price')],
                  [b('📦 موجودی',f'edit:variants:{v["id"]}:stock'),b('⏸ فعال / غیرفعال',f'toggle:variants:{v["id"]}')],
                  [b('🔐 موجودی خودکار',f'inventory:{v["product_id"]}:{v["id"]}')],[b('↩️ گزینه‌ها',f'variants:{v["product_id"]}')]]
            return await self.show(u,f'🎛 {esc(v["title"])}\nقیمت: {money(v["price"])}\nموجودی: {v["stock"] if v["stock"] is not None else "بدون شمارش"}\nفعال: {"بله" if v["active"] else "خیر"}',rows)
        if action=='fields': return await self.field_list(u,integer())
        if action=='form_ready':
            self.d.set('registration_ready','1')
            return await self.show(u,'✅ فرم ثبت‌نام آماده اعلام شد. حتی فرم بدون فیلد، تأیید مسئول پرونده را برای خرید لازم دارد.',[[b('🛠 ادامهٔ راه‌اندازی','setup:3')]])
        if action=='new_field': return await self.ask(u,ctx,'عنوان سؤال را بنویسید:',{'type':'new_field','pid':integer() or None})
        if action=='field_kind':
            flow=ctx.user_data.get('flow',{})
            if flow.get('type')!='field_kind' or args[0] not in KINDS: raise ShopError('فرم را دوباره باز کنید.')
            flow.update(type='field_required',kind=args[0])
            ctx.user_data['flow']=flow
            return await self.show(u,'پاسخ به این سؤال الزامی باشد؟',[[b('اجباری','field_required:1'),b('اختیاری','field_required:0')]])
        if action=='field_required':
            flow=ctx.user_data.get('flow',{})
            if flow.get('type')!='field_required' or integer() not in (0,1): raise ShopError('فرم را دوباره باز کنید.')
            self.d.run('INSERT INTO fields(product_id,label,kind,required) VALUES(?,?,?,?)',flow['pid'],flow['label'],flow['kind'],integer())
            ctx.user_data.pop('flow',None)
            return await self.field_list(u,flow['pid'] or 0)
        if action=='field':
            f=self.d.one('SELECT * FROM fields WHERE id=?',integer())
            if not f: raise ShopError('فیلد پیدا نشد.')
            return await self.show(u,f'📝 {esc(f["label"])}\nنوع: {KINDS[f["kind"]]}\nاجباری: {"بله" if f["required"] else "خیر"}\nفعال: {"بله" if f["active"] else "خیر"}',[
                [b('✏️ عنوان',f'edit:fields:{f["id"]}:label'),b('↕️ ترتیب',f'edit:fields:{f["id"]}:position')],
                [b('🎛 تغییر نوع پاسخ',f'change_field_kind:{f["id"]}')],
                [b('اجباری / اختیاری',f'field_toggle_required:{f["id"]}'),b('⏸ فعال / غیرفعال',f'toggle:fields:{f["id"]}')],
                [b('↩️ فرم',f'fields:{f["product_id"] or 0}')]])
        if action=='change_field_kind':
            return await self.show(u,'نوع پاسخ جدید را انتخاب کنید. سوابق قبلی با محتوای اصلی در بایگانی باقی می‌مانند.',chunks([b(label,f'change_field_set:{integer()}:{kind}') for kind,label in KINDS.items()]))
        if action=='change_field_set':
            if args[1] not in KINDS: raise ShopError('نوع معتبر نیست.')
            self.d.run('UPDATE fields SET kind=? WHERE id=?',args[1],integer())
            return await self.after_edit(u,'fields',integer())
        if action=='field_toggle_required':
            self.d.run('UPDATE fields SET required=1-required WHERE id=?',integer())
            f=self.d.one('SELECT * FROM fields WHERE id=?',integer())
            return await self.field_list(u,f['product_id'] or 0)
        if action=='inventory': return await self.inventory(u,integer(),integer(1))
        if action in ('add_unit','bulk_units'):
            return await self.ask(u,ctx,'یک متن، عکس یا فایل بفرستید.' if action=='add_unit' else 'کدهای متنی را بفرستید؛ هر خط دقیقاً یک واحد مستقل (حداکثر ۲۰۰ خط).',{'type':action,'pid':integer(),'vid':integer(1) or None})
        if action=='units':
            pid,vid,page=integer(),integer(1),integer(2)
            units=self.d.all('SELECT * FROM inventory WHERE product_id=? AND variant_id IS ? ORDER BY id DESC LIMIT 11 OFFSET ?',pid,vid or None,page*10)
            rows=[[b(f'واحد #{x["id"]} · {INVENTORY_STATUS[x["status"]]}',f'unit:{x["id"]}')] for x in units[:10]]
            if page: rows.append([b('⬅️ قبلی',f'units:{pid}:{vid}:{page-1}')])
            if len(units)>10: rows.append([b('بعدی ➡️',f'units:{pid}:{vid}:{page+1}')])
            rows.append([b('↩️ موجودی',f'inventory:{pid}:{vid}')])
            return await self.show(u,'🗃 موجودی — فقط واحد آماده قابل غیرفعال‌شدن است.',rows)
        if action=='unit':
            unit=self.d.one('SELECT * FROM inventory WHERE id=?',integer())
            if not unit: raise ShopError('واحد پیدا نشد.')
            await send_payload(ctx.bot,uid,json.loads(unit['payload']),prefix=f'موجودی #{unit["id"]} / {INVENTORY_STATUS[unit["status"]]}')
            rows=[[b('↩️ موجودی',f'inventory:{unit["product_id"]}:{unit["variant_id"] or 0}')]]
            if unit['status']=='available': rows.insert(0,[b('🗑 خارج‌کردن از فروش',f'retire:{unit["id"]}','danger')])
            return await self.show(u,'جزئیات واحد موجودی',rows)
        if action=='retire':
            unit=self.d.one('SELECT * FROM inventory WHERE id=?',integer())
            if not unit or not self.d.run("UPDATE inventory SET status='retired' WHERE id=? AND status='available'",integer()).rowcount: raise ShopError('واحد قابل حذف از فروش نیست.')
            return await self.inventory(u,unit['product_id'],unit['variant_id'] or 0)
        if action=='admins': return await self.admins(u)
        if action=='new_admin': return await self.ask(u,ctx,'شناسهٔ عددی ادمین را وارد کنید. سپس آیدی چت را در صفحهٔ ادمین تنظیم کنید؛ ادمین باید /start بزند.',{'type':'new_admin'})
        if action=='admin':
            a=self.d.one('SELECT * FROM admins WHERE id=?',integer())
            if not a: raise ShopError('ادمین پیدا نشد.')
            return await self.show(u,f'🧑‍💼 ادمین {a["id"]}\n@{esc(a["username"])}\nفعال: {"بله" if a["active"] else "خیر"}',[
                [b('✏️ آیدی پشتیبانی',f'admin_username:{a["id"]}')],[b('⏸ تغییر وضعیت ادمین',f'admin_toggle:{a["id"]}','danger')],[b('↩️ ادمین‌ها','admins')]])
        if action=='admin_username': return await self.ask(u,ctx,'آیدی چت ادمین را بدون @ وارد کنید:',{'type':'admin_username','id':integer()})
        if action=='admin_toggle':
            with self.d.tx():
                self.d.run('UPDATE admins SET active=1-active WHERE id=?',integer())
                a=self.d.one('SELECT * FROM admins WHERE id=?',integer())
                if a and not a['active']: self.d.run('UPDATE users SET admin_id=NULL WHERE admin_id=?',integer())
                self.s.audit(uid,'admin_toggle',integer())
            return await self.admins(u)
        if action=='assign':
            target=integer()
            rows=[[b('👑 خود مالک',f'assign_set:{target}:{self.s.owner}')]]
            rows += [[b(f'{a["id"]} @{a["username"]}',f'assign_set:{target}:{a["id"]}')] for a in self.d.all('SELECT * FROM admins WHERE active=1 AND id<>?',target)]
            return await self.show(u,'مسئول ثبت‌نام و سفارش‌های این مشتری را انتخاب کنید.',rows)
        if action=='assign_set':
            self.s.assign(uid,integer(),integer(1))
            return await self.case(u,integer())
        if action=='block':
            if integer()==self.s.owner: raise ShopError('مالک قابل مسدودکردن نیست.')
            self.d.run('UPDATE users SET blocked=1-blocked WHERE id=?',integer())
            self.s.audit(uid,'block_toggle',integer())
            return await self.case(u,integer())
        if action=='adjust': return await self.ask(u,ctx,'مبلغ تغییر را به تومان وارد کنید؛ مثبت برای افزایش و منفی برای کاهش. مرحلهٔ بعد تأیید می‌گیرید.',{'type':'adjust','id':integer()})
        if action=='adjust_confirm':
            flow=ctx.user_data.get('flow',{})
            if flow.get('type')!='adjust_confirm': raise ShopError('درخواست را دوباره ثبت کنید.')
            self.s.change_wallet(uid,flow['id'],flow['amount'],flow['key'],'اصلاح موجودی توسط مالک')
            ctx.user_data.pop('flow',None)
            return await self.case(u,flow['id'])
        if action=='purge':
            return await self.show(u,'مدارک ثبت‌نام این مشتری از بایگانی ربات پاک و وضعیت ثبت‌نام دوباره پیش‌نویس شود؟ نسخه‌های قبلی در چت تلگرام با این کار حذف نمی‌شوند.',[[b('🗑 بله، پاک شود',f'purge_confirm:{integer()}','danger')],[b('انصراف',f'case:{integer()}')]])
        if action=='purge_confirm':
            self.s.purge_documents(uid,integer())
            return await self.case(u,integer())
        if action=='channels': return await self.channels(u)
        if action=='new_channel': return await self.ask(u,ctx,'شناسهٔ عددی کانال (با -100 شروع می‌شود) را وارد کنید. ربات باید ادمین کانال باشد.',{'type':'channel_id'})
        if action=='delete_channel':
            self.d.run('DELETE FROM channels WHERE id=?',integer())
            if not self.d.one('SELECT 1 FROM channels'): self.d.set('store_open','0')
            return await self.channels(u)
        if action=='broadcast': return await self.ask(u,ctx,'پیام همگانی را به صورت متن، عکس یا فایل بفرستید. پیش از ارسال تأیید خواهید داشت.',{'type':'broadcast'})
        if action=='broadcast_confirm':
            flow=ctx.user_data.get('flow',{})
            if flow.get('type')!='broadcast_confirm': raise ShopError('پیام را دوباره انتخاب کنید.')
            bid=self.s.create_broadcast(uid,flow['payload'])
            ctx.user_data.pop('flow',None)
            return await self.show(u,f'📣 ارسال همگانی #{bid} در صف قرار گرفت. نتیجه در گزارش مالک قابل مشاهده است.')
        if action=='refund':
            return await self.ask(u,ctx,'مبلغ بازپرداخت را به تومان وارد کنید (صفر برای بستن بدون بازپرداخت). برای سفارش منقضی، سهم کیف پول قبلاً برگشته است.',{'type':'refund_amount','id':integer()})
        if action=='refund_method':
            flow=ctx.user_data.get('flow',{})
            if flow.get('type')!='refund_method' or args[0] not in ('wallet','bank'): raise ShopError('درخواست را دوباره باز کنید.')
            flow.update(type='refund_reason',method=args[0])
            return await self.ask(u,ctx,'دلیل تسویه را بنویسید. در روش بانکی، ابتدا واریز را خارج از ربات انجام دهید؛ ربات صرفاً ثبت می‌کند.',flow)
        if action=='refund_confirm':
            flow=ctx.user_data.get('flow',{})
            if flow.get('type')!='refund_confirm': raise ShopError('درخواست را دوباره ثبت کنید.')
            self.s.refund(uid,flow['id'],flow['method'],flow['amount'],flow['reason'])
            ctx.user_data.pop('flow',None)
            return await self.order(u,flow['id'])
        if action=='uncertain':
            did=integer()
            d=self.d.one("SELECT * FROM deliveries WHERE id=? AND status='uncertain'",did)
            if not d: raise ShopError('ارسال نامشخص پیدا نشد.')
            return await self.show(u,f'⚠️ ارسال #{did} ممکن است به مشتری رسیده باشد. ابتدا با مشتری بررسی کنید. تکرار ممکن است همان کد را دوباره بفرستد.',[
                [b('✅ دریافت مشتری تأیید شد',f'delivery_resolve:{did}:sent','success')],[b('🔄 دریافت نشده؛ ارسال مجدد همان محتوا',f'delivery_resolve:{did}:retry','danger')]])
        if action=='delivery_resolve':
            did=integer()
            d=self.d.one("SELECT * FROM deliveries WHERE id=? AND status='uncertain'",did)
            if not d: raise ShopError('وضعیت قبلاً تعیین شده است.')
            if args[1]=='sent': self.s.delivery_sent(did,0)
            elif args[1]=='retry': self.d.run("UPDATE deliveries SET status='pending' WHERE id=?",did)
            else: raise ShopError('گزینه معتبر نیست.')
            self.s.audit(uid,'delivery_resolve',did,args[1])
            return await self.show(u,'✅ تصمیم ثبت شد.')
        if action=='report': return await self.report(u)
        if action=='backup':
            output=io.BytesIO()
            # SQLite backup uses a separate connection so WAL changes are included consistently.
            import tempfile
            from pathlib import Path
            with tempfile.TemporaryDirectory() as temp:
                path=Path(temp)/'localshop-backup.db'
                conn=sqlite3.connect(path)
                self.d.conn.backup(conn)
                conn.close()
                output.write(path.read_bytes())
            output.seek(0)
            await ctx.bot.send_document(uid,output,filename='localshop-backup.db',caption='بکاپ کامل؛ شامل اطلاعات شخصی و موجودی کدها. در محل امن نگهداری کنید.')
            self.s.audit(uid,'backup')
            return
        raise ShopError('این دکمه قدیمی است؛ منوی اصلی را باز کنید.')

    async def deposit_view(self,u,did):
        dep=self.d.one('SELECT * FROM deposits WHERE id=?',did)
        if not dep: raise ShopError('درخواست پیدا نشد.')
        self.s.access(u.effective_user.id,dep['user_id'])
        rows=[[b('👤 پرونده',f'case:{dep["user_id"]}')]]
        if dep['receipt']: rows.append([b('🧾 مشاهدهٔ رسید',f'see_receipt:d:{did}')])
        if dep['status']=='pending': rows.append([b('✅ تأیید شارژ',f'dep_ok:{did}','success'),b('❌ رد',f'dep_no:{did}','danger')])
        await self.show(u,f'💳 شارژ #{did}\nمشتری: {dep["user_id"]}\nمبلغ: {money(dep["amount"])}\nوضعیت: {STATUS.get(dep["status"],dep["status"])}\n{esc(dep["reason"])}',rows)

    async def edit_prompt(self,u,ctx,table,rid,key):
        allowed={'categories':{'title','position','parent_id'},'products':{'title','description','photo','price','display_price','stock','position','category_id'},'variants':{'title','price','stock'},'fields':{'label','position'}}
        if table not in allowed or key not in allowed[table]: raise ShopError('فیلد قابل ویرایش نیست.')
        row=self.d.one(f'SELECT * FROM {table} WHERE id=?',rid)
        if not row: raise ShopError('مورد پیدا نشد.')
        current='بدون شمارش' if row[key] is None else ('عکس ثبت‌شده' if key=='photo' and row[key] else row[key])
        prompt=f'مقدار جدید «{EDIT_LABELS[key]}» را بفرستید.\nمقدار فعلی: {esc(current)}'
        if key=='stock': prompt+='\nاین عدد موجودی قابل فروش فعلی است، جدا از سفارش‌های رزروشده. «رد کردن» = بدون شمارش موجودی.'
        if key in ('parent_id','category_id'): prompt+='\nشناسهٔ دسته را از صفحهٔ مدیریت دسته بردارید. برای انتقال دسته به ریشه، صفر بفرستید.'
        if key=='photo': prompt+='\nعکس ارسال کنید. «رد کردن» عکس را حذف می‌کند.'
        await self.ask(u,ctx,prompt,{'type':'edit','table':table,'id':rid,'key':key},optional=key in ('stock','photo','description','display_price'))

    async def after_edit(self,u,table,rid):
        if table=='categories': return await self.manage_cat(u,rid)
        if table=='products': return await self.manage_product(u,rid)
        row=self.d.one(f'SELECT * FROM {table} WHERE id=?',rid)
        if table=='variants': return await self.variants(u,row['product_id'])
        return await self.field_list(u,row['product_id'] or 0)

    async def report(self,u):
        self.s.owner_only(u.effective_user.id)
        text='📊 گزارش فروشگاه\n'
        text+=f'\nمشتریان: {self.d.one("SELECT count(*) n FROM users")["n"]}'
        text+=f'\nمجموع موجودی کیف پول‌ها: {money(self.d.one("SELECT coalesce(sum(balance),0) n FROM users")["n"])}'
        for row in self.d.all('SELECT status,count(*) n FROM orders GROUP BY status'):
            text+=f'\nسفارش {STATUS[row["status"]]}: {row["n"]}'
        for row in self.d.all('SELECT b.id,t.status,count(*) n FROM broadcasts b JOIN broadcast_targets t ON t.broadcast_id=b.id GROUP BY b.id,t.status ORDER BY b.id DESC LIMIT 12'):
            text+=f'\nهمگانی #{row["id"]}: {OUTCOME.get(row["status"],row["status"])} = {row["n"]}'
        text+='\n\nآخرین فعالیت‌های مدیریتی:'
        for row in self.d.all('SELECT * FROM audit ORDER BY id DESC LIMIT 10'):
            text+=f'\n{row["actor"]} · {esc(ACTION_LABELS.get(row["action"],row["action"]))} · {esc(row["object_id"])}'
        rows=[[b('👥 بایگانی مشتریان','cases:0'),b('🧑‍💼 رسیدگی سفارش‌ها','work')]]
        for row in self.d.all("SELECT id FROM orders WHERE status='expired' AND receipt IS NOT NULL ORDER BY id DESC LIMIT 10"):
            rows.append([b(f'⚠️ رسید دیرهنگام #{row["id"]}',f'order:{row["id"]}')])
        for row in self.d.all("SELECT DISTINCT l.order_id FROM deliveries d JOIN order_lines l ON l.id=d.line_id WHERE d.status='uncertain' LIMIT 10"):
            rows.append([b(f'⚠️ ارسال نامشخص #{row["order_id"]}',f'order:{row["order_id"]}')])
        await self.show(u,text,rows)

    async def input(self,u,ctx,skip=False):
        flow=ctx.user_data.get('flow')
        if not flow:
            return await self.show(u,'برای ادامه از منو استفاده کنید.')
        typ=flow['type']
        if typ=='appearance':
            import appearance
            return await appearance.receive(self,u,ctx)
        uid=u.effective_user.id
        message=u.effective_message
        text=(message.text or '').strip() if not skip else ''
        if typ.startswith('premium_'):return await premium.receive(self,u,ctx,flow,text)
        if typ.startswith('star_'):return await stars.receive(self,u,ctx,flow,text)
        if typ.startswith('wa_'):
            import activation
            return await activation.receive(self,u,ctx,flow,text)
        if typ.startswith('ex_'): return await exchange.input_flow(self,u,ctx,flow,text)
        if typ.startswith('discount_'):
            import discounts
            return await discounts.receive(self,u,ctx,flow,text)
        owner_flows={'setting','new_category','new_product','edit','new_variant','variant_price','new_field','field_kind','field_required','add_unit','bulk_units','new_admin','admin_username','channel_id','channel_title','channel_url','broadcast','broadcast_confirm','refund_amount','refund_method','refund_reason','refund_confirm','adjust','adjust_confirm'}
        if typ in owner_flows: self.s.owner_only(uid)
        if typ in ('profile','item'):
            if flow.get('stage') in ('confirm','payment'): raise ShopError('از دکمهٔ تأیید یا انتخاب روش پرداخت استفاده کنید.')
            f=self.d.one('SELECT * FROM fields WHERE id=? AND active=1',flow.get('field_id'))
            if not f: raise ShopError('فرم تغییر کرده است؛ از ابتدا باز کنید.')
            if skip:
                if f['required']: raise ShopError('این فیلد اجباری است.')
                value=None
            elif f['kind']=='phone':
                contact=message.contact
                value={'user_id':contact.user_id,'phone':contact.phone_number} if contact else None
            elif f['kind'] in ('photo','document'): value=payload(message)
            else: value=text
            if value is not None: self.s.validate_answer(f,value,uid)
            elif not skip: raise ShopError('شماره را با دکمهٔ اشتراک شمارهٔ خودتان بفرستید.')
            flow['answers'][str(f['id'])]=value
            if typ=='profile':
                self.d.run('INSERT INTO profiles VALUES(?,?,?) ON CONFLICT(user_id,field_id) DO UPDATE SET value=excluded.value',uid,f['id'],dumps(value))
            flow['index']+=1
            return await self.next_field(u,ctx,flow)
        if typ=='cart_qty':
            item=self.d.one('SELECT * FROM cart WHERE user_id=? AND id=?',uid,flow['id'])
            if not item: raise ShopError('این قلم دیگر در سبد نیست.')
            with self.d.tx():
                self.d.run('DELETE FROM cart WHERE id=?',item['id'])
                self.s.add_cart(uid,item['product_id'],item['variant_id'],number(text),item['method'],json.loads(item['answers']))
            ctx.user_data.pop('flow',None)
            return await self.cart(u,ctx)
        if typ=='qty':
            qty=number(text)
            if not 1<=qty<=100: raise ShopError('تعداد بین ۱ تا ۱۰۰ باشد.')
            flow.update(type='item',qty=qty,index=0,answers={})
            return await self.next_field(u,ctx,flow)
        if typ=='order_receipt':
            self.s.submit_order_receipt(uid,flow['id'],payload(message))
            ctx.user_data.pop('flow',None)
            return await self.order(u,flow['id'])
        if typ=='ton_amount':
            n=exchange.units(text)
            rate,_=await exchange.rate(self.d)
            inv=self.ton.issue(uid,n*rate//NANO,rate,exact=n)
            ctx.user_data.pop('flow',None)
            return await self.ton.display(self,u,inv)
        if typ=='ton_rate':
            self.s.owner_only(uid)
            rate=number(text)
            if not 0<=rate<=10**10: raise ShopError('نرخ نامعتبر است.')
            ctx.user_data['flow']={'type':'ton_save','rate':rate}
            return await self.show(u,f'نرخ هر TON برابر {money(rate)} ثبت شود؟ صفر صدور فاکتور جدید را می‌بندد.',[[b('تأیید','ton_save','success')]])
        if typ=='topup':
            did=self.s.new_deposit(uid,number(text))
            return await self.ask(u,ctx,f'مبلغ {money(number(text))} را به کارت <code>{esc(self.d.setting("card_number"))}</code> به نام {esc(self.d.setting("card_holder"))} واریز و رسید را ارسال کنید.',{'type':'deposit_receipt','id':did})
        if typ=='deposit_receipt':
            self.s.submit_deposit(uid,flow['id'],payload(message))
            ctx.user_data.pop('flow',None)
            return await self.show(u,'✅ رسید شارژ ثبت شد و منتظر تأیید مسئول پرونده است.')
        if typ=='search_users':
            ctx.user_data.pop('flow',None)
            return await self.cases(u,query=text.lstrip('@'))
        if typ=='profile_no':
            if not text: raise ShopError('دلیل را بنویسید.')
            self.s.review_profile(uid,flow['id'],False,text[:1000])
            ctx.user_data.pop('flow',None)
            return await self.case(u,flow['id'])
        if typ=='reject_order':
            if not text: raise ShopError('دلیل را بنویسید.')
            self.s.reject_order(uid,flow['id'],text[:1000])
            ctx.user_data.pop('flow',None)
            return await self.order(u,flow['id'])
        if typ=='dep_no':
            if not text: raise ShopError('دلیل را بنویسید.')
            self.s.review_deposit(uid,flow['id'],False,text[:1000])
            ctx.user_data.pop('flow',None)
            return await self.deposit_view(u,flow['id'])
        if typ=='manual_payload':
            line=self.d.one('SELECT o.user_id FROM order_lines l JOIN orders o ON o.id=l.order_id WHERE l.id=?',flow['id'])
            if not line: raise ShopError('قلم پیدا نشد.')
            self.s.access(uid,line['user_id'])
            data=payload(message)
            await send_payload(ctx.bot,uid,data,prefix='پیش‌نمایش تحویل')
            flow.update(type='manual_confirm',payload=data)
            ctx.user_data['flow']=flow
            return await self.show(u,'همین محتوا برای مشتری ارسال شود؟ مطمئن شوید همهٔ واحدهای این قلم را پوشش می‌دهد.',[[b('✅ تأیید و تحویل','manual_confirm','success')]])
        if typ=='setting':
            key=flow['key']
            if not text or len(text)>2000: raise ShopError('متن بین ۱ تا ۲۰۰۰ نویسه باشد.')
            if key=='welcome':
                if text=='/default':text='خوش آمدید {name}'
                if len(text)>1000 or text.count('{name}')>2:raise ShopError('حداکثر ۱۰۰۰ نویسه و دو بار {name} مجاز است.')
            if key=='shop_name' and len(text)>80: raise ShopError('نام فروشگاه حداکثر ۸۰ نویسه باشد.')
            if key=='support_username':
                text=text.lstrip('@')
                text=re.sub(r'^(?:https?://)?t[.]me/', '', text, flags=re.I).rstrip('/')
                if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{3,31}',text): raise ShopError('نام کاربری عمومی تلگرام مثل @ShopSupport وارد کنید. شناسه عددی پذیرفته نمی‌شود.')
            if key=='card_number':
                text=text.translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹','0123456789')).replace(' ','').replace('-','')
                if not re.fullmatch(r'\d{16}',text): raise ShopError('شماره کارت باید ۱۶ رقم باشد.')
            self.d.set(key,text)
            if key in ('welcome','rules','shop_name','card_holder'): richtext.save(self.d,'setting:'+key,message,text)
            ctx.user_data.pop('flow',None)
            return await self.settings(u)
        if typ in ('new_category','new_product','new_variant','new_field'):
            if not text or len(text)>80: raise ShopError('عنوان بین ۱ تا ۸۰ نویسه باشد.')
            if typ=='new_category':
                rid=self.d.run('INSERT INTO categories(parent_id,title) VALUES(?,?)',flow['parent'],text).lastrowid
                richtext.save(self.d,f'categories:{rid}:title',message,text,f'browse:{rid}')
                ctx.user_data.pop('flow',None)
                return await self.manage_cat(u,rid)
            if typ=='new_product':
                rid=self.d.run('INSERT INTO products(category_id,title) VALUES(?,?)',flow['category'],text).lastrowid
                richtext.save(self.d,f'products:{rid}:title',message,text,f'product:{rid}')
                ctx.user_data.pop('flow',None)
                return await self.manage_product(u,rid)
            if typ=='new_variant':
                flow.update(type='variant_price',title=text)
                return await self.ask(u,ctx,'مبلغ محاسباتی این گزینه را به تومان وارد کنید:',flow)
            flow.update(type='field_kind',label=text)
            ctx.user_data['flow']=flow
            return await self.show(u,'نوع پاسخ را انتخاب کنید:',chunks([b(label,'field_kind:'+kind) for kind,label in KINDS.items()]))
        if typ=='variant_price':
            price=number(text)
            if not 0<=price<=10**12: raise ShopError('قیمت باید بین صفر و یک تریلیون تومان باشد.')
            self.d.run('INSERT INTO variants(product_id,title,price) VALUES(?,?,?)',flow['pid'],flow['title'],price)
            ctx.user_data.pop('flow',None)
            return await self.variants(u,flow['pid'])
        if typ=='edit':
            table,key,rid=flow['table'],flow['key'],flow['id']
            if key=='photo':
                if skip: value=''
                elif message.photo: value=message.photo[-1].file_id
                else: raise ShopError('عکس را ارسال کنید.')
            elif key in ('price','stock','position','parent_id','category_id'):
                value=None if skip and key=='stock' else number(text)
                if value is not None and value<0 and key!='position': raise ShopError('عدد منفی مجاز نیست.')
                if key in ('price','stock') and value is not None and value>10**12: raise ShopError('این مقدار حداکثر یک تریلیون است.')
                if key=='parent_id':
                    value=value or None
                    parent=value
                    while parent:
                        if parent==rid: raise ShopError('دسته نمی‌تواند زیرمجموعهٔ خودش شود.')
                        c=self.d.one('SELECT parent_id FROM categories WHERE id=?',parent)
                        if not c: raise ShopError('دستهٔ بالاتر پیدا نشد.')
                        parent=c['parent_id']
                if key=='category_id' and not self.d.one('SELECT 1 FROM categories WHERE id=?',value): raise ShopError('دسته پیدا نشد.')
            else:
                value='' if skip else text
                maxlen=2000 if key=='description' else 80
                if len(value)>maxlen or (not value and key in ('title','label')): raise ShopError(f'متن معتبر تا {maxlen} نویسه وارد کنید.')
            self.d.run(f'UPDATE {table} SET {key}=? WHERE id=?',value,rid)
            if key in ('title','description','label','display_price'):
                button=({'products':'product','categories':'browse'}.get(table)+':'+str(rid)) if key=='title' and table in ('products','categories') else None
                richtext.save(self.d,f'{table}:{rid}:{key}',message,value,button)
            self.s.audit(uid,'edit_'+table,rid,key)
            ctx.user_data.pop('flow',None)
            return await self.after_edit(u,table,rid)
        if typ in ('add_unit','bulk_units'):
            if typ=='add_unit': self.s.add_inventory(uid,flow['pid'],flow['vid'],payload(message))
            else:
                codes=[x.strip() for x in text.splitlines() if x.strip()]
                if not 1<=len(codes)<=200: raise ShopError('بین ۱ تا ۲۰۰ خط کد بفرستید.')
                with self.d.tx():
                    for code in codes: self.s.add_inventory(uid,flow['pid'],flow['vid'],{'kind':'text','text':code})
            ctx.user_data.pop('flow',None)
            return await self.inventory(u,flow['pid'],flow['vid'] or 0)
        if typ=='new_admin':
            aid=number(text)
            if aid<=0 or aid==self.s.owner: raise ShopError('شناسهٔ مثبت ادمین را وارد کنید؛ مالک از قبل تمام دسترسی‌ها را دارد.')
            user=self.s.user(aid)
            self.d.run('INSERT INTO admins(id,username) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET active=1',aid,user['username'] if user else '')
            self.s.audit(uid,'admin_add',aid)
            ctx.user_data.pop('flow',None)
            return await self.admins(u)
        if typ=='admin_username':
            text=text.lstrip('@')
            text=re.sub(r'^(?:https?://)?t[.]me/', '', text, flags=re.I).rstrip('/')
            if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{3,31}',text): raise ShopError('نام کاربری عمومی تلگرام مثل @ShopSupport وارد کنید. شناسه عددی پذیرفته نمی‌شود.')
            self.d.run('UPDATE admins SET username=? WHERE id=?',text,flow['id'])
            ctx.user_data.pop('flow',None)
            return await self.admins(u)
        if typ=='sales_input':
            import reports
            return await reports.configure(self,u,ctx,text)
        if typ=='channel_id':
            cid=number(text)
            chat=await ctx.bot.get_chat(cid)
            if chat.type!='channel': raise ShopError('شناسه باید مربوط به کانال باشد.')
            me=await ctx.bot.get_chat_member(cid,ctx.bot.id)
            if me.status not in ('administrator','creator'): raise ShopError('ابتدا ربات را ادمین کانال کنید.')
            flow.update(type='channel_url',cid=cid,title=chat.title or str(cid))
            return await self.ask(u,ctx,'لینک عضویت عمومی یا دعوت کانال را وارد کنید (https://t.me/...):',flow)
        if typ=='channel_url':
            if not re.fullmatch(r'https://t\.me/[^\s]+',text): raise ShopError('لینک معتبر تلگرام بفرستید.')
            self.d.run('INSERT INTO channels VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,url=excluded.url',flow['cid'],flow['title'],text)
            ctx.user_data.pop('flow',None)
            return await self.channels(u)
        if typ=='broadcast':
            data=payload(message)
            entities=message.entities if message.text else message.caption_entities
            data['custom']=[e.to_dict() for e in entities if e.type=='custom_emoji']
            await send_payload(ctx.bot,uid,data,prefix='پیش‌نمایش پیام همگانی')
            ctx.user_data['flow']={'type':'broadcast_confirm','payload':data}
            return await self.show(u,'این پیام برای تمام کاربران غیرمسدود ارسال شود؟',[[b('📣 تأیید ارسال','broadcast_confirm','success')]])
        if typ=='adjust':
            amount=number(text)
            flow.update(type='adjust_confirm',amount=amount,key=secrets.token_hex(12))
            ctx.user_data['flow']=flow
            return await self.show(u,f'تغییر موجودی مشتری {flow["id"]}: {amount:+,} تومان. تأیید می‌کنید؟',[[b('✅ تأیید اصلاح','adjust_confirm','success')]])
        if typ=='refund_amount':
            amount=number(text)
            if amount<0: raise ShopError('مبلغ منفی مجاز نیست.')
            flow.update(type='refund_method',amount=amount)
            ctx.user_data['flow']=flow
            return await self.show(u,'روش تسویه را انتخاب کنید:',[[b('👛 واریز به کیف پول','refund_method:wallet')],[b('💳 ثبت بازپرداخت بانکی انجام‌شده','refund_method:bank')]])
        if typ=='refund_reason':
            if not text: raise ShopError('توضیح لازم است.')
            flow.update(type='refund_confirm',reason=text[:1000])
            ctx.user_data['flow']=flow
            return await self.show(u,f'سفارش #{flow["id"]} با مبلغ {money(flow["amount"])} و روش {"کیف پول" if flow["method"]=="wallet" else "بانکی انجام‌شده"} بسته شود؟\n{esc(flow["reason"])}',[[b('✅ تأیید نهایی تسویه','refund_confirm','danger')]])
        raise ShopError('برای این مرحله از دکمه‌ها استفاده کنید یا منوی اصلی را بزنید.')
