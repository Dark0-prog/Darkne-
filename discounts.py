"""Coupon engine and Telegram UI for product-store discounts."""
from __future__ import annotations

import html
import re
import unicodedata
from datetime import datetime
from zoneinfo import ZoneInfo

import jdatetime

from db import now
from shop import ShopError, number

TEHRAN = ZoneInfo("Asia/Tehran")
PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize_code(value):
    # Codes copied from Telegram posts often carry invisible marks (RLM/LRM/ZWNJ/ZWSP) or NBSP.
    value = "".join(ch for ch in str(value or "") if unicodedata.category(ch) != "Cf")
    value = value.replace("\u00a0", " ").strip().translate(PERSIAN_DIGITS).upper()
    if not re.fullmatch(r"[A-Z0-9_-]{3,32}", value):
        raise ShopError("کد باید ۳ تا ۳۲ نویسه و شامل حروف انگلیسی، عدد، خط تیره یا زیرخط باشد.")
    return value


def jalali_now():
    return jdatetime.datetime.fromgregorian(datetime=datetime.now(TEHRAN))


def epoch_for_jalali(year, month, day, end=False):
    try:
        gregorian = jdatetime.date(int(year), int(month), int(day)).togregorian()
        local = datetime(gregorian.year, gregorian.month, gregorian.day,
                          23 if end else 0, 59 if end else 0, 59 if end else 0, tzinfo=TEHRAN)
        return int(local.timestamp())
    except (ValueError, TypeError) as exc:
        raise ShopError("تاریخ شمسی معتبر نیست.") from exc


def jalali_label(stamp, end=False):
    if stamp is None:
        return "بدون محدودیت"
    local = datetime.fromtimestamp(int(stamp), TEHRAN)
    j = jdatetime.datetime.fromgregorian(datetime=local)
    return j.strftime("%Y/%m/%d") + (" ۲۳:۵۹" if end else " ۰۰:۰۰")


def get_selected_code(db, uid):
    return db.one("""SELECT c.* FROM cart_discounts x JOIN discount_codes c ON c.id=x.code_id
                     WHERE x.user_id=? AND c.deleted_at IS NULL""", uid)


