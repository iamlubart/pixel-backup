"""Фото, збережені на iPhone з Google Фото: python3 t_google.py <Resources>"""
import sys,sqlite3,tempfile,os,json,asyncio,time
sys.path.insert(0,sys.argv[1]); import iphone as I
bad=0
def T(n,c,x=""):
    global bad; bad+=not c; print("·" if c else "✗",n,x)
R=[("DCIM/100APPLE","IMG_0001.HEIC","a.heic","com.google.photos"),("DCIM/100APPLE","IMG_0002.HEIC","b","com.apple.camera"),
   ("DCIM/100APPLE","IMG_0003.JPG","c",None),("DCIM/100APPLE","IMG_0003.PNG","c","com.google.photos"),
   ("PhotoData/CPLAssets/group1","AA-1.JPG","P/1.JPG","com.google.photos"),("PhotoData/CPLAssets/group1","BB-2.JPG",None,"com.apple.camera"),(None,None,None,None)]
I._GOOGLE[""]=I.find_google(R); g=I.is_google
T("збережене з Google Фото",g("100APPLE","IMG_0001.HEIC")); T("відео його Live Photo",g("100APPLE","IMG_0001.MOV"))
T("камера",not g("100APPLE","IMG_0002.HEIC")); T("однаковий номер, різні програми",g("100APPLE","IMG_0003.PNG") and not g("100APPLE","IMG_0003.JPG"))
T("та сама назва в іншій теці",not g("101APPLE","IMG_0001.HEIC")); T("з iCloud",g("iCloud/AA-1","P_1.JPG") and not g("iCloud/BB-2","BB-2.JPG"))
T("правка фото з Google лишається в бекапі",not g("100APPLE","IMG_E0001.HEIC")); T("інший телефон",not g("100APPLE","IMG_0001.HEIC","iPhone-X"))
d=tempfile.mkdtemp(); raw=[("u/100APPLE/"+n,"100APPLE",n,5,1.7e9) for n in ("IMG_0001.HEIC","IMG_0002.HEIC")]
st=lambda cfg,db={}:[e["status"] for e in I.classify(d,cfg,d,raw,db)]
T("статуси",st({})==["google","new"],st({})); T("вимикач",st({"skip_google":False})==["new","new"]); T("уже скопійоване не змінюється",st({},{raw[0][0]:5})[0]=="copied")
# стара iOS без поля
class A: pass
def cap(sql):
    s=tempfile.mkdtemp(); p=s+"/iphone_photos_db"; os.makedirs(p); c=sqlite3.connect(p+"/Photos.sqlite"); c.executescript(sql); c.commit(); c.close()
    class F:
        async def stat(self,x): return {"st_size":1,"st_mtime":"1"}
    json.dump([[n,1,"1"] for n in ("Photos.sqlite","Photos.sqlite-wal")],open(p+"/sig.json","w"))
    I._GOOGLE.clear(); return asyncio.run(I._capture_dates(F(),s))
r=cap("create table ZASSET(Z_PK,ZDIRECTORY,ZFILENAME,ZDATECREATED); insert into ZASSET values(1,'DCIM/100APPLE','IMG_0001.HEIC',1);")
T("база без цього поля — не падає",len(r)==1 and not I.is_google("100APPLE","IMG_0001.HEIC"))
r=cap("create table ZASSET(Z_PK,ZDIRECTORY,ZFILENAME,ZDATECREATED); insert into ZASSET values(1,'DCIM/100APPLE','IMG_0001.HEIC',1); create table ZADDITIONALASSETATTRIBUTES(ZASSET,ZORIGINALFILENAME,ZIMPORTEDBYBUNDLEIDENTIFIER); insert into ZADDITIONALASSETATTRIBUTES values(1,'x','com.google.photos');")
T("з базою",I.is_google("100APPLE","IMG_0001.HEIC"))
print("погано:",bad)
