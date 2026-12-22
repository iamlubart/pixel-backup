import sys,time,threading,os,struct
from concurrent.futures import ThreadPoolExecutor
from lab import Lab
RES=sys.argv[1]; T=int(sys.argv[2]) if len(sys.argv)>2 else 50; only=sys.argv[3:] 
def base(n,k=60):
    return Lab(n,RES,k)
def s_plain():
    L=base("plain"); [L.f(f"a{i}.jpg") for i in range(6)]; L.write(); L.start(); return L.report(L.wait(T))
def s_screen():      # після завершення й після «Зупинити» екран телефона повертається до свого стану
    import signal; L=base("screen"); L.f("a.jpg"); L.write(); open(L.d+"/set_screen_off_timeout","w").write("30000"); L.start(); r=L.report(L.wait(T)); v=lambda n:open(L.d+"/set_"+n).read().strip()
    a=(v("stay_on_while_plugged_in"),v("screen_off_timeout")); r["screen"]=a; r["two_alive"]=a!=("0","30000"); return r
def s_small():
    L=base("small"); [L.f(f"s{i}.jpg",250000) for i in range(3)]; L.write(); L.start(); return L.report(L.wait(T))
def s_badmov():      # обрізаний mp4: 64-бітний розмір атома обірваний
    L=base("badmov"); L.f("a.jpg"); L.f("b.mp4",data=os.urandom(0)+struct.pack(">I4s",1,b"free")+b"\0\0"); L.f("c.jpg"); L.f("d.jpg"); L.write(); L.start(); return L.report(L.wait(T))
def s_names():
    L=base("names")
    for n in("емодзі 😀🎬.jpg","лапка' \"$(touch x)`id`;&.jpg","-rf тире.jpg","Screenshot 2024-01-02 at 1.23.45\u202fPM.png","нерозр\u00a0пробіл.jpg","ї й ґ.jpg","*?[a].jpg","д"*120+".jpg","рядок\u2028розділ.jpg","%s %d.jpg"): L.f(n)
    L.write(); L.start(); r=L.report(L.wait(T)); r["deleted"]=os.path.exists(L.d+"/deleted.txt") and open(L.d+"/deleted.txt").read(); return r
def s_unplug():      # кабель висмикнули під час копіювання, потім повернули
    L=base("unplug"); [L.f(f"a{i:02}.jpg") for i in range(30)]; L.write(); L.start(); 
    while not any(x.startswith("NAS") for x in L.lines("batch_00001.txt")): time.sleep(.02)
    L.mode("offline"); time.sleep(3); L.mode("ok"); return L.report(L.wait(T))
def s_flaky():
    L=base("flaky"); [L.f(f"a{i:02}.jpg") for i in range(20)]; L.write(); L.mode("flaky"); L.start(); return L.report(L.wait(T))
def s_mvdrop():
    L=base("mvdrop"); [L.f(f"a{i}.jpg") for i in range(4)]; L.write(); L.mode("mvdrop"); L.start(); return L.report(L.wait(T))
def s_changed():     # файл змінився після сканування
    L=base("changed"); L.f("a.jpg"); L.f("b.jpg",4000000,rsize=1000); L.f("c.jpg",1000,rsize=9000000); L.write(); L.start(); return L.report(L.wait(T))
def s_growing():     # експорт відео ще триває
    L=base("growing"); L.f("a.jpg"); p=L.f("export.mov",200000); L.write(); 
    t0=time.time()+.15
    def w():
        for _ in range(60):
            with open(p,"ab") as f: f.write(os.urandom(100000))
            v=t0+(time.time()-t0)*60; os.utime(p,(v,v)); time.sleep(.1)
    threading.Thread(target=w).start(); L.start(); return L.report(L.wait(T))
def s_missing():     # файл видалено після сканування, решта має піти, рушій — вийти або чекати
    L=base("missing"); L.f("a.jpg"); os.remove(L.f("b.jpg")); L.f("c.jpg"); L.write(); L.start(); return L.report(L.wait(T))