def calculate(db, uid, lines, timestamp=None, code_id=None):
    """Validate a coupon and return exact line allocations. Must be called in checkout tx too."""
    timestamp = now() if timestamp is None else int(timestamp)
    if code_id is None:
        selected = db.one("SELECT code_id FROM cart_discounts WHERE user_id=?", uid)
        code_id = selected['code_id'] if selected else None
    if not code_id:
        return None
    code = db.one("SELECT * FROM discount_codes WHERE id=? AND deleted_at IS NULL", code_id)
    if not code or not code['active']:
        raise ShopError("این کد تخفیف فعال نیست.")
    if code['starts_at'] is not None and timestamp < code['starts_at']:
        raise ShopError("زمان شروع اعتبار این کد هنوز نرسیده است.")
    if code['ends_at'] is not None and timestamp > code['ends_at']:
        raise ShopError("اعتبار این کد تخفیف به پایان رسیده است.")
    if code['starts_at'] is not None and code['ends_at'] is not None and code['ends_at'] < code['starts_at']:
        raise ShopError("بازه اعتبار کد تخفیف نامعتبر است.")
    if db.one("""SELECT 1 FROM discount_redemptions
                 WHERE code_id=? AND user_id=? AND status IN ('reserved','used')""", code_id, uid):
        raise ShopError("شما قبلاً از این کد تخفیف استفاده کرده‌اید.")
    used = db.one("""SELECT count(*) FROM discount_redemptions
                     WHERE code_id=? AND status IN ('reserved','used')""", code_id)[0]
    if code['max_uses'] is not None and used >= code['max_uses']:
        raise ShopError("ظرفیت استفاده از این کد تخفیف تکمیل شده است.")
    products = {r['product_id'] for r in db.all(
        "SELECT product_id FROM discount_products WHERE code_id=?", code_id)}
    scoped = not bool(code['scope_all'])
    eligible = []
    eligible_total = 0
    for line in lines:
        amount = int(line['price']) * int(line['cart']['qty'])
        if not scoped or int(line['product']['id']) in products:
            eligible.append((line, amount))
            eligible_total += amount
    if not eligible or eligible_total <= 0:
        raise ShopError("این کد برای محصولات سبد خرید شما قابل استفاده نیست.")
    if eligible_total < code['min_subtotal']:
        raise ShopError(f"حداقل خرید واجد شرایط برای این کد {code['min_subtotal']:,} تومان است.")
    if code['kind'] == 'percent':
        discount = eligible_total * int(code['value']) // 100
    else:
        discount = min(eligible_total, int(code['value']))
    if code['max_discount'] is not None:
        discount = min(discount, int(code['max_discount']))
    discount = max(0, min(discount, eligible_total))
    if discount <= 0:
        raise ShopError("مبلغ سفارش برای محاسبه تخفیف مثبت کافی نیست.")
    # Deterministic proportional allocation; remainder is distributed without exceeding line totals.
    allocations = {}
    if discount:
        remaining = discount
        for index, (line, amount) in enumerate(eligible):
            if index == len(eligible) - 1:
                share = min(amount, remaining)
            else:
                share = min(amount, discount * amount // eligible_total)
            allocations[line['cart']['id']] = share
            remaining -= share
        if remaining:
            for line, amount in eligible:
                key = line['cart']['id']
                room = amount - allocations.get(key, 0)
                add = min(room, remaining)
                allocations[key] = allocations.get(key, 0) + add
                remaining -= add
                if not remaining:
                    break
    return {"code": code, "eligible_subtotal": eligible_total, "discount": discount,
            "allocations": allocations}


def apply_to_cart(db, uid, raw_code, lines, timestamp=None):
    code = normalize_code(raw_code)
    row = db.one("SELECT id FROM discount_codes WHERE code=? COLLATE NOCASE AND deleted_at IS NULL", code)
    if not row:
        raise ShopError("کد تخفیف پیدا نشد.")
    preview = calculate(db, uid, lines, timestamp, row['id'])
    with db.tx():
        db.run("INSERT INTO cart_discounts(user_id,code_id,applied_at) VALUES(?,?,?) "
               "ON CONFLICT(user_id) DO UPDATE SET code_id=excluded.code_id,applied_at=excluded.applied_at",
               uid, row['id'], now())
    return preview


def remove_from_cart(db, uid):
    db.run("DELETE FROM cart_discounts WHERE user_id=?", uid)


def reserve_for_order(db, uid, order_id, result, status):
    if not result:
        return
    redemption_status = "used" if status in ("paid", "completed") else "reserved"
    db.run("""INSERT INTO discount_redemptions(code_id,user_id,order_id,discount_amount,status,created_at,used_at)
              VALUES(?,?,?,?,?,?,?)""",
           result['code']['id'], uid, order_id, result['discount'], redemption_status, now(),
           now() if redemption_status == "used" else None)
    db.run("DELETE FROM cart_discounts WHERE user_id=?", uid)


def mark_used(db, order_id):
    db.run("""UPDATE discount_redemptions SET status='used',used_at=coalesce(used_at,?)
              WHERE order_id=? AND status='reserved'""", now(), order_id)


def release_reservation(db, order_id):
    db.run("UPDATE discount_redemptions SET status='released' WHERE order_id=? AND status='reserved'", order_id)


# ----------------------------- Telegram UI -----------------------------

def _b(label, data, color="primary"):
    from ui import b
    return b(label, data, color)


def _years():
    y = jalali_now().year
    return range(y - 1, y + 6)


async def panel(ui, u, ctx, action, args):
    ui.s.owner_only(u.effective_user.id)
    d = ui.d
    if action in ("discounts", "discount_list", "discount_view", "discount_toggle", "discount_delete"):
        ctx.user_data.pop("flow", None)
        ctx.user_data.pop("discount_edit_id", None)
    if action in ("discounts", "discount_list"):
        rows = [[_b("➕ ساخت کد تخفیف", "discount_new", "success")]]
        codes = d.all("SELECT * FROM discount_codes WHERE deleted_at IS NULL ORDER BY id DESC LIMIT 30")
        for c in codes:
            state = "🟢" if c['active'] else "⏸"
            rows.append([_b(f"{state} {c['code']} · {c['value']}{'٪' if c['kind']=='percent' else ' تومان'}",
                            f"discount_view:{c['id']}")])
        rows.append([_b("👑 پنل مالک", "owner")])
        return await ui.show(u, "🎟 مدیریت کدهای تخفیف\nکدها و تعداد مصرف را مدیریت کنید.", rows)
    if action == "discount_new":
        ctx.user_data['discount_edit_id'] = None
        ctx.user_data['flow'] = {"type":"discount_code_input", "values":{}}
        return await ui.ask(u,ctx,"کد تخفیف را وارد کنید؛ ۳ تا ۳۲ نویسه انگلیسی، عدد، - یا _:",ctx.user_data['flow'])
    if action == "discount_view":
        cid = int(args[0])
        c = d.one("SELECT * FROM discount_codes WHERE id=? AND deleted_at IS NULL", cid)
        if not c: raise ShopError("کد تخفیف پیدا نشد.")
        count = d.one("SELECT count(*) FROM discount_redemptions WHERE code_id=? AND status IN ('reserved','used')",cid)[0]
        scope = d.all("SELECT p.title FROM discount_products x JOIN products p ON p.id=x.product_id WHERE x.code_id=? ORDER BY p.title",cid)
        scope_text = "همه محصولات" if c['scope_all'] else ("، ".join(html.escape(x['title']) for x in scope) or "هیچ محصولی")
        typ = "درصدی" if c['kind']=="percent" else "مبلغ ثابت"
        max_discount = "بدون سقف" if c['max_discount'] is None else f"{c['max_discount']:,} تومان"
        max_uses = "نامحدود" if c['max_uses'] is None else str(c['max_uses'])
        text = (f"🎟 کد: <b>{c['code']}</b>\nوضعیت: {'فعال' if c['active'] else 'غیرفعال'}\n"
                f"نوع: {typ}\nمقدار: {c['value']:,}{'٪' if c['kind']=='percent' else ' تومان'}\n"
                f"حداقل خرید: {c['min_subtotal']:,} تومان\nحداکثر تخفیف: {max_discount}\n"
                f"مصرف: {count}/{max_uses}\nشروع: {jalali_label(c['starts_at'])}\nپایان: {jalali_label(c['ends_at'],True)}\n"
                f"دامنه: {scope_text}\nزمان‌ها به وقت تهران هستند.")
        rows = [[_b("✏️ ویرایش تنظیمات","discount_edit:"+str(cid))],
                [_b("🟢 فعال‌سازی" if not c['active'] else "⏸ غیرفعال‌سازی","discount_toggle:"+str(cid))],
                [_b("🗑 حذف نرم","discount_delete:"+str(cid),"danger")],
                [_b("↩️ فهرست کدها","discounts")]]
        return await ui.show(u,text,rows)
    if action == "discount_toggle":
        cid = int(args[0])
        d.run("UPDATE discount_codes SET active=1-active,updated_at=? WHERE id=? AND deleted_at IS NULL",now(),cid)
        return await panel(ui,u,ctx,"discount_view",[str(cid)])
    if action == "discount_delete":
        cid = int(args[0])
        # `code` is UNIQUE across soft-deleted rows too, so tag the old row to free the name.
        d.run("UPDATE discount_codes SET active=0,deleted_at=?,updated_at=?,code=code||'~'||id WHERE id=? AND deleted_at IS NULL",now(),now(),cid)
        d.run("DELETE FROM cart_discounts WHERE code_id=?",cid)
        return await panel(ui,u,ctx,"discounts",[])
    if action == "discount_edit":
        cid=int(args[0])
        c=d.one("SELECT * FROM discount_codes WHERE id=? AND deleted_at IS NULL",cid)
        if not c: raise ShopError("کد تخفیف پیدا نشد.")
        values={k:c[k] for k in ("code","kind","value","min_subtotal","max_discount","max_uses","starts_at","ends_at","scope_all")}
        products=[r['product_id'] for r in d.all("SELECT product_id FROM discount_products WHERE code_id=?",cid)]
        values['products']=products
        ctx.user_data['discount_edit_id']=cid
        ctx.user_data['flow']={"type":"discount_value_input","stage":"code","values":values}
        return await _wizard_step(ui,u,ctx)
    if action.startswith("discount_"):
        return await callback(ui,u,ctx,action,args)
    raise ShopError("عملیات کد تخفیف نامعتبر است.")


async def _wizard_step(ui,u,ctx):
    flow=ctx.user_data.get("flow",{})
    vals=flow.get("values",{})
    stage=flow.get("stage","")
    if stage=="code":
        return await ui.ask(u,ctx,"متن کد تخفیف را وارد کنید:",flow)
    if stage=="kind":
        return await ui.show(u,"نوع تخفیف را انتخاب کنید:",[[_b("درصدی","discount_kind:percent")],[_b("مبلغ ثابت","discount_kind:fixed")]])
    if stage=="value":
        unit="درصد (۱ تا ۱۰۰)" if vals.get("kind")=="percent" else "مبلغ به تومان"
        return await ui.ask(u,ctx,f"مقدار تخفیف را وارد کنید ({unit}):",flow)
    if stage=="min":
        return await ui.ask(u,ctx,"حداقل مبلغ خرید واجد شرایط را به تومان وارد کنید (صفر یعنی بدون حداقل):",flow,optional=bool(ctx.user_data.get('discount_edit_id')))
    if stage=="max":
        return await ui.ask(u,ctx,"حداکثر مبلغ تخفیف را به تومان وارد کنید (صفر یعنی بدون سقف):",flow,optional=True)
    if stage=="uses":
        return await ui.ask(u,ctx,"حداکثر تعداد کل مصرف را وارد کنید (عدد صحیح مثبت). صفر = نامحدود. «رد کردن» در ساخت کد یعنی نامحدود و در ویرایش یعنی حفظ مقدار فعلی:",flow,optional=True)
    if stage=="scope":
        return await ui.show(u,"دامنه کد تخفیف را انتخاب کنید:",[[_b("تمام محصولات","discount_scope:all")],[_b("محصولات انتخابی","discount_scope:selected")]])
    if stage=="products":
        selected=set(vals.get("products",[]))
        page=int(flow.get("product_page",0))
        products=ui.d.all("SELECT id,title,active FROM products ORDER BY title,id LIMIT 10 OFFSET ?",page*10)
        rows=[[_b(("☑️ " if p['id'] in selected else "▫️ ")+p['title'][:42],f"discount_product:{p['id']}")] for p in products]
        nav=[]
        if page: nav.append(_b("⬅️ قبلی",f"discount_product_page:{page-1}"))
        if len(ui.d.all("SELECT id FROM products ORDER BY title,id LIMIT 11 OFFSET ?",page*10))>10:
            nav.append(_b("بعدی ➡️",f"discount_product_page:{page+1}"))
        if nav: rows.append(nav)
        rows.append([_b("ادامه","discount_products_done","success")])
        return await ui.show(u,"محصولات مشمول را انتخاب کنید. انتخاب چند محصول مجاز است:",rows)
    if stage in ("start_date","end_date"):
        label="شروع" if stage=="start_date" else "پایان"
        field='starts_at' if stage=='start_date' else 'ends_at'
        date_rows=[[_b("بدون تاریخ "+label,"discount_date_none:"+stage)],
                   [_b("انتخاب تاریخ شمسی","discount_date_begin:"+stage,"success")]]
        if vals.get(field) is not None:
            date_rows.append([_b("حفظ تاریخ فعلی","discount_date_keep:"+stage)])
        date_rows.append([_b("بازگشت","discounts")])
        return await ui.show(u,f"تاریخ {label} را انتخاب کنید. ساعت شروع ۰۰:۰۰ و پایان ۲۳:۵۹ تهران است.",date_rows)
    if stage=="date_year":
        field=flow['date_field']
        rows=[[_b(str(y),f"discount_date_year:{field}:{y}")] for y in _years()]
        return await ui.show(u,"سال شمسی را انتخاب کنید:",rows)
    if stage=="date_month":
        field=flow['date_field']; year=flow['date_year']
        names=["فروردین","اردیبهشت","خرداد","تیر","مرداد","شهریور","مهر","آبان","آذر","دی","بهمن","اسفند"]
        rows=[[_b(f"{i+1} - {name}",f"discount_date_month:{field}:{i+1}")] for i,name in enumerate(names)]
        return await ui.show(u,f"ماه سال {year} را انتخاب کنید:",rows)
    if stage=="date_day":
        field=flow['date_field']; year=flow['date_year']; month=flow['date_month']
        days=31 if month<=6 else 30 if month<=11 else 29
        if month==12:
            try: jdatetime.date(year,12,30); days=30
            except ValueError: days=29
        buttons=[_b(str(day),f"discount_date_day:{field}:{day}") for day in range(1,days+1)]
        rows=[buttons[i:i+7] for i in range(0,len(buttons),7)]
        return await ui.show(u,f"روز {month}/{year} را انتخاب کنید:",rows)
    if stage=="confirm":
        return await ui.show(u,_summary(vals),[[_b("💾 ذخیره کد تخفیف","discount_save","success")],
                                               [_b("انصراف","discounts","danger")]])
    raise ShopError("مرحله ساخت کد تخفیف نامعتبر است.")


def _summary(v):
    code=v['code']; kind=v['kind']; value=v['value']
    max_discount = "بدون سقف" if v.get('max_discount') is None else f"{v['max_discount']:,} تومان"
    max_uses = "نامحدود" if v.get('max_uses') is None else str(v['max_uses'])
    scope = "همه محصولات" if v.get('scope_all', not bool(v.get('products'))) else f"{len(v.get('products', []))} محصول انتخابی"
    return (f"پیش‌نمایش کد <b>{code}</b>\nنوع: {'درصدی' if kind=='percent' else 'مبلغ ثابت'}\n"
            f"مقدار: {value:,}{'٪' if kind=='percent' else ' تومان'}\nحداقل خرید: {v.get('min_subtotal',0):,} تومان\n"
            f"حداکثر تخفیف: {max_discount}\nسقف مصرف: {max_uses}\n"
            f"شروع: {jalali_label(v.get('starts_at'))}\nپایان: {jalali_label(v.get('ends_at'),True)}\n"
            f"محصولات: {scope}\nزمان‌ها به وقت تهران هستند.")


def _require_wizard(flow):
    if flow.get("type") != "discount_value_input" or not isinstance(flow.get("values"), dict):
        raise ShopError("این مرحله منقضی شده است. از «مدیریت کدهای تخفیف» دوباره شروع کنید.")


async def callback(ui,u,ctx,action,args):
    ui.s.owner_only(u.effective_user.id)
    flow=ctx.user_data.get("flow",{})
    _require_wizard(flow)
    if action=="discount_kind":
        flow['values']['kind']=args[0]; flow['stage']='value'; ctx.user_data['flow']=flow
        return await _wizard_step(ui,u,ctx)
    if action=="discount_scope":
        flow['values']['scope_all'] = (args[0] == "all")
        flow['values']['products']=[] if args[0]=="all" else flow['values'].get('products',[])
        flow['stage']='products' if args[0]=="selected" else 'start_date'
        ctx.user_data['flow']=flow
        return await _wizard_step(ui,u,ctx)
    if action=="discount_product_page":
        flow['product_page']=max(0,int(args[0])); flow['stage']='products'; ctx.user_data['flow']=flow
        return await _wizard_step(ui,u,ctx)
    if action=="discount_product":
        pid=int(args[0]); selected=set(flow['values'].get('products',[]))
        if pid in selected: selected.remove(pid)
        else: selected.add(pid)
        flow['values']['products']=sorted(selected); flow['stage']='products'; ctx.user_data['flow']=flow
        return await _wizard_step(ui,u,ctx)
    if action=="discount_products_done":
        if not flow['values'].get('products'): raise ShopError("حداقل یک محصول انتخاب کنید یا دامنه «تمام محصولات» را انتخاب کنید.")
        flow['stage']='start_date'; ctx.user_data['flow']=flow
        return await _wizard_step(ui,u,ctx)
    if action=="discount_date_keep":
        if args[0]=='end_date':
            a=flow['values'].get('starts_at'); b=flow['values'].get('ends_at')
            if a is not None and b is not None and b<a:
                flow['stage']='end_date'; ctx.user_data['flow']=flow
                raise ShopError("تاریخ پایان فعلی قبل از شروع جدید است؛ تاریخ پایان را اصلاح کنید.")
        flow['stage']='end_date' if args[0]=='start_date' else 'confirm'
        ctx.user_data['flow']=flow
        return await _wizard_step(ui,u,ctx)
    if action=="discount_date_none":
        field=args[0]
        flow['values']['starts_at' if field=="start_date" else 'ends_at']=None
        flow['stage']='end_date' if field=="start_date" else 'confirm'
        ctx.user_data['flow']=flow
        return await _wizard_step(ui,u,ctx)
    if action=="discount_date_begin":
        flow['date_field']='starts_at' if args[0]=="start_date" else 'ends_at'
        flow['stage']='date_year'; ctx.user_data['flow']=flow
        return await _wizard_step(ui,u,ctx)
    if action=="discount_date_year":
        flow['date_year']=int(args[1]); flow['stage']='date_month'; ctx.user_data['flow']=flow
        return await _wizard_step(ui,u,ctx)
    if action=="discount_date_month":
        flow['date_month']=int(args[1]); flow['stage']='date_day'; ctx.user_data['flow']=flow
        return await _wizard_step(ui,u,ctx)
    if action=="discount_date_day":
        field=flow['date_field']; end=field=="ends_at"
        stamp=epoch_for_jalali(flow['date_year'],flow['date_month'],int(args[1]),end)
        flow['values'][field]=stamp
        flow['stage']='end_date' if field=="starts_at" else 'confirm'
        ctx.user_data['flow']=flow
        if flow['stage']=="confirm":
            a=flow['values'].get('starts_at'); b=flow['values'].get('ends_at')
            if a is not None and b is not None and b<a:
                flow['stage']='end_date'
                ctx.user_data['flow']=flow
                raise ShopError("تاریخ پایان نمی‌تواند قبل از تاریخ شروع باشد. تاریخ پایان را دوباره انتخاب کنید.")
        return await _wizard_step(ui,u,ctx)
    if action=="discount_save":
        if flow.get("stage") != "confirm": raise ShopError("ابتدا همهٔ مراحل ساخت کد را کامل کنید.")
        vals=flow.get('values',{})
        _validate_values(vals)
        edit_id=ctx.user_data.get('discount_edit_id')
        duplicate=ui.d.one("SELECT id FROM discount_codes WHERE code=? COLLATE NOCASE AND deleted_at IS NULL AND id IS NOT ?",vals['code'],edit_id or -1)
        if duplicate:
            raise ShopError("این کد قبلاً ساخته شده است.")
        with ui.d.tx():
            if not vals.get('scope_all', not bool(vals.get('products'))) and not vals.get('products'):
                raise ShopError("برای دامنه محصولات انتخابی، حداقل یک محصول لازم است.")
            if edit_id:
                ui.d.run("""UPDATE discount_codes SET code=?,kind=?,value=?,min_subtotal=?,max_discount=?,max_uses=?,
                            starts_at=?,ends_at=?,scope_all=?,updated_at=? WHERE id=? AND deleted_at IS NULL""",
                         vals['code'],vals['kind'],vals['value'],vals['min_subtotal'],vals['max_discount'],vals['max_uses'],
                         vals.get('starts_at'),vals.get('ends_at'),int(bool(vals.get('scope_all', not bool(vals.get('products'))))),now(),edit_id)
                cid=edit_id
                ui.d.run("DELETE FROM discount_products WHERE code_id=?",cid)
            else:
                cid=ui.d.run("""INSERT INTO discount_codes(code,kind,value,min_subtotal,max_discount,max_uses,starts_at,ends_at,scope_all,created_at,updated_at)
                                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                             vals['code'],vals['kind'],vals['value'],vals['min_subtotal'],vals['max_discount'],vals['max_uses'],
                             vals.get('starts_at'),vals.get('ends_at'),int(bool(vals.get('scope_all', not bool(vals.get('products'))))),now(),now()).lastrowid
            for pid in vals.get('products',[]):
                if not ui.d.one("SELECT 1 FROM products WHERE id=?",pid):
                    raise ShopError("یکی از محصولات انتخابی دیگر وجود ندارد؛ انتخاب محصولات را اصلاح کنید.")
                ui.d.run("INSERT INTO discount_products(code_id,product_id) VALUES(?,?)",cid,pid)
            ui.s.audit(u.effective_user.id,'discount_edit' if edit_id else 'discount_create',cid)
        ctx.user_data.pop('flow',None); ctx.user_data.pop('discount_edit_id',None)
        return await panel(ui,u,ctx,'discount_view',[str(cid)])
    raise ShopError("دکمه کد تخفیف نامعتبر است.")


def _validate_values(v):
    v['code']=normalize_code(v.get('code'))
    if v.get('kind') not in ('percent','fixed'): raise ShopError("نوع تخفیف نامعتبر است.")
    if not 1<=int(v.get('value',0))<=100 and v['kind']=='percent': raise ShopError("درصد تخفیف باید بین ۱ تا ۱۰۰ باشد.")
    if v['kind']=='fixed' and not 1<=int(v.get('value',0))<=10**12: raise ShopError("مبلغ تخفیف نامعتبر است.")
    if not 0<=int(v.get('min_subtotal',0))<=10**12: raise ShopError("حداقل خرید نامعتبر است.")
    if v.get('max_discount') is not None and not 1<=int(v['max_discount'])<=10**12: raise ShopError("حداکثر تخفیف باید مثبت باشد.")
    if v.get('max_uses') is not None and not 1<=int(v['max_uses'])<=10**9: raise ShopError("سقف مصرف باید مثبت باشد.")
    if v.get('starts_at') is not None and v.get('ends_at') is not None and v['ends_at']<v['starts_at']:
        raise ShopError("تاریخ پایان نمی‌تواند قبل از شروع باشد.")
    if v.get('products') is not None:
        for pid in v['products']:
            if not ui_product_exists(v, pid): raise ShopError("محصول انتخابی معتبر نیست.")


def ui_product_exists(v,pid):
    return isinstance(pid,int) and pid>0


async def receive(ui,u,ctx,flow,text):
    uid=u.effective_user.id
    typ=flow['type']
    if typ=="discount_apply":
        lines,_=ui.s.cart_quote(uid)
        apply_to_cart(ui.d,uid,text,lines)
        ctx.user_data.pop('flow',None)
        return await ui.cart(u,ctx)
    ui.s.owner_only(uid)
    vals=flow.setdefault('values',{})
    if typ=="discount_code_input":
        vals['code']=normalize_code(text)
        flow['type']='discount_value_input'; flow['stage']='kind'
    elif typ=="discount_value_input":
        stage=flow['stage']
        n=number(text) if text and stage != "code" else None
        if stage=="code":
            vals['code']=normalize_code(text); flow['stage']='kind'
        elif stage=="value":
            if n is None or n<=0: raise ShopError("مقدار تخفیف باید مثبت باشد.")
            if vals.get('kind')=='percent' and n>100: raise ShopError("درصد تخفیف باید بین ۱ تا ۱۰۰ باشد.")
            if n>10**12: raise ShopError("مقدار تخفیف بیش از حد بزرگ است.")
            vals['value']=n; flow['stage']='min'
        elif stage=="min":
            if n is None and ctx.user_data.get('discount_edit_id'):
                pass
            elif n is None or n<0 or n>10**12:
                raise ShopError("حداقل خرید نامعتبر است.")
            else:
                vals['min_subtotal']=n
            flow['stage']='max'
        elif stage=="max":
            if n is not None and (n<0 or n>10**12): raise ShopError("حداکثر تخفیف نامعتبر است.")
            if n is not None:
                vals['max_discount']=n or None
            elif not ctx.user_data.get('discount_edit_id'):
                vals['max_discount']=None
            flow['stage']='uses'
        elif stage=="uses":
            if n is None:
                if not ctx.user_data.get('discount_edit_id'):
                    vals['max_uses']=None          # create + skip = unlimited
            elif n==0:
                vals['max_uses']=None              # 0 = unlimited
            elif n<0 or n>10**9:
                raise ShopError("سقف کل مصرف باید صفر (نامحدود) یا عدد صحیح مثبت باشد.")
            else:
                vals['max_uses']=n
            flow['stage']='scope'
        else:
            raise ShopError("مرحله ورود اطلاعات نامعتبر است.")
    else:
        raise ShopError("فرم کد تخفیف معتبر نیست.")
    ctx.user_data['flow']=flow
    return await _wizard_step(ui,u,ctx)
