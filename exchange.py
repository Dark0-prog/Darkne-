"""TON purchase, direct payment quotes and owner settings."""
import secrets
import re
import html
import time
from decimal import Decimal
import rates,payouts
from db import now
from shop import ShopError,number
from ton import NANO,amount,raw

def decimal_value(text,digits):
    text=text.strip().translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫','01234567890123456789.'))
    if len(text)>30 or not re.fullmatch(r'[0-9]+(?:\.[0-9]{1,'+str(digits)+'})?',text):
        raise ShopError(f'عدد مثبت با حداکثر {digits} رقم اعشار وارد کنید.')
    return Decimal(text)

def units(text):
    n=int(decimal_value(text,9)*NANO)
    if n<NANO//10:raise ShopError('حداقل مقدار ۰٫۱ TON است.')
    if n>=2**63:raise ShopError('مقدار خارج از ظرفیت عددی سیستم است.')
    return n

async def rate(d,sale=False):
    mode=d.setting('ton_mode','manual')
    base=int(d.setting('ton_rate','0'))
    source='دستی'
    if mode=='auto':
        try:base,source=await rates.quote(d)
        except ShopError:
            if d.setting('fallback')!='1' or base<=0:raise
            source='نرخ دستی پشتیبان'
    if base<=0:raise ShopError('نرخ TON غیرفعال است.')
    bp=int(d.setting('sell_bp' if sale else 'pay_bp','0'))
    value=(base*(10000+bp)+9999)//10000
    if not 0<value<=10**10:raise ShopError('نرخ نهایی نامعتبر است.')
    return value,source

def purchase(shop,uid,f):
    d=shop.db
    with d.tx():
        old=d.one('SELECT * FROM orders WHERE request_key=? AND user_id=?',f['ref'],uid)
        if old:return old['id']
        user=shop.user(uid)
        if user['status']!='approved' or user['blocked'] or d.setting('store_open')!='1' or d.setting('sell_enabled')!='1':
            raise ShopError('فروش TON برای این حساب فعال نیست.')
        if now()>=f['until']:raise ShopError('زمان پیش‌فاکتور تمام شد. دوباره قیمت بگیرید.')
        wa=f.get('activation',False)
        if wa:
            import activation
            if not user['username'] or user['username']!=f['username'] or activation.fee(d)!=(f['fee'],f['description']):
                raise ShopError('هزینه یا نام کاربری تغییر کرده است. دوباره سفارش دهید.')
        else:raw(f['address'])
        total=(f['rate']*f['nano']+NANO-1)//NANO
        if wa:total+=f['fee']
        bank=f['method']=='card'
        if bank and not d.setting('card_number'):raise ShopError('کارت فروشگاه تنظیم نشده است.')
        if total>=2**63:raise ShopError('مبلغ خارج از ظرفیت عددی است.')
        oid=d.run('INSERT INTO orders(user_id,status,wallet_amount,card_amount,created_at,expires_at,request_key) VALUES(?,?,?,?,?,?,?)',
                  uid,'awaiting_receipt' if bank else 'paid',0 if bank else total,total if bank else 0,now(),now()+600,f['ref']).lastrowid
        if not bank:shop.wallet(uid,-total,'sale:'+str(oid),f'خرید TON #{oid}')
        state='queued' if d.setting('auto_send')=='1' and payouts.configured() else 'manual'
        if wa:state='activation'
        d.run('INSERT INTO ton_sales(oid,destination,nano,memo,rate,ref,state) VALUES(?,?,?,?,?,?,?)',
              oid,f['address'],f['nano'],f['memo'],f['rate'],f['ref'],state)
        if wa:
            d.run('INSERT INTO wallet_activation VALUES(?,?,?,?)',oid,f['username'],f['fee'],f['description'])
            status='منتظر پرداخت بانکی' if bank else 'پرداخت شد'
            shop.notify(shop.owner,f'👛 @{f["username"]} به فعالسازی ولت تلگرام نیاز دارد.\n{amount(f["nano"])} TON + فعالسازی {f["fee"]:,} تومان\n{status} /order_{oid}',f'activation:{oid}')

        else:shop.alert(uid,f'💎 خرید {amount(f["nano"])} TON توسط {uid} /order_{oid}',f'sale:{oid}')
        return oid

