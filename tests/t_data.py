import sys,os,json,shutil,time,threading,random,struct,types
sys.dont_write_bytecode=True
H=os.path.dirname(os.path.abspath(__file__)); RES=sys.argv[1]; W=f"{H}/w/data_{os.path.basename(RES)}"
shutil.rmtree(W,ignore_errors=True); os.makedirs(W+"/state"); os.makedirs(W+"/home/Documents")
os.environ.update(PB_STATE=W+"/state",HOME=W+"/home"); S=W+"/state/"; sys.path.insert(0,RES)
import control as C, files as F, iphone as I, android as A, wifiadb as X, plat
assert C.STATE==W+"/state" and C.TEMP.startswith(W)
bad=0; events=[]
def T(name,fn):
    global bad
    for f in os.listdir(S):
        if os.path.isfile(S+f): os.remove(S+f)
    F._CACHE["sig"]=None; C._PQ.update(sig=None,n=0)
    try: ok,info=fn()
    except Exception as e: ok,info=False,f"виняток {type(e).__name__}: {e}"
    bad+=not ok; print("·" if ok else "✗",name,"" if ok else str(info)[:170])
def put(p,data=b"x"*1000): os.makedirs(os.path.dirname(p),exist_ok=True); open(p,"wb").write(data); return p
def scan(*paths,cfg=None):
    C.save_cfg(dict({"sources":[{"path":p,"label":os.path.basename(p)} for p in paths]},**(cfg or {}))); C.scan_sources(); time.sleep(.05)
    while C.SCAN["busy"]: time.sleep(.02)
    try: return [l.rstrip("\n").split("\t") for l in open(S+"work.tsv",encoding="utf-8",newline="\n")]
    except OSError: return []
def mov(dur,extra=b"",pad=0):
    mv=struct.pack(">I4sIIIII",28+80,b"mvhd",0,3800000000,3800000000,600,int(dur*600))+b"\0"*80
    body=mv+extra; return struct.pack(">I4s",16,b"ftyp")+b"qt  \0\0\0\0"+struct.pack(">I4s",8+len(body),b"moov")+body+struct.pack(">I4s",8+pad,b"mdat")+b"\0"*pad
def t1():
    d=W+"/s1"; put(d+"/Reel.jpg"); put(d+"/Reel.mp4",mov(45,pad=300000)); put(d+"/IMG_1.HEIC"); put(d+"/IMG_1.MOV",mov(2.8,b"com.apple.quicktime.content.identifier")); put(d+"/IMG_2.HEIC"); put(d+"/IMG_2.MOV",mov(2.5))
    r=sorted(os.path.basename(x[1]) for x in scan(d)); return r==["IMG_1.HEIC","IMG_2.HEIC","Reel.jpg","Reel.mp4"],r
T("ролик із обкладинкою Reel.mp4+Reel.jpg не зникає",t1)
def t2():
    d=W+"/s2"; [put(d+"/"+n) for n in("ok.jpg","з\tтаб.jpg","з\nрядком.jpg","з\rповернен.jpg","u\u2028sep.jpg","x\x85.jpg","-rf.jpg")]
    r=scan(d); C.F=None; files,_=F.load(C.STATE); good=all(len(x)==4 and os.path.exists(x[1]) for x in r)
    msg=C.SCAN["msg"]; return good and len(r)>=4 and "3" in msg and "назв" in msg,(len(r),good,msg)
T("табуляція/перенос рядка в назві: список цілий, людина знає",t2)
def t3():
    d=W+"/s3"; put(d+"/a.jpg"); scan(W+"/нема",d); m=C.SCAN["msg"]; return "едоступн" in m,m
T("недоступна папка: повідомлення лишається",t3)
def t4():
    d=W+"/s4"; put(d+"/a.jpg"); put(d+"/lock/b.jpg"); os.chmod(d+"/lock",0); scan(d); os.chmod(d+"/lock",0o755); m=C.SCAN["msg"]; return "доступ" in m or "прочита" in m,m
