"""Validated, readback-backed global profile snapshots (v28).

No transport, Qt or implicit hardware writes. Profiles contain typed fields,
never executable serial strings. Absent channels are None and cannot be
silently substituted by defaults.
"""
from __future__ import annotations
from dataclasses import asdict
import copy
import math
try:
    from .protocol import parse_status, parse_curve, validate_curve, make_curve_command
    from .cooling_assist import CoolingAssistConfig, parse_assist_reply, make_assist_command
    from .native_effects_protocol import parse_fx_line, make_fx_set
    from .reactive_argb import ReactiveScene, parse_readback, make_set, validate_slot
    from .case_layout import parse_group, validate_group, group_command, parse_group_geometry, validate_geometry, FIRST_SPATIAL
    from .temperature_argb import ZoneTemperatureConfig, OFF
    from .temperature_palette import parse_palette_reply, make_palette_command, validate_palette
    from .device_config_protocol import decode_value, encode_value
    from .argb_effects import MODES as STUDIO_MODES
except ImportError:
    from protocol import parse_status, parse_curve, validate_curve, make_curve_command
    from cooling_assist import CoolingAssistConfig, parse_assist_reply, make_assist_command
    from native_effects_protocol import parse_fx_line, make_fx_set
    from reactive_argb import ReactiveScene, parse_readback, make_set, validate_slot
    from case_layout import parse_group, validate_group, group_command, parse_group_geometry, validate_geometry, FIRST_SPATIAL
    from temperature_argb import ZoneTemperatureConfig, OFF
    from temperature_palette import parse_palette_reply, make_palette_command, validate_palette
    from device_config_protocol import decode_value, encode_value
    from argb_effects import MODES as STUDIO_MODES


def integer(v, lo, hi):
    if type(v) is not int or not lo <= v <= hi:
        raise ValueError("Значення поза межами профілю")
    return v


def flag(v):
    if type(v) is not bool:
        raise ValueError("Некоректний прапорець профілю")
    return v


def string(v, limit=256, empty=False):
    if not isinstance(v,str) or (not empty and not v) or len(v)>limit or any(ord(c)<32 for c in v):
        raise ValueError("Некоректна назва або ідентифікатор")
    return v


def color(v):
    if not isinstance(v,(list,tuple)) or len(v)!=3:
        raise ValueError("Некоректний RGB")
    return [integer(x,0,255) for x in v]


def curve(v):
    if not isinstance(v,list) or len(v)!=5 or any(
        not isinstance(p,(list,tuple)) or len(p)!=2 or any(type(x) is not int for x in p) for p in v
    ) or not validate_curve(v):
        raise ValueError("Некоректна крива PWM")
    return [list(p) for p in v]


def gains(v):
    if v is None:return None
    if not isinstance(v,(list,tuple)) or len(v)!=3:raise ValueError("Некоректний PID")
    return [integer(x,0,lim) for x,lim in zip(v,(80,15,20))]


def assist(v):
    if v is None:return None
    return asdict(CoolingAssistConfig(**v).validate())


def reactive(ch,v):
    if not isinstance(v,dict):raise ValueError("Некоректний RFX")
    # Only settings, not live scalar, freshness or active telemetry.
    scene=ReactiveScene(channel=ch,**v)
    make_set(scene)
    flag(scene.boot)
    data=asdict(scene)
    for k in ("channel","active","fresh","value"):data.pop(k)
    data["primary"]=color(data["primary"])
    data["secondary"]=color(data["secondary"])
    return data


def native(ch,v):
    if not isinstance(v,dict):raise ValueError("Некоректний FX")
    data={k:v[k] for k in ("mode","primary","secondary","speed","brightness","direction","boot")}
    data["primary"]=color(data["primary"]);data["secondary"]=color(data["secondary"])
    flag(data["boot"])
    make_fx_set(ch,data["mode"],data["primary"],data["secondary"],data["speed"],data["brightness"],data["direction"])
    return data


def audio(v):
    if not isinstance(v,dict):raise ValueError("Некоректний AUDIOCFG")
    return {"style":integer(v["style"],1,4),"gain":integer(v["gain"],1,200),
            "brightness":integer(v["brightness"],0,255),
            "primary":color(v["primary"]),"secondary":color(v["secondary"]),"boot":flag(v["boot"])}


