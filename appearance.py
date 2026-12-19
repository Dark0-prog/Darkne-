"""Owner-managed appearance. Store identifiers only; never rewrite user payloads."""
import html
import json
import re
from pathlib import Path
from telegram import InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup, KeyboardButton
from telegram.ext import ExtBot
from telegram.error import BadRequest
from db import dumps
from shop import ShopError

BASE=r'[\U0001F000-\U0001FAFF\u2600-\u27bf⏰⏳⌛⏱⏸⏩↩↪↕⬅⬆⬇⬜⭐ℹ⛔]'
EMO=re.compile(BASE+r'\ufe0f?(?:\u200d'+BASE+r'\ufe0f?)*')
COLORS={'primary':'🔵 آبی','success':'🟢 سبز','danger':'🔴 قرمز','default':'رنگ تلگرام'}
FILES=('ui.py','bot.py','shop.py','ton.py','appearance.py')
ICONS=sorted(set(x for f in FILES for x in EMO.findall(Path(__file__).with_name(f).read_text())))
MENU={'manage_root':'دسته‌بندی و محصولات','home':'منوی اصلی','wallet':'کیف پول','browse:0':'فروشگاه','cart':'سبد خرید','orders':'سفارش‌ها',
      'register':'ثبت‌نام','rules':'قوانین','work':'میز کار','owner':'پنل مالک','support':'پشتیبانی',
      'ex_buy':'خرید TON از فروشگاه','ex_none':'ممو ندارم','ex_wallet':'تأیید با کیف پول','ex_card':'تأیید با کارت','ex_sent':'ثبت هش انتقال','ex_panel':'فروش و سود TON',
      'premium_buy':'خرید پرمیوم تلگرام','star_buy':'خرید استارز تلگرام','star_self':'برای خودم','star_confirm':'تأیید و افزودن به سبد','star_submit':'ثبت و پرداخت استارز','ex_existing':'ولت دارم، ادامه خرید TON','ton_start':'شارژ TON','ton_check':'Payment Check','keeper':'Tonkeeper','topup':'شارژ بانکی',
      'manage_cat':'مدیریت دسته‌ها','cases':'پرونده‌ها','admins':'ادمین‌ها','settings':'تنظیمات',
      'setup':'راه‌اندازی','report':'گزارش','channels':'کانال‌ها','broadcast':'پیام همگانی','backup':'بکاپ',
      'phone':'اشتراک تلفن','fixed':'منوی ثابت','join':'عضویت کانال','contact':'چت مشتری'}

