"""Випадкові збої: режими телефона міняються навмання, рушій вбивають, файли змінюють і видаляють. Інваріант: позначено готовим => справді в «хмарі»."""
import sys,random,time,os
from concurrent.futures import ThreadPoolExecutor
from lab import Lab,sha
RES=sys.argv[1]; seeds=range(int(sys.argv[2]),int(sys.argv[3]))
def one(sd):
    r=random.Random(sd); V={}; L=Lab(f"chaos{sd}",RES,80)
    for i in range(r.randint(8,26)): L.f(r.choice(["фото","IMG","a b","відео'"])+f"{i:02}"+r.choice([".jpg",".mov",".heic"]),r.choice([1000,300000,1500000,4000000]))
    L.write(); L.start(); end=time.time()+24
    while time.time()<end:
        time.sleep(r.uniform(.2,1.6)); L.mode(r.choice(["ok","ok","offline","pushfail","cut","mvdrop","lsfail1","lsfail2","flaky","nocloud","full","off"]))
        x=r.random()
        if x<.12: L.p.kill(); L.p.wait()
        if x>.93:
            w=r.choice(L.rows)
            if w[0] not in L.lines("done.txt"): V.setdefault(w[0],[]).append(sha(w[1])); open(w[1],"ab").write(b"zz"); os.utime(w[1],(1.7e9+sd,1.7e9+sd)); 
        if L.p.poll() is not None: L.start()
    L.mode("ok")
    for _ in range(6):
        if L.p.poll() is None and not L.wait(18): break
        rep=L.report(True)
        if not rep["miss"]: break
        L.start()
    L.p.poll() is None and L.p.kill(); rep=L.report(True); up=set(open(L.d+"/up.txt").read().split())
    rep["lie"]=[x for x in rep["lie"] if not any(set(h)&up for k,h in V.items() if os.path.basename(k)[:40]==x)]; return sd,rep,len(L.rows)
bad=0
with ThreadPoolExecutor(6) as ex:
    for sd,rep,n in ex.map(one,seeds):
        b=bool(rep["lie"] or rep["miss"] or rep["tb"]); bad+=b
        print("✗" if b else "·",sd,n,{k:v for k,v in rep.items() if v and k in("lie","miss","tb","unc")})
print("погано:",bad)
