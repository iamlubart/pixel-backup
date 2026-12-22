import os,sys,shutil,subprocess,time,json,hashlib,threading,random,struct
H=os.path.dirname(os.path.abspath(__file__))
sha=lambda p:hashlib.sha256(open(p,"rb").read()).hexdigest()
class Lab:
    def __init__(s,name,res,k=60):
        s.d=f"{H}/w/{name}"; shutil.rmtree(s.d,ignore_errors=True); s.res=res; s.k=k
        for x in("state","src","phone/DCIM/Camera","phone/NASstage"): os.makedirs(f"{s.d}/{x}")
        open(s.d+"/k","w").write(str(k)); s.mode("ok"); open(s.d+"/up.txt","w")
        open(s.d+"/adb","w").write(f'#!/bin/sh\nPB_LAB="{s.d}" exec /usr/bin/python3 -B "{H}/fakeadb.py" "$@"\n'); os.chmod(s.d+"/adb",0o755)
        s.rows=[]; json.dump({"sources":[],"adb":s.d+"/adb"},open(s.d+"/state/config.json","w"))
    def mode(s,m): open(s.d+"/mode","w").write(m)
    def f(s,name,size=1500000,data=None,row=True,rsize=None):
        p=f"{s.d}/src/{name}"; os.makedirs(os.path.dirname(p),exist_ok=True)
        open(p,"wb").write(data if data is not None else os.urandom(size)); t=time.time()-86400*30; os.utime(p,(t,t))
        if row: s.rows.append([f"./src/{name}",p,str(rsize or os.path.getsize(p)),"disk"])
        return p
    def write(s): open(s.d+"/state/work.tsv","w").write("".join("\t".join(r)+"\n" for r in s.rows))
    def start(s): s.log=open(s.d+"/out.txt","a"); s.p=subprocess.Popen(["/usr/bin/python3","-B",H+"/eng.py",s.res,s.d],stdout=s.log,stderr=s.log); return s
    def wait(s,t=45):
        try: s.p.wait(t); return True
        except subprocess.TimeoutExpired: s.p.kill(); s.p.wait(); return False
    def lines(s,n):
        try: return [l.rstrip("\n").split("\t")[0] for l in open(s.d+"/state/"+n,encoding="utf-8")]
        except OSError: return []
    def report(s,exited):
        up=set(open(s.d+"/up.txt").read().split()); done=set(s.lines("done.txt")); unc=set(s.lines("uncertain.txt"))
        lie=[];miss=[]
        for r in s.rows:
            if not os.path.exists(r[1]): continue
            try: ok=sha(r[1]) in up
            except OSError: continue
            if r[0] in done and not ok: lie.append(os.path.basename(r[0])[:40])
            if r[0] not in done: miss.append(os.path.basename(r[0])[:40])
        o=open(s.d+"/out.txt").read()
        return dict(exited=exited,lie=lie,miss=miss,unc=len(unc),tb=[l for l in o.splitlines() if "Error" in l and "ПОМИЛКА" not in l][-2:],tail=o.splitlines()[-1][:110] if o else "")
