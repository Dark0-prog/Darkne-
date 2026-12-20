import richtext
"""Fixed Stars product and per-line recipients."""
import re
import secrets
from html import escape
from shop import ShopError,number

from db import now


TITLE='خرید پرمیوم تلگرام'
STATUS={'pending':'منتظر پیگیری مالک','done':'تحویل شد','cancelled':'لغو شد'}

def title(d):
    return d.setting('premium_title',TITLE)

PLANS=(1,3,6,12)

def price(d,n):
    return int(d.setting('premium_price_'+str(quantity(n)),'0'))

def prices(d):
    return tuple(price(d,n) for n in PLANS)

def enabled(d):
    return d.setting('premium_active','0')=='1' and any(prices(d))

def cost(n,unit):
    quantity(n)
    total=unit
    if not 0<total<2**63:raise ShopError('مبلغ خارج از ظرفیت محاسبه است.')
    return total

def eligible(ui,uid):
    user=ui.s.user(uid)
    if not enabled(ui.d) or ui.d.setting('store_open')!='1':
        raise ShopError('ثبت درخواست پرمیوم فعال نیست.')
    if user['status']!='approved' or user['blocked']:
        raise ShopError('برای خرید، ابتدا ثبت‌نام خود را تکمیل کنید.')

def quantity(qty):
    if qty not in PLANS:raise ShopError('مدت اشتراک نامعتبر است.')
    return qty

def username(text):
    name=text.strip().removeprefix('@')
    if not re.fullmatch('[a-zA-Z][a-zA-Z0-9_]{2,30}[a-zA-Z0-9]',name):
        raise ShopError('نام کاربری گیرنده را مثل @example بفرستید. لینک یا شناسه عددی پذیرفته نمی‌شود.')
    return '@'+name


def recipient(row):
    return 'برای دیگری · '+row['gift'] if row['gift'] else 'برای خودم'

async def ask_qty(ui,u,ctx):
    eligible(ui,u.effective_user.id)
    from ui import b
    ctx.user_data['flow']={'type':'premium_qty'}
    await ui.show(u,f'💎 <b>{richtext.render(ui.d,"setting:premium_title",title(ui.d))}</b>\n{richtext.render(ui.d,"setting:premium_description",ui.d.setting("premium_description"))}\nمدت اشتراک را انتخاب کنید.',[[b(f'{n} ماهه • {price(ui.d,n):,} تومان',f'premium_plan:{n}')] for n in PLANS if price(ui.d,n)>0]+[[b('بازگشت','home' if ui.d.setting('catalog_home','1')=='1' else 'browse:0')]])

async def panel(ui,u):
    from ui import b
    ui.s.owner_only(u.effective_user.id)
    d=ui.d
    count=d.one("SELECT count(*) FROM premium_requests WHERE status='pending'")[0]
    text=f'💎 {escape(title(d))}\n{escape(d.setting("premium_description"))}\nتحویل دستی • پرداخت آزمایشی کیف پول\nوضعیت {"فعال" if enabled(d) else "خاموش"}'
    rows=[[b(f'قیمت {n} ماهه: {price(d,n):,} تومان',f'premium_price:{n}')] for n in PLANS]
    rows += [[b(f'درخواست‌های باز ({count})','premium_pending:0')],[b('تاریخچه','premium_history:0')],[b('ویرایش عنوان','premium_title'),b('ویرایش توضیحات','premium_description')],[b('تغییر وضعیت فروش','premium_toggle')],[b('پنل مالک','owner')]]
    return await ui.show(u,text,rows)

