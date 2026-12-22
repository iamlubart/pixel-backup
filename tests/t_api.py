import sys,os,json,shutil,time,threading,subprocess,socket,http.client,statistics
from lab import Lab
H=os.path.dirname(os.path.abspath(__file__)); RES=sys.argv[1]; P=int(sys.argv[2]); N=int(sys.argv[3]) if len(sys.argv)>3 else 100000
L=Lab("api_"+os.path.basename(RES),RES,1); S=L.d+"/state/"; os.makedirs(L.d+"/home/Documents"); os.makedirs(L.d+"/stub")
for n in("open","osascript","qlmanage"): open(f"{L.d}/stub/{n}","w").write("#!/bin/sh\nexit 1\n"); os.chmod(f"{L.d}/stub/{n}",0o755)
evil='<img src=x onerror=alert(1)>"\'.jpg'; L.f(evil); L.f("a.jpg"); L.write()
env=dict(os.environ,PB_STATE=S[:-1],PB_PORT=str(P),PB_LAN_PORT=str(P+1),HOME=L.d+"/home",PATH=L.d+"/stub:"+os.environ["PATH"])
def up():
    p=subprocess.Popen(["/usr/bin/python3","-B",RES+"/dashboard.py"],env=env,stdout=subprocess.DEVNULL,stderr=open(S+"server.txt","a"),cwd=RES)
    for _ in range(100):
        try: socket.create_connection(("127.0.0.1",P),.2).close(); break
        except OSError: time.sleep(.1)
    return p
def rq(m,path,body=None,h=None,port=P,t=20,host=None):
    c=http.client.HTTPConnection("127.0.0.1",port,timeout=t); hh={"Host":host or f"127.0.0.1:{port}"}; hh.update(h or {})
    try: c.request(m,path,body,hh); r=c.getresponse(); return r.status,r.read()
    except Exception as e: return type(e).__name__,b""
def raw(b,t=4):
    s=socket.create_connection(("127.0.0.1",P),t); s.settimeout(t); s.sendall(b)
    try: d=s.recv(200)
    except Exception as e: d=type(e).__name__.encode()
    s.close(); return d.split(b"\r\n")[0].decode()
bad=0
def T(n,ok,info=""):
    global bad; bad+=not ok; print("·" if ok else "✗",n,"" if ok else str(info)[:200])
