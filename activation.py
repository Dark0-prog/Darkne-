"""Optional Telegram wallet assistance attached to a TON order."""
from html import escape
from db import now
from shop import number,ShopError
from ton import NANO,raw

def label(d):
    unit=d.setting('activation_unit')
    n=int(d.setting('activation_price','0'))
    if unit=='cent':return f'{n:,} سنت آمریکا'
    if unit=='toman':return f'{n:,} تومان'
    return 'غیرفعال'

def fee(d):
    n=int(d.setting('activation_price','0'))
    unit=d.setting('activation_unit')
    if unit=='cent':
        dollar=int(d.setting('activation_usd','0'))
        if not dollar:raise ShopError('نرخ دلار برای هزینه فعالسازی تعیین نشده است.')
        return (n*dollar+99)//100,label(d)+f' با دلار {dollar:,} تومانی'
    if unit=='toman':return n,label(d)
    raise ShopError('فعالسازی ولت در حال حاضر غیرفعال است.')

async def panel(ui,u):
    from ui import b
    ui.s.owner_only(u.effective_user.id)
    d=ui.d
    await ui.show(u,'👛 فعالسازی ولت تلگرام\nهزینه فعلی '+label(d)+
        f'\nنرخ دستی هر دلار {int(d.setting("activation_usd","0")):,} تومان'+
        '\nدر حالت سنت، نرخ دلار را خودتان به‌روز کنید. تغییر هزینه شامل سفارش‌های ثبت‌شده نمی‌شود.',
        [[b('هزینه به تومان','wa_toman'),b('هزینه به سنت دلار','wa_cent')],
         [b('نرخ دلار به تومان','wa_usd')],
         [b('غیرفعال کردن خدمت','wa_off','danger')],[b('تنظیمات TON','ex_panel')]])

async def callback(ui,u,ctx,action,args):
    from ui import b
    uid=u.effective_user.id
    d=ui.d
    f=ctx.user_data.get('flow',{})
    if action=='wa_request':
        if f.get('type')!='ex_address' or not d.setting('activation_unit'):
            raise ShopError('از خرید TON دوباره شروع کنید.')
        user=ui.s.user(uid)
        if not user['username']:
            raise ShopError('برای هماهنگی، در تنظیمات تلگرام یک نام کاربری عمومی انتخاب و دوباره تلاش کنید.')
        ui.s.notify(ui.s.owner,f'👛 @{user["username"]} درخواست فعالسازی ولت تلگرام دارد. هنوز سفارش نهایی نشده است.',f'wa-lead:{uid}:{now()//600}')
        from exchange import rate
        price,_=await rate(d,True)
        cost,_=fee(d)
        return await ui.ask(u,ctx,f'👛 فعالسازی ولت تلگرام برای @{escape(user["username"])}\nهزینه تقریبی {cost:,} تومان به مبلغ خرید افزوده می‌شود.\nپس از پرداخت، مالک برای فعالسازی با شما هماهنگ می‌کند. رمز، کد ورود و عبارت بازیابی را ارسال نکنید.\nهر TON فعلاً {price:,} تومان است. مقدار خرید را به TON وارد کنید (حداقل ۰٫۱).',
               dict(type='wa_qty',username=user['username']))
    if action=='wa_address':
        oid=number(args[0])
        pending(d,uid,oid)
        return await ui.ask(u,ctx,'آدرس عمومی ولت جدید را روی شبکه اصلی TON بفرستید (UQ یا EQ).',dict(type='wa_destination',oid=oid))
    if action=='wa_skip':
        if f.get('type')!='wa_memo' or args!=[str(f['oid'])]:raise ShopError('دوباره سفارش را باز کنید.')
        f['memo']=''
        return await confirm(ui,u,ctx,f)
    if action=='wa_confirm':
        if f.get('type')!='wa_confirm' or args!=[f['token']]:raise ShopError('تأیید قبلی معتبر نیست.')
        oid=f['oid']
        with d.tx():
            pending(d,uid,oid)
            d.run("UPDATE ton_sales SET destination=?,memo=?,state='manual' WHERE oid=?",f['address'],f['memo'],oid)
            ui.s.notify(ui.s.owner,f'✅ مقصد مشتری ثبت شد. تحویل دستی /order_{oid}',f'wa-ready:{oid}')
        ctx.user_data.pop('flow',None)
        return await ui.order(u,oid)
    ui.s.owner_only(uid)
    key=action[3:]
    ctx.user_data.pop('flow',None)
    if key=='off':d.set('activation_unit','')
    hints={'toman':'هزینه ثابت را به تومان وارد کنید.','cent':'هزینه را به سنت آمریکا وارد کنید. برای ۰٫۱۱ دلار عدد ۱۱ را بفرستید.','usd':'قیمت یک دلار را به تومان وارد کنید.'}
    if key in hints:
        if key=='cent' and not int(d.setting('activation_usd','0')):raise ShopError('ابتدا نرخ دلار را تعیین کنید.')
        return await ui.ask(u,ctx,hints[key],dict(type='wa_price',key=key))
    return await panel(ui,u)