def group_entry(v):
    if v is None:return None
    g=validate_group(v["config"])
    angles=v["angles"]
    if not isinstance(angles,list) or len(angles)!=8:raise ValueError("Некоректні кути ARGB")
    mask=sum(1<<(ch-1) for ch in g["channels"])
    active=integer(v["active"],0,255)
    if active&~mask:raise ValueError("Некоректна активна маска групи")
    result={"name":string(v["name"],48),"config":g,"angles":[integer(x,0,359) for x in angles],
            "active":active}
    if g["layout"]>=FIRST_SPATIAL:
        result["geometry"]=validate_geometry(v["geometry"])
    return result


def studio(v):
    if not isinstance(v,dict) or v.get("mode") not in STUDIO_MODES:
        raise ValueError("Некоректний Studio")
    return {"kind":"studio","mode":v["mode"],"colors":[color(c) for c in v["colors"]],
            "brightness":integer(v["brightness"],0,255),"speed":integer(v["speed"],10,250),
            "all_zones":flag(v["all_zones"]),"channel":integer(v["channel"],1,8)}


def temperature(v):
    cfg=ZoneTemperatureConfig.from_dict(v["config"])
    p=v.get("palette")
    if p is not None:p=[list(x) for x in validate_palette(tuple(tuple(x) for x in p))]
    return {"config":cfg.as_dict(),"palette":p}


def validate_snapshot(kind,data):
    """Return a canonical JSON-compatible snapshot or raise ValueError."""
    try:
        if not isinstance(data,dict) or data.get("version")!=2 or not isinstance(data.get("channels"),list) or len(data["channels"])!=8:
            raise ValueError("Потрібен профіль версії 2 з вісьмома каналами")
        result={"version":2,"channels":[]}
        if kind=="fan":
            for row in data["channels"]:
                if row is None:result["channels"].append(None);continue
                if row["mode"] not in ("auto","manual","rpm"):raise ValueError("Недоступний режим FAN")
                ids=row["group_ids"];weights=row["weights"]
                if not isinstance(ids,list) or len(ids)>128 or len(set(ids))!=len(ids) or not isinstance(weights,dict):
                    raise ValueError("Некоректна група датчиків")
                for ident in ids:string(ident)
                for ident,w in weights.items():
                    string(ident)
                    if type(w) not in (float,int) or not math.isfinite(w) or not 0<=w<=10000:
                        raise ValueError("Некоректна вага датчика")
                result["channels"].append(dict(curve=curve(row["curve"]),curve2=curve(row["curve2"]),
                    pid=flag(row["pid"]),dual=flag(row["dual"]),gains=gains(row["gains"]),
                    source=string(row["source"]),source2=string(row["source2"]),group_ids=list(ids),weights=dict(weights),
                    mode=row["mode"],manual_pwm=integer(row["manual_pwm"],0,100) if row["mode"]=="manual" else None,
                    target=integer(row["target"],0,20000) if row["mode"]=="rpm" else None))
            result.update(assist=assist(data.get("assist")),smoothing=flag(data["smoothing"]))
            if result["assist"]:
                result["assist"]["roles"]=list(result["assist"]["roles"])
                result["assist"]["sources"]=list(result["assist"]["sources"])
        elif kind=="rgb":
            groups=data["groups"]
            if not isinstance(groups,list) or len(groups)!=8:raise ValueError("Потрібно 8 слотів груп ARGB")
            result["groups"]=[group_entry(g) for g in groups]
            occupied=0;boot=0
            for g in result["groups"]:
                if not g:continue
                mask=sum(1<<(ch-1) for ch in g["config"]["channels"])
                if occupied&g["active"] or (g["config"]["boot"] and boot&mask):
                    raise ValueError("Перетин груп ARGB")
                occupied|=g["active"]
                if g["config"]["boot"]:boot|=mask
            host=data["host"]
            if not isinstance(host,dict) or host.get("kind") not in ("none","sdk","e131","temperature","studio","unmanaged"):
                raise ValueError("Невідомий власник RGB-потоку")
            result["host"]=studio(host) if host["kind"]=="studio" else {"kind":host["kind"]}
            if host["kind"] in ("studio","temperature") and "channels" in host:
                channels=host["channels"]
                if not isinstance(channels,list) or not channels or len(channels)>8:
                    raise ValueError("Некоректні цілі RGB-потоку")
                channels=[integer(ch,1,8) for ch in channels]
                if len(set(channels))!=len(channels):raise ValueError("Повторені цілі RGB-потоку")
                result["host"]["channels"]=channels
            if host["kind"]=="studio" and len(result["host"]["colors"])!=2:raise ValueError("Потрібно два кольори Studio")
            slots=data["reactive_slots"]
            if not isinstance(slots,list) or len(slots)!=8:raise ValueError("Потрібно 8 слотів RFX")
            result["reactive_slots"]=[validate_slot(s) for s in slots]
            result["audio_capture"]=flag(data["audio_capture"])
            for ch,row in enumerate(data["channels"],1):
                if row is None:result["channels"].append(None);continue
                mode=row["mode"]
                if mode not in ("off","solid","rainbow","native","reactive","audio","group","external"):
                    raise ValueError("Некоректний режим ARGB")
                v={"mode":mode,"brightness":integer(row["brightness"],0,255)}
                if mode=="solid":v["rgb"]=color(row["rgb"])
                elif mode=="native":v["effect"]=native(ch,row["effect"])
                elif mode=="reactive":v["effect"]=reactive(ch,row["effect"])
                elif mode=="audio":v["effect"]=audio(row["effect"])
                elif mode=="group":
                    slot=integer(row["group"],1,8)
                    entry=result["groups"][slot-1]
                    if not entry or not entry["active"]&(1<<(ch-1)):
                        raise ValueError("Канал не належить активній групі")
                    v["group"]=slot
                elif mode=="external" and result["host"]["kind"]=="none":
                    raise ValueError("Зовнішній потік без визначеного власника")
                if row.get("temperature") is not None:v["temperature"]=temperature(row["temperature"])
                result["channels"].append(v)
            for i,entry in enumerate(result["groups"],1):
                if not entry:continue
                for ch,row in enumerate(result["channels"],1):
                    if row is not None and entry["active"]&(1<<(ch-1)) and (row["mode"]!="group" or row.get("group")!=i):
                        raise ValueError("Активна група не відповідає режиму каналу")
            if result["host"]["kind"]=="temperature" and not any(
                row and row.get("temperature") and row["temperature"]["config"]["source"]!=OFF for row in result["channels"]
            ):raise ValueError("Немає джерел температурної підсвітки")
        else:raise ValueError("Невідомий тип профілю")
        return result
    except (KeyError,TypeError,IndexError,AttributeError,OverflowError) as exc:
        raise ValueError("Некоректний формат профілю") from exc


