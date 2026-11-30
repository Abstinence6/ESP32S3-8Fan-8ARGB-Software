"""Strict serial wire helpers for the optional resonance and Web controls."""
from __future__ import annotations
from ipaddress import IPv4Address
import re

def validate_bands(values):
    if not isinstance(values,(list,tuple)) or len(values)!=4 or any(type(x) is not int for x in values):
        raise ValueError("Очікуються чотири цілі RPM")
    a,b,c,d=values
    for lo,hi in ((a,b),(c,d)):
        if (lo,hi)!=(0,0) and not 60<=lo<=hi<=20000:
            raise ValueError("Діапазон: 60–20000 RPM; 0/0 — вимкнено")
    if a and c and not (b<c or d<a):
        raise ValueError("Діапазони не повинні перетинатися")
    return tuple(values)

def resonance_command(ch,values):
    if type(ch) is not int or not 1<=ch<=8:raise ValueError("Invalid channel")
    return "RESON "+str(ch)+" "+" ".join(map(str,validate_bands(values)))

def _fields(line,prefix,keys):
    parts=line.split()
    if not parts or parts[0]!=prefix:raise ValueError("Invalid response")
    entries=[p.split("=",1) for p in parts[1:]]
    if any(len(p)!=2 for p in entries):raise ValueError("Invalid field")
    result=dict(entries)
    if len(result)!=len(entries) or set(result)!=set(keys):raise ValueError("Invalid fields")
    return result

def _number(s,maximum):
    if not re.fullmatch(r"[0-9]{1,5}",s):raise ValueError("Invalid number")
    n=int(s)
    if n>maximum:raise ValueError("Out of range")
    return n

def parse_resonance(line):
    f=_fields(line,"RESON",("CH","LOW1","HIGH1","LOW2","HIGH2","READY"))
    ch=_number(f["CH"],8)
    if ch==0:raise ValueError("Invalid channel")
    bands=validate_bands([_number(f[k],20000) for k in ("LOW1","HIGH1","LOW2","HIGH2")])
    return ch,bands,bool(_number(f["READY"],1))

def web_key_command(key):
    if not isinstance(key,str) or not re.fullmatch(r"[a-f0-9]{32}",key):
        raise ValueError("Потрібен ключ із 32 малих hex-символів")
    return "WEB KEY "+key

def parse_web_status(line):
    f=_fields(line,"WEB",("READY","ENABLED","IP","PORT"))
    ready=bool(_number(f["READY"],1));enabled=bool(_number(f["ENABLED"],1))
    if f["PORT"]!="8080" or enabled and not ready:raise ValueError("Invalid web status")
    ip=None if f["IP"]=="-" else str(IPv4Address(f["IP"]))
    return ready,enabled,ip


def pc_standby_command(mode,timeout,cooldown,targets):
    if any(type(n) is not int for n in (mode,timeout,cooldown,targets)):
        raise ValueError("Invalid standby settings")
    if not (0<=mode<=3 and 15<=timeout<=300 and 30<=cooldown<=600 and 1<=targets<=3):
        raise ValueError("Invalid standby settings")
    return f"PCSTBY SET {mode} {timeout} {cooldown} {targets}"


def parse_pc_standby(line):
    f=_fields(line,"PCSTBY",("MODE","TIMEOUT","COOLDOWN","TARGETS","READY","PLED","PORT","OFF","ARGB","FAN","PWM_MASK"))
    cfg=tuple(_number(f[k],maximum) for k,maximum in zip(("MODE","TIMEOUT","COOLDOWN","TARGETS"),(3,300,600,3)))
    pc_standby_command(*cfg)
    if f["PLED"] not in ("disabled","unknown","off","on") or f["PORT"] not in ("active","quiet"):
        raise ValueError("Invalid PC state")
    flags={k.lower():bool(_number(f[k],1)) for k in ("READY","OFF","ARGB","FAN")}
    return cfg,dict(flags,pled=f["PLED"],port=f["PORT"],pwm_mask=_number(f["PWM_MASK"],255))
