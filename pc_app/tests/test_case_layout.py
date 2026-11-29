import unittest
from pc_app.case_layout import loads,dumps,group_command,parse_group,preview_group
class CaseLayoutTests(unittest.TestCase):
    def test_order_angles_and_preview(self):
        d=loads("");g=d["groups"][0];g["channels"]=[3,1,5];g["reverse"]=1;g["gap"]=4
        d["positions"][2][2]=90
        self.assertEqual(loads(dumps(d)),d)
        cmd=group_command(1,g,d["positions"]).split()
        self.assertEqual(cmd[-11:-8],["3","1","5"])
        self.assertEqual(cmd[-6],"90")
        self.assertEqual(set(preview_group(g,d["positions"],[12]*8,1.0)),{3,1,5})
        with self.assertRaises(ValueError):group_command(1,g,d["positions"],1)
    def test_duplicate_and_bad_rotation_rejected(self):
        d=loads("");d["groups"][0]["channels"]=[1,1]
        with self.assertRaises(ValueError):dumps(d)
        d=loads("");d["positions"][0][2]=360
        with self.assertRaises(ValueError):dumps(d)
    def test_readback(self):
        r=parse_group("FXGROUP ID=1 ACTIVE=3 BOOT=1 LAYOUT=0 GAP=0 REVERSE=0 MODE=5 SPEED=3 BRIGHT=64 DIR=0 R1=20,160,255 R2=255,50,140 CHANNELS=2,1 ANGLES=0,90,0,0,0,0,0,0")
        self.assertEqual(r[1]["channels"],[2,1])
        self.assertEqual(r[2][1],90)