async def callback(ui,u,ctx,action,args):
    from ui import b
    uid=u.effective_user.id
    d=ui.d
    f=ctx.user_data.get('flow',{})
    if action=='premium_buy':return await ask_qty(ui,u,ctx)
    if action=='premium_plan':
        if f.get('type')!='premium_qty':raise ShopError('خرید را دوباره باز کنید.')
        return await choose(ui,u,ctx,quantity(number(args[0])))
    if action=='premium_setplan':
        eligible(ui,uid)
        if f.get('type')!='premium_change' or args[0]!=f['token']:raise ShopError('سبد را دوباره باز کنید.')
        n=quantity(number(args[1]))
        cost(n,price(d,n))
        if not d.run("UPDATE premium_requests SET qty=? WHERE id=? AND uid=? AND status='cart'",n,f['rid'],uid).rowcount:raise ShopError('سبد تغییر کرده است.')
        ctx.user_data.pop('flow',None)
        return await ui.cart(u,ctx)
    if action=='premium_self':
        if f.get('type')!='premium_who' or args!=[f['token']]:raise ShopError('مدت پرمیوم را دوباره مشخص کنید.')
        return await verify(ui,u,ctx,f,'')
    if action in ('premium_yes','premium_no'):
        if f.get('type')!='premium_verify' or args!=[f['token']]:raise ShopError('این تأییدیه قدیمی است.')
        if action=='premium_no':return await choose(ui,u,ctx,f['qty'])
        return await preview(ui,u,ctx,f,f['gift'])
    if action in ('premium_confirm','premium_pay','premium_back'):
        if f.get('type')!='premium_review' or args!=[f['token']]:raise ShopError('این پیش‌فاکتور دیگر معتبر نیست.')
        if action=='premium_back':return await choose(ui,u,ctx,f['qty'])
        if price(d,f['qty'])!=f['unit']:
            return await preview(ui,u,ctx,f,f['gift'],True)
        if action=='premium_pay':
            total=submit(ui,uid,None,f)
            ctx.user_data.pop('flow',None)
            return await ui.show(u,f'✅ سفارش ثبت شد. {total:,} تومان از کیف پول کسر شد.\nمانده {ui.s.user(uid)["balance"]:,} تومان',[[b('پیگیری سفارش','premium_mine:0')]])
        return await add(ui,u,ctx,f,f['gift'])
    if action=='premium_remove':
        d.run("DELETE FROM premium_requests WHERE id=? AND uid=? AND status='cart'",number(args[0]),uid)
        return await ui.cart(u,ctx)
    if action=='premium_change':
        rid=number(args[0])
        if not d.one("SELECT 1 FROM premium_requests WHERE id=? AND uid=? AND status='cart'",rid,uid):raise ShopError('سبد تغییر کرده است.')
        token=secrets.token_hex(8)
        ctx.user_data['flow']=dict(type='premium_change',rid=rid,token=token)
        return await ui.show(u,'مدت جدید را انتخاب کنید.',[[b(f'{n} ماهه',f'premium_setplan:{token}:{n}')] for n in PLANS if price(d,n)>0])
    if action=='premium_submit':
        total=submit(ui,uid,args[0])
        ctx.user_data.pop('flow',None)
        return await ui.show(u,f'✅ سفارش پرمیوم ثبت شد. {total:,} تومان از کیف پول شما کسر شد.\nمانده {ui.s.user(uid)["balance"]:,} تومان\nاز سفارش‌های من پیگیری کنید.',[[b('درخواست‌های من','premium_mine:0')],[b('سبد خرید','cart')]])
    if action=='premium_mine':return await listing(ui,u,action,number(args[0]))
    if action=='premium_view':return await view(ui,u,number(args[0]))
    ui.s.owner_only(uid)
    ctx.user_data.pop('flow',None)
    if action in ('premium_pending','premium_history'):return await listing(ui,u,action,number(args[0]))
    if action in ('premium_done','premium_cancelled'):
        rid=number(args[0])
        state=action[8:]
        with d.tx():
            row=d.one("SELECT * FROM premium_requests WHERE id=? AND status='pending'",rid)
            if not row:raise ShopError('این درخواست قبلاً تعیین تکلیف شده است.')
            d.run('UPDATE premium_requests SET status=?,closed=? WHERE id=?',state,now(),rid)
            refund=''
            if state=='done':
                import reports
                reports.enqueue(d,'premium',rid)
            if state=='cancelled':
                charge=d.one('SELECT paid FROM premium_charges WHERE rid=? AND refunded=0',rid)
                if charge:
                    ui.s.wallet(row['uid'],charge['paid'],f'premium-refund:{rid}',f'برگشت خرید پرمیوم #{rid}')
                    d.run('UPDATE premium_charges SET refunded=1 WHERE rid=?',rid)
                    refund=f'\n{charge["paid"]:,} تومان به کیف پول برگشت.'
            ui.s.audit(uid,action,rid)
            ui.s.notify(row['uid'],f'💎 درخواست پرمیوم #{rid}، {row["qty"]:,} ماهه، {recipient(row)} • {STATUS[state]}{refund}',f'premium-result:{rid}')
        return await view(ui,u,rid)
    if action=='premium_toggle':
        if d.setting('premium_active','0')!='1' and not any(prices(d)):raise ShopError('ابتدا قیمت پلن پرمیوم را تعیین کنید.')
        d.set('premium_active',int(d.setting('premium_active','0')!='1'))
        ui.s.audit(uid,'premium_toggle')
    key=action[8:]
    if key=='price':
        n=quantity(number(args[0]))
        return await ui.ask(u,ctx,'قیمت پلن به تومان (صفر برای توقف پلن)',dict(type='premium_edit',key='price',plan=n))
    prompts={'price':'قیمت هر یک پرمیوم را به تومان وارد کنید. مثلاً ۲۵۰۰','title':'عنوان محصول را بنویسید.','description':'توضیحات محصول را بفرستید.'}
    if key in prompts:return await ui.ask(u,ctx,prompts[key],dict(type='premium_edit',key=key))
    return await panel(ui,u)

