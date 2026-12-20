import richtext
"""Fixed Stars product and per-line recipients."""
import re
import secrets
from html import escape
from shop import ShopError,number

from db import now
from telegram import InlineKeyboardButton

TITLE='خرید استارز تلگرام'
STATUS={'pending':'منتظر پیگیری مالک','done':'تحویل شد','cancelled':'لغو شد'}

def title(d):
    return d.setting('star_title',TITLE)

def price(d):
    return int(d.setting('star_price','0'))

def enabled(d):
    return d.setting('star_active','0')=='1' and price(d)>0

def cost(n,unit):
    total=quantity(n)*unit
    if not 0<total<2**63:raise ShopError('مبلغ خارج از ظرفیت محاسبه است.')
    return total

def eligible(ui,uid):
    user=ui.s.user(uid)
    if not enabled(ui.d) or ui.d.setting('store_open')!='1':
        raise ShopError('ثبت درخواست استارز فعال نیست.')
    if user['status']!='approved' or user['blocked']:
        raise ShopError('برای خرید، ابتدا ثبت‌نام خود را تکمیل کنید.')

def parse_qty(text):
    if not re.fullmatch(r'(?:-?\d+|\d{1,3}(?:[,٬]\d{3})+)',text):
        raise ShopError('تعداد استارز باید عدد صحیح باشد. حداقل ۵۰ عدد است.')
    return quantity(number(text))

def quantity(qty):
    if not isinstance(qty,int) or qty<50:
        raise ShopError('حداقل خرید ۵۰ استارز است. عدد صحیح ۵۰ یا بیشتر بفرستید.')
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
    ctx.user_data['flow']={'type':'star_qty'}
    text=(f'⭐ <b>{richtext.render(ui.d,"setting:star_title",title(ui.d))}</b>\n{richtext.render(ui.d,"setting:star_description",ui.d.setting("star_description"))}\n'
          f'💰 قیمت هر استارز {price(ui.d):,} تومان\n📊 حداقل خرید ۵۰ عدد\n\n👇 تعداد استارز مورد نیاز خود را وارد کنید.')
    await ui.show(u,text,[[b('👛 خرید با کل موجودی','star_max','success')],[b('بازگشت','browse:0','danger')]])

async def panel(ui,u):
    from ui import b
    ui.s.owner_only(u.effective_user.id)
    d=ui.d
    count=d.one("SELECT count(*) FROM star_requests WHERE status='pending'")[0]
    text=f'⭐ {escape(title(d))}\n{escape(d.setting("star_description"))}\nحداقل ۵۰ عدد • تحویل دستی\nقیمت هر استارز {price(d):,} تومان\nوضعیت {"فعال" if enabled(d) else "خاموش"}\nپرداخت با کیف پول تومانی برای آزمایش است. تلگرام برای کالای دیجیتال پرداخت XTR می‌خواهد.'
    rows=[[b('💰 ویرایش قیمت هر استارز','star_price')],[b(f'درخواست‌های باز ({count})','star_pending:0')],[b('تاریخچهٔ درخواست‌ها','star_history:0')],
          [b('ویرایش عنوان','star_title'),b('ویرایش توضیحات','star_description')],
          [b('توقف درخواست‌ها' if enabled(d) else 'فعال‌سازی محصول','star_toggle')],
          [b('پنل مالک','owner')]]
    return await ui.show(u,text,rows)