LABELS={'home': '✖️ انصراف', 'browse': '🛍 فروشگاه', 'cart': '🧺 سبد خرید', 'orders': '📦 سفارش\u200cهای من', 'wallet': '👛 کیف پول', 'register': '🪪 ثبت\u200cنام و احراز هویت', 'rules': '📜 قوانین فروشگاه', 'topup': '➕ شارژ با کارت\u200cبه\u200cکارت', 'profile_view': '🪪 مشاهدهٔ اطلاعات و مدارک', 'profile_history': '🗃 سوابق فرم\u200cها', 'receipts': '🧾 بایگانی رسیدها', 'cases': '👥 پرونده\u200cهای مشتریان', 'search_users': '🔎 جست\u200cوجوی مشتری', 'market_rate': '💎 نرخ و فعال\u200cسازی TON', 'default_payment': '💳 روش پرداخت پیش\u200cفرض', 'setup': '🛠 ادامهٔ راه\u200cاندازی', 'manage_cat': '⬅️ قبلی', 'new_category': '➕ دسته / زیردسته', 'payment': '💳 روش پرداخت', 'delivery_mode': '📤 روش تحویل', 'variants': '🎛 گزینه\u200cها / گونه\u200cهای محصول', 'fields': '📝 فرم محصول', 'inventory': '🔐 موجودی تحویل خودکار', 'toggle': 'فعال یا غیرفعال', 'new_field': '➕ افزودن فیلد', 'new_variant': '➕ گزینهٔ قیمت\u200cدار جدید', 'manage_product': 'مدیریت محصول', 'add_unit': '➕ افزودن یک واحد', 'bulk_units': '📋 کدهای گروهی', 'units': '🗃 دیدن و غیرفعال\u200cکردن موجودی', 'new_admin': '➕ افزودن ادمین', 'new_channel': '➕ افزودن کانال', 'case': 'پرونده مشتری', 'work': '🧑\u200d💼 رسیدگی سفارش\u200cها', 'skip': '↪️ رد کردن این گزینه', 'owner': '👑 پنل مالک', 'add': '➕ انتخاب تعداد و افزودن به سبد', 'cart_remove': '❌ حذف', 'receipt': '⚠️ واریز کرده\u200cام؛ ارسال رسید دیرهنگام', 'refund': '↩️ لغو / تسویه و بازپرداخت', 'ton_start': '💎 شارژ با TON', 'ton_list': '🗃 همهٔ فاکتورهای TON', 'profile_ok': '✅ تأیید ثبت\u200cنام', 'profile_no': '❌ رد برای اصلاح', 'deposit': 'رسید شارژ', 'form_ready': '✅ تأیید آماده\u200cبودن فرم ثبت\u200cنام', 'edit': 'ویرایش', 'unit': 'واحد موجودی', 'assign_set': 'انتخاب مسئول', 'see_receipt': '🧾 مشاهدهٔ رسید', 'dep_ok': '✅ تأیید شارژ', 'dep_no': '❌ رد', 'order': 'جزئیات سفارش', 'profile_submit': '✅ ارسال ثبت\u200cنام برای بررسی', 'checkout': '✅ ثبت نهایی سفارش', 'approve_order': '✅ تأیید پرداخت', 'reject_order': '❌ رد رسید', 'uncertain': '⚠️ تعیین تکلیف ارسال #', 'dep_receipt': 'ارسال رسید شارژ #', 'assign': '👥 تعیین مسئول', 'adjust': '👛 اصلاح کیف پول', 'purge': '🗑 پاک\u200cکردن مدارک ثبت\u200cنام', 'look': '🎨 شخصی\u200cسازی ظاهر ربات', 'settings': '⚙️ تنظیمات فروشگاه', 'admins': '🧑\u200d💼 ادمین\u200cها', 'channels': '📢 کانال\u200cهای اجباری', 'broadcast': '📣 پیام همگانی', 'report': '📊 گزارش و بایگانی', 'backup': '💾 دریافت بکاپ', 'new_product': '➕ محصول جدید', 'retire': '🗑 خارج\u200cکردن از فروش', 'market_test': 'بررسی نرخ خودکار والکس', 'ton_rate': 'تنظیم دستی یا توقف', 'market_on': 'فعال\u200cسازی نرخ خودکار', 'delivery_set': 'انتخاب تحویل', 'field_required': 'اجباری', 'change_field_kind': '🎛 تغییر نوع پاسخ', 'field_toggle_required': 'اجباری / اختیاری', 'admin_username': '✏️ آیدی پشتیبانی', 'admin_toggle': '⏸ تغییر وضعیت ادمین', 'purge_confirm': '🗑 بله، پاک شود', 'delivery_resolve': '✅ دریافت مشتری تأیید شد', 'ton_save': 'تأیید', 'manual_confirm': '✅ تأیید و تحویل', 'broadcast_confirm': '📣 تأیید ارسال', 'adjust_confirm': '✅ تأیید اصلاح', 'refund_method': 'روش عودت', 'refund_confirm': '✅ تأیید نهایی تسویه', 'ton_view': 'جزئیات فاکتور', 'method': 'روش پرداخت', 'activate_product': '✅ تأیید فعال\u200cسازی', 'check_member': '✅ عضو شدم؛ بررسی کن', 'ton_check': '🔎 Payment Check', 'ton_help': '📖 راهنمای پرداخت ارزی', 'admin': 'مشخصات ادمین', 'field': 'سؤال فرم', 'variant': 'گزینه محصول', 'archive': 'نمایش بایگانی', 'setting': 'تنظیمات', 'payset': 'روش پرداخت', 'field_kind': 'نوع سؤال', 'default_set': 'روش پیش\u200cفرض', 'change_field_set': 'نوع پاسخ'}