class Readbacks:
    """Parse only real wire data. No guessed fields; invalid replies are ignored."""
    def __init__(self):
        self.values={}
        self._temperature={}

    def feed(self,line):
        try:
            status=parse_status(line)
            if status:
                self.values["status",status.channel]=dict(mode=status.mode,pwm=status.pwm,
                    target=status.target_rpm,failsafe=status.failsafe,feedback=status.rpm_feedback,
                    fresh=status.fresh,fault=status.fault)
                return
            if line.startswith(("CURVE ","CURVE2 ")):
                secondary=line.startswith("CURVE2 ")
                parsed=parse_curve(line.replace("CURVE2 ","CURVE ",1) if secondary else line)
                if parsed:
                    ch,points=parsed
                    self.values["curve2" if secondary else "curve",ch]=[list(p) for p in points]
                return
            fields=dict(token.split("=",1) for token in line.split() if "=" in token)
            if line.startswith("CONFIG "):
                ch=integer(int(line.split()[1]),1,8)
                self.values["config",ch]=dict(pid=bool(integer(int(fields["PID"]),0,1)),
                    dual=bool(integer(int(fields["DUAL"]),0,1)),
                    calibrated=bool(integer(int(fields.get("CALIBRATED","0")),0,1)),
                    type=integer(int(fields["TYPE"]),2,3))
            elif line.startswith("PIDGAINS CH="):
                self.values["gains",integer(int(fields["CH"]),1,8)]=gains([int(fields[k]) for k in ("KP","KI","KD")])
            elif line.startswith("ASSIST ENABLE="):
                self.values["assist",0]=asdict(parse_assist_reply(line))
            elif line.startswith("ARGBZONE "):
                ch=integer(int(fields["CH"]),1,8)
                self.values["rgb",ch]=dict(mode=integer(int(fields["MODE"]),0,6),
                    brightness=integer(int(fields["BRIGHT"]),0,255),
                    group=integer(int(fields.get("GROUP","0")),0,8),
                    rgb=color([int(x) for x in fields["RGB"].split(",")]) if "RGB" in fields else None)
            elif line=="ARGBSTATE_END":self.values["rgb_end",0]=True
            elif line.startswith("FX CH="):
                v=parse_fx_line(line)
                if v:
                    d=asdict(v)
                    self.values["fx",v.channel]=native(v.channel,d)
            elif line.startswith("RFX CH="):
                v=parse_readback(line)
                if v:
                    d=asdict(v)
                    for k in ("channel","active","fresh","value"):d.pop(k)
                    self.values["rfx",v.channel]=reactive(v.channel,d)
            elif line.startswith("AUDIOCFG CH="):
                ch=integer(int(fields["CH"]),1,8)
                self.values["audio",ch]=audio(dict(style=int(fields["STYLE"]),gain=int(fields["GAIN"]),
                    brightness=int(fields["BRIGHT"]),primary=[int(x) for x in fields["R1"].split(",")],
                    secondary=[int(x) for x in fields["R2"].split(",")],boot=bool(integer(int(fields["BOOT"]),0,1))))
            elif line.startswith("FXGROUP ID="):
                slot,g,angles,active=parse_group(line)
                entry={"config":g,"angles":angles,"active":active}
                geometry=parse_group_geometry(line)
                if geometry is not None:entry["geometry"]=geometry
                self.values["group",slot]=entry
            elif line.startswith("TARGB CH="):
                ch=integer(int(fields["CH"]),1,8)
                self._temperature[ch]=dict(source=decode_value(fields["SOURCE_HEX"],95),group_ids=[],
                    low_c=int(fields["LOW"]),high_c=int(fields["HIGH"]),brightness=int(fields["BRIGHT"]),
                    count=integer(int(fields["COUNT"]),0,8))
            elif line.startswith("TARGB_GROUP "):
                ch=integer(int(fields["CH"]),1,8)
                self._temperature[ch]["group_ids"].append(decode_value(fields["ID_HEX"],95))
            elif line.startswith("TARGB_END "):
                ch=integer(int(fields["CH"]),1,8)
                d=self._temperature.pop(ch)
                if len(d["group_ids"])==d.pop("count"):
                    self.values["temperature",ch]=ZoneTemperatureConfig.from_dict(d).as_dict()
            elif line.startswith("TPAL CH="):
                ch,p=parse_palette_reply(line)
                self.values["palette",ch]=[list(x) for x in p]
        except (ValueError,TypeError,KeyError,IndexError,AttributeError):
            return