T("папка без дозволу на читання: повідомлення",t4)
def t5():
    d=W+"/s5"; put(d+"/a.jpg"); w0=os.walk
    def slow(*a,**k):
        time.sleep(.5); yield from w0(*a,**k)
    open(S+"work.tsv","w").write(""); C.os.walk=slow
    try:
        C.save_cfg({"sources":[{"path":d,"label":"s5"}]}); C.scan_sources(); time.sleep(.2)
        with open(S+"work.tsv","a") as f: f.write("./@iphone/100APPLE/N.HEIC\t/x/N.HEIC\t5\tiphone\n")
        while C.SCAN["busy"]: time.sleep(.02)
    finally: C.os.walk=w0
    k=[l.split("\t")[0] for l in open(S+"work.tsv")]; return len(k)==2,k
T("файли з телефона, додані під час сканування, не губляться",t5)
def t6():
    d=W+"/s6"; p=put(d+"/export.mp4",mov(9,pad=1000)); r=scan(d); open(S+"done.txt","w").write(r[0][0]+"\n"); put(p,mov(9,pad=5000)); r=scan(d); r2=scan(d); done=set(open(S+"done.txt").read().split("\n"))
    new=[x for x in r2 if x[0] not in done]; return len(new)==1 and int(new[0][2])==os.path.getsize(p) and len(r2)==2,r2
T("файл перезаписано після вивантаження: нова версія в черзі",t6)
def t6b():
    d=W+"/s6b"; p=put(d+"/e.jpg"); scan(d); put(p,b"y"*7777); r=scan(d); return len(r)==1 and r[0][2]=="7777",r
T("файл змінився ще до вивантаження: розмір оновлено",t6b)
def t7():
    C.save_cfg({"sources":[{"path":"/a","label":"a"}]}); C.save_cfg(dict(C.load_cfg(),lang="en")); open(C.CFG,"w").write('{"sources":[{"pa'); c=C.load_cfg(); c["lang"]="uk"; C.save_cfg(c); return bool(C.load_cfg()["sources"]),C.load_cfg()
T("обірваний config.json: папки не зникають",t7)
def t7b():
    open(C.CFG,"w").write('[1]'); return isinstance(C.load_cfg(),dict),""
T("config.json не того типу",t7b)
def t8():
    p=put(C.TEMP+"/Android/P/DCIM/a.jpg",b"1"*500); C.phone_new([("./@android/P/DCIM/a.jpg",p,500)],"android"); open(S+"done.txt","w").write("./@android/P/DCIM/a.jpg\n"); C.cleanup_temp(); gone=not os.path.exists(p)
    put(p,b"2"*900); C.cleanup_temp(); alive=os.path.exists(p); C.phone_new([("./@android/P/DCIM/a.jpg",p,900)],"android"); C.cleanup_temp()
    done=set(open(S+"done.txt").read().split("\n")); q=[l for l in open(S+"work.tsv") if l.split("\t")[0] not in done]; return gone and alive and os.path.exists(p) and len(q)==1,(gone,alive,os.path.exists(p),q)
T("фото відредаговане на телефоні під тією ж назвою: іде в бекап, копія не стирається",t8)
def t8b():
    e={"dir":"100APPLE","name":"IMG_1.HEIC","path":C.TEMP+"/iPhone/100APPLE/IMG_1.HEIC","size":10}; put(e["path"],b"1"*10); C.phone_new([(I.row_key(e),e["path"],10)],"iphone"); open(S+"done.txt","w").write(I.row_key(e)+"\n"); C.cleanup_temp(); put(e["path"],b"2"*77); C.phone_new([(I.row_key(e),e["path"],77)],"iphone"); C.phone_new([(I.row_key(e),e["path"],77)],"iphone"); n=C.phone_pending(); return n==1,n
T("iPhone повторив назву файлу: новий файл у черзі один раз",t8b)
def t9():
    C.phone_new([("./@iphone/1/a","/a",5)],"iphone"); return C.phone_pending()==1,C.phone_pending()
T("новий користувач без done.txt: лічильник черги телефона",t9)
def t10():
    open(S+"work.tsv","w").write("./s/a.jpg\t/s/a.jpg\t5\tdisk\n./s/b.jpg\t/s/b.jpg\t5\tdi"); C.phone_new([("./@iphone/1/c","/c",5)],"iphone"); return any(l.startswith("./@iphone/1/c\t") for l in open(S+"work.tsv")),open(S+"work.tsv").read()
