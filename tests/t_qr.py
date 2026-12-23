"""Адреса й QR для перегляду з телефона: python3 t_qr.py <Resources>"""
import sys,os,tempfile,time
os.environ["PB_STATE"]=tempfile.mkdtemp(); sys.path.insert(0,sys.argv[1])
import plat as P, control as C, qr
bad=0
def T(n,c,x=""):
    global bad; bad+=not c; print("·" if c else "✗",n,x)
real=(P.local_name(),P.run,P.socket.getaddrinfo,P.IS_MAC); T("назва цього комп'ютера",bool(real[0]),real[0])
def mac(n):
    P.IS_MAC=True; P.run=lambda *a,**k:type("R",(),{"stdout":n+"\n"}); return P.local_name()
P.socket.getaddrinfo=lambda *a,**k:[1]
T("інша назва",mac("iMac-Oleny")=="iMac-Oleny.local"); T("порожня",mac("") is None); T("кирилиця",mac("Мак") is None); T("розмітка не проходить",mac("a<b>") is None)
P.IS_MAC=False; P.socket.gethostname=lambda:"DESKTOP-1A2B"; T("Windows",P.local_name()=="DESKTOP-1A2B.local")
def no(*a,**k): raise OSError()
P.socket.getaddrinfo=no; T("Windows: назву не видно",P.local_name() is None)
C.lan_url=lambda:"http://10.0.0.5:8778"; got=[]; S0=qr.svg; qr.svg=lambda u,px=4:(got.append(u),S0(u,px))[1]
def url(v): C._NAME.update(t=time.time(),v=v); got.clear(); C._lan_qr(); return got[-1]
T("QR з назвою",url("Mac.local")=="http://Mac.local:8778"); T("без назви — цифрова",url(None)=="http://10.0.0.5:8778")
z="a"*63+".local"; r=url(z); C._NAME["v"]=z; T("найдовша назва: код усе одно є",bool(C._lan_qr()),r[:30])
C.lan_url=lambda:None; T("без мережі — без коду",C._lan_qr() is None and C.lan_name_url() is None)
print("погано:",bad)
