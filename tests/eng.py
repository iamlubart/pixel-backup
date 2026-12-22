"""Запуск рушія з прискореним часом. argv: Resources, lab"""
import sys,os,time as T,threading,queue,types
sys.dont_write_bytecode=True
RES,LAB=sys.argv[1:3]; K=float(open(LAB+"/k").read())
os.environ.update(PB_STATE=LAB+"/state",PB_ADB=LAB+"/adb",PB_LAB=LAB)
class Ev(threading.Event):
    def wait(self,t=None): return super().wait(None if t is None else t/K)
class Q(queue.Queue):
    def get(self,block=True,timeout=None): return super().get(block,None if timeout is None else timeout/K)
r0=T.time()
class FT(types.ModuleType):
    def __getattr__(s,n): return getattr(T,n)
    def time(s): return r0+(T.time()-r0)*K
    def sleep(s,x): T.sleep(x/K)
    def strftime(s,f,t=None): return T.strftime(f,t or T.localtime(s.time()))
O=threading.Event; threading.Event=Ev
sys.path.insert(0,RES); import run as R
threading.Event=O
assert R.STATE==LAB+"/state",R.STATE
R.time=FT("t"); qm=types.ModuleType("q"); qm.Queue=Q; qm.Empty=queue.Empty; qm.Full=queue.Full; R.queue=qm
if hasattr(R,"LAB_HOOK"): R.LAB_HOOK()
try: R.main(); print("EXIT main-returned")
except SystemExit as e: print("EXIT code",e.code); 
except KeyboardInterrupt: print("EXIT int")
