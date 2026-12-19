"""Scoped owner text metadata; plain database values remain unchanged."""
import html
import json

def spans(message, text):
    raw=message.text or ''
    lead=len(raw)-len(raw.lstrip())
    result=[]
    encoded=raw.encode('utf-16-le')
    for e in message.entities or ():
        if e.type!='custom_emoji' or not str(e.custom_emoji_id).isdigit(): continue
        try:
            start=len(encoded[:e.offset*2].decode('utf-16-le'))-lead
            end=len(encoded[:(e.offset+e.length)*2].decode('utf-16-le'))-lead
        except UnicodeError: continue
        if 0<=start<end<=len(text) and raw.strip()==text:
            result.append([start,end,str(e.custom_emoji_id)])
    return sorted(result)

def save(db,key,message,text,button=None):
    parts=spans(message,text)
    db.set('rich:'+key,json.dumps({'text':text,'spans':parts},ensure_ascii=False))
    if button and parts:
        cfg=json.loads(db.setting('appearance','{}'))
        item=cfg.setdefault('b:'+button,{})
        item['id']=parts[0][2]
        item['source_icon']=text[parts[0][0]:parts[0][1]]
        db.set('appearance',json.dumps(cfg,ensure_ascii=False))

def render(db,key,text):
    data=json.loads(db.setting('rich:'+key,'{}'))
    if data.get('text')!=text:return html.escape(text)
    out=[]; pos=0
    for a,b,eid in data.get('spans',[]):
        if pos<=a<b<=len(text) and str(eid).isdigit():
            out.extend([html.escape(text[pos:a]),f'<tg-emoji emoji-id="{eid}">{html.escape(text[a:b])}</tg-emoji>']); pos=b
    return ''.join(out)+html.escape(text[pos:])