def key_for(btn):
    if isinstance(btn,KeyboardButton):
        return 'phone' if btn.request_contact else 'fixed'
    if btn.url:
        if 'tonkeeper.com' in btn.url: return 'keeper'
        if 'پشتیبانی' in btn.text: return 'support'
        return 'contact' if 'گفت‌وگو' in btn.text else 'join'
    parts=str(btn.callback_data or '').split(':')
    if str(btn.callback_data)=='manage_cat:0':return 'manage_root'
    if parts[0] in ('browse','product') and len(parts)>1:
        return ':'.join(parts[:2])
    if parts[0] in ('setting','method','edit','payset','delivery_set','refund_method','default_set'):
        return parts[0]+':'+parts[-1]
    return parts[0]

def theme(db):
    return json.loads(db.setting('appearance','{}'))

def decorate(btn,config):
    key=key_for(btn)
    if key.startswith('look'): return btn
    item=config.get('b:'+key,{})
    old=EMO.match(btn.text)
    eid=item.get('id') or (config.get('e:'+old[0],{}).get('id') if old else None)
    label=btn.text.strip()
    if eid and old and (isinstance(btn,InlineKeyboardButton) or key in ('fixed','phone')):
        label=label[old.end():].strip() or label
    if item.get('source_icon') and eid and key.split(':')[0] in ('browse','product','star_buy','premium_buy'):
        label=label.replace(item['source_icon'],'',1).strip() or label
    if item.get('title'):
        title=item['title']
        if key.split(':')[0] in ('premium_plan','premium_setplan','premium_price','premium_submit','premium_view','premium_change','premium_remove','star_submit','star_view','star_change','star_remove','order','case','deposit','variant','unit','cart_remove','ton_view','deliver','archive','field','lineinfo','assign_set','admin','dep_receipt','orders','cases','manage_cat','manage_product','product','browse','setup','inventory','units','ton_list','receipt_history') and key!='browse:0':
            label=title+' · '+label
        else:
            label=title
    color=item.get('color',config.get('c:'+str(btn.style or 'default'),{}).get('color',btn.style))
    data=btn.to_dict()
    data.update(text=label,style=None if color=='default' else color)
    if eid: data['icon_custom_emoji_id']=eid
    return type(btn).de_json(data,None)

def render(text,config):
    def replace(m):
        icon=m[0]
        eid=config.get('e:'+icon,{}).get('id')
        return f'<tg-emoji emoji-id="{eid}">{icon}</tg-emoji>' if eid else icon
    return ''.join(part if i%2 else EMO.sub(replace,part)
                   for i,part in enumerate(re.split(r'(<code>.*?</code>|<tg-emoji\b[^>]*>.*?</tg-emoji>|<[^>]+>)',text,flags=re.S)))