async def receive(ui,u,ctx,f,text):
    from ui import b
    import secrets
    uid=u.effective_user.id
    if f['type']=='premium_edit':
        ui.s.owner_only(uid)
        field=f['key']
        limit={'price':16,'title':60,'description':1000}[field]
        if not text or len(text)>limit:raise ShopError(f'بین یک تا {limit} نویسه وارد کنید.')
        if field=='price':
            text=number(text)
            if not 0<=text<=10**10:raise ShopError('قیمت باید عدد صحیح غیرمنفی تا ۱۰ میلیارد تومان باشد.')
        ui.d.set('premium_'+field+('_'+str(f['plan']) if field=='price' else ''),text)
        if field in ('title','description'): richtext.save(ui.d,'setting:premium_'+field,u.effective_message,text,'premium_buy' if field=='title' else None)
        ui.s.audit(uid,'premium_'+field)
        ctx.user_data.pop('flow',None)
        return await panel(ui,u)
    if f['type']=='premium_who':
        if not text.startswith('@'):raise ShopError('نام کاربری را با @ بفرستید. مثال @example')
        name=username(text)
        if name[1:].lower()==(u.effective_user.username or '').lower():name=''
        return await verify(ui,u,ctx,f,name)
    raise ShopError('از دکمهٔ تأیید یا اصلاح گیرنده استفاده کنید.')

async def choose(ui,u,ctx,n):
    from ui import b
    eligible(ui,u.effective_user.id)
    cost(n,price(ui.d,n))
    token=secrets.token_hex(8)
    ctx.user_data['flow']=dict(type='premium_who',qty=n,token=token)
    return await ui.show(u,f'💎 {n:,} پرمیوم\nنام کاربری تلگرام گیرنده را همراه @ بفرستید.\n✅ <code>@example</code>\n❌ example\nبرای خرید برای حساب خودتان، دکمهٔ زیر را بزنید.',[[b('برای خودم','premium_self:'+token,'success')]])

async def verify(ui,u,ctx,f,gift):
    from ui import b
    token=secrets.token_hex(8)
    ctx.user_data['flow']=dict(type='premium_verify',qty=f['qty'],gift=gift,token=token)
    name=u.effective_user.username
    target=gift or ('@'+name if name else 'حساب خودم')
    return await ui.show(u,f'<b>{escape(target)}</b>\n\nآیا این گیرنده را تأیید می‌کنید؟',
                         [[b('✅ بله','premium_yes:'+token,'success'),b('❌ خیر','premium_no:'+token,'danger')]])