async def callback(ui,u,ctx,action,args):
    from ui import b
    uid=u.effective_user.id
    d=ui.d
    f=ctx.user_data.get('flow',{})
    if action=='star_buy':return await ask_qty(ui,u,ctx)
    if action=='star_max':
        if f.get('type')!='star_qty':raise ShopError('خرید استارز را دوباره باز کنید.')
        eligible(ui,uid)
        n=ui.s.user(uid)['balance']//price(d)
        if n<50:
            return await ui.show(u,f'برای ۵۰ استارز حداقل {50*price(d):,} تومان موجودی لازم است.',[[b('شارژ کیف پول','wallet')],[b('بازگشت','star_buy')]])
        return await choose(ui,u,ctx,n)
    if action=='star_self':
        if f.get('type')!='star_who' or args!=[f['token']]:raise ShopError('تعداد استارز را دوباره مشخص کنید.')
        return await verify(ui,u,ctx,f,'')
    if action in ('star_yes','star_no'):
        if f.get('type')!='star_verify' or args!=[f['token']]:raise ShopError('این تأییدیه قدیمی است.')
        if action=='star_no':return await choose(ui,u,ctx,f['qty'])
        return await preview(ui,u,ctx,f,f['gift'])
    if action in ('star_confirm','star_pay','star_back'):
        if f.get('type')!='star_review' or args!=[f['token']]:raise ShopError('این پیش‌فاکتور دیگر معتبر نیست.')
        if action=='star_back':return await choose(ui,u,ctx,f['qty'])
        if price(d)!=f['unit']:
            return await preview(ui,u,ctx,f,f['gift'],True)
        if action=='star_pay':
            total=submit(ui,uid,None,f)
            ctx.user_data.pop('flow',None)
            return await ui.show(u,f'✅ سفارش ثبت شد. {total:,} تومان از کیف پول کسر شد.\nمانده {ui.s.user(uid)["balance"]:,} تومان',[[b('پیگیری سفارش','star_mine:0')]])
        return await add(ui,u,ctx,f,f['gift'])
    if action=='star_remove':
        d.run("DELETE FROM star_requests WHERE id=? AND uid=? AND status='cart'",number(args[0]),uid)
        return await ui.cart(u,ctx)
    if action=='star_change':
        rid=number(args[0])
        if not d.one("SELECT 1 FROM star_requests WHERE id=? AND uid=? AND status='cart'",rid,uid):raise ShopError('سبد تغییر کرده است.')
        return await ui.ask(u,ctx,'تعداد جدید استارز را وارد کنید. حداقل ۵۰ عدد است.',dict(type='star_change',rid=rid))
    if action=='star_submit':
        total=submit(ui,uid,args[0])
        ctx.user_data.pop('flow',None)
        return await ui.show(u,f'✅ سفارش استارز ثبت شد. {total:,} تومان از کیف پول شما کسر شد.\nمانده {ui.s.user(uid)["balance"]:,} تومان\nاز سفارش‌های من پیگیری کنید.',[[b('درخواست‌های من','star_mine:0')],[b('سبد خرید','cart')]])
    if action=='star_mine':return await listing(ui,u,action,number(args[0]))
    if action=='star_view':return await view(ui,u,number(args[0]))
    ui.s.owner_only(uid)
    ctx.user_data.pop('flow',None)
    if action in ('star_pending','star_history'):return await listing(ui,u,action,number(args[0]))
    if action in ('star_done','star_cancelled'):
        rid=number(args[0])
        state=action[5:]
        with d.tx():
            row=d.one("SELECT * FROM star_requests WHERE id=? AND status='pending'",rid)
            if not row:raise ShopError('این درخواست قبلاً تعیین تکلیف شده است.')
            d.run('UPDATE star_requests SET status=?,closed=? WHERE id=?',state,now(),rid)
            refund=''
            if state=='done':
                import reports
                reports.enqueue(d,'star',rid)
            if state=='cancelled':
                charge=d.one('SELECT paid FROM star_charges WHERE rid=? AND refunded=0',rid)
                if charge:
                    ui.s.wallet(row['uid'],charge['paid'],f'star-refund:{rid}',f'برگشت خرید استارز #{rid}')
                    d.run('UPDATE star_charges SET refunded=1 WHERE rid=?',rid)
                    refund=f'\n{charge["paid"]:,} تومان به کیف پول برگشت.'
            ui.s.audit(uid,action,rid)
            ui.s.notify(row['uid'],f'⭐ درخواست استارز #{rid}، {row["qty"]:,} عدد، {recipient(row)} • {STATUS[state]}{refund}',f'star-result:{rid}')
        return await view(ui,u,rid)
    if action=='star_toggle':
        if not price(d):raise ShopError('ابتدا قیمت هر استارز را تعیین کنید.')
        d.set('star_active',int(not enabled(d)))
        ui.s.audit(uid,'stars_toggle')
    key=action[5:]
    prompts={'price':'قیمت هر یک استارز را به تومان وارد کنید. مثلاً ۲۵۰۰','title':'عنوان محصول را بنویسید.','description':'توضیحات محصول را بفرستید.'}
    if key in prompts:return await ui.ask(u,ctx,prompts[key],dict(type='star_edit',key=key))
    return await panel(ui,u)