class StyledBot(ExtBot):
    __slots__=('store',)
    def __init__(self,store,**kwargs):
        super().__init__(**kwargs)
        object.__setattr__(self,'store',store)

    async def _do_post(self,endpoint,data,**kwargs):
        if endpoint not in ('sendMessage','editMessageText','sendPhoto','sendDocument'):
            return await super()._do_post(endpoint,data,**kwargs)
        cfg=theme(self.store)
        markup=data.get('reply_markup')
        styled=data.copy()
        if isinstance(markup,InlineKeyboardMarkup):
            registry=json.loads(self.store.setting('button_registry','{}'))
            initial=len(registry)
            for row in markup.inline_keyboard:
                for btn in row:
                    key=key_for(btn)
                    if key and not key.startswith('look') and key not in MENU and key not in registry:
                        # Keep only generic labels; never store user-specific captions.
                        registry[key]=btn.text[:45] if ':' not in str(btn.callback_data) else (EMO.match(btn.text)[0] if EMO.match(btn.text) else '')
            if len(registry)!=initial:self.store.set('button_registry',dumps(registry))
            if cfg:
                rows=[]
                # Home keyboard contains these three stable navigation callbacks.
                callbacks={b.callback_data for row in markup.inline_keyboard for b in row}
                compact={'cart','wallet','register','rules'}.issubset(callbacks)
                for row in markup.inline_keyboard:
                    final=[decorate(b,cfg) for b in row]
                    if not compact and len(final)>1 and any(len(btn.text)>18 for btn in final):
                        rows.extend([[btn] for btn in final])
                    else:
                        rows.append(final)
                styled['reply_markup']=InlineKeyboardMarkup(rows)
        elif cfg and isinstance(markup,ReplyKeyboardMarkup):
            obj=markup.to_dict()
            obj['keyboard']=[[decorate(b,cfg).to_dict() for b in row] for row in markup.keyboard]
            styled['reply_markup']=ReplyKeyboardMarkup.de_json(obj,None)
        if cfg and data.get('parse_mode')=='HTML':
            for field in ('text','caption'):
                if data.get(field): styled[field]=render(data[field],cfg)
        try:
            return await super()._do_post(endpoint,styled,**kwargs)
        except BadRequest as exc:
            # Never replace the customized keyboard on a harmless repeated edit.
            if "message is not modified" in str(exc).lower(): raise
            raise

def options(db,section):
    if section=='icons':return [('e:'+i,i) for i in ICONS]
    if section=='colors':return [('c:'+k,v) for k,v in COLORS.items()]
    if section=='items':
        return [('b:browse:'+str(r['id']),'📁 '+r['title']) for r in db.all('SELECT id,title FROM categories')]+[('b:product:'+str(r['id']),'🎁 '+r['title']) for r in db.all('SELECT id,title FROM products')]
    entries=MENU.copy()
    for k,v in json.loads(db.setting('button_registry','{}')).items():
        if not k.startswith(('product:','browse:')): entries.setdefault(k, LABELS.get(k.split(':')[0],v or 'دکمه')+(' · '+k.split(':')[-1] if ':' in k else ''))
    return [('b:'+k,v) for k,v in entries.items()]

