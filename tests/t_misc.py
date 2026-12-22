"""Щоденна перевірка, лаунчер, повний диск, переклади, 3.9."""
import sys,os,json,time,subprocess,types,threading,http.server,socket
from lab import Lab
RES=sys.argv[1]; bad=0
def T(n,ok,i=""):
    global bad; bad+=not ok; print("·" if ok else "✗",n,"" if ok else str(i)[:300])
L=Lab("misc",RES,60); code=f'''
import sys,os,json,time
sys.argv=["eng","{RES}","{L.d}"]
src=open("{os.path.dirname(os.path.abspath(__file__))}/eng.py").read().split("try: R.main()")[0]; exec(src)
# повний диск
real=open
import builtins
def op(p,m="r",*a,**k):
    if "a" in m or "w" in m: raise OSError(28,"No space left on device")
    return real(p,m,*a,**k)
R.open=op; R.log("рядок"); R.beat(); R.attention("a","b","c"); print("RES5 ok")
'''
r=subprocess.run(["/usr/bin/python3","-B","-c",code],capture_output=True,text=True); o=r.stdout
T("повний диск Mac не валить журнал","RES5 ok" in o,r.stderr[-200:])
# лаунчер: порт зайнятий чужою програмою
class X(http.server.BaseHTTPRequestHandler):
    def do_GET(s): s.send_response(200); s.end_headers(); s.wfile.write(b"hello")
    def log_message(s,*a): pass
def launch(port): 
    t=open(RES+"/start_server.sh").read().replace("PORT=8777",f"PORT={port}"); p=L.d+"/st.sh"; open(p,"w").write(t.replace('RES="$(cd "$(dirname "$0")" && pwd)"',f'RES="{RES}"')); h=L.d+"/home"; os.makedirs(h,exist_ok=True)
    return subprocess.run(["/bin/bash",p],env=dict(os.environ,HOME=h,PB_NO_BROWSER="1",PB_LAN_PORT=str(port+1)),capture_output=True,text=True,timeout=60)
s=http.server.HTTPServer(("127.0.0.1",18891),X); threading.Thread(target=s.serve_forever,daemon=True).start()
T("порт зайняла чужа програма → код 3",launch(18891).returncode==3)
k=socket.socket(); k.bind(("127.0.0.1",18893)); k.listen(5); r=launch(18893) if "-m 20" not in open(RES+"/start_server.sh").read() else None
r=launch(18895); a=subprocess.run(["curl","-s","-m","20","http://127.0.0.1:18895/api/setup"],capture_output=True,text=True).stdout; T("чистий Mac: сервер стартує сам","state_dir" in a,(r,a[:100])); r=launch(18895); n=subprocess.run(["lsof","-t","-iTCP:18895","-sTCP:LISTEN"],capture_output=True,text=True).stdout.split(); T("другий запуск не створює другий сервер",r.returncode==0 and len(n)==1,(r,n)); st=json.loads(a) if a else {}; T("дані нового користувача — в Application Support",st.get("state_dir","").endswith("Application Support/Pixel Backup"),st.get("state_dir")); [os.kill(int(x),15) for x in n]
r=subprocess.run(["/usr/bin/python3","-B","-c",f"import sys,ast,glob\nfor f in glob.glob('{RES}/*.py'): compile(open(f).read(),f,'exec')"],capture_output=True,text=True); T("усі модулі збираються на Python 3.9",r.returncode==0,r.stderr[-200:])
j=json.load(open(RES+"/assets/i18n.json"))["tr"]; T("7 мов, однаковий набір",len({len(v) for v in j.values()})==1 and len(j)==7,{k:len(v) for k,v in j.items()})
print("погано:",bad)