def pending(d,uid,oid):
    if not d.one("""SELECT 1 FROM ton_sales s JOIN orders o ON o.id=s.oid
        JOIN wallet_activation w ON w.oid=s.oid WHERE s.oid=? AND o.user_id=?
        AND o.status='paid' AND s.state='activation'""",oid,uid):
        raise ShopError('سفارش در انتظار آدرس شما نیست.')

async def confirm(ui,u,ctx,f):
    from ui import b
    import secrets
    f.update(type='wa_confirm',token=secrets.token_hex(10))
    await ui.show(u,f'آدرس نهایی سفارش #{f["oid"]}\n<code>{escape(f["address"])}</code>\nممو <code>{escape(f["memo"]) or "ندارد"}</code>\nپس از تأیید امکان تغییر مقصد ندارید.',
        [[b('تأیید مقصد','wa_confirm:'+f['token'])],[b('اصلاح آدرس',f'wa_address:{f["oid"]}')]])

async def receive(ui,u,ctx,f,text):
    from ui import b
    import exchange
    d=ui.d
    typ=f['type']
    if typ=='wa_price':
        uid=u.effective_user.id
        ui.s.owner_only(uid)
        key=f['key']
        n=number(text)
        if not 0<n<=10**12: raise ShopError('عدد مثبت و معتبر وارد کنید.')
        with d.tx():
            if key=='usd':d.set('activation_usd',n)
            else:
                d.set('activation_unit',key)
                d.set('activation_price',n)
            ui.s.audit(uid,'activation_'+key,n)
        ctx.user_data.pop('flow',None)
        return await panel(ui,u)
    if typ=='wa_qty':
        n=exchange.units(text)
        price,source=await exchange.rate(d,True)
        cost,desc=fee(d)
        if cost+(n*price+NANO-1)//NANO>=2**63:raise ShopError('مبلغ خارج از ظرفیت عددی است.')
        import secrets
        return await exchange.preview(ui,u,ctx,dict(address='',nano=n,memo='',rate=price,source=source,
            until=now()+120,ref='sale_'+secrets.token_hex(14),activation=True,
            username=f['username'],fee=cost,description=desc))
    if typ=='wa_destination':
        raw(text)
        f.update(type='wa_memo',address=text)
        return await ui.show(u,'مموی مقصد را وارد کنید یا گزینه زیر را بزنید.',[[b('ممو ندارم',f'wa_skip:{f["oid"]}')]])
    if typ=='wa_memo':
        if not text or not text.isprintable() or len(text.encode())>64:raise ShopError('ممو باید تک‌خطی و حداکثر ۶۴ بایت باشد.')
        f['memo']=text
        return await confirm(ui,u,ctx,f)
    raise ShopError('از دکمهٔ تأیید مقصد استفاده کنید.')
