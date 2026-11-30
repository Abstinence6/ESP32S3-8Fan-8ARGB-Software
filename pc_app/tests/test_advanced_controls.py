import unittest
from pc_app.advanced_controls_protocol import validate_bands,resonance_command,parse_resonance,web_key_command,parse_web_status

class AdvancedControlsTests(unittest.TestCase):
    def test_resonance_bounds_and_readback(self):
        self.assertEqual(resonance_command(8,(900,1100,0,0)),"RESON 8 900 1100 0 0")
        self.assertEqual(parse_resonance("RESON CH=1 LOW1=900 HIGH1=1100 LOW2=0 HIGH2=0 READY=1"),(1,(900,1100,0,0),True))
        for bad in ((0,500,0,0),(900,1100,1100,1500),(50,60,0,0),(60,20001,0,0),(True,100,0,0)):
            with self.assertRaises(ValueError):validate_bands(bad)
        with self.assertRaises(ValueError):resonance_command(9,(0,0,0,0))
        with self.assertRaises(ValueError):parse_resonance("RESON CH=1 LOW1=0 HIGH1=0 LOW2=0 HIGH2=0 READY=2")

    def test_web_key_and_status(self):
        self.assertEqual(web_key_command("a"*32),"WEB KEY "+"a"*32)
        for bad in ("short","A"*32,"g"*32,"a"*31+" "):
            with self.assertRaises(ValueError):web_key_command(bad)
        self.assertEqual(parse_web_status("WEB READY=1 ENABLED=1 IP=192.168.1.80 PORT=8080"),(True,True,"192.168.1.80"))
        self.assertEqual(parse_web_status("WEB READY=1 ENABLED=0 IP=- PORT=8080"),(True,False,None))
        for line in ("WEB READY=1 ENABLED=1 IP=example.com PORT=8080","WEB READY=1 ENABLED=1 IP=1.2.3.4 PORT=80","WEB READY=0 ENABLED=1 IP=- PORT=8080"):
            with self.assertRaises(ValueError):parse_web_status(line)


    def test_pc_standby_policy(self):
        from pc_app.advanced_controls_protocol import pc_standby_command,parse_pc_standby
        self.assertEqual(pc_standby_command(3,30,60,3),"PCSTBY SET 3 30 60 3")
        for args in ((4,30,60,3),(2,14,60,3),(1,30,29,3),(2,30,60,0),(True,30,60,3)):
            with self.assertRaises(ValueError):pc_standby_command(*args)
        cfg,state=parse_pc_standby("PCSTBY MODE=3 TIMEOUT=30 COOLDOWN=60 TARGETS=3 READY=1 PLED=off PORT=quiet OFF=1 ARGB=1 FAN=1 PWM_MASK=0")
        self.assertEqual(cfg,(3,30,60,3))
        self.assertTrue(state["fan"]);self.assertEqual(state["pwm_mask"],0)
