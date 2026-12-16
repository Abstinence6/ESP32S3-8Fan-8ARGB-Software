import unittest
from pc_app.case_layout import loads,dumps,group_command,parse_group,preview_group
class CaseLayoutTests(unittest.TestCase):
    def test_fan_sizes_include_92_and_100_mm_and_reject_unlisted_sizes(self):
        from pc_app.case_layout import FAN_SIZES_MM, load_fan_sizes
        import json

        class Settings:
            def __init__(self, sizes):
                self.sizes = sizes

            def value(self, key, default):
                return json.dumps(self.sizes) if key == "caseFanSizesV1" else default

        sizes = [80, 92, 100, 120, 140, 92, 100, 120]
        self.assertEqual(FAN_SIZES_MM, (80, 92, 100, 120, 140))
        self.assertEqual(load_fan_sizes(Settings(sizes)), sizes)
        self.assertEqual(load_fan_sizes(Settings([101] + sizes[1:])), [120] * 8)

    def test_order_angles_and_preview(self):
        d=loads("");g=d["groups"][0];g["channels"]=[3,1,5];g["reverse"]=1;g["gap"]=4
        d["positions"][2][2]=90
        self.assertEqual(loads(dumps(d)),d)
        cmd=group_command(1,g,d["positions"]).split()
        self.assertEqual(cmd[-11:-8],["3","1","5"])
        self.assertEqual(cmd[-6],"90")
        self.assertEqual(set(preview_group(g,d["positions"],[12]*8,1.0)),{3,1,5})
        with self.assertRaises(ValueError):group_command(1,g,d["positions"],1)
    def test_sequential_layout_uses_contiguous_pixel_positions(self):
        from pc_app.case_layout import LAYOUTS
        from pc_app.argb_effects import render_effect
        self.assertEqual(LAYOUTS[0], "Послідовно")
        self.assertEqual(LAYOUTS[3], "По кільцях")
        d = loads("")
        g = d["groups"][0]
        g.update(channels=[6, 3, 7], layout=0, mode=1, bright=255,
                 gap=3, reverse=4, primary=[0, 10, 50], secondary=[255, 200, 0])
        d["positions"][5][2] = 90
        counts = [12, 12, 24, 12, 12, 12, 36, 12]
        seconds = 1.0
        pixels = preview_group(g, d["positions"], counts, seconds)
        total = 12 + 24 + 36 + 6
        raw = render_effect("Gradient", total, seconds, tuple(g["primary"]),
                            tuple(g["secondary"]), 255, g["speed"]/5, virtual=True)
        indices = {6: [(i + 3) % 12 for i in range(12)],
                   3: [15 + 23 - 2*i for i in range(12)],
                   7: [42 + 3*i for i in range(12)]}
        for channel, positions in indices.items():
            self.assertEqual(pixels[channel],
                             [tuple(raw[3*p:3*p+3]) for p in positions])
        g["direction"] = 1
        flipped = preview_group(g, d["positions"], counts, seconds)
        for channel, positions in indices.items():
            self.assertEqual(flipped[channel],
                             [tuple(raw[3*(total-1-p):3*(total-p)]) for p in positions])
        self.assertEqual(group_command(2, g, d["positions"]).split()[3], "0")

    def test_v28_perimeter_and_legacy_migration(self):
        from pc_app.case_layout import CASE_W, CASE_H, FAN_SIZE, clamp_position
        d=loads("")
        self.assertEqual(d["version"],2)
        self.assertEqual((CASE_W, CASE_H),(555,493))
        self.assertEqual(FAN_SIZE,120)
        self.assertEqual(d["positions"][0],[400,40,0])
        for a,b in ((0,1),(1,5),(2,3),(3,4)):
            p,q=d['positions'][a],d['positions'][b]
            self.assertGreaterEqual(max(abs(p[0]-q[0]),abs(p[1]-q[1])),FAN_SIZE)
        self.assertEqual(clamp_position(-10,999),(40,453))
        legacy=dict(version=1,positions=[[320,200,90] for _ in range(8)],groups=d["groups"])
        legacy["groups"][0]["channels"]=[6,3,7]
        import json
        migrated=loads(json.dumps(legacy))
        self.assertEqual(migrated["positions"][0],[278,246,90])
        self.assertEqual(migrated["groups"][0]["channels"],[6,3,7])
        self.assertEqual(loads(dumps(migrated)),migrated)

    def test_duplicate_and_bad_rotation_rejected(self):
        d=loads("");d["groups"][0]["channels"]=[1,1]
        with self.assertRaises(ValueError):dumps(d)
        d=loads("");d["positions"][0][2]=360
        with self.assertRaises(ValueError):dumps(d)
    def test_readback(self):
        r=parse_group("FXGROUP ID=1 ACTIVE=3 BOOT=1 LAYOUT=0 GAP=0 REVERSE=0 MODE=5 SPEED=3 BRIGHT=64 DIR=0 R1=20,160,255 R2=255,50,140 CHANNELS=2,1 ANGLES=0,90,0,0,0,0,0,0")
        self.assertEqual(r[1]["channels"],[2,1])
        self.assertEqual(r[2][1],90)

    def test_spatial_geometry_order_and_readback(self):
        from pc_app.case_layout import spatial_led_index, parse_group_geometry
        d=loads("");g=d["groups"][0]
        g.update(channels=[1,2],layout=11,mode=1,bright=255,primary=[0,0,0],secondary=[255,0,0])
        d["positions"][0]=[100,200,0]
        d["positions"][1]=[400,200,0]
        before=preview_group(g,d["positions"],[12]*8,0)
        self.assertLess(before[1][0][0],before[2][0][0])
        self.assertGreater(before[1][3][0],before[1][9][0])
        g["channels"].reverse()
        self.assertEqual(before,preview_group(g,d["positions"],[12]*8,0))
        d["positions"][0][0]=200
        after=preview_group(g,d["positions"],[12]*8,0)
        self.assertGreater(after[1][0][0],before[1][0][0])
        self.assertEqual(after[2],before[2])
        d["positions"][0][2]=90
        self.assertEqual(after,preview_group(g,d["positions"],[12]*8,0))
        self.assertGreater(spatial_led_index(11,[200,200],3,12),spatial_led_index(11,[200,200],9,12))
        xy=[p[:2] for p in d["positions"]]
        cmd=group_command(1,g,d["positions"]).split()
        self.assertEqual(list(map(int,cmd[-16:])),[v for p in xy for v in p])
        line="FXGROUP ID=1 ACTIVE=3 BOOT=0 LAYOUT=11 GAP=0 REVERSE=0 MODE=1 SPEED=3 BRIGHT=255 DIR=0 R1=0,0,0 R2=255,0,0 CHANNELS=2,1 ANGLES=90,0,0,0,0,0,0,0"
        with self.assertRaises((ValueError,KeyError)):parse_group(line)
        line+=" XY="+",".join(str(v) for p in xy for v in p)
        self.assertEqual(parse_group_geometry(line),xy)
        self.assertEqual(parse_group(line)[1]["layout"],11)
        with self.assertRaises(ValueError):group_command(1,g,[[0,0,0]]*8)

    def test_extended_group_mappings_and_all_spatial_modes(self):
        d=loads("");g=d["groups"][0]
        g.update(channels=[1,2,3],mode=1,bright=255,primary=[0,0,0],secondary=[255,0,0])
        from pc_app.case_layout import FIRST_SPATIAL_3D
        for layout in range(8,FIRST_SPATIAL_3D):
            g["layout"]=layout
            frames=preview_group(g,d["positions"],[30]*8,2.0)
            self.assertEqual(set(frames),{1,2,3})
            self.assertTrue(all(len(row)==12 for row in frames.values()))
            if layout<11:
                self.assertTrue(all(len(set(row))==1 for row in frames.values()))

    def test_expanded_catalog_and_moving_fields(self):
        from pc_app.case_layout import GROUP_PRESETS, MAX_LAYOUT, MODES, spatial_index
        self.assertEqual((len(GROUP_PRESETS), MAX_LAYOUT, len(MODES)), (41,32,30))
        self.assertEqual(len({(l,m) for _,l,m in GROUP_PRESETS}), len(GROUP_PRESETS))
        d=loads("");g=d["groups"][0]
        g.update(channels=[1,2,3],bright=255,primary=[255,0,0],secondary=[0,0,255])
        for name,layout,mode in GROUP_PRESETS:
            with self.subTest(preset=name):
                g.update(layout=layout,mode=mode)
                frames=preview_group(g,d["positions"],[30]*8,1.6)
                self.assertEqual(set(frames),{1,2,3})
                self.assertTrue(all(len(row)==12 for row in frames.values()))
                self.assertLessEqual(len(group_command(1,g,d["positions"])),256)
        for layout in (23,24):
            g.update(layout=layout,mode=1)
            start=preview_group(g,d["positions"],[30]*8,0)
            moved=preview_group(g,d["positions"],[30]*8,10.24/3) # quarter-turn is 256 ticks
            self.assertNotEqual(start,moved)
            g["channels"].reverse()
            self.assertEqual(moved,preview_group(g,d["positions"],[30]*8,10.24/3))
            self.assertNotEqual(spatial_index(layout,100,200,1,0),spatial_index(layout,100,200,0,1))
