"""Pure snapshot/plan regressions; no Qt dependency or hardware access."""
import unittest
from pc_app.profile_state import Readbacks, validate_snapshot, snapshot_fan, fan_plan, rgb_plan, snapshot_rgb, profile_matches
from pc_app.case_layout import default_group

class ProfileStateTests(unittest.TestCase):
    def fan(self):
        w=Readbacks()
        w.feed("CH 1 FAN=50% RPM=1200 TEMP=450 MODE=manual SENSOR=ok TYPE=3 FAULT=0 FAILSAFE=none")
        w.feed("CONFIG 1 TYPE=3 PPR=2 CRIT=90 STALL=200 PID=0 DUAL=0 CALIBRATED=1")
        w.feed("CURVE 1 25 25 35 35 50 55 65 80 80 100")
        w.feed("CURVE2 1 25 25 35 35 50 55 65 80 80 100")
        w.feed("PIDGAINS CH=1 KP=20 KI=4 KD=0")
        local={1:dict(source="cpu",source2="gpu",group_ids=[],weights={}),"smoothing":True}
        return w,snapshot_fan(w,[1],local,True,False)

    def test_cooling_snapshot_and_commands(self):
        import copy
        w,base=self.fan()
        desired=copy.deepcopy(base)
        desired["channels"][0].update(pid=True,dual=True,gains=[25,5,1],mode="rpm",target=1500,manual_pwm=None)
        desired["channels"][0]["curve"][0]=[20,20]
        ops,merged=fan_plan(base,desired,[1],w)
        self.assertIn(("PIDGAINS 1 25 5 1","OK PIDGAINS_SAVED"),ops)
        self.assertIn(("DUAL 1 1","OK CONFIG"),ops)
        self.assertEqual(ops[-1],("RPM 1 1500","OK RPM"))
        self.assertTrue(profile_matches("fan",desired,merged,[1]))
        self.assertFalse(any("CRIT" in cmd or "TYPE" in cmd for cmd,_ in ops))

    def test_manual_failsafe_cannot_be_saved_as_requested_pwm(self):
        w,base=self.fan()
        w.feed("CH 1 FAN=100% RPM=1200 TEMP=450 MODE=manual SENSOR=stale TYPE=3 FAULT=0 FAILSAFE=sensor")
        with self.assertRaises(ValueError):
            snapshot_fan(w,[1],{1:dict(source="cpu",source2="gpu",group_ids=[],weights={}),"smoothing":True},True,False)

    def test_rgb_native_reactive_audio_and_group(self):
        import copy
        w=Readbacks()
        w.feed("ARGBZONE CH=1 MODE=1 BRIGHT=64 LEDS=24 GROUP=0 RGB=20,30,40")
        w.feed("ARGBZONE CH=2 MODE=1 BRIGHT=64 LEDS=24 GROUP=0 RGB=0,0,0")
        now=snapshot_rgb(w,[1,2],{"kind":"none"},[""]*8,False,["G"]*8,False,False,False)
        desired=copy.deepcopy(now)
        desired["channels"][0]={"mode":"native","brightness":80,"effect":dict(mode=3,primary=[1,2,3],secondary=[4,5,6],speed=4,brightness=80,direction=1,boot=True)}
        desired["channels"][1]={"mode":"audio","brightness":100,"effect":dict(style=2,gain=80,brightness=100,primary=[10,20,30],secondary=[40,50,60],boot=True)}
        ops,merged=rgb_plan(now,desired,[1,2],dict(fx=True,fxmax=18,audio=True))
        self.assertIn(("FX SET 1 3 1 2 3 4 5 6 4 80 1","OK FX"),ops)
        self.assertIn(("AUDIOCFG SET 2 2 80 100 10 20 30 40 50 60","OK AUDIOCFG"),ops)
        self.assertTrue(profile_matches("rgb",desired,merged,[1,2]))
        group=default_group();group["channels"]=[2,1]
        group["mode"]=4;group["boot"]=True
        desired["groups"][0]=dict(name="Контур",config=group,angles=[0]*8,active=3)
        desired["channels"][0]={"mode":"group","brightness":64,"group":1}
        desired["channels"][1]={"mode":"group","brightness":64,"group":1}
        ops,_=rgb_plan(now,desired,[1,2],dict(groups=True))
        self.assertTrue(ops[0][0].startswith("FXGROUP SET 1 0"))
        self.assertIn(("FXGROUP SAVE 1 1","OK FXGROUP"),ops)
        with self.assertRaises(ValueError):rgb_plan(now,desired,[1],dict(groups=True))

    def test_spatial_profile_preserves_wire_geometry_and_requires_capability(self):
        import copy
        from pc_app.case_layout import loads
        w=Readbacks()
        w.feed("ARGBZONE CH=1 MODE=1 BRIGHT=64 LEDS=24 GROUP=0 RGB=20,30,40")
        now=snapshot_rgb(w,[1],{"kind":"none"},[""]*8,False,["G"]*8,False,False,False)
        desired=copy.deepcopy(now)
        group=default_group()
        group.update(channels=[1],layout=15,mode=2)
        xy=[p[:2] for p in loads("")["positions"]]
        desired["groups"][0]=dict(name="Радіальна хвиля",config=group,angles=[0]*8,geometry=xy,active=1)
        desired["channels"][0]={"mode":"group","brightness":64,"group":1}
        with self.assertRaises(ValueError):rgb_plan(now,desired,[1],dict(groups=True))
        ops,merged=rgb_plan(now,desired,[1],dict(groups=True,group_layout_max=18))
        self.assertEqual(list(map(int,ops[0][0].split()[-16:])),[v for p in xy for v in p])
        self.assertTrue(profile_matches("rgb",desired,merged,[1]))
        wire="FXGROUP ID=1 ACTIVE=1 BOOT=0 LAYOUT=15 GAP=0 REVERSE=0 MODE=2 SPEED=3 BRIGHT=64 DIR=0 R1=20,160,255 R2=255,50,140 CHANNELS=1 ANGLES=0,0,0,0,0,0,0,0"
        w.feed(wire)
        self.assertNotIn(("group",1),w.values)
        w.feed(wire+" XY="+",".join(str(v) for p in xy for v in p))
        self.assertEqual(w.values["group",1]["geometry"],xy)

    def test_new_group_pattern_requires_firmware_fxmax(self):
        import copy
        w=Readbacks()
        w.feed("ARGBZONE CH=1 MODE=1 BRIGHT=64 LEDS=24 GROUP=0 RGB=20,30,40")
        now=snapshot_rgb(w,[1],{"kind":"none"},[""]*8,False,["G"]*8,False,False,False)
        want=copy.deepcopy(now)
        group=default_group();group.update(channels=[1],mode=30)
        want["groups"][0]=dict(name="Interference",config=group,angles=[0]*8,active=1)
        want["channels"][0]={"mode":"group","brightness":64,"group":1}
        with self.assertRaises(ValueError):rgb_plan(now,want,[1],dict(groups=True,fxmax=18))
        ops,merged=rgb_plan(now,want,[1],dict(groups=True,fxmax=30))
        self.assertTrue(ops[0][0].startswith("FXGROUP SET 1 "))
        self.assertTrue(profile_matches("rgb",want,merged,[1]))

    def test_no_inferred_solid_color_or_missing_channel(self):
        w=Readbacks();w.feed("ARGBZONE CH=1 MODE=1 BRIGHT=64 LEDS=24")
        with self.assertRaises(ValueError):
            snapshot_rgb(w,[1],{"kind":"none"},[""]*8,False,["G"]*8,False,False,False)
        w,now=self.fan()
        with self.assertRaises(ValueError):fan_plan(now,now,[2],w)

if __name__=="__main__":
    unittest.main()
