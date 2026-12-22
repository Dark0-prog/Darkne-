"""Business rules shared by customer, owner and staff interfaces. No external shop API."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from secrets import token_hex

from db import DB, dumps, now


class ShopError(Exception):
    """A safe, customer-facing Persian error."""


def receipt_deadline(timestamp):
    local = datetime.fromtimestamp(timestamp, timezone(timedelta(hours=3, minutes=30)))
    return local.strftime('%Y-%m-%d %H:%M:%S') + ' به وقت تهران'


def number(text):
    text = str(text).translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789'))
    text = text.replace(',', '').replace('٬', '').strip()
    if not re.fullmatch(r'-?\d+', text):
        raise ShopError('لطفاً عدد صحیح وارد کنید؛ مبلغ محاسباتی همیشه تومان است.')
    value = int(text)
    # Telegram channel IDs include the -100 prefix and routinely exceed 10**12.
    if abs(value) > 9 * 10**15:
        raise ShopError('عدد بیش از حد بزرگ است.')
    return value


def national_valid(text):
    if not re.fullmatch(r'\d{10}', text) or len(set(text)) == 1:
        return False
    remainder = sum(int(text[i]) * (10-i) for i in range(9)) % 11
    return int(text[-1]) == (remainder if remainder < 2 else 11-remainder)


class Shop:
    def __init__(self, db: DB, owner_id: int, admins=()):
        self.db, self.owner = db, owner_id
        for aid in admins:
            if aid != owner_id:
                db.run('INSERT OR IGNORE INTO admins(id) VALUES(?)', aid)

    def ensure_owner(self):
        self.db.run('INSERT INTO users(id,name,created_at) VALUES(?,?,?) ON CONFLICT(id) DO NOTHING',
                    self.owner, 'مالک', now())

    def user(self, uid):
        return self.db.one('SELECT * FROM users WHERE id=?', uid)

    def touch(self, uid, name='', username='', inviter=None):
        if inviter and inviter != uid and self.db.setting('ref_on')=='1':
            with self.db.tx():
                new = self.user(uid) is None
                self.touch(uid,name,username)
                parent = self.user(inviter)
                if new and parent and not parent['blocked']:
                    self.db.run('INSERT INTO referrals VALUES(?,?,?)',uid,inviter,now())
            return
        self.db.run('INSERT INTO users(id,name,username,created_at) VALUES(?,?,?,?) '
                    'ON CONFLICT(id) DO UPDATE SET name=excluded.name,username=excluded.username', uid, name, username or '', now())
        self.db.run('UPDATE admins SET username=? WHERE id=?', username or '', uid)

    def staff(self, uid):
        return uid == self.owner or bool(self.db.one('SELECT 1 FROM admins WHERE id=? AND active=1', uid))

    def owner_only(self, uid):
        if uid != self.owner:
            raise ShopError('این بخش فقط برای مالک است.')

    def access(self, actor, user_id):
        user = self.user(user_id)
        if not user or (actor != self.owner and (not self.staff(actor) or user['admin_id'] != actor)):
            raise ShopError('به این پرونده دسترسی ندارید.')
        return user

    def audit(self, actor, action, obj='', detail=''):
        self.db.run('INSERT INTO audit(actor,action,object_id,detail,created_at) VALUES(?,?,?,?,?)', actor, action, str(obj), detail, now())

    def notify(self, recipient, text, key):
        self.db.run('INSERT OR IGNORE INTO notifications(recipient,text,event_key) VALUES(?,?,?)', recipient, text, key)

    def alert(self, uid, text, key):
        user = self.user(uid)
        recipients = {self.owner}
        if user and user['admin_id'] and self.staff(user['admin_id']):
            recipients.add(user['admin_id'])
        for recipient in recipients:
            self.notify(recipient, text, f'{key}:{recipient}')

    def support(self, uid):
        user = self.user(uid)
        if user and user['admin_id']:
            admin = self.db.one('SELECT * FROM admins WHERE id=? AND active=1', user['admin_id'])
            if admin and admin['username']:
                return admin['username'].lstrip('@')
        return self.db.setting('support_username').strip().lstrip('@')

    def assign(self, actor, uid, aid):
        self.owner_only(actor)
        if aid is not None and aid != self.owner and not self.staff(aid):
            raise ShopError('ادمین فعال نیست.')
        if aid == uid and uid != self.owner:
            raise ShopError('ادمین نمی‌تواند مسئول پروندهٔ خودش باشد.')
        # NULL means the owner personally handles the case.
        aid = None if aid == self.owner else aid
        with self.db.tx():
            if not self.user(uid):
                raise ShopError('کاربر باید ابتدا /start بزند.')
            self.db.run('UPDATE users SET admin_id=? WHERE id=?', aid, uid)
            self.audit(actor, 'assign', uid, str(aid or self.owner))
            self.alert(uid, f'📁 پروندهٔ مشتری {uid} واگذار شد. /case_{uid}', f'assign:{uid}:{token_hex(8)}')

    def fields(self, product_id=None):
        return self.db.all('SELECT * FROM fields WHERE product_id IS ? AND active=1 ORDER BY position,id', product_id)

    def validate_answer(self, field, value, uid):
        kind = field['kind']
        if kind in ('photo', 'document'):
            if not isinstance(value, dict) or value.get('kind') != kind or not value.get('file_id'):
                raise ShopError('لطفاً نوع فایل خواسته‌شده را ارسال کنید.')
        elif kind == 'phone':
            if not isinstance(value, dict) or value.get('user_id') != uid or not value.get('phone'):
                raise ShopError('شماره را فقط با دکمهٔ اشتراک شمارهٔ حساب خودتان بفرستید.')
        else:
            if not isinstance(value, str) or not value.strip() or len(value) > 2000:
                raise ShopError('متن معتبر تا ۲۰۰۰ نویسه وارد کنید.')
            if kind in ('number', 'national'):
                normalized = value.translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789')).strip()
                if kind == 'number':
                    number(normalized)
                elif not national_valid(normalized):
                    raise ShopError('کد ملی ۱۰ رقمی معتبر وارد کنید.')

    def validate_answers(self, fields, answers, uid):
        clean = {}
        for field in fields:
            value = answers.get(str(field['id']))
            if value is None or value == '':
                if field['required']:
                    raise ShopError(f'«{field["label"]}» الزامی است؛ فرم را تکمیل کنید.')
                continue
            self.validate_answer(field, value, uid)
            clean[str(field['id'])] = value
        return clean

    def submit_profile(self, uid, answers):
        user = self.user(uid)
        if not user or user['blocked']:
            raise ShopError('دسترسی ندارید.')
        if user['status'] in ('approved', 'pending'):
            raise ShopError('ثبت‌نام شما قبلاً ثبت شده است.')
        clean = self.validate_answers(self.fields(), answers, uid)
        with self.db.tx():
            self.db.run('DELETE FROM profiles WHERE user_id=?', uid)
            for fid, value in clean.items():
                self.db.run('INSERT INTO profiles VALUES(?,?,?)', uid, int(fid), dumps(value))
                field = self.db.one('SELECT kind FROM fields WHERE id=?', int(fid))
                if field['kind'] == 'phone':
                    self.db.run('UPDATE users SET phone=? WHERE id=?', value['phone'], uid)
            self.db.run("UPDATE users SET status='pending',reason='' WHERE id=?", uid)
            snapshot = [{'label': f['label'], 'value': clean[str(f['id'])]} for f in self.fields() if str(f['id']) in clean]
            self.db.run('INSERT INTO profile_versions(user_id,data,created_at) VALUES(?,?,?)', uid, dumps(snapshot), now())
            self.alert(uid, f'🪪 ثبت‌نام مشتری {uid} نیاز به بررسی دارد. /case_{uid}', f'profile:{uid}:{token_hex(8)}')

    def review_profile(self, actor, uid, approve, reason=''):
        self.access(actor, uid)
        if actor == uid and actor != self.owner:
            raise ShopError('بررسی احراز هویت خودتان مجاز نیست.')
        with self.db.tx():
            row = self.db.run("UPDATE users SET status=?,reason=? WHERE id=? AND status='pending'",
                              'approved' if approve else 'rejected', reason, uid)
            if not row.rowcount:
                raise ShopError('این پرونده دیگر در انتظار بررسی نیست.')
            if approve and self.db.setting('ref_on')=='1':
                parent=self.db.one('SELECT parent FROM referrals WHERE child=?',uid)
                if parent:
                    import referrals
                    referrals.invite_notice(self,parent['parent'],uid)
            self.audit(actor, 'profile_approved' if approve else 'profile_rejected', uid, reason)
            msg = '✅ ثبت‌نام شما تأیید شد. اکنون امکان خرید دارید.' if approve else f'❌ ثبت‌نام نیاز به اصلاح دارد: {reason}'
            self.notify(uid, msg, f'profile-result:{uid}:{token_hex(8)}')

    def payment_option(self,table,row):
        return self.db.setting(f'pay_{table}_{row["id"]}',row['payment'])

    def payment(self, product):
        if self.payment_option('products',product) != 'inherit':
            return self.payment_option('products',product)
        cid, seen = product['category_id'], set()
        while cid is not None:
            if cid in seen:
                raise ShopError('ساختار دسته‌ها نامعتبر است.')
            seen.add(cid)
            cat = self.db.one('SELECT * FROM categories WHERE id=?', cid)
            if not cat:
                raise ShopError('دسته پیدا نشد.')
            if self.payment_option('categories',cat) != 'inherit':
                return self.payment_option('categories',cat)
            cid = cat['parent_id']
        return self.db.setting('default_payment', 'card')

    def active_product(self, pid):
        p = self.db.one('SELECT * FROM products WHERE id=? AND active=1', pid)
        if not p:
            raise ShopError('محصول فعال نیست.')
        cid, seen = p['category_id'], set()
        while cid is not None:
            if cid in seen:
                raise ShopError('ساختار دسته‌ها نامعتبر است.')
            seen.add(cid)
            cat = self.db.one('SELECT * FROM categories WHERE id=? AND active=1', cid)
            if not cat:
                raise ShopError('دستهٔ این محصول غیرفعال است.')
            cid = cat['parent_id']
        return p

    def quote(self, pid, vid=None):
        p = self.active_product(pid)
        if vid:
            variant = self.db.one('SELECT * FROM variants WHERE id=? AND product_id=? AND active=1', vid, pid)
            if not variant:
                raise ShopError('گزینهٔ محصول دیگر فعال نیست.')
        else:
            if self.db.one('SELECT 1 FROM variants WHERE product_id=? AND active=1', pid):
                raise ShopError('گزینهٔ محصول را انتخاب کنید.')
            variant = None
        return p, variant

    def available(self, p, variant=None):
        vid = variant['id'] if variant else None
        stock = variant['stock'] if variant else p['stock']
        if p['delivery'] == 'auto':
            n = self.db.one("SELECT count(*) n FROM inventory WHERE product_id=? AND variant_id IS ? AND status='available'", p['id'], vid)['n']
            return min(stock, n) if stock is not None else n
        return stock

    def cart_size(self,uid):
        return self.db.one("SELECT (SELECT count(*) FROM cart WHERE user_id=?) + (SELECT count(*) FROM star_requests WHERE uid=? AND status='cart') + (SELECT count(*) FROM premium_requests WHERE uid=? AND status='cart')",uid,uid,uid)[0]

    def add_cart(self, uid, pid, vid, qty, method, answers):
        if self.cart_size(uid) >= 12:
            raise ShopError('هر سبد حداکثر ۱۲ قلم دارد؛ ابتدا سفارش فعلی را ثبت کنید.')
        if not 1 <= qty <= 100:
            raise ShopError('تعداد باید بین ۱ تا ۱۰۰ باشد.')
        p, v = self.quote(pid, vid)
        allowed = self.payment(p)
        if method not in ('wallet','card','ton') or allowed not in (method, 'choice'):
            raise ShopError('روش پرداخت این محصول تغییر کرده است؛ دوباره انتخاب کنید.')
        clean = self.validate_answers(self.fields(pid), answers, uid)
        available = self.available(p, v)
        existing = self.db.one('SELECT coalesce(sum(qty),0) n FROM cart WHERE user_id=? AND product_id=? AND variant_id IS ?', uid, pid, vid)['n']
        if available is not None and qty + existing > available:
            raise ShopError('موجودی کافی نیست.')
        self.db.run('INSERT INTO cart(user_id,product_id,variant_id,qty,method,answers) VALUES(?,?,?,?,?,?)', uid, pid, vid, qty, method, dumps(clean))

    def cart_quote(self, uid):
        lines, totals = [], {'card': 0, 'wallet': 0, 'ton':0}
        for item in self.db.all('SELECT * FROM cart WHERE user_id=? ORDER BY id', uid):
            p, v = self.quote(item['product_id'], item['variant_id'])
            if self.payment(p) not in (item['method'], 'choice'):
                raise ShopError('روش پرداخت یکی از اقلام تغییر کرده؛ آن را از سبد حذف و دوباره اضافه کنید.')
            answers = self.validate_answers(self.fields(p['id']), json.loads(item['answers']), uid)
            price = v['price'] if v else p['price']
            totals[item['method']] += price * item['qty']
            lines.append({'cart': item, 'product': p, 'variant': v, 'price': price, 'answers': answers})
        if not lines:
            raise ShopError('سبد خرید خالی است.')
        return lines, totals

    def cart_fingerprint(self, uid):
        lines, totals = self.cart_quote(uid)
        snapshot = [(x['cart']['id'], x['cart']['qty'], x['cart']['method'], x['price'],
                     x['product']['title'], x['product']['delivery'],
                     x['variant']['title'] if x['variant'] else '', x['answers']) for x in lines]
        selected = self.db.one('''SELECT c.id,c.updated_at FROM cart_discounts x
                                  JOIN discount_codes c ON c.id=x.code_id WHERE x.user_id=?''', uid)
        coupon_state = (selected['id'], selected['updated_at']) if selected else None
        return hashlib.sha256(dumps([snapshot, totals, coupon_state]).encode()).hexdigest()

    def wallet(self, uid, amount, reference, note):
        # Must be called in a transaction. Unique references make financial operations idempotent.
        if self.db.one('SELECT 1 FROM ledger WHERE reference=?', reference):
            return
        if not self.db.run('UPDATE users SET balance=balance+? WHERE id=? AND balance+?>=0', amount, uid, amount).rowcount:
            raise ShopError('موجودی کیف پول کافی نیست؛ ابتدا آن را شارژ کنید.')
        balance = self.user(uid)['balance']
        self.db.run('INSERT INTO ledger(user_id,amount,balance_after,reference,note,created_at) VALUES(?,?,?,?,?,?)', uid, amount, balance, reference, note, now())

    def checkout(self, uid, request_key, timestamp=None, expected_fingerprint=None, ton_rate=None):
        timestamp = now() if timestamp is None else timestamp
        with self.db.tx():
            prior = self.db.one('SELECT * FROM orders WHERE request_key=?', request_key)
            if prior:
                if prior['user_id'] != uid:
                    raise ShopError('سفارش معتبر نیست.')
                return prior['id']
            user = self.user(uid)
            if not user or user['blocked'] or user['status'] != 'approved':
                raise ShopError('ابتدا ثبت‌نام و احراز هویت شما باید تأیید شود.')
            if self.db.setting('store_open') != '1':
                raise ShopError('فروشگاه فعلاً آمادهٔ ثبت سفارش نیست.')
            lines, totals = self.cart_quote(uid)
            if expected_fingerprint is not None and self.cart_fingerprint(uid) != expected_fingerprint:
                raise ShopError('سبد یا قیمت‌ها تغییر کرده‌اند؛ سبد را دوباره ببینید و تأیید کنید.')
            import discounts
            discount_result = discounts.calculate(self.db, uid, lines, timestamp)
            subtotal = sum(totals.values())
            discount_amount = discount_result['discount'] if discount_result else 0
            if discount_result:
                for line in lines:
                    amount = discount_result['allocations'].get(line['cart']['id'], 0)
                    line['discount_amount'] = amount
                    totals[line['cart']['method']] -= amount
            else:
                for line in lines:
                    line['discount_amount'] = 0
            if any(value < 0 for value in totals.values()):
                raise ShopError('محاسبه تخفیف نامعتبر است؛ سبد را دوباره باز کنید.')
            if totals['card'] and not self.db.setting('card_number'):
                raise ShopError('شماره کارت فروشگاه هنوز تنظیم نشده است.')
            if totals['wallet'] > user['balance']:
                raise ShopError('موجودی کیف پول کافی نیست؛ ابتدا شارژ کنید. سبد شما حفظ شده است.')
            status = 'awaiting_receipt' if totals['card'] or totals['ton'] else 'paid'
            coupon_code = discount_result['code']['code'] if discount_result else ''
            oid = self.db.run('''INSERT INTO orders(user_id,status,wallet_amount,card_amount,created_at,expires_at,request_key,subtotal,discount_amount,discount_code)
                                 VALUES(?,?,?,?,?,?,?,?,?,?)''',
                              uid, status, totals['wallet'], totals['card'], timestamp,
                              timestamp+(1800 if totals['ton'] else 600), request_key, subtotal, discount_amount, coupon_code).lastrowid
            discounts.reserve_for_order(self.db, uid, oid, discount_result, status)
            if totals['ton']:
                from ton import Ton
                inv=Ton(self).issue(uid,totals['ton'],ton_rate,product=True)
                self.db.run('INSERT INTO ton_parts(oid,code,total) VALUES(?,?,?)',oid,inv['id'],totals['ton'])
            if totals['wallet']:
                self.wallet(uid, -totals['wallet'], f'order-debit:{oid}', f'خرید سفارش {oid}')
            for line in lines:
                item, p, v = line['cart'], line['product'], line['variant']
                stock_item = v if v else p
                count = stock_item['stock'] is not None
                title = p['title'] + (f' — {v["title"]}' if v else '')
                # Preserve form labels along with answers in the order snapshot.
                answers = [{'label': f['label'], 'value': line['answers'].get(str(f['id']))} for f in self.fields(p['id']) if str(f['id']) in line['answers']]
                lid = self.db.run('INSERT INTO order_lines(order_id,product_id,variant_id,title,qty,price,method,delivery,answers,stock_counted,discount_amount) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                                  oid, p['id'], item['variant_id'], title, item['qty'], line['price'], item['method'], p['delivery'], dumps(answers), int(count), line['discount_amount']).lastrowid
                if count:
                    table = 'variants' if v else 'products'
                    if not self.db.run(f'UPDATE {table} SET stock=stock-? WHERE id=? AND stock>=?', item['qty'], stock_item['id'], item['qty']).rowcount:
                        raise ShopError(f'موجودی «{title}» کافی نیست.')
                if p['delivery'] == 'auto':
                    units = self.db.all("SELECT id FROM inventory WHERE product_id=? AND variant_id IS ? AND status='available' ORDER BY id LIMIT ?", p['id'], item['variant_id'], item['qty'])
                    if len(units) != item['qty']:
                        raise ShopError(f'موجودی تحویل خودکار «{title}» کافی نیست.')
                    for unit in units:
                        self.db.run("UPDATE inventory SET status='reserved',line_id=? WHERE id=?", lid, unit['id'])
            self.db.run('DELETE FROM cart WHERE user_id=?', uid)
            self.alert(uid, f'🛒 سفارش جدید #{oid} از مشتری {uid}. /order_{oid}', f'order:{oid}')
            if status == 'paid':
                self.queue_auto(oid)
            return oid

    def release(self, oid):
        for line in self.db.all('SELECT * FROM order_lines WHERE order_id=?', oid):
            if line['stock_counted']:
                table = 'variants' if line['variant_id'] else 'products'
                sid = line['variant_id'] or line['product_id']
                # If owner disabled stock accounting in the meantime, keep NULL unlimited.
                self.db.run(f'UPDATE {table} SET stock=stock+? WHERE id=? AND stock IS NOT NULL', line['qty'], sid)
        self.db.run("UPDATE inventory SET status='available',line_id=NULL WHERE status='reserved' AND line_id IN (SELECT id FROM order_lines WHERE order_id=?)", oid)

    def expire(self, timestamp=None):
        timestamp = now() if timestamp is None else timestamp
        with self.db.tx():
            for order in self.db.all("SELECT * FROM orders WHERE status='awaiting_receipt' AND expires_at<=?", timestamp):
                oid, uid = order['id'], order['user_id']
                part=self.db.one('SELECT * FROM ton_parts WHERE oid=?',oid)
                if part and part['bank_ok']:
                    self.db.run("UPDATE orders SET status='review',reason='پرداخت بانکی تأیید شده، نیاز به بررسی سهم TON' WHERE id=?",oid)
                    self.alert(uid,f'بررسی تسویه سهم TON /order_{oid}',f'partial:{oid}')
                    continue
                if part and part['received']:
                    self.wallet(uid,part['total'],f'ton-expire:{oid}','برگشت سهم TON سفارش منقضی')
                self.release(oid)
                if order['wallet_amount']:
                    self.wallet(uid, order['wallet_amount'], f'order-expire:{oid}', f'برگشت خودکار سفارش منقضی {oid}')
                self.db.run("UPDATE orders SET status='expired' WHERE id=?", oid)
                import discounts
                discounts.release_reservation(self.db, oid)
                message=f'⌛ مهلت سفارش #{oid} تمام شد. رزرو آزاد شد و سهم کسرشده از کیف پول برگشت.'
                if part:message+=' واریز به‌موقع TON پس از تأیید به کیف پول اضافه می‌شود. از فاکتور، Payment Check را بزنید.'
                if order['card_amount']:message+=' برای واریز بانکی دیرهنگام، رسید را از صفحه سفارش ارسال کنید.'
                self.notify(uid,message,f'expired:{oid}')

    def remind_reviews(self, timestamp):
        # One reminder per receipt, including older receipts after a restart.
        with self.db.tx():
            rows = self.db.all("""
                SELECT o.id, o.user_id, h.id AS receipt_id
                FROM orders o JOIN receipt_history h ON h.unique_id=o.receipt_unique
                WHERE o.status='review' AND h.created_at<=?
                  AND NOT EXISTS (SELECT 1 FROM notifications
                                  WHERE event_key='review-reminder:' || h.id || ':' || ?)
            """, timestamp - 3600, self.owner)
            for row in rows:
                self.alert(row['user_id'], f"⏰ سفارش /order_{row['id']} هنوز نیاز به بررسی دارد.",
                           f"review-reminder:{row['receipt_id']}")

    def submit_order_receipt(self, uid, oid, payload):
        with self.db.tx():
            order = self.db.one('SELECT * FROM orders WHERE id=? AND user_id=?', oid, uid)
            if not order or not order['card_amount'] or order['receipt'] or order['status'] not in ('awaiting_receipt','expired'):
                raise ShopError('این سفارش امکان ارسال رسید ندارد.')
            if order['status'] == 'awaiting_receipt' and order['expires_at'] <= now():
                raise ShopError('مهلت تمام شد؛ صفحهٔ سفارش را دوباره باز کنید و رسید دیرهنگام بفرستید.')
            unique = payload.get('unique_id')
            if not unique or payload.get('kind') not in ('photo','document'):
                raise ShopError('رسید باید عکس یا فایل باشد.')
            if self.db.one('SELECT 1 FROM receipt_history WHERE unique_id=?', unique):
                raise ShopError('این رسید قبلاً ثبت شده است.')
            self.db.run('INSERT INTO receipt_history(user_id,kind,object_id,payload,unique_id,outcome,created_at) VALUES(?,?,?,?,?,?,?)',
                        uid, 'order', oid, dumps(payload), unique, 'late' if order['status']=='expired' else 'pending', now())
            if order['status'] == 'expired':
                self.db.run('UPDATE orders SET receipt=?,receipt_unique=?,reason=? WHERE id=?', dumps(payload), unique, 'رسید دیرهنگام؛ فقط بررسی و تصمیم مالک، بدون تحویل خودکار', oid)
                self.notify(self.owner, f'⚠️ رسید دیرهنگام سفارش منقضی #{oid}. موجودی آزاد و کیف پول برگردانده شده است. /order_{oid}', f'late:{oid}')
            else:
                self.db.run("UPDATE orders SET status='review',receipt=?,receipt_unique=? WHERE id=?", dumps(payload), unique, oid)
                self.alert(uid, f'🧾 رسید سفارش #{oid} آمادهٔ بررسی است. /order_{oid}', f'receipt:{oid}:{unique}')

    def approve_order(self, actor, oid):
        with self.db.tx():
            order = self.db.one('SELECT * FROM orders WHERE id=?', oid)
            if not order:
                raise ShopError('سفارش پیدا نشد.')
            self.access(actor, order['user_id'])
            part=self.db.one('SELECT * FROM ton_parts WHERE oid=?',oid)
            if order['status'] != 'review' or not order['receipt'] or (part and part['bank_ok']):
                raise ShopError('سفارش در انتظار تأیید رسید نیست.')
            if actor==order['user_id'] and actor!=self.owner:
                raise ShopError('نمی‌توانید رسید خودتان را تأیید کنید.')
            if part:
                self.db.run('UPDATE ton_parts SET bank_ok=1 WHERE oid=?',oid)
                if not part['received']:
                    self.db.run("UPDATE receipt_history SET outcome='approved' WHERE unique_id=?",order['receipt_unique'])
                    self.db.run("UPDATE orders SET status='awaiting_receipt',reason='بانک تأیید شد، منتظر تأیید TON' WHERE id=?",oid)
                    self.notify(order['user_id'],f'رسید بانکی تأیید شد. سهم TON را از /order_{oid} بررسی کنید.',f'bank-ok:{oid}')
                    self.audit(actor,'approve_order',oid)
                    return
            self.db.run("UPDATE orders SET status='paid',reason='' WHERE id=?", oid)
            import discounts
            discounts.mark_used(self.db, oid)
            self.db.run("UPDATE receipt_history SET outcome='approved' WHERE unique_id=?", order['receipt_unique'])
            self.queue_auto(oid)
            self.audit(actor, 'approve_order', oid)
            wa=self.db.one('SELECT * FROM wallet_activation WHERE oid=?',oid)
            if wa:
                self.notify(self.owner,f'👛 پرداخت @{wa["username"]} تأیید شد. برای فعالسازی ولت هماهنگ کنید. /order_{oid}',f'wa-paid:{oid}')
                self.notify(order['user_id'],f'✅ پرداخت تأیید شد. پس از هماهنگی با مالک، آدرس و ممو را در /order_{oid} ثبت کنید.',f'paid:{oid}')
                return
            self.notify(order['user_id'], f'✅ پرداخت سفارش #{oid} تأیید شد. اقلام سفارش آمادهٔ تحویل هستند.', f'paid:{oid}')

    def reject_order(self, actor, oid, reason):
        with self.db.tx():
            order = self.db.one('SELECT * FROM orders WHERE id=?', oid)
            if not order:
                raise ShopError('سفارش پیدا نشد.')
            self.access(actor, order['user_id'])
            part=self.db.one('SELECT * FROM ton_parts WHERE oid=?',oid)
            if order['status'] != 'review' or not order['receipt'] or (part and part['bank_ok']):
                raise ShopError('رسید قبلاً بررسی شده است.')
            self.db.run("UPDATE receipt_history SET outcome='rejected' WHERE unique_id=?", order['receipt_unique'])
            # Keep both the order and stock pending the customer's correction.
            current = now()
            deadline = max(order['expires_at'], current + 600) if part else current + 600
            self.db.run("UPDATE orders SET status='awaiting_receipt',receipt=NULL,receipt_unique=NULL,reason=?,expires_at=? WHERE id=?", reason, deadline, oid)
            self.audit(actor, 'reject_receipt', oid, reason)
            self.notify(order['user_id'], f'❌ رسید سفارش #{oid} تأیید نشد: {reason}\nمهلت ارسال رسید صحیح تا {receipt_deadline(deadline)} است. /order_{oid} اگر واریز کرده‌اید با پشتیبان تماس بگیرید.', f'reject-order:{oid}:{token_hex(8)}')

    def new_deposit(self, uid, amount):
        user = self.user(uid)
        if not user or user['status'] != 'approved' or user['blocked']:
            raise ShopError('ابتدا احراز هویت باید تأیید شود.')
        if not 1000 <= amount <= 10**10:
            raise ShopError('مبلغ شارژ بین ۱۰۰۰ تا ۱۰ میلیارد تومان باشد.')
        if not self.db.setting('card_number'):
            raise ShopError('شماره کارت فروشگاه تنظیم نشده است.')
        return self.db.run('INSERT INTO deposits(user_id,amount,created_at) VALUES(?,?,?)', uid, amount, now()).lastrowid

    def submit_deposit(self, uid, did, payload):
        unique = payload.get('unique_id')
        if not unique or payload.get('kind') not in ('photo','document'):
            raise ShopError('رسید را به صورت عکس یا فایل بفرستید.')
        with self.db.tx():
            if self.db.one('SELECT 1 FROM receipt_history WHERE unique_id=?', unique):
                raise ShopError('این رسید قبلاً ثبت شده است.')
            if not self.db.run("UPDATE deposits SET status='pending',receipt=?,receipt_unique=? WHERE id=? AND user_id=? AND status='draft'", dumps(payload), unique, did, uid).rowcount:
                raise ShopError('درخواست شارژ معتبر نیست.')
            self.db.run('INSERT INTO receipt_history(user_id,kind,object_id,payload,unique_id,created_at) VALUES(?,?,?,?,?,?)', uid, 'deposit', did, dumps(payload), unique, now())
            self.alert(uid, f'💳 رسید شارژ #{did} از مشتری {uid}. /deposit_{did}', f'deposit:{did}')

    def review_deposit(self, actor, did, approve, reason=''):
        with self.db.tx():
            dep = self.db.one('SELECT * FROM deposits WHERE id=?', did)
            if not dep:
                raise ShopError('درخواست پیدا نشد.')
            self.access(actor, dep['user_id'])
            if actor==dep['user_id'] and actor!=self.owner: raise ShopError('تأیید رسید خودتان مجاز نیست.')
            if dep['status'] != 'pending':
                raise ShopError('این رسید قبلاً بررسی شده است.')
            self.db.run('UPDATE deposits SET status=?,reason=? WHERE id=?', 'approved' if approve else 'rejected', reason, did)
            self.db.run('UPDATE receipt_history SET outcome=? WHERE unique_id=?', 'approved' if approve else 'rejected', dep['receipt_unique'])
            if approve:
                self.wallet(dep['user_id'], dep['amount'], f'deposit:{did}', f'شارژ تأییدشده {did}')
            self.audit(actor, 'deposit_approved' if approve else 'deposit_rejected', did, reason)
            msg = f'✅ شارژ {dep["amount"]:,} تومان تأیید شد.' if approve else f'❌ رسید شارژ تأیید نشد: {reason}'
            self.notify(dep['user_id'], msg, f'deposit-result:{did}')

    def add_inventory(self, actor, pid, vid, payload):
        self.owner_only(actor)
        if not self.db.one('SELECT 1 FROM products WHERE id=?', pid):
            raise ShopError('محصول پیدا نشد.')
        if vid is not None and not self.db.one('SELECT 1 FROM variants WHERE id=? AND product_id=?', vid, pid):
            raise ShopError('گزینه معتبر نیست.')
        if payload.get('kind') not in ('text','photo','document') or not (payload.get('text') or payload.get('file_id')):
            raise ShopError('متن، عکس یا فایل معتبر بفرستید.')
        data = dumps(payload)
        # Prevent reusing the same deliverable across products/variants.
        identity = payload.get('unique_id') or payload.get('text') or payload.get('file_id')
        fingerprint = hashlib.sha256(str(identity).encode()).hexdigest()
        if self.db.one('SELECT 1 FROM inventory WHERE fingerprint=?', fingerprint):
            raise ShopError('این کد یا فایل قبلاً به موجودی اضافه شده است.')
        self.db.run('INSERT INTO inventory(product_id,variant_id,payload,fingerprint) VALUES(?,?,?,?)', pid, vid, data, fingerprint)
        self.audit(actor, 'inventory_add', pid)

    def queue_auto(self, oid):
        for unit in self.db.all("SELECT i.* FROM inventory i JOIN order_lines l ON l.id=i.line_id WHERE l.order_id=? AND i.status='reserved'", oid):
            self.db.run('INSERT OR IGNORE INTO deliveries(line_id,unit_id,payload,created_at) VALUES(?,?,?,?)', unit['line_id'], unit['id'], unit['payload'], now())

    def manual_delivery(self, actor, lid, payload):
        with self.db.tx():
            line = self.db.one('SELECT l.*,o.user_id,o.status FROM order_lines l JOIN orders o ON o.id=l.order_id WHERE l.id=?', lid)
            if not line:
                raise ShopError('قلم سفارش پیدا نشد.')
            self.access(actor, line['user_id'])
            if line['status'] != 'paid' or line['delivery'] != 'manual' or line['fulfilled']:
                raise ShopError('این قلم آمادهٔ تحویل دستی نیست.')
            if self.db.one('SELECT 1 FROM deliveries WHERE line_id=?', lid):
                raise ShopError('محتوای تحویل قبلاً ثبت شده؛ وضعیت ارسال را بررسی کنید.')
            self.db.run('INSERT INTO deliveries(line_id,payload,created_at) VALUES(?,?,?)', lid, dumps(payload), now())
            self.audit(actor, 'manual_delivery', lid)

    def delivery_sent(self, did, message_id):
        with self.db.tx():
            d = self.db.one('SELECT * FROM deliveries WHERE id=?', did)
            self.db.run("UPDATE deliveries SET status='sent',message_id=? WHERE id=?", message_id, did)
            if d['unit_id']:
                self.db.run("UPDATE inventory SET status='delivered' WHERE id=?", d['unit_id'])
            line = self.db.one('SELECT * FROM order_lines WHERE id=?', d['line_id'])
            count = self.db.one("SELECT count(*) n FROM deliveries WHERE line_id=? AND status='sent'", line['id'])['n']
            needed = line['qty'] if line['delivery'] == 'auto' else 1
            if count >= needed:
                self.db.run('UPDATE order_lines SET fulfilled=1 WHERE id=?', line['id'])
            if not self.db.one('SELECT 1 FROM order_lines WHERE order_id=? AND fulfilled=0', line['order_id']):
                if self.db.run("UPDATE orders SET status='completed' WHERE id=? AND status='paid'", line['order_id']).rowcount:
                    import reports
                    reports.enqueue(self.db,'order',line['order_id'])


    def refund(self, actor, oid, method, amount, reason):
        self.owner_only(actor)
        if method not in ('wallet','bank') or amount < 0:
            raise ShopError('روش یا مبلغ بازپرداخت معتبر نیست.')
        with self.db.tx():
            order = self.db.one('SELECT * FROM orders WHERE id=?', oid)
            if not order or order['status'] in ('refunded','cancelled'):
                raise ShopError('سفارش قبلاً بسته شده است.')
            if self.db.one("SELECT 1 FROM deliveries d JOIN order_lines l ON l.id=d.line_id WHERE l.order_id=? AND d.status IN ('sending','uncertain')", oid):
                raise ShopError('ابتدا وضعیت ارسال نامشخص را بررسی و تعیین تکلیف کنید.')
            # Owner may cancel/refund a real transfer while its receipt is still under review.
            paid = order['wallet_amount'] + (order['card_amount'] if order['receipt'] or order['status'] in ('paid','completed') else 0)
            if order['status'] == 'expired':
                # Expiry already returned the wallet. Owner may record a late card transfer refund.
                paid = order['card_amount'] if order['receipt'] else 0
            sale=self.db.one('SELECT state FROM ton_sales WHERE oid=?',oid)
            if sale and sale['state'] in ('submitted','unknown','sent'):
                raise ShopError('ارسال TON انجام شده یا در حال بررسی است. بازپرداخت مسدود است.')
            part=self.db.one('SELECT * FROM ton_parts WHERE oid=?',oid)
            if part and part['received'] and order['status']!='expired': paid+=part['total']
            if amount > paid:
                raise ShopError('مبلغ بازپرداخت از مبلغ قابل تسویه بیشتر است.')
            if method == 'wallet' and amount:
                self.wallet(order['user_id'], amount, f'order-refund:{oid}', f'بازپرداخت مالک؛ سفارش {oid}')
            # Restore only undelivered units; sent gift codes can never be resold.
            if order['status'] != 'expired':
                for line in self.db.all('SELECT * FROM order_lines WHERE order_id=?', oid):
                    sent = self.db.one("SELECT count(*) n FROM deliveries WHERE line_id=? AND status='sent'", line['id'])['n']
                    restore = line['qty']-sent if line['delivery'] == 'auto' else (0 if sent else line['qty'])
                    if line['stock_counted'] and restore:
                        table = 'variants' if line['variant_id'] else 'products'
                        self.db.run(f'UPDATE {table} SET stock=stock+? WHERE id=? AND stock IS NOT NULL', restore, line['variant_id'] or line['product_id'])
                self.db.run("UPDATE inventory SET status='available',line_id=NULL WHERE status='reserved' AND line_id IN (SELECT id FROM order_lines WHERE order_id=?)", oid)
            self.db.run("DELETE FROM deliveries WHERE status='pending' AND line_id IN (SELECT id FROM order_lines WHERE order_id=?)", oid)
            self.db.run("UPDATE orders SET status='refunded',refund_method=?,refunded_amount=?,reason=? WHERE id=?", method, amount, reason, oid)
            import discounts
            if order['status'] in ('paid','completed'):
                discounts.mark_used(self.db, oid)
            else:
                # A reservation is consumed only after payment is confirmed.
                discounts.release_reservation(self.db, oid)
            self.audit(actor, 'refund_'+method, oid, f'{amount}: {reason}')
            self.notify(order['user_id'], f'↩️ سفارش #{oid} بسته شد. مبلغ بازپرداخت: {amount:,} تومان؛ روش: {"کیف پول" if method == "wallet" else "کارت‌به‌کارت توسط مالک"}. توضیح: {reason}', f'refund:{oid}')

    def change_wallet(self, actor, uid, amount, reference, note):
        self.owner_only(actor)
        if abs(amount) > 10**12:
            raise ShopError('هر اصلاح موجودی باید حداکثر یک تریلیون تومان باشد.')
        with self.db.tx():
            self.wallet(uid, amount, 'owner:'+reference, note)
            self.audit(actor, 'wallet_adjust', uid, str(amount))

    def purge_documents(self, actor, uid):
        self.owner_only(actor)
        with self.db.tx():
            # Remove local references. Telegram copies/notifications are not deleted by this action.
            self.db.run('DELETE FROM profiles WHERE user_id=?', uid)
            self.db.run('DELETE FROM profile_versions WHERE user_id=?', uid)
            self.db.run("UPDATE users SET phone='',status='draft',reason='مدارک توسط مالک پاک شد' WHERE id=?", uid)
            self.audit(actor, 'purge_profile', uid)

    def create_broadcast(self, actor, payload):
        self.owner_only(actor)
        with self.db.tx():
            bid = self.db.run('INSERT INTO broadcasts(payload,created_at) VALUES(?,?)', dumps(payload), now()).lastrowid
            self.db.run('INSERT INTO broadcast_targets(broadcast_id,user_id) SELECT ?,id FROM users WHERE blocked=0', bid)
            self.audit(actor, 'broadcast', bid)
            return bid
