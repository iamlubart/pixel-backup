"""iPhone по Wi-Fi зникає і з'являється на кілька секунд: python3 t_watch.py <Resources>"""
import sys,os,time,tempfile,threading
sys.path.insert(0,os.path.abspath(sys.argv[1])); import iphone as I
bad=0
def T(n,ok,i=""):
    global bad; bad+=not ok; print("·" if ok else "✗",n,"" if ok else str(i)[:300])
I.time=type("t",(),{"time":staticmethod(lambda:time.time()*20),"sleep":staticmethod(lambda x:time.sleep(x/20))})
class W(threading.Event):
    def wait(s,t=None): return super().wait(None if t is None else t/20)
def case(visible,works,secs,wake=None):
    """20-кратний час; повертає моменти спроб у секундах програми"""
    I.PH.clear(); I._wake=W(); t0=I.time.time(); tries=[]; stop=[False]; now=lambda:I.time.time()-t0
    I._visible=lambda:{"U"} if visible(now()) else set()
    I.targets=lambda st,c:[] if stop[0] else ["U"]
    def once(*a):
        tries.append(round(now())); ok=visible(now()) and works; I.ST.update(failed=not ok,warn=None,soon=False,msg="",device="x"); return 0
    I.run_once=once; I.start_loop(lambda:{"iphone":{"on":True}},"",print,None)
    if wake: time.sleep(wake/20); I._wake.set()
    time.sleep((secs-(wake or 0))/20); stop[0]=True; I._wake.set(); r=list(tries); time.sleep(.1); return r
r=case(lambda t:60<=t<66,True,200); T("з'явився на 6 с: підключились одразу",any(60<=x<=66 for x in r),r); T("після успіху не смикає",len(r)==2,r)
r=case(lambda t:False,True,400); T("немає в мережі: пробує раз на 2 хв",len(r)==4,r)
r=case(lambda t:True,False,400); T("видно, але не довіряє: пробує дедалі рідше",5<=len(r)<=10,r)
r=case(lambda t:False,True,60,40); T("«Перевірити зараз» діє одразу",len(r)==2 and 39<=r[1]<=46,r)
print("погано:",bad)