async def menu(ui,u,ctx,action,args):
    from ui import b
    ui.s.owner_only(u.effective_user.id)
    db=ui.d
    cfg=theme(db)
    if action=='look':
        ctx.user_data.pop('flow',None)
        return await ui.show(u,'🎨 ظاهر ربات برای همهٔ کاربران، ادمین‌ها و مالک تغییر می‌کند. ابتدا ایموجی‌های مشترک را انتخاب کنید. تنظیم جداگانهٔ هر دکمه اولویت دارد.',[
            [b('ایموجی‌های پیام‌ها و دکمه‌ها','looklist:icons:0')],
            [b('دکمه‌های منوها','looklist:buttons:0'),b('دسته‌ها و محصولات','looklist:items:0')],
            [b('رنگ‌های عمومی','looklist:colors:0')],[b('بازنشانی کل ظاهر','lookreset','danger')],[b('پنل مالک','owner')]])
    if action=='lookreset':
        return await ui.show(u,'همهٔ تنظیمات ظاهری پاک شود؟',[[b('بله، بازنشانی','lookclear','danger'),b('انصراف','look')]])
    if action=='lookclear':
        db.set('appearance','{}')
        return await menu(ui,u,ctx,'look',[])
    if action=='looklist':
        ctx.user_data.pop('flow',None)
        section,page=args[0],int(args[1])
        choices=options(db,section)
        size=24 if section=='icons' else 10
        buttons=[]
        for i,(k,label) in enumerate(choices[page*size:(page+1)*size]):
            buttons.append(b(('✓ ' if k in cfg else '')+label,f'lookpick:{section}:{page*size+i}'))
        n=6 if section=='icons' else 2
        rows=[buttons[i:i+n] for i in range(0,len(buttons),n)]
        nav=[]
        if page:nav.append(b('قبلی',f'looklist:{section}:{page-1}'))
        if len(choices)>(page+1)*size:nav.append(b('بعدی',f'looklist:{section}:{page+1}'))
        rows.extend(([nav] if nav else [])+[[b('بازگشت','look')]])
        return await ui.show(u,'گزینه را انتخاب کنید. دکمه‌های فرعی پس از اولین نمایش در فهرست ظاهر می‌شوند.',rows)
    if action=='lookpick':
        section,index=args[0],int(args[1])
        key,label=options(db,section)[index]
        ctx.user_data['flow']={'type':'appearance','key':key,'label':label,'draft':cfg.get(key,{}),
                               'back':f'looklist:{section}:{index//(24 if section=="icons" else 10)}'}
    flow=ctx.user_data.get('flow',{})
    if flow.get('type')!='appearance':raise ShopError('گزینه را دوباره از تنظیمات ظاهر انتخاب کنید.')
    draft,key=flow['draft'],flow['key']
    if action=='lookcolor' and args[0] in COLORS: draft['color']=args[0]
    if action=='looktitleclear':draft.pop('title',None)
    if action=='lookremove': draft.clear()
    if action=='looksave':
        if draft: cfg[key]=draft
        else: cfg.pop(key,None)
        db.set('appearance',dumps(cfg))
        ctx.user_data.pop('flow',None)
        return await menu(ui,u,ctx,'looklist',flow['back'].split(':')[1:])
    label=html.escape(flow['label'])
    msg='تنظیم ظاهر '+label
    if not key.startswith('c:'):
        msg+='\nیک ایموجی پرمیوم را به‌تنهایی در یک پیام بفرستید. سپس پیش‌نمایش را بررسی و ذخیره کنید.'
    rows=[]
    if not key.startswith('e:'):
        rows=[[b(v,'lookcolor:'+k) for k,v in list(COLORS.items())[i:i+2]] for i in (0,2)]
    color=draft.get('color','primary')
    if key.startswith('b:'):
        msg+='\nبرای تغییر عنوان، متن جدید را با حداکثر ۳۲ نویسه بفرستید. یک ایموجی پرمیوم را هم می‌توانید همراه متن یا جداگانه بفرستید.'
        rows.append([b('حذف عنوان سفارشی','looktitleclear')])
    preview=InlineKeyboardButton(draft.get('title','پیش‌نمایش'),callback_data='lookpreview',style=None if color=='default' else color,icon_custom_emoji_id=draft.get('id'))
    rows+=[[preview],[b('ذخیره','looksave','success'),b('پاک کردن انتخاب','lookremove','danger')],[b('بازگشت',flow['back'])]]
    await ui.show(u,msg,rows)

async def receive(ui,u,ctx):
    ui.s.owner_only(u.effective_user.id)
    msg=u.effective_message
    entities=[e for e in msg.entities if e.type=='custom_emoji']
    flow=ctx.user_data['flow']
    text=(msg.text or '').strip()
    if flow['key'].startswith('c:') or not text or len(entities)>1:
        raise ShopError('یک عنوان یا یک ایموجی پرمیوم بفرستید.')
    if entities:
        from richtext import spans
        parts=spans(msg,text)
        if parts:
            a,z,_=parts[0]
            text=(text[:a]+text[z:]).strip()
    if text:
        if not flow['key'].startswith('b:'):
            raise ShopError('فقط یک ایموجی پرمیوم بفرستید.')
        if len(text)>32 or text.startswith('/') or '\n' in text or text=='💬 پشتیبانی':
            raise ShopError('عنوان کوتاه و تک‌خطی تا ۳۲ نویسه بفرستید.')
        flow['draft']['title']=text
    if entities:flow['draft']['id']=entities[0].custom_emoji_id
    await menu(ui,u,ctx,'lookpreview',[])