async def receive(ui,u,ctx,f,text):
    from ui import b
    import secrets
    uid=u.effective_user.id
    if f['type']=='star_edit':
        ui.s.owner_only(uid)
        field=f['key']
        limit={'price':16,'title':60,'description':1000}[field]
        if not text or len(text)>limit:raise ShopError(f'بین یک تا {limit} نویسه وارد کنید.')
        if field=='price':
            text=number(text)
            if not 1<=text<=10**10:raise ShopError('قیمت باید عدد صحیح مثبت تا ۱۰ میلیارد تومان باشد.')
        ui.d.set('star_'+field,text)
        if field in ('title','description'): richtext.save(ui.d,'setting:star_'+field,u.effective_message,text,'star_buy' if field=='title' else None)
        ui.s.audit(uid,'stars_'+field)
        ctx.user_data.pop('flow',None)
        return await panel(ui,u)
    if f['type']=='star_change':
        n=parse_qty(text)
        if not ui.d.run("UPDATE star_requests SET qty=? WHERE id=? AND uid=? AND status='cart'",n,f['rid'],uid).rowcount:
            raise ShopError('سبد تغییر کرده است.')
        ctx.user_data.pop('flow',None)
        return await ui.cart(u,ctx)
    if f['type']=='star_qty':
        return await choose(ui,u,ctx,parse_qty(text))
    if f['type']=='star_who':
        if not text.startswith('@'):raise ShopError('نام کاربری را با @ بفرستید. مثال @example')
        name=username(text)
        if name[1:].lower()==(u.effective_user.username or '').lower():name=''
        return await verify(ui,u,ctx,f,name)
    raise ShopError('از دکمهٔ تأیید یا اصلاح گیرنده استفاده کنید.')

async def choose(ui,u,ctx,n):
    from ui import b
    eligible(ui,u.effective_user.id)
    cost(n,price(ui.d))
    token=secrets.token_hex(8)
    ctx.user_data['flow']=dict(type='star_who',qty=n,token=token)
    return await ui.show(u,f'⭐ {n:,} استارز\nنام کاربری تلگرام گیرنده را همراه @ بفرستید.\n✅ <code>@example</code>\n❌ example\nبرای خرید برای حساب خودتان، دکمهٔ زیر را بزنید.',[[b('برای خودم','star_self:'+token,'success')]])

async def verify(ui,u,ctx,f,gift):
    from ui import b
    token=secrets.token_hex(8)
    ctx.user_data['flow']=dict(type='star_verify',qty=f['qty'],gift=gift,token=token)
    name=u.effective_user.username
    target=gift or ('@'+name if name else 'حساب خودم')
    return await ui.show(u,f'<b>{escape(target)}</b>\n\nآیا این گیرنده را تأیید می‌کنید؟',
                         [[b('✅ بله','star_yes:'+token,'success'),b('❌ خیر','star_no:'+token,'danger')]])