def snapshot_fan(wire,channels,local,with_gains,with_assist):
    v=wire.values;rows=[None]*8
    for ch in channels:
        status=v["status",ch];cfg=v["config",ch]
        if status["mode"]=="cal":raise ValueError("Спочатку заверши калібрування")
        if status["mode"]=="manual" and status["failsafe"]!="none":
            raise ValueError(f"FAN {ch:02d}: захист активний або стан ручного PWM невідомий")
        rows[ch-1]=dict(**local[ch],curve=v["curve",ch],curve2=v["curve2",ch],
            pid=cfg["pid"],dual=cfg["dual"],gains=v["gains",ch] if with_gains else None,
            mode=status["mode"],manual_pwm=status["pwm"] if status["mode"]=="manual" else None,
            target=status["target"] if status["mode"]=="rpm" else None)
    return validate_snapshot("fan",dict(version=2,channels=rows,
        assist=v["assist",0] if with_assist else None,smoothing=local["smoothing"]))


def snapshot_rgb(wire,channels,host,slots,capture,names,with_groups,with_temperature,with_palette):
    v=wire.values;rows=[None]*8;groups=[None]*8
    if with_groups:
        for slot in range(1,9):
            g=copy.deepcopy(v["group",slot]);g["name"]=names[slot-1]
            groups[slot-1]=g
    for ch in channels:
        state=v["rgb",ch];mode=state["mode"]
        row={"mode":("off","solid","rainbow","external","native","reactive","audio")[mode],
             "brightness":state["brightness"]}
        if state["group"]:
            row.update(mode="group",group=state["group"])
        elif mode==1:
            if state["rgb"] is None:raise ValueError("Онови прошивку: потрібне зчитування RGB= у ARGBSTATE")
            row["rgb"]=state["rgb"]
        elif mode in (4,5,6):
            row["effect"]=v[{4:"fx",5:"rfx",6:"audio"}[mode],ch]
        if with_temperature:
            row["temperature"]={"config":v["temperature",ch],
                "palette":v["palette",ch] if with_palette else None}
        rows[ch-1]=row
    return validate_snapshot("rgb",dict(version=2,channels=rows,groups=groups,host=host,
                                      reactive_slots=list(slots),audio_capture=capture))