async def preview(ui,u,ctx,f,gift,changed=False):
    from ui import b
    uid=u.effective_user.id
    eligible(ui,uid)
    unit=price(ui.d,f['qty'])
    n=f['qty']
    total=cost(n,unit)
    token=secrets.token_hex(8)
    ctx.user_data['flow']=dict(type='premium_review',qty=n,gift=gift,unit=unit,token=token)
    name=ui.s.user(uid)['username']
    target=gift or ('برای خودم'+(' · @'+name if name else ''))
    text='⚠️ قیمت تغییر کرده است. مبلغ جدید را بررسی کنید.\n' if changed else ''
    balance=ui.s.user(uid)['balance']
    text+=(f'🧾 <b>فاکتور خرید پرمیوم</b>\n\n💎 مدت {n:,} ماهه\n👤 گیرنده <b>{escape(target)}</b>\n'
           f'قیمت پلن پرمیوم {unit:,} تومان\n👛 موجودی کیف پول {balance:,} تومان\n\n'
           f'💰 مبلغ نهایی <b>{total:,} تومان</b>\n')
    rows=[]
    if balance>=total:
        text+=f'مانده پس از خرید {balance-total:,} تومان\nبا تأیید، مبلغ از کیف پول کسر و سفارش ثبت می‌شود.'
        rows.append([b('✅ تأیید و پرداخت','premium_pay:'+token,'success')])
    else:
        text+=f'کسری موجودی {total-balance:,} تومان. برای حفظ سفارش، آن را به سبد اضافه کنید.'
        rows.append([b('شارژ کیف پول','wallet')])
    rows+=[[b('🧺 افزودن به سبد بدون پرداخت','premium_confirm:'+token)],
           [b('اصلاح گیرنده','premium_back:'+token),b('انصراف','home','danger')]]
    return await ui.show(u,text,rows)

async def add(ui,u,ctx,f,gift=''):
    from ui import b
    uid=u.effective_user.id
    eligible(ui,uid)
    with ui.d.tx():
        if ui.s.cart_size(uid)>=12:raise ShopError('ظرفیت سبد ۱۲ قلم است.')
        ui.d.run('INSERT INTO premium_requests(uid,qty,gift) VALUES(?,?,?)',uid,quantity(f['qty']),gift)
    ctx.user_data.pop('flow',None)
    return await ui.show(u,'💎 پرمیوم به سبد اضافه شد. برای ثبت، مدت و گیرنده را در سبد بررسی کنید.',[[b('🧺 مشاهدهٔ سبد','cart')],[b('💎 خرید پرمیوم دیگر','premium_buy')]])

def drafts(d,uid):
    return d.all("SELECT * FROM premium_requests WHERE uid=? AND status='cart' ORDER BY id",uid)

def signature(items,unit):
    import hashlib
    return hashlib.sha256(repr((unit,[(r['id'],r['qty'],r['gift']) for r in items])).encode()).hexdigest()[:32]

def section(d,items,rows):
    from ui import b
    if not items:return ''
    unit=prices(d)
    total=sum(price(d,r['qty']) for r in items)
    text=f'\n💎 <b>{escape(title(d))}</b>'
    for i,r in enumerate(items,1):
        text+=f'\n{i}. {r["qty"]:,} ماهه • {escape(recipient(r))} • {price(d,r["qty"]):,} تومان'
        rows.append([b(f'✏️ مدت پرمیوم {i}',f'premium_change:{r["id"]}'),b(f'حذف پرمیوم {i}',f'premium_remove:{r["id"]}','danger')])
    if not enabled(d) or any(not price(d,r['qty']) for r in items):
        text+='\nفروش پرمیوم متوقف است.\n'
    elif total>=2**63:
        text+='\nمبلغ بیش از ظرفیت است. مدت را کم کنید.\n'
    else:
        text+=f'\nجمع پرمیوم <b>{total:,} تومان</b>\nبا تأیید نهایی، این مبلغ از کیف پول کسر می‌شود. سایر محصولات جداگانه ثبت می‌شوند.\n'
        rows.append([b(f'✅ ثبت پرمیوم و پرداخت {total:,} تومان','premium_submit:'+signature(items,unit),'success')])
    return text

