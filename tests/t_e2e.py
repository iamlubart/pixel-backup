import sys,os,time,json,subprocess,http.client,signal
from lab import Lab
RES=sys.argv[1]; P=18911; L=Lab("e2e",RES,1); [L.f(f"a{i}.jpg") for i in range(5)]; L.write(); S=L.d+"/state"; os.makedirs(L.d+"/home/Documents"); os.makedirs(L.d+"/stub")
json.dump({"sources":[],"adb":L.d+"/adb","hidden_phones":["OLDPHONE123"]},open(S+"/config.json","w")); json.dump({"OLDPHONE123":{"name":"Старий"},"KEEP1234567":{"name":"Знайомий"}},open(S+"/iphone_known.json","w"))
open(L.d+"/set_screen_off_timeout","w").write("30000")
env=dict(os.environ,PB_STATE=S,PB_PORT=str(P),PB_LAN_PORT=str(P+1),HOME=L.d+"/home"); bad=0
def T(n,ok,i=""):
    global bad; bad+=not ok; print("·" if ok else "✗",n,"" if ok else str(i)[:300])
def up():
    p=subprocess.Popen(["/usr/bin/python3","-B",RES+"/dashboard.py"],env=env,stdout=subprocess.DEVNULL,stderr=open(S+"/server.txt","a"))
    for _ in range(80):
        try: rq("GET","/api/setup"); break
        except OSError: time.sleep(.1)
    return p
def rq(m,p,b=None):
    c=http.client.HTTPConnection("127.0.0.1",P,timeout=90); c.request(m,p,b and json.dumps(b),{"Content-Type":"application/json"}); return json.loads(c.getresponse().read())
eng=lambda:[x for x in subprocess.run(["pgrep","-f",RES+"/run.py"],capture_output=True,text=True).stdout.split() if "caffeinate" not in subprocess.run(["ps","-o","command=","-p",x],capture_output=True,text=True).stdout]
srv=up()
try:
    ph=[x["id"] for x in rq("GET","/api/setup")["phones"]]; T("прихований телефон не показується, інші лишились",ph==["KEEP1234567"],ph)
    r=rq("POST","/api/phones",{"hide":"KEEP1234567"}); T("«Прибрати» працює",r["ok"] and rq("GET","/api/setup")["phones"]==[],r)
    r=rq("POST","/api/start",{"force":True}); time.sleep(4); T("старт: один рушій",r["ok"] and len(eng())==1,(r,eng()))
    r=rq("POST","/api/start"); T("другий старт не створює рушія",not r["ok"] and len(eng())==1,r)
    e=eng(); srv.kill(); srv.wait(); srv=up(); time.sleep(2); T("сервер убито — рушій живий і підхоплений",eng()==e and rq("GET","/api/setup")["running"],eng())
    os.kill(int(eng()[0]),9); time.sleep(1); log=open(S+"/log.txt").read(); T("рушій убито: сервер не впав",rq("GET","/api/setup") is not None)
    rq("POST","/api/stop"); rq("POST","/api/start",{"force":True}); time.sleep(4); T("стоп і старт після аварії",len(eng())==1,eng())
    t=time.time(); rq("POST","/api/stop"); dt=time.time()-t; time.sleep(.5); T(f"«Зупинити» за {dt:.1f} с, рушія немає",not eng() and dt<20,(eng(),dt))
    v=open(L.d+"/set_screen_off_timeout").read().strip(); T("після «Зупинити» екран Pixel як був",v=="30000",v)
    T("без трасувань на сервері й рушії","Traceback" not in open(S+"/server.txt").read()+open(S+"/engine_err.txt").read(),(open(S+"/server.txt").read()+open(S+"/engine_err.txt").read())[-300:])
finally:
    srv.terminate(); srv.wait(); [os.kill(int(x),9) for x in eng()]
    [os.kill(int(x),15) for x in subprocess.run(["pgrep","-f",RES+"/thermal_log.py"],capture_output=True,text=True).stdout.split()]
print("погано:",bad)