def detail(s,wa=None):
    value=(s['rate']*s['nano']+NANO-1)//NANO
    text=f'\n💎 مقدار خرید <code>{amount(s["nano"])}</code> TON\nنرخ فروش {s["rate"]:,} تومان\nقیمت TON خریداری‌شده {value:,} تومان'
    if wa:
        text+=f'\n👛 فعالسازی ولت تلگرام برای @{html.escape(wa["username"])}\nهزینه {html.escape(wa["description"])}، معادل {wa["fee"]:,} تومان'
    if not s['destination']:return text+'\nآدرس و ممو پس از پرداخت و هماهنگی با مالک ثبت می‌شود. تحویل دستی است.'
    return text+f'\nآدرس دریافت\n<code>{html.escape(s["destination"])}</code>\nممو <code>{html.escape(s["memo"]) or "ندارد"}</code>'

async def panel(ui,u):
    from ui import b
    d=ui.d
    text=(f'💎 تنظیمات TON\nسود فروش {int(d.setting("sell_bp","0"))/100:g}٪\nتعدیل نرخ دریافت {int(d.setting("pay_bp","0"))/100:g}٪'
          f'\nنرخ دستی ذخیره‌شده {int(d.setting("ton_rate","0")):,} تومان'
          '\nدرصد مثبت دریافت، ارزش تومانی هر TON ورودی را افزایش می‌دهد. برای کاهش، عدد منفی وارد کنید.'
          '\nدرصد فروش به قیمت پایه اضافه می‌شود. کارمزد ارسال با فروشگاه است.')
    rows=[[b('👛 هزینه فعالسازی ولت تلگرام','wa_panel')],[b('درصد سود فروش','ex_sell_bp'),b('درصد نرخ دریافت','ex_pay_bp')],
          [b('غیرفعال کردن فروش' if d.setting('sell_enabled')=='1' else 'فعال کردن فروش TON','ex_sell_enabled')],
          [b('توقف هنگام قطع نرخ' if d.setting('fallback')=='1' else 'استفاده از نرخ دستی هنگام قطعی','ex_fallback')],
          [b('توقف ارسال خودکار' if d.setting('auto_send')=='1' else 'بررسی و فعال‌سازی ارسال خودکار','ex_auto_send')],
          [b('نرخ بازار و دستی','market_rate')]]
    text+='\nهنگام قطعی '+('استفاده از نرخ دستی' if d.setting('fallback')=='1' else 'توقف دریافت نرخ جدید')
    await ui.show(u,text,rows)

async def preview(ui,u,ctx,f):
    from ui import b
    if 'rate' not in f:
        f['rate'],source=await rate(ui.d,True)
        f.update(source=source,until=now()+120,ref='sale_'+secrets.token_hex(14))
    f.update(type='ex_confirm',destination=f['address'])
    ctx.user_data['flow']=f
    total=(f['nano']*f['rate']+NANO-1)//NANO
    wa=f if f.get('activation') else None
    if wa:total+=f['fee']
    await ui.show(u,'🧾 فاکتور خرید TON'+detail(f,wa)+f'\nمنبع {f["source"]}\nمبلغ نهایی <b>{total:,} تومان</b>\nاعتبار پیش‌فاکتور ۲ دقیقه است. جزئیات سفارش را قبل از تأیید بررسی کنید. با انتخاب روش زیر سفارش ثبت می‌شود.',
                  [[b('تأیید و کسر از کیف پول','ex_wallet:'+f['ref'],'success')],[b('تأیید و کارت‌به‌کارت','ex_card:'+f['ref'])],[b('انصراف','home','danger')]])

