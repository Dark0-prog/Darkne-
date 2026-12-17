"""Fixed Stars product and per-line recipients."""
import re
from html import escape
from shop import ShopError,number

from db import now
from telegram import InlineKeyboardButton

TITLE='خرید استارز تلگرام'
STATUS={'pending':'منتظر پیگیری مالک','done':'تحویل شد','cancelled':'لغو شد'}

def title(d):
    return d.setting('star_title',TITLE)

def enabled(d):
    return d.setting('star_active','1')=='1'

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
    await ui.ask(u,ctx,f'⭐ <b>{escape(title(ui.d))}</b>\n{escape(ui.d.setting("star_description"))}\nقیمت و تحویل با مالک هماهنگ می‌شود. در ربات وجهی دریافت نمی‌شود.\nچند استارز می‌خواهید؟ حداقل خرید ۵۰ عدد است.',{'type':'star_qty'})

async def panel(ui,u):
    from ui import b
    ui.s.owner_only(u.effective_user.id)
    d=ui.d
    count=d.one("SELECT count(*) FROM star_requests WHERE status='pending'")[0]
    text=f'⭐ {escape(title(d))}\n{escape(d.setting("star_description"))}\nحداقل ۵۰ عدد • قیمت‌گذاری و تحویل دستی با مالک'
    rows=[[b(f'درخواست‌های باز ({count})','star_pending:0')],[b('تاریخچهٔ درخواست‌ها','star_history:0')],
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
    if action in ('star_self','star_gift'):
        if f.get('type')!='star_who' or args!=[f['token']]:raise ShopError('تعداد استارز را دوباره مشخص کنید.')
        if action=='star_gift':
            return await ui.ask(u,ctx,'نام کاربری تلگرام گیرنده را بفرستید. مثال @example',dict(type='star_name',qty=f['qty']))
        return await add(ui,u,ctx,f)
    if action=='star_remove':
        d.run("DELETE FROM star_requests WHERE id=? AND uid=? AND status='cart'",number(args[0]),uid)
        return await ui.cart(u,ctx)
    if action=='star_change':
        rid=number(args[0])
        if not d.one("SELECT 1 FROM star_requests WHERE id=? AND uid=? AND status='cart'",rid,uid):raise ShopError('سبد تغییر کرده است.')
        return await ui.ask(u,ctx,'تعداد جدید استارز را وارد کنید. حداقل ۵۰ عدد است.',dict(type='star_change',rid=rid))
    if action=='star_submit':
        submit(ui,uid,args[0])
        ctx.user_data.pop('flow',None)
        return await ui.show(u,'✅ درخواست استارز برای مالک ثبت شد. هیچ مبلغی کسر نشد. از سفارش‌های من پیگیری کنید.',[[b('درخواست‌های من','star_mine:0')],[b('سبد خرید','cart')]])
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
            ui.s.audit(uid,action,rid)
            ui.s.notify(row['uid'],f'⭐ درخواست استارز #{rid}، {row["qty"]:,} عدد، {recipient(row)} • {STATUS[state]}',f'star-result:{rid}')
        return await view(ui,u,rid)
    if action=='star_toggle':
        d.set('star_active',int(not enabled(d)))
        ui.s.audit(uid,'stars_toggle')
    key=action[5:]
    prompts={'title':'عنوان محصول را بنویسید.','description':'توضیحات محصول را بفرستید.'}
    if key in prompts:return await ui.ask(u,ctx,prompts[key],dict(type='star_edit',key=key))
    return await panel(ui,u)

async def receive(ui,u,ctx,f,text):
    from ui import b
    import secrets
    uid=u.effective_user.id
    if f['type']=='star_edit':
        ui.s.owner_only(uid)
        field=f['key']
        limit={'title':60,'description':1000}[field]
        if not text or len(text)>limit:raise ShopError(f'بین یک تا {limit} نویسه وارد کنید.')
        ui.d.set('star_'+field,text)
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
        n=parse_qty(text)
        token=secrets.token_hex(8)
        f.update(type='star_who',qty=n,token=token)
        return await ui.show(u,f'⭐ {n:,} استارز برای چه کسی می‌خواهید؟',[[b('برای خودم','star_self:'+token),b('برای دیگری','star_gift:'+token)]])
    if f['type']=='star_name':
        name=username(text)
        if name[1:].lower()==(u.effective_user.username or '').lower():
            raise ShopError('این آیدی خودتان است. نام کاربری شخص دیگری را بفرستید.')
        return await add(ui,u,ctx,f,name)
    raise ShopError('گیرنده را از دکمه‌ها انتخاب کنید.')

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

def signature(items):
    import hashlib
    return hashlib.sha256(repr([(r['id'],r['qty'],r['gift']) for r in items]).encode()).hexdigest()[:32]

def section(d,items,rows):
    from ui import b
    if not items:return ''
    text='\n⭐ <b>'+escape(title(d))+'</b>\nهماهنگی قیمت با مالک، بدون پرداخت در ربات'
    for i,r in enumerate(items,1):
        text+=f'\n{i}. {r["qty"]:,} عدد • {escape(recipient(r))}'
        rows.append([b(f'✏️ تعداد استارز {i}',f'star_change:{r["id"]}'),b(f'حذف استارز {i}',f'star_remove:{r["id"]}','danger')])
    text+='\nنام کاربری گیرنده را بررسی کنید. درخواست استارز جدا از محصولات دیگر ثبت می‌شود.\n'
    rows.append([b('⭐ ثبت درخواست استارز','star_submit:'+signature(items),'success')])
    return text

def submit(ui,uid,key):
    d=ui.d
    with d.tx():
        eligible(ui,uid)
        items=drafts(d,uid)
        if not items or key!=signature(items):raise ShopError('این سبد تغییر کرده یا قبلاً ثبت شده است. سبد را باز کنید.')
        user=ui.s.user(uid)
        who='@'+user['username'] if user['username'] else user['name']
        for r in items:
            rid=r['id']
            d.run("UPDATE star_requests SET status='pending',submitted=? WHERE id=?",now(),rid)
            target=r['gift'] or who
            ui.s.notify(ui.s.owner,f'⭐ درخواست #{rid} از {who}\n{r["qty"]:,} استارز • {recipient(r)}\nگیرنده {target}\n/stars_{rid}',f'star-new:{rid}')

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
    rows=[]
    if uid==ui.s.owner:
        rows.append([b('پروندهٔ مشتری',f'case:{r["uid"]}')])
        if user['username']:rows.append([InlineKeyboardButton('گفت‌وگو با مشتری',url='https://t.me/'+user['username'])])
        if r['status']=='pending':
            text+='\nپس از بررسی گیرنده و تحویل واقعی، نتیجه را ثبت کنید.'
            rows.append([b('تحویل انجام شد',f'star_done:{rid}','success'),b('لغو درخواست',f'star_cancelled:{rid}','danger')])
        rows.append([b('درخواست‌های باز','star_pending:0')])
    else:rows.append([b('درخواست‌های من','star_mine:0')])
    await ui.show(u,text,rows)