T("обірваний останній рядок work.tsv не з'їдає новий файл",t10)
def t11():
    p=put(S+"platform-tools/adb",b"#!/bin/sh\n"); os.chmod(p,0o755); C.save_cfg({}); ex=os.path.exists; A.os.path.exists=lambda q: ex(q) and not q.startswith(("/opt","/usr/local"))
    try: a=A._adb()
    finally: A.os.path.exists=ex
    return a==p,a
T("ADB, встановлений програмою, бачить і бекап з Android",t11)
def t12():
    err=[]
    def w(i):
        try:
            for j in range(40): c=C.load_cfg(); c["k%d"%i]=j; C.save_cfg(c)
        except Exception as e: err.append(repr(e))
    C.save_cfg({"sources":[{"path":"/a","label":"a"}]}); th=[threading.Thread(target=w,args=(i,)) for i in range(6)]; [t.start() for t in th]; [t.join() for t in th]
    return not err and C.load_cfg()["sources"]!=[],err[:2]
T("одночасний запис налаштувань",t12)
def t13():
    d=W+"/s13"; [put(d+f"/{i}.jpg") for i in range(4000)]; C.save_cfg({"sources":[{"path":d,"label":"s"}]}); th=[threading.Thread(target=C.scan_sources) for _ in range(8)]; [t.start() for t in th]; [t.join() for t in th]; time.sleep(.3)
    while C.SCAN["busy"]: time.sleep(.02)
    n=sum(1 for l in open(C.LOG) if "Сканування" in l); return n==1,n
T("вісім натискань «Сканувати» = одне сканування",t13)
def t14():
    open(S+"work.tsv","wb").write(b"./a\t/s/a.jpg\t5\tdisk\n\xff\xfe\t/x\t5\td\n"); open(S+"done.txt","wb").write(b"\xff\n"); open(S+"user_skipped.txt","wb").write(b"\xff\n"); open(S+"uncertain.txt","wb").write(b"\xff\n"); open(S+"priority.txt","wb").write(b"\xff\n")
    F.tree(C.STATE); F.listing(C.STATE,"/"); C.phone_pending(); F.set_skip(C.STATE,"/s"); return True,""
T("биті байти у файлах стану не валять сторінку «Файли»",t14)
def t15():
    X.plat.run=lambda cmd,**k: types.SimpleNamespace(returncode=0,stderr="",stdout="List\nSAMSUNG1\tdevice product:x model:SM_G991B\nPIX1\tdevice product:sailfish model:Pixel\n" if "-l" in cmd else "List\nSAMSUNG1\tdevice\nPIX1\tdevice\n" if "devices" in cmd else "")
    r=X.pick("adb",C.STATE,manage=False); return r[0]=="PIX1",r
r0=plat.run
T("Samsung і Pixel на кабелях: вивантаження йде через Pixel",t15); plat.run=r0
def t16():
    import dates; mk=lambda n:dates.check((n,put(W+"/d/"+n),"0",""))
    a=mk("IMG_20280105_120000.jpg") if time.localtime().tm_year>=2027 else ("","fix"); b=dates.name_date("RPReplay_Final1800000123.mp4"); c=dates.check(("./x/b.mp4",put(W+"/d/b.mp4",struct.pack(">I4s",1,b"free")+b"\0"),"0","")); return b and b.year==2027 and c[1]!="error",(a,b,c)
T("дати після 15 січня 2027 і битий mp4",t16)
def t17():
    n=[0]; C.find_adb=lambda:"/bin/echo"; C.phone_state=lambda:{"state":"device"}; C.preflight_run=lambda **k:(time.sleep(.3),[])[1]; C.engine_pids=lambda:[]; C._start_thermal=lambda:None
    def sup(g=0): n[0]+=1; time.sleep(1)
    C._supervisor=sup; open(S+"work.tsv","w").write("a\tb\t1\td\n"); C.ENGINE["want"]=False; th=[threading.Thread(target=C.start) for _ in range(6)]; [t.start() for t in th]; [t.join() for t in th]; C.ENGINE["want"]=False; return n[0]==1,n[0]
T("шість натискань «Почати» = один рушій",t17)
print("погано:",bad)