async def callback(ui,u,ctx,action,args):
    from ui import b
    uid=u.effective_user.id
    d=ui.d
    f=ctx.user_data.get('flow',{})
    if action in ('ex_buy','ex_existing'):
        if d.setting('sell_enabled')!='1' or d.setting('store_open')!='1':raise ShopError('فروش TON فعال نیست.')
        if ui.s.user(uid)['status']!='approved':raise ShopError('ثبت‌نام باید تأیید شود.')
        import activation
        ctx.user_data['flow']={'type':'ex_address'}
        rows=[]
        text='💎 خرید TON از فروشگاه\nآدرس عمومی ولت دریافت روی شبکه اصلی TON را بفرستید (UQ یا EQ).'
        if action=='ex_buy' and d.setting('activation_unit'):
            rows.append([b('💎 ولت دارم، ادامه خرید TON','ex_existing','success')])
            text+='\nاگر ولت دارید، مستقیم آدرس را بفرستید یا دکمهٔ ادامه خرید را بزنید. هزینهٔ فعالسازی فقط با درخواست شما اضافه می‌شود.'
            text+='\nولت ندارید؟ هزینه فعالسازی '+activation.label(d)+'\nبا انتخاب فعالسازی، نام کاربری شما برای هماهنگی به مالک ارسال می‌شود.'
            rows.append([b('فعالسازی ولت تلگرام','wa_request')])
        if action=='ex_existing':rows.append([b('بازگشت','ex_buy')])
        return await ui.show(u,text,rows)
    if action=='ex_none' and f.get('type')=='ex_memo':
        f['memo']=''
        return await preview(ui,u,ctx,f)
    if action in ('ex_wallet','ex_card'):
        if f.get('type')!='ex_confirm' or args!=[f['ref']]:raise ShopError('این پیش‌فاکتور فعال نیست.')
        f['method']=action[3:]
        oid=purchase(ui.s,uid,f)
        ctx.user_data.pop('flow',None)
        return await ui.order(u,oid)
    if action=='ex_sent':
        oid=number(args[0])
        row=d.one("SELECT * FROM orders WHERE id=? AND status='paid'",oid)
        if not row:raise ShopError('سفارش معتبر نیست.')
        ui.s.access(uid,row['user_id'])
        return await ui.ask(u,ctx,'فقط پس از اطمینان از انتقال واقعی، هش تراکنش TON را در قالب ۶۴ رقم هگز ارسال کنید.',{'type':'ex_hash','id':oid})
    ui.s.owner_only(uid)
    key=action[3:]
    if key in ('sell_bp','pay_bp'):
        return await ui.ask(u,ctx,'درصد را وارد کنید. مثلاً ۵ یا ۲٫۵'+('، برای نرخ دریافت عدد منفی هم مجاز است.' if key=='pay_bp' else ' برای سود فروش.'),{'type':'ex_percent','key':key})
    if key in ('auto_send','sell_enabled','fallback'):
        value=d.setting(key)!='1'
        if value and key=='auto_send':
            if not payouts.configured():raise ShopError('متغیرهای CRYPTOMUS_MERCHANT_ID و CRYPTOMUS_PAYOUT_KEY تنظیم نشده‌اند.')
            try:ok=await payouts.available()
            except Exception:ok=False
            if not ok:raise ShopError('سرویس پرداخت TON در حساب در دسترس نیست. تحویل دستی برقرار است.')
        if value and key=='fallback' and not int(d.setting('ton_rate','0')):raise ShopError('ابتدا نرخ دستی مثبت ذخیره و سپس نرخ خودکار را فعال کنید.')
        d.set(key,int(value))
        ui.s.audit(uid,'ton_'+key,int(value))
    return await panel(ui,u)

async def input_flow(ui,u,ctx,f,text):
    from ui import b
    uid=u.effective_user.id
    typ=f['type']
    if typ=='ex_address':
        raw(text)
        price,_=await rate(ui.d,True)
        return await ui.ask(u,ctx,f'هر TON فعلاً {price:,} تومان است. مقدار TON را وارد کنید. حداقل ۰٫۱ و نمونه ۰٫۵ یا ۲٫۵',{'type':'ex_qty','address':text})
    if typ=='ex_qty':
        f.update(nano=units(text),type='ex_memo')
        return await ui.show(u,'ممو (کامنت) مقصد را دقیق بفرستید. اگر ولت ممو نمی‌خواهد گزینهٔ زیر را بزنید.',[[b('ممو ندارم','ex_none')]])
    if typ=='ex_memo':
        if not text or len(text.encode())>64 or not text.isprintable():raise ShopError('ممو کوتاه و تک‌خطی تا ۶۴ بایت باشد.')
        f['memo']=text
        return await preview(ui,u,ctx,f)
    if typ=='ex_hash':
        if not re.fullmatch('[a-fA-F0-9]{64}',text):raise ShopError('هش تراکنش ۶۴ نویسه باشد.')
        payouts.finish(ui.s,f['id'],text.lower(),uid)
        ctx.user_data.pop('flow',None)
        return await ui.order(u,f['id'])
    if typ=='ex_percent':
        ui.s.owner_only(uid)
        negative=text.startswith('-')
        bp=int(decimal_value(text[1:] if negative else text,2)*100)*(-1 if negative else 1)
        if bp<=-10000 or (bp<0 and f['key']=='sell_bp') or bp>1000000:raise ShopError('درصد معتبر نیست.')
        ui.d.set(f['key'],bp)
        ctx.user_data.pop('flow',None)
        return await panel(ui,u)
    raise ShopError('از دکمهٔ پیش‌فاکتور استفاده کنید.')
