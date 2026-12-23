"""Local Shop storage. All money is integer toman; transactions serialize stock/money writes."""
from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS admins(id INTEGER PRIMARY KEY, username TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS users(
 id INTEGER PRIMARY KEY, name TEXT NOT NULL DEFAULT '', username TEXT NOT NULL DEFAULT '',
 balance INTEGER NOT NULL DEFAULT 0 CHECK(balance>=0), blocked INTEGER NOT NULL DEFAULT 0,
 status TEXT NOT NULL DEFAULT 'draft', admin_id INTEGER REFERENCES admins(id),
 phone TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS star_requests(
 id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL REFERENCES users(id),
 qty INTEGER NOT NULL CHECK(qty>=50), gift TEXT NOT NULL DEFAULT '',
 status TEXT NOT NULL DEFAULT 'cart' CHECK(status IN ('cart','pending','done','cancelled')),
 submitted INTEGER, closed INTEGER);
CREATE TABLE IF NOT EXISTS star_charges(
 rid INTEGER PRIMARY KEY REFERENCES star_requests(id),
 unit INTEGER NOT NULL CHECK(unit>0), paid INTEGER NOT NULL CHECK(paid>0),
 refunded INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS star_user ON star_requests(uid,status,id);
CREATE INDEX IF NOT EXISTS star_status ON star_requests(status,id);
CREATE TABLE IF NOT EXISTS premium_requests(
 id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL REFERENCES users(id),
 qty INTEGER NOT NULL CHECK(qty IN (1,3,6,12)), gift TEXT NOT NULL DEFAULT '',
 status TEXT NOT NULL DEFAULT 'cart' CHECK(status IN ('cart','pending','done','cancelled')),
 submitted INTEGER, closed INTEGER);
CREATE TABLE IF NOT EXISTS premium_charges(
 rid INTEGER PRIMARY KEY REFERENCES premium_requests(id),
 unit INTEGER NOT NULL CHECK(unit>0), paid INTEGER NOT NULL CHECK(paid>0),
 refunded INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS premium_user ON premium_requests(uid,status,id);
CREATE INDEX IF NOT EXISTS premium_status ON premium_requests(status,id);
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY, title TEXT NOT NULL, url TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS categories(
 id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES categories(id), title TEXT NOT NULL,
 payment TEXT NOT NULL DEFAULT 'inherit' CHECK(payment IN ('inherit','card','wallet','choice')),
 position INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS products(
 id INTEGER PRIMARY KEY, category_id INTEGER NOT NULL REFERENCES categories(id),
 title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', photo TEXT NOT NULL DEFAULT '',
 price INTEGER NOT NULL DEFAULT 0 CHECK(price>=0), display_price TEXT NOT NULL DEFAULT '',
 stock INTEGER CHECK(stock>=0), payment TEXT NOT NULL DEFAULT 'inherit' CHECK(payment IN ('inherit','card','wallet','choice')),
 delivery TEXT NOT NULL DEFAULT 'manual' CHECK(delivery IN ('manual','auto')),
 position INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS variants(
 id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id), title TEXT NOT NULL,
 price INTEGER NOT NULL CHECK(price>=0), stock INTEGER CHECK(stock>=0), active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS fields(
 id INTEGER PRIMARY KEY, product_id INTEGER REFERENCES products(id), label TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('text','number','phone','photo','document','national')),
 required INTEGER NOT NULL DEFAULT 1, active INTEGER NOT NULL DEFAULT 1, position INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS profiles(
 user_id INTEGER NOT NULL REFERENCES users(id), field_id INTEGER NOT NULL REFERENCES fields(id),
 value TEXT NOT NULL, PRIMARY KEY(user_id,field_id));
CREATE TABLE IF NOT EXISTS profile_versions(
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
 data TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS cart(
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), product_id INTEGER NOT NULL REFERENCES products(id),
 variant_id INTEGER REFERENCES variants(id), qty INTEGER NOT NULL CHECK(qty BETWEEN 1 AND 100),
 method TEXT NOT NULL CHECK(method IN ('wallet','card','ton')), answers TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS orders(
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
 status TEXT NOT NULL CHECK(status IN ('awaiting_receipt','review','paid','completed','expired','cancelled','refunded')),
 wallet_amount INTEGER NOT NULL CHECK(wallet_amount>=0), card_amount INTEGER NOT NULL CHECK(card_amount>=0),
 created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
 receipt TEXT, receipt_unique TEXT UNIQUE, reason TEXT NOT NULL DEFAULT '', refund_method TEXT,
 refunded_amount INTEGER NOT NULL DEFAULT 0 CHECK(refunded_amount>=0), request_key TEXT NOT NULL UNIQUE,
 subtotal INTEGER NOT NULL DEFAULT 0 CHECK(subtotal>=0), discount_amount INTEGER NOT NULL DEFAULT 0 CHECK(discount_amount>=0), discount_code TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS discount_codes(
 id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE COLLATE NOCASE,
 kind TEXT NOT NULL CHECK(kind IN ('percent','fixed')),
 value INTEGER NOT NULL CHECK(value>0),
 min_subtotal INTEGER NOT NULL DEFAULT 0 CHECK(min_subtotal>=0),
 max_discount INTEGER CHECK(max_discount IS NULL OR max_discount>=0),
 max_uses INTEGER CHECK(max_uses IS NULL OR max_uses>0),
 starts_at INTEGER, ends_at INTEGER,
 active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), scope_all INTEGER NOT NULL DEFAULT 1 CHECK(scope_all IN (0,1)),
 deleted_at INTEGER, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS discount_products(
 code_id INTEGER NOT NULL REFERENCES discount_codes(id) ON DELETE CASCADE,
 product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
 PRIMARY KEY(code_id,product_id));
CREATE TABLE IF NOT EXISTS discount_redemptions(
 id INTEGER PRIMARY KEY, code_id INTEGER NOT NULL REFERENCES discount_codes(id),
 user_id INTEGER NOT NULL REFERENCES users(id), order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id),
 discount_amount INTEGER NOT NULL CHECK(discount_amount>=0),
 status TEXT NOT NULL CHECK(status IN ('reserved','used','released')),
 created_at INTEGER NOT NULL, used_at INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS discount_user_once
 ON discount_redemptions(code_id,user_id) WHERE status IN ('reserved','used');
CREATE INDEX IF NOT EXISTS discount_capacity ON discount_redemptions(code_id,status);
CREATE TABLE IF NOT EXISTS cart_discounts(
 user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 code_id INTEGER NOT NULL REFERENCES discount_codes(id) ON DELETE CASCADE,
 applied_at INTEGER NOT NULL);

DROP INDEX IF EXISTS one_open_checkout;
CREATE TABLE IF NOT EXISTS ton_parts(
 oid INTEGER PRIMARY KEY REFERENCES orders(id), code INTEGER UNIQUE NOT NULL, total INTEGER NOT NULL,
 received INTEGER DEFAULT 0, bank_ok INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS ton_sales(
 oid INTEGER PRIMARY KEY REFERENCES orders(id), destination TEXT NOT NULL, nano INTEGER NOT NULL,
 memo TEXT NOT NULL, rate INTEGER NOT NULL, ref TEXT UNIQUE NOT NULL, state TEXT NOT NULL,
 txid TEXT UNIQUE, next_check INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0);

CREATE TABLE IF NOT EXISTS wallet_activation(
 oid INTEGER PRIMARY KEY REFERENCES ton_sales(oid),username TEXT NOT NULL,
 fee INTEGER NOT NULL CHECK(fee>0),description TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS order_lines(
 id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL REFERENCES orders(id), product_id INTEGER NOT NULL REFERENCES products(id),
 variant_id INTEGER REFERENCES variants(id), title TEXT NOT NULL, qty INTEGER NOT NULL CHECK(qty>0),
 price INTEGER NOT NULL, method TEXT NOT NULL, delivery TEXT NOT NULL, answers TEXT NOT NULL,
 stock_counted INTEGER NOT NULL, fulfilled INTEGER NOT NULL DEFAULT 0, discount_amount INTEGER NOT NULL DEFAULT 0 CHECK(discount_amount>=0));
CREATE TABLE IF NOT EXISTS inventory(
 id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id), variant_id INTEGER REFERENCES variants(id),
 payload TEXT NOT NULL, fingerprint TEXT NOT NULL UNIQUE,
 status TEXT NOT NULL DEFAULT 'available' CHECK(status IN ('available','reserved','delivered','retired')),
 line_id INTEGER REFERENCES order_lines(id));
CREATE TABLE IF NOT EXISTS deposits(
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), amount INTEGER NOT NULL CHECK(amount>0),
 status TEXT NOT NULL DEFAULT 'draft', receipt TEXT, receipt_unique TEXT UNIQUE, reason TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS referrals(
 child INTEGER PRIMARY KEY REFERENCES users(id), parent INTEGER NOT NULL REFERENCES users(id),
 created_at INTEGER NOT NULL, CHECK(child<>parent));
CREATE INDEX IF NOT EXISTS referrals_parent ON referrals(parent);
CREATE TABLE IF NOT EXISTS ledger(
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), amount INTEGER NOT NULL,
 balance_after INTEGER NOT NULL CHECK(balance_after>=0), reference TEXT NOT NULL UNIQUE, note TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS receipt_history(
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), kind TEXT NOT NULL,
 object_id INTEGER NOT NULL, payload TEXT NOT NULL, unique_id TEXT NOT NULL UNIQUE,
 outcome TEXT NOT NULL DEFAULT 'pending', created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS deliveries(
 id INTEGER PRIMARY KEY, line_id INTEGER NOT NULL REFERENCES order_lines(id), unit_id INTEGER UNIQUE REFERENCES inventory(id),
 payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','sending','sent','uncertain')),
 message_id INTEGER, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS notifications(
 id INTEGER PRIMARY KEY, recipient INTEGER NOT NULL, text TEXT NOT NULL,
 event_key TEXT NOT NULL UNIQUE, status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
 next_attempt INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS broadcasts(id INTEGER PRIMARY KEY, payload TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS broadcast_targets(
 broadcast_id INTEGER NOT NULL REFERENCES broadcasts(id), user_id INTEGER NOT NULL REFERENCES users(id),
 status TEXT NOT NULL DEFAULT 'pending', PRIMARY KEY(broadcast_id,user_id));
CREATE TABLE IF NOT EXISTS sales_reports(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, rid INTEGER NOT NULL,
 body TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending', retry_at INTEGER NOT NULL DEFAULT 0,
 UNIQUE(kind,rid));
CREATE TABLE IF NOT EXISTS audit(
 id INTEGER PRIMARY KEY, actor INTEGER NOT NULL, action TEXT NOT NULL, object_id TEXT NOT NULL,
 detail TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS order_user_idx ON orders(user_id,id);
CREATE INDEX IF NOT EXISTS users_admin_idx ON users(admin_id,status);
CREATE INDEX IF NOT EXISTS inventory_lookup ON inventory(product_id,variant_id,status);
"""


def now():
    return int(time.time())


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


class DB:
    def __init__(self, path):
        if path != ':memory:':
            Path(path).resolve().parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path, isolation_level=None, timeout=15)
        self.conn.row_factory = sqlite3.Row
        existing = {r['name'] for r in self.conn.execute('PRAGMA table_info(users)')}
        if existing and not {'status', 'admin_id', 'balance', 'blocked'}.issubset(existing):
            self.conn.close()
            raise RuntimeError('این دیتابیس متعلق به فروشگاه جدید نیست. DB_PATH و Volume مستقل تعیین کنید؛ دیتابیس ربات قبلی را استفاده نکنید.')
        self.conn.execute('PRAGMA foreign_keys=ON')
        self.conn.execute('PRAGMA journal_mode=WAL')
        self.conn.execute('PRAGMA busy_timeout=15000')
        self.conn.executescript(SCHEMA)
        # Databases created by earlier discount prototypes may lack some of these columns.
        for column, declaration in (('min_subtotal', 'INTEGER NOT NULL DEFAULT 0'), ('max_discount', 'INTEGER'),
                                    ('max_uses', 'INTEGER'), ('starts_at', 'INTEGER'), ('ends_at', 'INTEGER'),
                                    ('active', 'INTEGER NOT NULL DEFAULT 1'), ('scope_all', 'INTEGER NOT NULL DEFAULT 1'),
                                    ('deleted_at', 'INTEGER'), ('created_at', 'INTEGER NOT NULL DEFAULT 0'),
                                    ('updated_at', 'INTEGER NOT NULL DEFAULT 0')):
            self._ensure_column('discount_codes', column, declaration)
        # Soft-deleted codes used to keep their name and blocked re-creating the same code (UNIQUE).
        self.conn.execute("UPDATE discount_codes SET code=code||'~'||id WHERE deleted_at IS NOT NULL AND instr(code,'~')=0")
        self._ensure_column('orders', 'subtotal', "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column('orders', 'discount_amount', "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column('orders', 'discount_code', "TEXT NOT NULL DEFAULT ''")
        self._ensure_column('order_lines', 'discount_amount', "INTEGER NOT NULL DEFAULT 0")
        if "'ton'" not in self.one("SELECT sql FROM sqlite_master WHERE name='cart'")[0]:
            with self.tx():
                self.run('ALTER TABLE cart RENAME TO cart_previous')
                self.run('CREATE TABLE cart('+SCHEMA.split('CREATE TABLE IF NOT EXISTS cart(')[1].split(';')[0])
                self.run('INSERT INTO cart SELECT * FROM cart_previous')
                self.run('DROP TABLE cart_previous')

        if path != ':memory:':
            os.chmod(path, 0o600)

    def _ensure_column(self, table, column, declaration):
        columns = {row['name'] for row in self.conn.execute(f'PRAGMA table_info({table})')}
        if column not in columns:
            self.conn.execute(f'ALTER TABLE {table} ADD COLUMN {column} {declaration}')

    def run(self, sql, *params):
        return self.conn.execute(sql, params)

    def all(self, sql, *params):
        return self.run(sql, *params).fetchall()

    def one(self, sql, *params):
        return self.run(sql, *params).fetchone()

    def setting(self, key, default=''):
        row = self.one('SELECT value FROM settings WHERE key=?', key)
        return row['value'] if row else default

    def set(self, key, value):
        self.run('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', key, str(value))

    @contextmanager
    def tx(self):
        self.run('BEGIN IMMEDIATE')
        try:
            yield
        except BaseException:
            self.run('ROLLBACK')
            raise
        else:
            self.run('COMMIT')

    def close(self):
        self.conn.close()