def s_noperm():
    L=base("noperm"); L.f("a.jpg"); os.chmod(L.f("b.jpg"),0); L.f("c.jpg"); L.write(); L.start(); r=L.report(L.wait(T)); os.chmod(L.d+"/src/b.jpg",0o644); return r
def s_huge():        # відео, що не влізе на телефон ніколи
    L=base("huge"); L.f("a.jpg"); L.f("huge.mov",3000,rsize=90_000_000_000); L.f("z.jpg"); p=L.d+"/src/huge.mov"; os.truncate(p,90_000_000_000); L.rows[1][2]="90000000000"; L.write(); L.start(); ok=L.wait(T); os.truncate(p,10); return L.report(ok)
def s_full():
    L=base("full"); [L.f(f"a{i}.jpg") for i in range(4)]; L.write(); L.mode("full"); L.start(); time.sleep(6); L.mode("ok"); return L.report(L.wait(T))
def s_kill9():
    L=base("kill9"); [L.f(f"a{i:02}.jpg") for i in range(14)]; L.write()
    for d in(1.2,2.5,4): L.start(); time.sleep(d); L.p.kill(); L.p.wait()
    L.start(); return L.report(L.wait(T))
def s_double():      # два рушії одночасно
    L=base("double"); [L.f(f"a{i:02}.jpg") for i in range(8)]; L.write(); L.start(); a=L.p; time.sleep(.6); L.start(); b=L.p; time.sleep(3); both=a.poll() is None and b.poll() is None; r=L.report(L.wait(T))
    try: a.wait(T)
    except Exception: a.kill()
    r=L.report(True); r["two_alive"]=both; return r
def s_badstate():
    L=base("badstate"); L.f("a.jpg"); L.f("b.jpg"); L.write(); S=L.d+"/state/"
    open(S+"work.tsv","ab").write(b"\xff\xfe broken\n./x\t/y\n\n./trunc\t/no"); open(S+"dates.tsv","w").write("./src/a.jpg\tfix\t\t\tnot-a-date\n./q\tfix\n"); open(S+"done.txt","wb").write(b"./old\n./tail-no-newline"); open(S+"user_skipped.txt","w").write("\n"); open(S+"wifi_adb.json","w").write("[1"); open(S+"batch_00007.txt","w").write("x\n"); open(S+"priority.txt","wb").write(b"\xff\n")
    L.start(); return L.report(L.wait(T))
def s_off():         # бекап у Google Фото вимкнули посеред роботи
    L=base("off"); [L.f(f"a{i}.jpg") for i in range(4)]; L.write(); L.mode("off"); L.start(); time.sleep(8); L.mode("ok"); return L.report(L.wait(T))
def s_lsfail():      # обрив саме на ls під час перевірки «видалено вручну»
    L=base("lsfail"); [L.f(f"a{i}.jpg") for i in range(5)]; L.write(); L.mode("nocloud"); L.start(); time.sleep(5); L.mode("lsfail1"); time.sleep(3); r=L.report(L.wait(T)); r["skipped"]=len(L.lines("user_skipped.txt")); r["deleted"]=os.path.exists(L.d+"/deleted.txt"); return r
def s_cut():
    L=base("cut"); [L.f(f"a{i}.jpg") for i in range(6)]; L.write(); L.mode("cut"); L.start(); time.sleep(1.2); L.mode("ok"); return L.report(L.wait(T))
def s_gone2():       # останній у черзі файл зник, інших немає
    L=base("gone2"); os.remove(L.f("only.jpg")); L.write(); L.start(); return L.report(L.wait(T))
S={k[2:]:v for k,v in list(globals().items()) if k.startswith("s_")}
S={k:v for k,v in S.items() if not only or k in only}
def go(kv):
    try: return kv[0],kv[1]()
    except Exception as e: return kv[0],dict(HARNESS=repr(e))
bad=0
with ThreadPoolExecutor(9) as ex:
    for k,r in ex.map(go,S.items()):
        b=bool(r.get("HARNESS") or r.get("lie") or r.get("tb") or r.get("two_alive") or r.get("skipped") or r.get("deleted") or not r.get("exited")); bad+=b
        print(("✗" if b else "·"),k,{a:c for a,c in r.items() if c not in([],"",0)})
print("погано:",bad)
