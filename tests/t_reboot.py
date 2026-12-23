"""Коли програма сама перезавантажує Pixel: python3 t_reboot.py <Resources>"""
import sys,os,json,tempfile,time
d=tempfile.mkdtemp(); os.environ["PB_STATE"]=d; RES=os.path.abspath(sys.argv[1]); sys.path.insert(0,RES); sys.argv=["run.py"]
import importlib.util
sp=importlib.util.spec_from_file_location("eng",RES+"/run.py"); E=importlib.util.module_from_spec(sp); sp.loader.exec_module(E)
E.STATE=d; E.ATTN_F=d+"/attention.json"; E.LOG=d+"/log.txt"
bad=0
def T(n,c,x=""):
    global bad; bad+=not c; print("·" if c else "✗",n,x)
DEV=[]; SEC=["secure=false"]; done=[]
E.wifiadb.devices=lambda a:list(DEV); E.wifiadb.info=lambda s:{"serial":"PIX","ip":"10.0.0.9"}
def sh(c,timeout=0):
    if "window policy" in c:
        if SEC[0] is None: raise TimeoutError()
        return "      "+SEC[0]
    return "1" if "boot_completed" in c else ""
E.sh=sh; E.adb=lambda *a,**k:done.append(a); E.phone_ready=lambda:True; E.open_backup_panel=lambda:None; E.time=type("t",(),{"time":staticmethod(time.time),"sleep":staticmethod(lambda s:None),"strftime":staticmethod(time.strftime),"localtime":staticmethod(time.localtime)})
att=lambda:[x["id"] for x in json.load(open(E.ATTN_F))] if os.path.exists(E.ATTN_F) else []
def go(dev,sec="secure=false"):
    DEV[:]=dev; SEC[0]=sec; done.clear(); E.REBOOTS.clear(); return E.reboot_phone("тест"),[a[0] for a in done]
W=("10.0.0.9:5555","device"); U=("PIX","device")
T("лише Wi‑Fi: не перезавантажує, просить кабель",go([W])==(False,[]) and att()==["need_reboot"]); T("спроба не зараховується в ліміт",E.REBOOTS==[])
T("кабель: перезавантажує, сповіщення зникає",go([W,U])==(True,["reboot"]) and att()==[])
T("другий раз одразу — ні",E.reboot_phone("x") is False)
T("чужий телефон на кабелі — ні",go([W,("SAMSUNG","device")])==(False,[])); T("кабель без дозволу — ні",go([W,("PIX","unauthorized")])==(False,[]))
T("PIN: не перезавантажує",go([U],"secure=true")==(False,[]) and att()==["need_reboot"]); T("PIN невідомий, екран завис — перезавантажує",go([U],None)==(True,["reboot"]))
go([W]); E.UI_FAIL[0]=12; DEV[:]=[U]; done.clear(); E._ui_failed(); T("завис екран: кабель під'єднали пізніше — перезавантажує одразу",[a[0] for a in done]==["reboot"] and att()==[])
E.UI_FAIL[0]=11; E.REBOOTS.clear(); DEV[:]=[W]; done.clear(); E._ui_failed(); E._ui_failed(); E._ui_failed(); T("завис екран по Wi‑Fi — лише одне сповіщення",done==[] and att()==["need_reboot"],att())
print("погано:",bad)
