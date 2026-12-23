"""Простій: рушій подає сигнал, сторож не перезапускає живий рушій і не рахує сон комп'ютера. python3 t_idle.py <Resources>"""
import sys,os,json,time,subprocess
from lab import Lab
H=os.path.dirname(os.path.abspath(__file__)); RES=os.path.abspath(sys.argv[1]); bad=0
def T(n,ok,i=""):
    global bad; bad+=not ok; print("·" if ok else "✗",n,"" if ok else str(i)[:300])
def lab(n,hook=""):
    L=Lab(n,RES,60); L.f("a.jpg"); L.write(); c=json.load(open(L.d+"/state/config.json")); c["iphone"]={"on":True}; json.dump(c,open(L.d+"/state/config.json","w"))
    code=f'import sys\n__file__={H+"/eng.py"!r}\nsys.argv=["eng",{RES!r},{L.d!r}]\na,b=open({H+"/eng.py"!r}).read().split("try: R.main()")\nexec(a)\n{hook}\nexec("try: R.main()"+b)'
    L.p=subprocess.Popen(["/usr/bin/python3","-B","-c",code],stdout=open(L.d+"/out.txt","a"),stderr=subprocess.STDOUT); return L
hang="_p=R.pull_new\ndef pn(*a,**k):\n    while R.QUEUE_EMPTY.is_set(): T.sleep(1)\n    return _p(*a,**k)\nR.pull_new=pn"
A,B=lab("idle"),lab("idlehang",hang)
for _ in range(60):
    if A.lines("done.txt") and B.lines("done.txt"): break
    time.sleep(1)
time.sleep(12)                                   # 12 хв рушія: копіювальник B уже точно мовчить
hb=lambda L:L.d+"/state/heartbeat"
age=lambda L:time.time()-os.path.getmtime(hb(L)) if os.path.exists(hb(L)) else 999
T("файл вивантажено, рушій чекає нових",A.lines("done.txt") and A.p.poll() is None,open(A.d+"/out.txt").read()[-300:])
T("у простої сигнал свіжий",age(A)<3,age(A))
T("копіювальник завис: сигналу немає",B.p.poll() is None and age(B)>5,(B.p.poll(),age(B)))
for L in(A,B): L.p.kill(); L.p.wait()

# сторож: час підмінено
os.environ["PB_STATE"]=A.d+"/state"; sys.path.insert(0,RES); import control as C
class Clock:
    def __init__(s): s.t=1e9
    def time(s): return s.t
    def __getattr__(s,n): return getattr(time,n)
def run(steps,beats):
    k=Clock(); C.time=k; hit=[]; C.log=lambda m,*a:hit.append(m); C.engine_pids=lambda:[]; C.plat.interrupt=lambda p:None; C.plat.terminate=lambda p:None
    C.ENGINE["want"]=True; sign=[k.t]; C._last_sign=lambda:sign[0]; it=iter(steps)
    class P:
        pid=0
        def wait(s,timeout=None):
            if hit: return 1
            d=next(it,None)
            if d is None: return 0
            k.t+=d
            if beats: sign[0]=k.t
            raise subprocess.TimeoutExpired("x",timeout)
        def kill(s): pass
    C._wait_alive(P()); return len(hit)
T("2 год простою з сигналом: без перезапуску",run([30]*240,True)==0)
T("Mac спав 3 год: без перезапуску",run([30]*4+[10800]+[30]*20,False)==0)
T("рушій справді мовчить 41 хв: перезапуск є",run([30]*90,False)==1)
T("мовчить 41 хв після сну: перезапуск є",run([10800]+[30]*90,False)==1)
print("погано:",bad)