def channel_restore_commands(ch,row):
    """Restore one previously read autonomous zone without changing boot flags."""
    integer(ch,1,8)
    channels=[None]*8;channels[ch-1]=row
    row=validate_snapshot("rgb",dict(version=2,channels=channels,groups=[None]*8,
        host={"kind":"none"},reactive_slots=[""]*8,audio_capture=False))["channels"][ch-1]
    mode=row["mode"]
    if mode=="off":return ["OFF "+str(ch)]
    if mode=="solid":commands=[f"LED {ch} "+" ".join(map(str,row["rgb"]))]
    elif mode=="rainbow":commands=[f"RAINBOW {ch}"]
    elif mode=="native":
        e=row["effect"]
        commands=[make_fx_set(ch,e["mode"],e["primary"],e["secondary"],e["speed"],e["brightness"],e["direction"])]
    elif mode=="reactive":commands=[make_set(ReactiveScene(channel=ch,**row["effect"]))]
    elif mode=="audio":
        e=row["effect"]
        commands=["AUDIOCFG SET "+" ".join(map(str,[ch,e["style"],e["gain"],e["brightness"],*e["primary"],*e["secondary"]]))]
    else:raise ValueError("Спочатку зупини групу або зовнішній потік ARGB")
    commands.append(f"BRIGHT {ch} {row['brightness']}")
    return commands


def fan_plan(current,desired,targets,wire):
    """Only cooling policy, not GPIO/TACH/critical limits or calibration."""
    now=validate_snapshot("fan",current);want=validate_snapshot("fan",desired)
    merged=copy.deepcopy(now);ops=[]
    for ch in targets:
        old,new=now["channels"][ch-1],want["channels"][ch-1]
        if old is None or new is None:raise ValueError(f"У профілі немає FAN {ch:02d}")
        cfg=wire.values["config",ch]
        gains_changed=new["gains"] is not None and new["gains"]!=old["gains"]
        if (new["pid"] or new["mode"]=="rpm" or gains_changed) and (cfg["type"]!=3 or not cfg["calibrated"]):
            raise ValueError(f"FAN {ch:02d}: PID/RPM потребує TACH і калібрування")
        if new["gains"] is not None and old["gains"] is None:raise ValueError("Потрібна прошивка з PIDGAINS")
        for key,cmd in (("curve","CURVE"),("curve2","CURVE2")):
            if old[key]!=new[key]:
                ops.append((make_curve_command(ch,new[key]).replace("CURVE ",cmd+" ",1),"OK CURVE_SAVED"))
        if new["gains"] is not None and old["gains"]!=new["gains"]:
            ops.append((f"PIDGAINS {ch} "+" ".join(map(str,new["gains"])),"OK PIDGAINS_SAVED"))
        for key,cmd in (("pid","PID"),("dual","DUAL")):
            if old[key]!=new[key]:ops.append((f"{cmd} {ch} {int(new[key])}","OK CONFIG"))
        merged["channels"][ch-1]=copy.deepcopy(new)
        if new["gains"] is None:merged["channels"][ch-1]["gains"]=old["gains"]
    if want["assist"] is not None:
        if now["assist"] is None:raise ValueError("Потрібна прошивка з ASSIST")
        new=copy.deepcopy(want["assist"])
        for key in ("roles","sources"):
            for ch in range(1,9):
                if ch not in targets:new[key][ch-1]=now["assist"][key][ch-1]
        if new!=now["assist"]:ops.append((make_assist_command(CoolingAssistConfig(**new)),"OK ASSIST_SAVED"))
        merged["assist"]=new
    merged["smoothing"]=want["smoothing"]
    # Mode commands last, after all persistent curve/config writes.
    for ch in targets:
        new=merged["channels"][ch-1];old=now["channels"][ch-1]
        mode=new["mode"]
        if (mode,new["manual_pwm"],new["target"])==(old["mode"],old["manual_pwm"],old["target"]):continue
        cmd=f"AUTO {ch}" if mode=="auto" else f"FAN {ch} {new['manual_pwm']}" if mode=="manual" else f"RPM {ch} {new['target']}"
        ops.append((cmd,"OK RPM" if mode=="rpm" else "OK"))
    return ops,merged


