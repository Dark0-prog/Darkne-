"""Non-financial first-touch referral statistics."""
from html import escape

def summary(d,uid,owner=False):
    row=d.one("""SELECT count(CASE WHEN u.status='approved' THEN 1 END) verified
                 FROM referrals r JOIN users u ON u.id=r.child
                 WHERE r.parent=? AND u.blocked=0""",uid)
    n=row['verified']
    if owner:return f'دعوت تأییدشده {n} نفر'
    return f'آفرین! تا الان {n} نفر دعوت کردی که ثبت‌نامشون تأیید شده 👏' if n else 'هنوز دعوت تأییدشده‌ای نداری. لینک رو برای دوستات بفرست!'

def invite_notice(shop,uid,child):
    if shop.user(uid)['blocked'] or shop.user(child)['blocked']:return
    shop.notify(uid,summary(shop.db,uid),f'invite:{child}')

async def panel(ui,u,page):
    from ui import b
    ui.s.owner_only(u.effective_user.id)
    d=ui.d
    enabled=d.setting('ref_on')=='1'
    page=max(0,min(page,100000000))
    results=d.all("""SELECT p.id,p.name,p.username,
            count(CASE WHEN c.status='approved' THEN 1 END) approved
            FROM referrals r JOIN users p ON p.id=r.parent JOIN users c ON c.id=r.child
            WHERE p.blocked=0 AND c.blocked=0
            GROUP BY p.id HAVING approved>0
            ORDER BY approved DESC,p.id ASC LIMIT 11 OFFSET ?""",page*10)
    text='👥 دعوت از دوستان • '+('فعال' if enabled else 'خاموش')
    text+='\nرتبه بر اساس ثبت‌نام‌های تأییدشده'
    text+='\nحساب مسدود در آمار نیست. در تساوی، ترتیب نمایش با شناسه است. جایزه با تصمیم شماست.\n'
    rows=[]
    for i,r in enumerate(results[:10],page*10+1):
        icon=('🥇','🥈','🥉')[i-1] if i<=3 else str(i)+'.'
        label='@'+r['username'] if r['username'] else r['name']
        text+=f'\n{icon} {escape(label[:45])} • {r["approved"]} دعوت تأییدشده'
        rows.append([b(f'{i} · پروندهٔ {label[:32]}',f'case:{r["id"]}')])
    if not results:text+='\nهنوز دعوت واجد شرایطی ثبت نشده است.'
    nav=[]
    if page:nav.append(b('قبلی',f'refpage:{page-1}'))
    if len(results)>10:nav.append(b('بعدی',f'refpage:{page+1}'))
    if nav:rows.append(nav)
    rows+=[[b('توقف دعوت‌ها' if enabled else 'فعال‌سازی دعوت‌ها','refstop' if enabled else 'refenable')],
           [b('پنل مالک','owner')]]
    return await ui.show(u,text,rows)
