"""Exercise real PTB update parsing/dispatch against an in-memory Telegram API transport."""
from __future__ import annotations

import json
import unittest

from telegram import Update
from telegram.request import BaseRequest

from bot import build_app
from db import DB
from shop import Shop


class TelegramAPI(BaseRequest):
    @property
    def read_timeout(self): return 5

    def __init__(self):
        self.calls=[]
        self.mid=100
        self.member='member'

    async def initialize(self): pass
    async def shutdown(self): pass

    async def do_request(self,url,method,request_data=None,**kwargs):
        endpoint=url.rsplit('/',1)[-1]
        params=request_data.parameters if request_data else {}
        self.calls.append((endpoint,params))
        if endpoint=='getMe': result={'id':999,'is_bot':True,'first_name':'Shop','username':'test_shop_bot'}
        elif endpoint=='getChatMember' and self.member is None:
            return 400,json.dumps({'ok':False,'error_code':400,'description':'Bad Request: unavailable'}).encode()
        elif endpoint=='getChatMember': result={'status':'administrator' if int(params['user_id'])==999 else (self.member[int(params['chat_id'])] if isinstance(self.member,dict) else self.member),'user':{'id':int(params['user_id']),'is_bot':False,'first_name':'Member'}}
        elif endpoint=='getChat': result={'id':int(params['chat_id']),'type':'channel','title':'کانال تست','accent_color_id':1,'max_reaction_count':3}
        elif endpoint in ('answerCallbackQuery','setMyCommands'): result=True
        else:
            self.mid+=1
            result={'message_id':self.mid,'date':1700000000,'chat':{'id':int(params.get('chat_id',1)),'type':'private'},'from':{'id':999,'is_bot':True,'first_name':'Shop'}}
            if 'text' in params: result['text']=params['text']
            if endpoint=='sendPhoto': result['photo']=[{'file_id':'photo','file_unique_id':'photo_unique','width':100,'height':100}]
            if endpoint=='sendDocument': result['document']={'file_id':'doc','file_unique_id':'doc_unique'}
        if endpoint=='getChatMember' and result['status']=='administrator':
            result.update({k:True for k in ('can_be_edited','is_anonymous','can_manage_chat','can_delete_messages','can_manage_video_chats','can_restrict_members','can_promote_members','can_change_info','can_invite_users','can_post_stories','can_edit_stories','can_delete_stories')})
        return 200,json.dumps({'ok':True,'result':result}).encode()


class InterfaceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.d=DB(':memory:')
        self.s=Shop(self.d,1,[2,3])
        for uid in (1,2,3,10,11): self.s.touch(uid,str(uid),'username_'+str(uid))
        self.d.set('support_username','help_shop')
        self.d.set('shop_name','فروشگاه آزمایشی')
        self.d.set('card_number','6037990000000000')
        self.d.set('store_open','1')
        self.d.set('registration_ready','1')
        self.cat=self.d.run("INSERT INTO categories(title,payment) VALUES('دسته','wallet')").lastrowid
        self.pid=self.d.run("INSERT INTO products(category_id,title,price,stock,active) VALUES(?,'محصول',100,5,1)",self.cat).lastrowid
        self.d.run("UPDATE users SET status='approved',balance=1000 WHERE id=10")
        self.api=TelegramAPI()
        self.app=build_app('12345:TEST_TOKEN',self.s,request=self.api)
        await self.app.initialize()
        self.seq=0

    async def asyncTearDown(self):
        await self.app.shutdown()
        self.d.close()

    async def update(self,uid=10,text=None,callback=None,photo=None,contact=None):
        self.seq+=1
        user={'id':uid,'is_bot':False,'first_name':str(uid),'username':'username_'+str(uid)}
        msg={'message_id':self.seq,'date':1700000000,'chat':{'id':uid,'type':'private'},'from':user}
        if text is not None: msg['text']=text
        if photo: msg['photo']=[{'file_id':photo,'file_unique_id':photo+'_unique','width':100,'height':100}]
        if contact: msg['contact']=contact
        if callback:
            msg['from']={'id':999,'is_bot':True,'first_name':'Shop'}
            msg['text']='منو'
            data={'update_id':self.seq,'callback_query':{'id':str(self.seq),'from':user,'chat_instance':'test','data':callback,'message':msg}}
        else: data={'update_id':self.seq,'message':msg}
        await self.app.process_update(Update.de_json(data,self.app.bot))

    def texts(self):
        return '\n'.join(str(p.get('text',p.get('caption',''))) for _,p in self.api.calls)

    async def test_referral_links_and_owner_settings(self):
        await self.update(1,callback='refenable')
        await self.update(10,callback='refstop')
        await self.update(10,callback='invite')
        self.assertIn('?start=ref_10',self.texts())
        await self.update(55,text='/start ref_10')
        await self.update(55,text='/start ref_1')
        await self.update(56,text='/start ref_56')
        await self.update(10,text='/start ref_1')
        self.assertEqual([tuple(r) for r in self.d.all('SELECT child,parent FROM referrals')],[(55,10)])

    async def test_real_imports_colored_buttons_and_customer_flow(self):
        await self.update(text='/start')
        await self.update(callback='browse:0')
        await self.update(callback=f'browse:{self.cat}')
        await self.update(callback=f'product:{self.pid}')
        await self.update(callback=f'add:{self.pid}:0')
        await self.update(text='۲')
        self.assertIn('به سبد اضافه شد',self.texts())
        await self.update(callback='cart')
        key=self.app.user_data[10]['checkout_key']
        await self.update(callback='checkout:'+key)
        self.assertEqual(self.s.user(10)['balance'],800)
        self.assertIn('آمادهٔ تحویل',self.texts())
        markups=[params['reply_markup'] for _,params in self.api.calls if 'reply_markup' in params]
        self.assertTrue(any('success' in str(m) for m in markups))

    async def test_membership_feedback(self):
        self.d.run("INSERT INTO channels VALUES(-101,'اول','https://t.me/first'),(-102,'دوم','https://t.me/second')")
        for status, expected, alert in [
            ('left','۲ کانال',True),
            ({-101:'member',-102:'left'},'۱ کانال',True),
            (None,'فعلاً ممکن نیست',True),
            ('member','خوش آمدید',False),
            ('left','۲ کانال',True),
        ]:
            with self.subTest(status=status):
                self.api.member=status
                self.api.calls.clear()
                await self.update(uid=55,callback='check_member')
                answers=[p for e,p in self.api.calls if e=='answerCallbackQuery']
                self.assertEqual(len(answers),1)
                self.assertIn(expected,answers[0]['text'])
                self.assertEqual(bool(answers[0].get('show_alert')),alert)
                if isinstance(status,dict):
                    self.assertIn('https://t.me/second',str(self.api.calls))
                    self.assertNotIn('https://t.me/first',str(self.api.calls))

    async def test_unjoined_customer_blocked_but_support_available(self):
        self.d.run("INSERT INTO channels VALUES(-100123,'کانال','https://t.me/test')")
        self.api.member='left'
        await self.update(callback='browse:0')
        self.assertIn('ابتدا عضو کانال',self.texts())
        before=len(self.api.calls)
        await self.update(callback='support')
        self.assertIn('@help_shop',self.texts())
        self.assertFalse(any(endpoint=='getChatMember' for endpoint,_ in self.api.calls[before:]))

    async def test_customer_can_browse_without_registration_but_no_checkout(self):
        await self.update(uid=11,callback=f'product:{self.pid}')
        self.assertIn('محصول',self.texts())
        self.s.add_cart(11,self.pid,None,1,'wallet',{})
        await self.update(uid=11,callback='cart')
        key=self.app.user_data[11]['checkout_key']
        await self.update(uid=11,callback='checkout:'+key)
        self.assertIn('ابتدا ثبت‌نام',self.texts())
        self.assertEqual(self.d.one('SELECT count(*) n FROM orders')['n'],0)

    async def test_admin_cannot_forge_owner_actions_or_other_case(self):
        self.s.assign(1,10,2)
        await self.update(uid=3,callback='profile_view:10')
        await self.update(uid=2,callback='edit:products:1:price')
        await self.update(uid=2,callback='block:10')
        self.assertIn('دسترسی ندارید',self.texts())
        self.assertIn('فقط برای مالک',self.texts())
        self.assertEqual(self.s.user(10)['blocked'],0)

    async def test_owner_setup_and_product_edits(self):
        await self.update(uid=1,callback='setup:0')
        await self.update(uid=1,callback='setting:shop_name')
        await self.update(uid=1,text='فروشگاه جدید')
        await self.update(uid=1,callback=f'edit:products:{self.pid}:stock')
        await self.update(uid=1,callback='skip')
        self.assertEqual(self.d.setting('shop_name'),'فروشگاه جدید')
        self.assertIsNone(self.d.one('SELECT stock FROM products WHERE id=?',self.pid)['stock'])
        self.assertNotIn('انجام عملیات با مشکل',self.texts())

    async def test_registration_phone_optional_field_and_review(self):
        fid=self.d.run("INSERT INTO fields(label,kind) VALUES('شمارهٔ من','phone')").lastrowid
        self.d.run("INSERT INTO fields(label,kind,required) VALUES('تصویر اختیاری','photo',0)")
        await self.update(uid=11,callback='register')
        await self.update(uid=11,text='09120000000')
        self.assertIn('شماره را',self.texts())
        await self.update(uid=11,contact={'phone_number':'989120000000','first_name':'Test','user_id':11})
        await self.update(uid=11,callback='skip')
        await self.update(uid=11,callback='profile_submit')
        self.assertEqual(self.s.user(11)['status'],'pending')
        self.s.assign(1,11,2)
        await self.update(uid=2,callback='profile_ok:11')
        self.assertEqual(self.s.user(11)['status'],'approved')

    async def test_owner_form_builder_and_variant_wizard(self):
        await self.update(uid=1,callback=f'new_field:{self.pid}')
        await self.update(uid=1,text='ایمیل خریدار')
        await self.update(uid=1,callback='field_kind:text')
        await self.update(uid=1,callback='field_required:0')
        self.assertEqual(self.s.fields(self.pid)[0]['required'],0)
        await self.update(uid=1,callback=f'new_variant:{self.pid}')
        await self.update(uid=1,text='آمریکا / ۱۰ دلار')
        await self.update(uid=1,text='۲۰۰')
        self.assertEqual(self.d.one('SELECT price FROM variants')['price'],200)
        self.assertNotIn('انجام عملیات با مشکل',self.texts())

    async def test_product_payment_choice_and_media_receipt(self):
        self.d.run("UPDATE products SET payment='choice' WHERE id=?",self.pid)
        await self.update(callback=f'add:{self.pid}:0')
        await self.update(text='1')
        await self.update(callback='method:card')
        await self.update(callback='cart')
        await self.update(callback='checkout:'+self.app.user_data[10]['checkout_key'])
        oid=self.d.one('SELECT id FROM orders')['id']
        await self.update(callback=f'receipt:{oid}')
        await self.update(photo='bank_receipt')
        self.assertEqual(self.d.one('SELECT status FROM orders')['status'],'review')
        await self.update(uid=1,callback=f'approve_order:{oid}')
        self.assertEqual(self.d.one('SELECT status FROM orders')['status'],'paid')

    async def test_owner_can_move_category_but_cannot_create_cycle(self):
        child=self.d.run("INSERT INTO categories(parent_id,title) VALUES(?,'زیر')",self.cat).lastrowid
        await self.update(uid=1,callback=f'edit:categories:{self.cat}:parent_id')
        await self.update(uid=1,text=str(child))
        self.assertIsNone(self.d.one('SELECT parent_id FROM categories WHERE id=?',self.cat)['parent_id'])
        self.assertIn('زیرمجموعهٔ خودش',self.texts())

    async def test_manual_delivery_needs_confirmation(self):
        self.s.add_cart(10,self.pid,None,1,'wallet',{})
        oid=self.s.checkout(10,'manual-test')
        lid=self.d.one('SELECT id FROM order_lines')['id']
        self.s.assign(1,10,2)
        await self.update(uid=2,callback=f'deliver:{lid}')
        await self.update(uid=2,text='کد تحویل')
        self.assertEqual(self.d.one('SELECT count(*) n FROM deliveries')['n'],0)
        await self.update(uid=2,callback='manual_confirm')
        self.assertEqual(self.d.one('SELECT count(*) n FROM deliveries')['n'],1)

    async def test_deactivating_admin_removes_access_and_reassigns_owner(self):
        self.s.assign(1,10,2)
        await self.update(uid=1,callback='admin_toggle:2')
        self.assertFalse(self.s.staff(2))
        self.assertIsNone(self.s.user(10)['admin_id'])
        await self.update(uid=2,callback='case:10')
        self.assertIn('دسترسی ندارید',self.texts())

    async def test_owner_backup_and_report(self):
        await self.update(uid=1,callback='report')
        await self.update(uid=1,callback='backup')
        self.assertTrue(any(endpoint=='sendDocument' for endpoint,_ in self.api.calls))
        self.assertNotIn('انجام عملیات با مشکل',self.texts())

    async def test_setup_channel_and_launch(self):
        self.d.set('store_open','0')
        await self.update(uid=1,callback='new_channel')
        await self.update(uid=1,text='-1001234567890')
        await self.update(uid=1,text='https://t.me/test_store_channel')
        await self.update(uid=1,callback='setting:card_holder')
        await self.update(uid=1,text='صاحب حساب')
        await self.update(uid=1,callback='launch')
        self.assertEqual(self.d.setting('store_open'),'1')
        self.assertEqual(self.d.one('SELECT count(*) n FROM channels')['n'],1)
        await self.update(uid=1,callback='delete_channel:-1001234567890')
        self.assertEqual(self.d.setting('store_open'),'0')

    async def test_bulk_inventory_retire_and_privacy(self):
        await self.update(uid=1,callback=f'delivery_set:{self.pid}:auto')
        await self.update(uid=1,callback=f'bulk_units:{self.pid}:0')
        await self.update(uid=1,text='CODE-A\nCODE-B')
        self.assertEqual(self.d.one('SELECT count(*) n FROM inventory')['n'],2)
        unit=self.d.one('SELECT id FROM inventory ORDER BY id')['id']
        await self.update(uid=1,callback=f'units:{self.pid}:0:0')
        await self.update(uid=1,callback=f'unit:{unit}')
        before=len(self.api.calls)
        await self.update(uid=2,callback=f'unit:{unit}')
        texts='\n'.join(str(p.get('text','')) for _,p in self.api.calls[before:])
        self.assertNotIn('CODE-A',texts)
        await self.update(uid=1,callback=f'retire:{unit}')
        self.assertEqual(self.d.one('SELECT status FROM inventory WHERE id=?',unit)['status'],'retired')

    async def test_broadcast_preview_confirmation(self):
        await self.update(uid=1,callback='broadcast')
        await self.update(uid=1,text='خبر فروشگاه')
        self.assertEqual(self.d.one('SELECT count(*) n FROM broadcasts')['n'],0)
        await self.update(uid=1,callback='broadcast_confirm')
        self.assertEqual(self.d.one('SELECT count(*) n FROM broadcasts')['n'],1)
        self.assertEqual(self.d.one('SELECT count(*) n FROM broadcast_targets')['n'],5)

    async def test_owner_refund_wizard(self):
        self.s.add_cart(10,self.pid,None,1,'wallet',{})
        oid=self.s.checkout(10,'refund-test')
        await self.update(uid=1,callback=f'refund:{oid}')
        await self.update(uid=1,text='100')
        await self.update(uid=1,callback='refund_method:wallet')
        await self.update(uid=1,text='لغو با تصمیم مالک')
        self.assertEqual(self.s.user(10)['balance'],900)
        await self.update(uid=1,callback='refund_confirm')
        self.assertEqual(self.s.user(10)['balance'],1000)
        self.assertEqual(self.d.one('SELECT status FROM orders')['status'],'refunded')

    async def test_registration_archives_and_assignee_reassignment(self):
        fid=self.d.run("INSERT INTO fields(label,kind) VALUES('نام واقعی','text')").lastrowid
        self.s.submit_profile(11,{str(fid):'نسخهٔ اول'})
        self.s.review_profile(1,11,False,'اصلاح شود')
        self.s.submit_profile(11,{str(fid):'نسخهٔ دوم'})
        self.s.assign(1,11,2)
        version=self.d.one('SELECT id FROM profile_versions ORDER BY id')['id']
        await self.update(uid=2,callback='profile_history:11:0')
        await self.update(uid=2,callback=f'archive:profile_versions:{version}')
        self.assertIn('نسخهٔ اول',self.texts())
        self.s.assign(1,11,3)
        before=len(self.api.calls)
        await self.update(uid=2,callback=f'archive:profile_versions:{version}')
        after='\n'.join(str(p.get('text','')) for _,p in self.api.calls[before:])
        self.assertNotIn('نسخهٔ اول',after)
        self.assertIn('دسترسی ندارید',after)

    async def test_receipt_archive_after_rejection(self):
        self.d.run("UPDATE products SET payment='card' WHERE id=?",self.pid)
        self.s.add_cart(10,self.pid,None,1,'card',{})
        oid=self.s.checkout(10,'archive')
        self.s.submit_order_receipt(10,oid,{'kind':'photo','file_id':'saved_receipt','unique_id':'saved_unique'})
        self.s.reject_order(1,oid,'عکس خوانا نیست')
        archive=self.d.one('SELECT * FROM receipt_history')
        self.assertEqual(archive['outcome'],'rejected')
        await self.update(uid=1,callback='receipts:10:0')
        await self.update(uid=1,callback=f'archive:receipt_history:{archive["id"]}')
        self.assertTrue(any(ep=='sendPhoto' and p.get('photo')=='saved_receipt' for ep,p in self.api.calls))

    async def test_product_activation_and_edit_field_kind(self):
        self.d.run('UPDATE products SET active=0,price=0 WHERE id=?',self.pid)
        await self.update(uid=1,callback=f'toggle:products:{self.pid}')
        self.assertEqual(self.d.one('SELECT active FROM products')['active'],0)
        await self.update(uid=1,callback=f'activate_product:{self.pid}')
        self.assertEqual(self.d.one('SELECT active FROM products')['active'],1)
        fid=self.d.run("INSERT INTO fields(label,kind) VALUES('نمونه','text')").lastrowid
        await self.update(uid=1,callback=f'change_field_kind:{fid}')
        await self.update(uid=1,callback=f'change_field_set:{fid}:photo')
        self.assertEqual(self.d.one('SELECT kind FROM fields WHERE id=?',fid)['kind'],'photo')

    async def test_cases_filter_excludes_other_admins_customers(self):
        self.s.assign(1,10,2)
        self.s.assign(1,11,3)
        await self.update(uid=2,callback='cases:0:approved')
        self.assertNotIn('انجام عملیات با مشکل',self.texts())
        params=[p for ep,p in self.api.calls if ep in ('sendMessage','editMessageText')][-1]
        markup=str(params.get('reply_markup',''))
        self.assertIn('case:10',markup)
        self.assertNotIn('case:11',markup)


if __name__=='__main__': unittest.main()
