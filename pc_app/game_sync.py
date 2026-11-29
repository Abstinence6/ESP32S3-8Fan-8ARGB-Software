"""Local-only game events. Neither process inspection nor event adapters touch games."""
from __future__ import annotations
from http.server import BaseHTTPRequestHandler,HTTPServer
import hmac
import json
import re
import threading
import time
import secrets

PORT=8767
KEY="gameSyncV1"
TOKEN_KEY="gameGsiToken"
THEMES={
    "active":(17,(20,100,255),(120,20,255),4,70),
    "blue":(2,(20,100,255),(0,230,255),3,70),
    "amber":(12,(255,100,0),(255,210,30),4,80),
    "danger":(3,(255,10,0),(100,0,0),7,90),
    "victory":(5,(0,255,70),(180,255,90),6,100),
    "defeat":(3,(110,0,0),(255,20,0),2,55),
    "planted":(6,(255,100,0),(255,0,0),8,85),
}
def default_config():
    return dict(version=1,enabled=False,executable="cs2.exe",adapter="process",slot=1,theme="active")
def loads(raw):
    if not raw:return default_config()
    c=json.loads(raw)
    if not isinstance(c,dict) or set(c)!=set(default_config()) or c["version"]!=1 or type(c["enabled"]) is not bool or not isinstance(c["executable"],str) or not re.fullmatch(r"[\w .()+-]{1,124}\.exe",c["executable"],re.I) or c["adapter"] not in ("process","cs2","events") or type(c["slot"]) is not int or not 1<=c["slot"]<=8 or c["theme"] not in THEMES:
        raise ValueError("Invalid game sync config")
    c["executable"]=c["executable"].casefold()
    if c["adapter"]=="cs2" and c["executable"]!="cs2.exe":
        raise ValueError("CS2 adapter requires cs2.exe")
    return c
def command(slot,theme):
    mode,a,b,speed,bright=THEMES[theme]
    return "FXGAME SET "+" ".join(map(str,(slot,mode,*a,*b,speed,bright)))
def token(settings):
    current=str(settings.value(TOKEN_KEY,""))
    if not re.fullmatch(r"[a-f0-9]{48}",current):
        current=secrets.token_hex(24);settings.setValue(TOKEN_KEY,current)
    return current
def config_text(secret):
    if not re.fullmatch(r"[a-f0-9]{48}",secret):raise ValueError("Invalid local GSI token")
    return ('"FanARGB CS2"\n{\n'
            '    "uri" "http://127.0.0.1:8767/gsi"\n'
            '    "timeout" "1.0"\n    "buffer" "0.2"\n    "throttle" "0.2"\n    "heartbeat" "2.0"\n'
            '    "auth" { "token" "'+secret+'" }\n'
            '    "data" { "provider" "1" "map" "1" "round" "1" "player_id" "1" "player_state" "1" }\n}\n')

def _obj(value):
    return value if isinstance(value,dict) else {}
def cs2_theme(data):
    """Use only local player health and public round state, never spectator positions."""
    provider=_obj(data.get("provider"))
    if str(provider.get("appid",""))!="730":return None
    player=_obj(data.get("player"));round_state=_obj(data.get("round"));map_state=_obj(data.get("map"))
    if player.get("activity")!="playing" or map_state.get("phase") not in ("live","warmup"):return None
    team=player.get("team")
    own=bool(provider.get("steamid")) and provider.get("steamid")==player.get("steamid")
    if round_state.get("phase")=="over" and team in ("CT","T") and round_state.get("win_team") in ("CT","T"):
        return "victory" if team==round_state["win_team"] else "defeat"
    if own:
        health=_obj(player.get("state")).get("health")
        if type(health) is int and 0<=health<=100:
            if health==0:return "defeat"
            if health<=30:return "danger"
    if round_state.get("bomb")=="planted":return "planted"
    return "blue" if team=="CT" else "amber" if team=="T" else "active"

def decode_event(path,body,secret,adapter):
    value=json.loads(body)
    if not isinstance(value,dict):raise ValueError("Invalid event")
    received=_obj(value.get("auth")).get("token")
    if not isinstance(received,str) or not hmac.compare_digest(received,secret):
        raise PermissionError("Invalid local event token")
    if path=="/gsi" and adapter=="cs2":return cs2_theme(value)
    if path=="/event" and adapter=="events":
        event=value.get("event")
        if event=="idle":return None
        if isinstance(event,str) and event in THEMES:return event
    raise ValueError("Unsupported event")

class EventReceiver:
    def __init__(self,secret,adapter):
        self._lock=threading.Lock();self._latest=(None,0.0)
        owner=self
        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup();self.connection.settimeout(.6)
            def log_message(self,*args):pass
            def do_POST(self):
                try:
                    if self.headers.get("Transfer-Encoding"):raise ValueError("No chunking")
                    length=int(self.headers.get("Content-Length","0"))
                    if not 1<=length<=16384:raise ValueError("Invalid event size")
                    body=self.rfile.read(length)
                    if len(body)!=length:raise ValueError("Incomplete event")
                    theme=decode_event(self.path,body,secret,adapter)
                    with owner._lock:owner._latest=(theme,time.monotonic())
                    status=204
                except PermissionError:status=403
                except (ValueError,TypeError,OSError,RecursionError):status=400
                self.send_response(status);self.send_header("Content-Length","0");self.end_headers()
        self.server=HTTPServer(("127.0.0.1",PORT),Handler)
        self.thread=threading.Thread(target=self.server.serve_forever,kwargs={"poll_interval":.1},daemon=True,name="GameEvents")
        self.thread.start()
    def latest(self,now):
        with self._lock:theme,stamp=self._latest
        return theme if 0<=now-stamp<=5 else None
    def close(self):
        self.server.shutdown();self.server.server_close();self.thread.join(timeout=1)
