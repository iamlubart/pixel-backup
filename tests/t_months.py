"""Прибраний телефон не рахується у списку місяців: python3 t_months.py <Resources>"""
import sys,os,json,tempfile
d=tempfile.mkdtemp(); os.environ["PB_STATE"]=d; sys.path.insert(0,sys.argv[1])
import iphone as I, control as C
bad=0
def T(n,c,x=""):
    global bad; bad+=not c; print("·" if c else "✗",n,x)
A,B="00008110-AAAAAAAAAAAAAAAA","00008140-BBBBBBBBBBBBBBBB"; I._remember(d,A,"Старий"); I._remember(d,B,"Новий")
json.dump({A+"/100APPLE/a.jpg":1},open(d+"/iphone_db.json","w")); tb=I.tag_of(d,B)
e=lambda n,m,t:{"key":n,"dir":"100APPLE","name":n,"size":5,"mtime":1,"month":m,"status":"copied","path":"/x/"+n,"tag":t}
I._save_index(d,[e("a.jpg","2026-11",""),e("b.jpg","2026-12","")],""); I._save_index(d,[e("c.jpg","2026-12",tb)],tb)
f=lambda c:{m["month"]:m["n"] for m in C._iphone_state(c)["months"]}
T("два телефони разом",f({"iphone":{}})=={"2026-12":2,"2026-11":1},f({"iphone":{}}))
T("старий прибрано",f({"iphone":{},"hidden_phones":[A]})=={"2026-12":1}); T("прибрано новий",f({"iphone":{},"hidden_phones":[B]})=={"2026-12":1,"2026-11":1})
T("невідомий прибраний нічого не ховає",len(f({"iphone":{},"hidden_phones":["zzz"]}))==2); T("список для черги повний",len(I.load_index(d))==3)
print("погано:",bad)