async def preview(ui,u,ctx,f,gift,changed=False):
    from ui import b
    uid=u.effective_user.id
    eligible(ui,uid)
    unit=price(ui.d)
    n=f['qty']
    total=cost(n,unit)
    token=secrets.token_hex(8)
    ctx.user_data['flow']=dict(type='star_review',qty=n,gift=gift,unit=unit,token=token)
    name=ui.s.user(uid)['username']
    target=gift or ('برای خودم'+(' · @'+name if name else ''))
    text='⚠️ قیمت تغییر کرده است. مبلغ جدید را بررسی کنید.\n' if changed else ''
    balance=ui.s.user(uid)['balance']
    text+=(f'🧾 <b>فاکتور خرید استارز</b>\n\n⭐ تعداد {n:,} عدد\n👤 گیرنده <b>{escape(target)}</b>\n'
           f'قیمت هر استارز {unit:,} تومان\n👛 موجودی کیف پول {balance:,} تومان\n\n'
           f'💰 مبلغ نهایی <b>{total:,} تومان</b>\n')
    rows=[]
    if balance>=total:
        text+=f'مانده پس از خرید {balance-total:,} تومان\nبا تأیید، مبلغ از کیف پول کسر و سفارش ثبت می‌شود.'
        rows.append([b('✅ تأیید و پرداخت','star_pay:'+token,'success')])
    else:
        text+=f'کسری موجودی {total-balance:,} تومان. برای حفظ سفارش، آن را به سبد اضافه کنید.'
        rows.append([b('شارژ کیف پول','wallet')])
    rows+=[[b('🧺 افزودن به سبد بدون پرداخت','star_confirm:'+token)],
           [b('اصلاح گیرنده','star_back:'+token),b('انصراف','home','danger')]]
    return await ui.show(u,text,rows)

async def add(ui,u,ctx,f,gift=''):
    from ui import b
    uid=u.effective_user.id
    eligible(ui,uid)
    with ui.d.tx():
        if ui.s.cart_size(uid)>=12:raise ShopError('ظرفیت سبد ۱۲ قلم است.')
        ui.d.run('INSERT INTO star_requests(uid,qty,gift) VALUES(?,?,?)',uid,quantity(f['qty']),gift)
    ctx.user_data.pop('flow',None)
    return await ui.show(u,'⭐ استارز به سبد اضافه شد. برای ثبت، تعداد و گیرنده را در سبد بررسی کنید.',[[b('🧺 مشاهدهٔ سبد','cart')],[b('⭐ خرید استارز دیگر','star_buy')]])

def drafts(d,uid):
    return d.all("SELECT * FROM star_requests WHERE uid=? AND status='cart' ORDER BY id",uid)

def signature(items,unit):
    import hashlib
    return hashlib.sha256(repr((unit,[(r['id'],r['qty'],r['gift']) for r in items])).encode()).hexdigest()[:32]

def section(d,items,rows):
    from ui import b
    if not items:return ''
    unit=price(d)
    total=sum(r['qty']*unit for r in items)
    text=f'\n⭐ <b>{escape(title(d))}</b> • هر عدد {unit:,} تومان'
    for i,r in enumerate(items,1):
        text+=f'\n{i}. {r["qty"]:,} عدد • {escape(recipient(r))} • {r["qty"]*unit:,} تومان'
        rows.append([b(f'✏️ تعداد استارز {i}',f'star_change:{r["id"]}'),b(f'حذف استارز {i}',f'star_remove:{r["id"]}','danger')])
    if not enabled(d):
        text+='\nفروش استارز متوقف است.\n'
    elif total>=2**63:
        text+='\nمبلغ بیش از ظرفیت است. تعداد را کم کنید.\n'
    else:
        text+=f'\nجمع استارز <b>{total:,} تومان</b>\nبا تأیید نهایی، این مبلغ از کیف پول کسر می‌شود. سایر محصولات جداگانه ثبت می‌شوند.\n'
        rows.append([b(f'✅ ثبت استارز و پرداخت {total:,} تومان','star_submit:'+signature(items,unit),'success')])
    return text

