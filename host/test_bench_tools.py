"""Offline checks of bench models and the real snapshot method; no I/O devices."""
import ast
from collections import Counter
import json
from pathlib import Path
import struct
from types import SimpleNamespace

root=Path(__file__).resolve().parents[1]
tree=ast.parse((root/'tests/can_wifi_stress/business.py').read_text(encoding='utf-8'))
nodes=[n for n in tree.body if isinstance(n,(ast.ClassDef,ast.FunctionDef)) and n.name in ('Slaves','token')]
ns=dict(Counter=Counter,struct=struct)
exec(compile(ast.Module(body=nodes,type_ignores=[]),'business.py','exec'),ns)
s=ns['Slaves'](armor_count=2)
ann=s.on_frame(0x120,b'\x01')
assert len(ann)==8 and len(s.uids)==2
for i,uid in enumerate(s.uids,1):
    command=bytes([1,i])+ns['token'](uid).to_bytes(3,'little')+bytes(3)
    assert s.on_frame(0x122,command)[0][0]==0x123
assert len(s.nodes)==2 and s.on_frame(0x134,b'') and s.on_frame(0x144,b'')
assert not s.on_frame(0x154,b'') and not s.on_frame(0x164,b'')

tree=ast.parse((root/'tests/selftest_bench/run.py').read_text(encoding='utf-8'))
cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Test')
method=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='snapshot')
clock=SimpleNamespace(t=0.0)
ns=dict(json=json,time=SimpleNamespace(monotonic=lambda:clock.t))
exec(compile(ast.Module(body=[method],type_ignores=[]),'snapshot','exec'),ns)

class Diag:
    def __init__(self,reply):self.reply=reply;self.sent=[]
    def sendto(self,data,peer):self.sent.append((data,peer))
    def recv(self,size):
        if self.reply and clock.t>=.05:return b'{"rgb":[0,0,0]}'
        raise BlockingIOError

def pump(seconds):clock.t+=seconds
logs=[]
b=SimpleNamespace(diag=Diag(True),ip='192.0.2.1',pump=pump,log=lambda **r:logs.append(r))
assert ns['snapshot'](b)['rgb']==[0,0,0] and clock.t>=.05 and len(logs)==1
assert len(b.diag.sent)==1  # no hidden retries or repeated button commands
clock.t=0;b.diag=Diag(False)
try:ns['snapshot'](b,'BUTTON 1')
except TimeoutError:pass
else:raise AssertionError('Missing UDP must remain an explicit test failure')
assert clock.t>=2 and len(b.diag.sent)==1
print('Bench tools: two-node model, CAN pump during snapshot wait, explicit UDP timeout PASS')
