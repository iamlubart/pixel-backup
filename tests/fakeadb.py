#!/usr/bin/env python3
"""Підроблений Pixel. SB = PB_LAB. Журнал вивантаженого: up.txt (sha256)."""
import os,sys,shutil,subprocess,time,json,re,hashlib,fcntl,random
SB=os.environ["PB_LAB"]; PH=SB+"/phone"; CAM=PH+"/DCIM/Camera"
def rd(n,d=""):
    try: return open(SB+"/"+n).read().strip()
    except OSError: return d
MODE=rd("mode","ok"); K=float(rd("k","60")); SER="FAKE0001"
lk=open(SB+"/lock","w"); 
def step():
    fcntl.flock(lk,fcntl.LOCK_EX)
    try: s=json.load(open(SB+"/st.json"))
    except Exception: s={"up":{},"tx":0,"last":time.time()}
    now=time.time(); b=(now-s["last"])*20e6*K; s["last"]=now
    if MODE in("offline","nocloud"): b=0
    for f in sorted(os.listdir(CAM)):
        if not f.startswith("NAS_"): continue
        p=CAM+"/"+f
        try: z=os.path.getsize(p)
        except OSError: continue
        d=s["up"].get(f,0)
        if d>=z or b<=0: continue
        a=min(z-d,b); s["up"][f]=d+a; s["tx"]+=a*1.01; b-=a
        if s["up"][f]>=z:
            open(SB+"/up.txt","a").write(hashlib.sha256(open(p,"rb").read()).hexdigest()+"\n")
    pend=[f for f in os.listdir(CAM) if f.startswith("NAS_") and s["up"].get(f,0)<os.path.getsize(CAM+"/"+f)]
    json.dump(s,open(SB+"/st.json.t","w")); os.replace(SB+"/st.json.t",SB+"/st.json"); fcntl.flock(lk,fcntl.LOCK_UN)
    return s,pend
a=sys.argv[1:]
if a[:1]==["-s"]: a=a[2:]
c=a[0] if a else ""
if c=="devices":
    print("List of devices attached")
    if MODE!="offline": print(SER+"\tdevice"+(" usb:1 product:sailfish model:Pixel device:sailfish" if "-l" in a else ""))
    sys.exit()
if c in("kill-server","start-server","tcpip","connect","disconnect"): sys.exit()
if MODE=="offline": print("adb: no devices/emulators found",file=sys.stderr); sys.exit(1)
if c=="get-state": print("device"); sys.exit()
if c=="push":
    src,dst=a[1],a[2].replace("/sdcard",PH)
    if MODE=="pushfail" or (MODE=="flaky" and random.random()<.3): print("adb: error: failed to copy: remote write failed",file=sys.stderr); sys.exit(1)
    if len(os.path.basename(dst).encode())>255: print("adb: error: failed to copy: remote couldn't create file: File name too long",file=sys.stderr); sys.exit(1)
    os.makedirs(os.path.dirname(dst),exist_ok=True)
    try: shutil.copyfile(src,dst)
    except OSError as e: print("adb: error: cannot open",e,file=sys.stderr); sys.exit(1)
    if MODE=="cut":
        with open(dst,"r+b") as f: f.truncate(os.path.getsize(dst)//2)
        print("adb: error: failed to read copy response: EOF",file=sys.stderr); sys.exit(1)
    sys.exit()
if c!="shell": sys.exit(1)
s=" ".join(a[1:]).replace("/storage/emulated/0","/sdcard")
if MODE=="mvdrop" and "mv /sdcard/NASstage" in s:      # зв'язок зник саме під час переміщення
    open(SB+"/mode","w").write("ok"); print("error: closed",file=sys.stderr); sys.exit(1)
if "content query" in s:
    for i,f in enumerate(sorted(os.listdir(CAM))): print(f"Row: {i} _id={i+1}, _data=/storage/emulated/0/DCIM/Camera/{f}")
    sys.exit()
if MODE.startswith("lsfail") and s.startswith("ls /sdcard/DCIM/Camera"):   # обрив на команді ls
    n=int(MODE[6:] or 1); open(SB+"/mode","w").write("ok" if n<=1 else "lsfail%d"%(n-1)); print("error: closed",file=sys.stderr); sys.exit(1)
h=re.search(r"\[ -e '([^']+)' \]",s)
if h and os.path.exists(h.group(1).replace("/sdcard",PH)): print("HAVE"); sys.exit()
if h: print("GONE")
m=re.search(r'content delete.*_id=(\d+)',s)
if m:   # Android 10 видаляє і сам файл
    L=sorted(os.listdir(CAM)); i=int(m.group(1))-1
    if i<len(L): os.remove(CAM+"/"+L[i]); open(SB+"/deleted.txt","a").write(L[i]+"\n")
    sys.exit()
if "/proc/net/dev" in s and "dumpsys" not in s:
    st,_=step(); print(f" wlan0: 1 2 0 0 0 0 0 0 {int(st['tx'])} 3 0 0 0 0 0 0"); sys.exit()
st,pend=step(); n=len(pend)
ui=f'<node package="com.google.android.apps.photos" text="Backing up {n} photos"/><node text="{max(1,n//5)} min remaining"/>' if n and MODE!="nocloud" else '<node package="com.google.android.apps.photos" text="Backup complete"/>'
if MODE=="off": ui='<node package="com.google.android.apps.photos" text="Backup is off"/>'
free={"full":1000000,"small":3500000}.get(MODE,20000000)
s=s.replace("/sdcard",PH)
pre=f'''
dumpsys(){{ case "$1" in battery) echo "  AC powered: true"; echo "  level: 87"; echo "  temperature: 331";; wifi) echo "Wi-Fi is enabled";; window) echo "  mCurrentFocus=Window{{1 u0 com.google.android.apps.photos/x}}";; esac; }}
uiautomator(){{ echo '<hierarchy>{ui}<node content-desc="Dismiss"/></hierarchy>' > "$2"; }}
getprop(){{ case "$1" in ro.product.model) echo Pixel;; sys.boot_completed) echo 1;; ro.serialno) echo {SER};; esac; }}
am(){{ :; }}; monkey(){{ :; }}; input(){{ :; }}; svc(){{ :; }}; pm(){{ echo package:com.google.android.apps.photos; }}
settings(){{ [ "$1" = put ] && echo "$4" > {SB}/set_$3; [ "$1" = get ] && cat {SB}/set_$3 2>/dev/null; :; }}
ip(){{ echo "10.0.0.0/24 dev wlan0"; }}
df(){{ echo "Filesystem 1K-blocks Used Available Use% Mounted"; echo "/data/media 25000000 5000000 {free} 20% /storage"; }}
stat(){{ shift; shift; for x in "$@"; do [ -e "$x" ] && echo "$(/usr/bin/stat -f %z "$x")|$x"; done; }}
touch(){{ if [ "$1" = -m ]; then /usr/bin/touch -m -t $(date -r ${{3#@}} +%Y%m%d%H%M.%S) "$4"; else /usr/bin/touch "$@"; fi; }}
'''
r=subprocess.run(["/bin/bash","-c",pre+s],capture_output=True); sys.stdout.buffer.write(r.stdout); sys.stderr.buffer.write(r.stderr); sys.exit(r.returncode)