def submit(ui,uid,key,direct=None):
    d=ui.d
    with d.tx():
        eligible(ui,uid)
        unit=price(d)
        if direct:
            if direct['unit']!=unit:raise ShopError('قیمت تغییر کرده است. دوباره بررسی کنید.')
            rid=d.run("INSERT INTO star_requests(uid,qty,gift) VALUES(?,?,?)",uid,quantity(direct['qty']),direct['gift']).lastrowid
            items=[d.one("SELECT * FROM star_requests WHERE id=?",rid)]
        else:
            items=drafts(d,uid)
            if not items or key!=signature(items,unit):raise ShopError('سبد یا قیمت تغییر کرده یا قبلاً ثبت شده است. سبد را باز کنید.')
        total=sum(cost(r['qty'],unit) for r in items)
        user=ui.s.user(uid)
        if total>user['balance']:raise ShopError('موجودی کافی نیست. کیف پول را شارژ کنید. سبد شما حفظ شده است.')
        who='@'+user['username'] if user['username'] else user['name']
        for r in items:
            rid=r['id']
            paid=cost(r['qty'],unit)
            ui.s.wallet(uid,-paid,f'star-pay:{rid}',f'خرید استارز #{rid}')
            d.run('INSERT INTO star_charges(rid,unit,paid) VALUES(?,?,?)',rid,unit,paid)
            d.run("UPDATE star_requests SET status='pending',submitted=? WHERE id=?",now(),rid)
            target=r['gift'] or who
            ui.s.notify(ui.s.owner,f'⭐ درخواست #{rid} از {who}\n{r["qty"]:,} استارز • {recipient(r)}\nگیرنده {target}\nپرداخت از کیف پول {paid:,} تومان\n/stars_{rid}',f'star-new:{rid}')

        return total

async def listing(ui,u,action,page):
    from ui import b
    page=max(0,min(page,100000000))
    where={'star_mine':"uid=? AND status!='cart'",'star_history':"status!='cart'",'star_pending':"status='pending'"}[action]
    params=[u.effective_user.id] if action=='star_mine' else []
    if action!='star_mine':ui.s.owner_only(u.effective_user.id)
    items=ui.d.all(f'SELECT * FROM star_requests WHERE {where} ORDER BY submitted DESC,id DESC LIMIT 11 OFFSET ?',*params,page*10)
    rows=[[b(f'#{r["id"]} · {r["qty"]:,} ⭐ · {STATUS[r["status"]]}',f'star_view:{r["id"]}')] for r in items[:10]]
    nav=[]
    if page:nav.append(b('قبلی',f'{action}:{page-1}'))
    if len(items)>10:nav.append(b('بعدی',f'{action}:{page+1}'))
    if nav:rows.append(nav)
    if action!='star_mine':rows.append([b('مدیریت استارز','star_panel')])
    await ui.show(u,'⭐ درخواست‌های استارز'+('' if items else ' • موردی پیدا نشد.'),rows)

async def view(ui,u,rid):
    from ui import b
    uid=u.effective_user.id
    r=ui.d.one("SELECT * FROM star_requests WHERE id=? AND status!='cart'",rid)
    if not r or uid not in (r['uid'],ui.s.owner):raise ShopError('درخواست در دسترس نیست.')
    user=ui.s.user(r['uid'])
    who='@'+user['username'] if user['username'] else user['name']
    text=f'⭐ درخواست #{rid}\nتعداد {r["qty"]:,} عدد\n{escape(recipient(r))}\nسفارش‌دهنده {escape(who)}\nوضعیت {STATUS[r["status"]]}'
    charge=ui.d.one('SELECT * FROM star_charges WHERE rid=?',rid)
    if charge:
        text+=f'\nهر عدد {charge["unit"]:,} تومان\nمبلغ {charge["paid"]:,} تومان • '+('برگشت به کیف پول' if charge['refunded'] else 'پرداخت شد')
    else:text+='\nدرخواست قبلی، بدون کسر از کیف پول'
    rows=[]
    if uid==ui.s.owner:
        rows.append([b('پروندهٔ مشتری',f'case:{r["uid"]}')])
        if user['username']:rows.append([InlineKeyboardButton('گفت‌وگو با مشتری',url='https://t.me/'+user['username'])])
        if r['status']=='pending':
            text+='\nپس از بررسی گیرنده و تحویل واقعی، نتیجه را ثبت کنید.'
            rows.append([b('تحویل انجام شد',f'star_done:{rid}','success'),b('لغو و بازگشت وجه' if charge else 'لغو درخواست',f'star_cancelled:{rid}','danger')])
        rows.append([b('درخواست‌های باز','star_pending:0')])
    else:rows.append([b('درخواست‌های من','star_mine:0')])
    await ui.show(u,text,rows)