srv=up(); O={"Origin":f"http://127.0.0.1:{P}","Content-Type":"application/json"}
try:
    T("сторонній Origin → 403",rq("POST","/api/theme",'{"theme":"classic"}',{"Origin":"http://evil.com"})[0]==403)
    T("Origin null → 403",rq("POST","/api/theme",'{}',{"Origin":"null"})[0]==403)
    T("чужий Host (DNS rebinding) → 403",rq("GET","/api/setup",host="evil.com")[0]==403)
    T("Sec-Fetch-Site cross-site без Origin → 403",rq("POST","/api/theme",'{"theme":"classic"}',{"Sec-Fetch-Site":"cross-site"})[0]==403)
    r=rq("POST","/api/theme",'{"theme":"classic"}',{"Origin":f"http://localhost:{P}"},host=f"localhost:{P}"); T("сторінка з localhost: кнопки працюють",r[0]==200,r)
    h=f"POST /api/theme HTTP/1.1\r\nHost: 127.0.0.1:{P}\r\n".encode()
    for cl in(b"abc",b"-1",b"99999999999"): r=raw(h+b"Content-Length: "+cl+b"\r\n\r\n{}"); T(f"Content-Length {cl.decode()} → 400/413",(" 400" in r or " 413" in r),r)
    for b in('[1]','{',"null","\xff",'{"path":5}'): r=rq("POST","/api/files/skip",b.encode("latin1"),O); T(f"тіло {b!r} → 400",r[0]==400,r)
    for pth,b in(("/api/files/priority",'{"path":["x"]}'),("/api/remove",'{"path":{}}'),("/api/theme",'{"theme":[1]}'),("/api/files/export",'{"path":7}'),("/api/iphone",'{"month":{"a":1}}'),("/api/phones",'{"kind":[],"id":[1],"on":true}')):
        r=rq("POST",pth,b,O); T(f"{pth} {b} без падіння",isinstance(r[0],int),r)
    for u in("/api/files/list?offset=abc","/api/files/list?offset=-5&limit=-1","/api/files/list?limit=1e9","/api/files/tree?path=%00","/api/files/dates_list?offset=x","/api/files/list?path=%FF%FE","/preview.jpg?x"): r=rq("GET",u); T(f"GET {u}",r[0] in(200,400,404),r)
    for u in("/assets/../dashboard.py","/assets/..%2f..%2fetc/passwd","/assets/%2e%2e/control.py","/../../../../etc/passwd","/assets/config.json"): r=rq("GET",u); T(f"обхід шляху {u}",r[0] in(400,403,404),r)
    for u in("/api/setup","/files","/setup","/api/files/list","/api/files/tree"): T(f"LAN {u} закрито",rq("GET",u,port=P+1)[0]==403)
    T("LAN POST закрито",rq("POST","/api/stop","{}",port=P+1)[0]==403); T("LAN стан видно",rq("GET","/api/status",port=P+1)[0]==200)
    b=rq("GET","/api/status",port=P+1)[1].decode(); T("LAN не віддає акаунт і шляхи","@gmail" not in b and "/Users/" not in b and "serial" not in b,b[:100])
    s=socket.create_connection(("127.0.0.1",P)); s.sendall(h+b"Content-Length: 50\r\n\r\n{"); T("повільний клієнт не блокує інших",rq("GET","/api/setup",t=8)[0]==200); s.close()
    p2=subprocess.run(["/usr/bin/python3","-B",RES+"/dashboard.py"],env=env,capture_output=True,text=True,timeout=10); T("другий сервер на тому ж порту виходить без трасування","Traceback" not in p2.stderr,p2.stderr[-100:])
    for _ in range(20):
        s=socket.create_connection(("127.0.0.1",P)); s.sendall(f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{P}\r\n\r\n".encode()); s.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,b"\1\0\0\0\0\0\0\0"); s.close()
    time.sleep(.5); T("обірвані запити не засмічують server.txt","Traceback" not in open(S+"server.txt").read(),open(S+"server.txt").read()[-150:])
    # навантаження
    rows=[f"./s/{i//500:04d}/IMG_{i:06d}.JPG\t/Volumes/X/s/{i//500:04d}/IMG_{i:06d}.JPG\t{3000000+i}\tdisk\n" for i in range(N)]
    open(S+"work.tsv.t","w").write("".join(rows)); os.replace(S+"work.tsv.t",S+"work.tsv"); open(S+"done.txt","w").write("".join(r.split("\t")[0]+"\n" for r in rows[:N*3//4]))
    with open(S+"log.txt","a") as f:
        for i in range(60000): f.write(time.strftime("%Y-%m-%d %H:%M:%S ",time.localtime(time.time()-600000+i*10))+f"  хв {i%30}: швидкість 9000 КБ/с, надіслано {i%6000} / 6000 МБ\n")
    for u in("/api/status","/api/setup","/api/files/tree","/api/files/list?path=/&which=todo"):
        t=[]
        for _ in range(4): a=time.time(); r=rq("GET",u,t=60); t.append(time.time()-a)
        T(f"{N//1000} тис. файлів, 60 тис. рядків журналу: {u} ≤1.5 с (перший {t[0]:.2f}, далі {statistics.median(t[1:]):.2f})",r[0]==200 and statistics.median(t[1:])<=1.5,r[0])
    res=[]; th=[threading.Thread(target=lambda:res.append(rq("GET","/api/status",t=60)[0])) for _ in range(15)]; a=time.time(); [x.start() for x in th]; [x.join() for x in th]; T(f"15 одночасних /api/status ({time.time()-a:.1f} с)",res.count(200)==15,res)
    # хаос запитів
    import random; codes=set()
    def ch(i):
        rnd=random.Random(i)
        for _ in range(25): codes.add(rq(*rnd.choice([("GET","/api/status"),("POST","/api/theme",'{"theme":"minimal"}',O),("POST","/api/lang",'{"lang":"en"}',O),("POST","/api/files/priority",'{"path":"/Volumes/X/s/0001","on":true}',O),("POST","/api/files/skip",'{"path":"/Volumes/X/s/0002","on":%s}'%rnd.choice(["true","false"]),O),("GET","/api/files/list")]),t=60)[0])
    th=[threading.Thread(target=ch,args=(i,)) for i in range(5)]; [x.start() for x in th]; [x.join() for x in th]
    T("хаос: 125 одночасних змін",codes=={200},codes); T("config.json цілий",isinstance(json.load(open(S+"config.json")),dict))
    n=len({l.split("\t")[0] for l in open(S+"user_skipped.txt")}) if os.path.exists(S+"user_skipped.txt") else 0; T("user_skipped узгоджений",n in(0,500),n)
finally: srv.terminate(); srv.wait()
print("погано:",bad)