def rgb_plan(current,desired,targets,cap):
    now=validate_snapshot("rgb",current);want=validate_snapshot("rgb",desired)
    merged=copy.deepcopy(now);ops=[];mask=sum(1<<(ch-1) for ch in targets)
    for ch in targets:
        if not want["channels"][ch-1]:raise ValueError(f"У профілі немає ARGB {ch:02d}")
        merged["channels"][ch-1]=copy.deepcopy(want["channels"][ch-1])
        merged["reactive_slots"][ch-1]=want["reactive_slots"][ch-1]
    if want["host"]["kind"]=="unmanaged":raise ValueError("Невідомий зовнішній потік неможливо відновити з профілю")
    if any(ch not in targets for ch in want["host"].get("channels",[])):
        raise ValueError("Профіль потоку містить приховані або недоступні канали")
    merged["host"]=copy.deepcopy(want["host"])
    merged["audio_capture"]=want["audio_capture"]
    changed=[]
    for i,(old,new) in enumerate(zip(now["groups"],want["groups"]),1):
        old_members=sum(1<<(ch-1) for ch in old["config"]["channels"]) if old else 0
        new_members=sum(1<<(ch-1) for ch in new["config"]["channels"]) if new else 0
        if not (old_members|new_members)&mask:continue
        if old==new:continue
        if (old_members|new_members)&~mask:
            raise ValueError(f"Група ARGB {i} містить приховані або недоступні канали")
        if not cap.get("groups"):raise ValueError("Потрібна прошивка з FXGROUP")
        if new and new["config"]["layout"]>cap.get("group_layout_max",7):
            raise ValueError("Потрібна прошивка з FXLAYOUT")
        if new and new["config"]["mode"]>cap.get("fxmax",18):
            raise ValueError("Потрібна прошивка з новішим FXMAX")
        changed.append((i,old,new))
        merged["groups"][i-1]=copy.deepcopy(new)
    # Disable old boot memberships before starting different groups.
    for i,old,new in changed:
        if old and old["config"]["channels"] and old["config"]["boot"]:
            ops.append((f"FXGROUP SAVE {i} 0","OK FXGROUP"))
        if old and old["active"]:ops.append((f"FXGROUP STOP {i}","OK FXGROUP"))
    for i,old,new in changed:
        if not new or not new["config"]["channels"]:
            # Empty slots have no SET command. Preserve dormant firmware data,
            # but disable boot and activity; retain it as an inactive draft.
            if old and old["config"]["channels"]:
                dormant=copy.deepcopy(old);dormant["active"]=0;dormant["config"]["boot"]=False
                dormant["name"]=new["name"] if new else old["name"]
                merged["groups"][i-1]=dormant
            continue
        g=new["config"]
        xy=new.get("geometry",[[0,0] for _ in range(8)])
        pos=[[*p,a] for p,a in zip(xy,new["angles"])]
        ops.append((group_command(i,g,pos,mask),"OK FXGROUP"))
        ops.append((f"FXGROUP SAVE {i} {int(g['boot'])}","OK FXGROUP"))
        if not new["active"]:ops.append((f"FXGROUP STOP {i}","OK FXGROUP"))
    save=set()
    for ch in targets:
        row=merged["channels"][ch-1];old=now["channels"][ch-1];mode=row["mode"]
        # A group SET may light members that the target profile individually
        # overrides; reapply those zones even if the old scene matched.
        touched=any(new and ch in new["config"]["channels"] for _,_,new in changed)
        if mode!="group" and (row!=old or touched or old["mode"]=="external"):
            b=row["brightness"]
            if mode=="off":
                ops.extend([(f"OFF {ch}","OK"),(f"BRIGHT {ch} {b}","OK")])
            elif mode=="solid":
                ops.extend([(f"LED {ch} "+" ".join(map(str,row["rgb"])),"OK"),(f"BRIGHT {ch} {b}","OK")])
            elif mode=="rainbow":
                ops.extend([(f"RAINBOW {ch}","OK"),(f"BRIGHT {ch} {b}","OK")])
            elif mode=="native":
                if not cap.get("fx") or row["effect"]["mode"]>cap.get("fxmax",0):raise ValueError("Ефект FX не підтримується")
                e=row["effect"]
                ops.extend([(make_fx_set(ch,e["mode"],e["primary"],e["secondary"],e["speed"],e["brightness"],e["direction"]),"OK FX"),
                            (f"FX BOOT {ch} {int(e['boot'])}","OK FX")]);save.add("FX")
            elif mode=="reactive":
                if not cap.get("rfx"):raise ValueError("Потрібна прошивка з RFX")
                e=row["effect"]
                ops.extend([(make_set(ReactiveScene(channel=ch,**e)),"OK RFX"),
                            (f"RFX BOOT {ch} {int(e['boot'])}","OK RFX")]);save.add("RFX")
            elif mode=="audio":
                if not cap.get("audio"):raise ValueError("Потрібна прошивка з AUDIO")
                e=row["effect"];args=[ch,e["style"],e["gain"],e["brightness"],*e["primary"],*e["secondary"]]
                ops.extend([("AUDIOCFG SET "+" ".join(map(str,args)),"OK AUDIOCFG"),
                            (f"AUDIOCFG BOOT {ch} {int(e['boot'])}","OK AUDIOCFG")]);save.add("AUDIOCFG")
        if mode in ("native","reactive","audio") and row!=old and row["brightness"]!=row["effect"]["brightness"]:
            ops.append((f"BRIGHT {ch} {row['brightness']}","OK"))
        temp=row.get("temperature")
        if temp is not None and temp!=old.get("temperature"):
            if not cap.get("temperature"):raise ValueError("Потрібна прошивка з TARGB")
            c=ZoneTemperatureConfig.from_dict(temp["config"])
            if c.brightness>128 and not cap.get("temp_full"):raise ValueError("Потрібна нова прошивка TARGB")
            ops.extend([(f"TARGB BEGIN {ch}","OK TARGB_BEGIN"),
                        ("TARGB SOURCE "+encode_value(c.source,95),"OK TARGB_SOURCE")])
            ops.extend(("TARGB GROUP "+encode_value(ident,95),"OK TARGB_GROUP") for ident in c.group_ids)
            ops.extend([(f"TARGB RANGE {c.low_c} {c.high_c} {c.brightness}","OK TARGB_RANGE"),("TARGB COMMIT","OK TARGB_SAVED")])
            if temp["palette"] is not None:
                if not cap.get("palette"):raise ValueError("Потрібна прошивка з TPAL")
                ops.append((make_palette_command(ch,tuple(tuple(p) for p in temp["palette"])),"OK TPAL_SAVED"))
    for prefix in sorted(save):ops.append((prefix+" SAVE","OK "+prefix+"_SAVED"))
    return ops,validate_snapshot("rgb",merged)


def profile_matches(kind,expected,actual,targets):
    want=validate_snapshot(kind,expected);got=validate_snapshot(kind,actual)
    for ch in targets:
        a,b=want["channels"][ch-1],got["channels"][ch-1]
        if a is None or b is None:return False
        if kind=="rgb":
            a=copy.deepcopy(a);b=copy.deepcopy(b)
            # External frame brightness belongs to the external renderer, not
            # the ESP's stored strip brightness. Verify owner + active mode.
            if a["mode"]=="external" and b["mode"]=="external":
                a.pop("brightness",None);b.pop("brightness",None)
            if "temperature" not in a:b.pop("temperature",None)
        if a!=b:return False
    if kind=="fan":return want["assist"]==got["assist"] and want["smoothing"]==got["smoothing"]
    for a,b in zip(want["groups"],got["groups"]):
        if a and not a["config"]["channels"] and b and not b["active"] and not b["config"]["boot"]:continue
        if a!=b:return False
    expected_host=copy.deepcopy(want["host"])
    actual_host=copy.deepcopy(got["host"])
    if "channels" not in expected_host:actual_host.pop("channels",None)
    return expected_host==actual_host and want["reactive_slots"]==got["reactive_slots"] and want["audio_capture"]==got["audio_capture"]