def submit(ui,uid,key,direct=None):
    d=ui.d
    with d.tx():
        eligible(ui,uid)
        unit=prices(d)
        if direct:
            if direct['unit']!=price(d,direct['qty']):raise ShopError('قیمت تغییر کرده است. دوباره بررسی کنید.')
            rid=d.run("INSERT INTO premium_requests(uid,qty,gift) VALUES(?,?,?)",uid,quantity(direct['qty']),direct['gift']).lastrowid
            items=[d.one("SELECT * FROM premium_requests WHERE id=?",rid)]
        else:
            items=drafts(d,uid)
            if not items or key!=signature(items,unit):raise ShopError('سبد یا قیمت تغییر کرده یا قبلاً ثبت شده است. سبد را باز کنید.')
        total=sum(cost(r['qty'],price(d,r['qty'])) for r in items)
        user=ui.s.user(uid)
        if total>user['balance']:raise ShopError('موجودی کافی نیست. کیف پول را شارژ کنید. سبد شما حفظ شده است.')
        who='@'+user['username'] if user['username'] else user['name']
        for r in items:
            rid=r['id']
            paid=cost(r['qty'],price(d,r['qty']))
            ui.s.wallet(uid,-paid,f'premium-pay:{rid}',f'خرید پرمیوم #{rid}')
            d.run('INSERT INTO premium_charges(rid,unit,paid) VALUES(?,?,?)',rid,price(d,r['qty']),paid)
            d.run("UPDATE premium_requests SET status='pending',submitted=? WHERE id=?",now(),rid)
            target=r['gift'] or who
            ui.s.notify(ui.s.owner,f'💎 درخواست #{rid} از {who}\n{r["qty"]:,} ماهه پرمیوم • {recipient(r)}\nگیرنده {target}\nپرداخت از کیف پول {paid:,} تومان\n/premium_{rid}',f'premium-new:{rid}')

        return total

async def listing(ui,u,action,page):
    from ui import b
    page=max(0,min(page,100000000))
    where={'premium_mine':"uid=? AND status!='cart'",'premium_history':"status!='cart'",'premium_pending':"status='pending'"}[action]
    params=[u.effective_user.id] if action=='premium_mine' else []
    if action!='premium_mine':ui.s.owner_only(u.effective_user.id)
    items=ui.d.all(f'SELECT * FROM premium_requests WHERE {where} ORDER BY submitted DESC,id DESC LIMIT 11 OFFSET ?',*params,page*10)
    rows=[[b(f'#{r["id"]} · {r["qty"]:,} ماهه 💎 · {STATUS[r["status"]]}',f'premium_view:{r["id"]}')] for r in items[:10]]
    nav=[]
    if page:nav.append(b('قبلی',f'{action}:{page-1}'))
    if len(items)>10:nav.append(b('بعدی',f'{action}:{page+1}'))
    if nav:rows.append(nav)
    if action!='premium_mine':rows.append([b('مدیریت پرمیوم','premium_panel')])
    await ui.show(u,'💎 درخواست‌های پرمیوم'+('' if items else ' • موردی پیدا نشد.'),rows)

async def view(ui,u,rid):
    from telegram import InlineKeyboardButton
    from ui import b
    uid=u.effective_user.id
    r=ui.d.one("SELECT * FROM premium_requests WHERE id=? AND status!='cart'",rid)
    if not r or uid not in (r['uid'],ui.s.owner):raise ShopError('درخواست در دسترس نیست.')
    user=ui.s.user(r['uid'])
    who='@'+user['username'] if user['username'] else user['name']
    text=f'💎 درخواست #{rid}\nمدت {r["qty"]:,} ماهه\n{escape(recipient(r))}\nسفارش‌دهنده {escape(who)}\nوضعیت {STATUS[r["status"]]}'
    charge=ui.d.one('SELECT * FROM premium_charges WHERE rid=?',rid)
    if charge:
        text+=f'\nقیمت پلن {charge["unit"]:,} تومان\nمبلغ {charge["paid"]:,} تومان • '+('برگشت به کیف پول' if charge['refunded'] else 'پرداخت شد')
    else:text+='\nدرخواست قبلی، بدون کسر از کیف پول'
    rows=[]
    if uid==ui.s.owner:
        rows.append([b('پروندهٔ مشتری',f'case:{r["uid"]}')])
        if user['username']:rows.append([InlineKeyboardButton('گفت‌وگو با مشتری',url='https://t.me/'+user['username'])])
        if r['status']=='pending':
            text+='\nپس از بررسی گیرنده و تحویل واقعی، نتیجه را ثبت کنید.'
            rows.append([b('تحویل انجام شد',f'premium_done:{rid}','success'),b('لغو و بازگشت وجه' if charge else 'لغو درخواست',f'premium_cancelled:{rid}','danger')])
        rows.append([b('درخواست‌های باز','premium_pending:0')])
    else:rows.append([b('درخواست‌های من','premium_mine:0')])
    await ui.show(u,text,rows)
