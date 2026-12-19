import unittest
from types import SimpleNamespace
import richtext
class DB:
    def __init__(self): self.data={}
    def setting(self,k,default=''): return self.data.get(k,default)
    def set(self,k,v): self.data[k]=v
class RichTests(unittest.TestCase):
    def test_utf16_and_scope(self):
        d=DB(); text='😀 ⭐ &'
        m=SimpleNamespace(text=text,entities=[SimpleNamespace(type='custom_emoji',offset=3,length=1,custom_emoji_id='123')])
        richtext.save(d,'a',m,text,'product:1')
        self.assertEqual(richtext.render(d,'a',text),'😀 <tg-emoji emoji-id="123">⭐</tg-emoji> &amp;')
        self.assertEqual(richtext.render(d,'b',text),'😀 ⭐ &amp;')
        self.assertIn('product:1',d.data['appearance'])
    def test_stale(self):
        d=DB(); m=SimpleNamespace(text='⭐',entities=[SimpleNamespace(type='custom_emoji',offset=0,length=1,custom_emoji_id='123')])
        richtext.save(d,'a',m,'⭐'); self.assertEqual(richtext.render(d,'a','new'),'new')
