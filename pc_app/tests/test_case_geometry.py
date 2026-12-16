import unittest
import json
import math
from pc_app.case_geometry import (
    CaseGeometry, DEFAULT_DIMENSIONS, PLANES, VIEWS, hull, project,
)
LEGACY = [(400,40,0),(275,40,0),(514,165,0),(514,290,0),(514,415,0),(150,40,0),(41,185,0),(278,453,0)]
SIZES = [120]*8


class TestGeometry(unittest.TestCase):
    def test_migration_and_mounts(self):
        m=CaseGeometry.load('',LEGACY,SIZES)
        self.assertEqual([m.fan(ch)['plane'] for ch in range(1,9)],['top','top','front','front','front','top','rear','bottom'])
        for ch in range(1,9):
            self.assertTrue(all(0<=v<=d for p in m.fan_box(ch,120) for v,d in zip(p,m.dimensions)))
        self.assertEqual(LEGACY[0],(400,40,0))

    def test_roundtrip_and_bad_records(self):
        m=CaseGeometry.load('',LEGACY,SIZES);m.mount(2,'tray',120);m.airflow(2,'out');m.move(2,[125,90,200],120)
        self.assertEqual(CaseGeometry.load(m.dumps(),LEGACY,SIZES).dumps(),m.dumps())
        self.assertEqual(CaseGeometry.load('[]',LEGACY,SIZES).dimensions,DEFAULT_DIMENSIONS)
        self.assertEqual(CaseGeometry.load('{"version":1}',LEGACY,SIZES).dimensions,DEFAULT_DIMENSIONS)
        with self.assertRaises(ValueError):CaseGeometry.loads('{"version":1}',SIZES)

    def test_projections_and_drag(self):
        m=CaseGeometry.load('',LEGACY,SIZES);m.mount(1,'front',120);m.move(1,[200,100,200],120)
        original=tuple(m.fan(1)['xyz']);self.assertEqual(original[0],437)
        m.drag(1,'front',original,20,-50,120)
        self.assertEqual(m.fan(1)['xyz'],[437,120,250])
        self.assertEqual(project('front',m.fan(1)['xyz']),(120,-250))
        self.assertEqual(m.drag(1,'iso',original,100,100,120),(437,120,250))
        m.drag(1,'front',original,5000,-5000,140)
        self.assertEqual(m.fan(1)['xyz'],[437,140,380])

    def test_geometry_stays_inside(self):
        m=CaseGeometry.load('',LEGACY,SIZES)
        for plane in PLANES:
            for size in [80,92,100,120,140]:
                m.mount(1,plane,size);m.move(1,[-300,900,5000],size)
                for vertex in m.fan_box(1,size):self.assertTrue(all(0<=v<=d for v,d in zip(vertex,m.dimensions)))
                for view in VIEWS:self.assertGreaterEqual(len(hull([project(view,p) for p in m.fan_box(1,size)])),4)
                self.assertTrue(40<=m.legacy_xy(1)[0]<=515 and 40<=m.legacy_xy(1)[1]<=453)
        m.resize([600,250,520],SIZES)
        self.assertEqual(m.dimensions,(600,250,520))

    def test_cpu_mount_matches_reference_board_after_case_resize(self):
        from pc_app.case_artwork import build_artwork, VINGA_ELEGANT_DIMENSIONS
        model=CaseGeometry.load('',LEGACY,SIZES)
        for dims in ((450,210,450),VINGA_ELEGANT_DIMENSIONS):
            model.resize(dims,SIZES)
            _,parts=build_artwork(dims)
            socket=next(p for p in parts if p.role=="cpu")
            x,y,z=model.cpu_center()
            self.assertEqual(z,(socket.low[2]+socket.high[2])/2)
            self.assertEqual(x,(socket.low[0]+socket.high[0])/2)
            model.mount(1,'free',120)
            model.mount(1,'cpu',120)
            self.assertEqual(model.fan(1)['xyz'][2],z)
            self.assertEqual(model.fan(1)['rotation'],[0,0,90])
            self.assertTrue(model.fits(model.fan_box(1,120)))

    def test_cpu_free_position_rotation_and_migration(self):
        model=CaseGeometry.load('',LEGACY,SIZES)
        legacy=json.loads(model.dumps())
        legacy['version']=1;legacy.pop('strips')
        for entry in legacy['fans']:entry.pop('rotation')
        migrated=CaseGeometry.loads(json.dumps(legacy),SIZES)
        self.assertEqual(migrated.fan(1)['plane'],'top')
        self.assertEqual(migrated.fan(1)['rotation'],[0,0,0])
        self.assertIsNone(migrated.strip(1))
        model.mount(1,'cpu',120)
        self.assertEqual(model.fan(1)['plane'],'cpu')
        model.move(1,[150,100,200],120)
        self.assertEqual(model.fan(1)['xyz'],[150,100,200])
        model.airflow(1,'out')
        model.rotate_fan(1,[0,0,90],120)
        for a,b in zip(model.air_vector(1),[1,0,0]):self.assertAlmostEqual(a,b)
        model.rotate_fan(1,[90,0,0],120)
        for a,b in zip(model.air_vector(1),[0,0,-1]):self.assertAlmostEqual(a,b)
        model.rotate_fan(1,[17,37,123],120)
        self.assertTrue(model.fits(model.fan_box(1,120)))
        for view in VIEWS:
            self.assertGreaterEqual(len(hull([project(view,p) for p in model.fan_box(1,120)])),4)
            p,q=(model.ring_point(1,view,45,a) for a in (0,math.pi))
            self.assertAlmostEqual(math.dist(p,q),90)
        model.move(1,[150,100,200],120)
        origin=tuple(model.fan(1)['xyz'])
        model.drag(1,'top',origin,20,5,120)
        self.assertEqual(model.fan(1)['xyz'][0],170)
        self.assertEqual(model.fan(1)['xyz'][2],200)
        self.assertEqual(CaseGeometry.loads(model.dumps(),SIZES).dumps(),model.dumps())
        with self.assertRaises(ValueError):model.rotate_fan(1,[0,0,360],120)
        model.mount(1,'rear',120)
        self.assertEqual(model.fan(1)['xyz'][0],13)

    def test_argb_bar_separate_from_fan_and_other_channels(self):
        model=CaseGeometry.load('',LEGACY,SIZES)
        original=dict(model.fan(3));original['xyz']=list(original['xyz'])
        model.set_strip(3,True)
        model.configure_strip(3,[273,18,7],[0,0,0])
        model.move_strip(3,[210,70,40])
        self.assertEqual(model.fan(3),original)
        self.assertIsNone(model.strip(2))
        self.assertEqual(model.argb_center(3),[210,70,40])
        self.assertEqual(model.legacy_xy(3)[0],round(40+210*475/450))
        p,q=(model.strip_point(3,'top',t) for t in (0,1))
        self.assertAlmostEqual(math.dist(p,q),273*.94)
        model.configure_strip(3,[273,18,7],[0,90,0])
        p,q=(model.strip_point(3,'side',t) for t in (0,1))
        self.assertAlmostEqual(abs(p[2]-q[2]),273*.94)
        self.assertTrue(model.fits(model.strip_box(3)))
        origin=tuple(model.strip(3)['xyz'])
        model.drag(3,'side',origin,15,-30,120,target='strip')
        self.assertEqual(model.fan(3),original)
        self.assertEqual(model.strip(3)['xyz'][0],origin[0]+15)
        self.assertEqual(model.strip(3)['xyz'][1],origin[1])
        model.set_strip(7,True)
        model.configure_strip(7,[811,11,4],[0,0,0])
        self.assertFalse(model.fits(model.strip_box(7)))
        self.assertEqual(model.strip(7)['size'],[811,12,5])
        model.resize([900,250,500],SIZES)
        self.assertTrue(model.fits(model.strip_box(7)))
        self.assertEqual(CaseGeometry.loads(model.dumps(),SIZES).dumps(),model.dumps())
        model.set_strip(3,False)
        self.assertIsNone(model.strip(3))
        self.assertIsNotNone(model.strip(7))
        self.assertEqual(model.argb_center(3),model.fan(3)['xyz'])

    def test_bar_lengths_vary_but_cross_section_is_fixed(self):
        model=CaseGeometry.load('',LEGACY,SIZES)
        for ch,length in ((1,90),(2,273),(3,811)):
            model.set_strip(ch,True)
            model.configure_strip(ch,[length,12,5],[0,0,0])
            self.assertEqual(model.strip(ch)['size'],[length,12,5])
        raw=json.loads(model.dumps())
        # Existing backups may contain independently chosen width/thickness.
        raw['strips'][0]['size']=[90,25,9]
        raw['strips'][1]['size']=[273,2,1]
        raw['strips'][1]['rotation']=[0,90,0]
        before=raw['strips'][2]['xyz']
        migrated=CaseGeometry.loads(json.dumps(raw),SIZES)
        self.assertEqual(migrated.strip(1)['size'],[90,12,5])
        self.assertEqual(migrated.strip(2)['size'],[273,12,5])
        self.assertEqual(migrated.strip(2)['rotation'],[0,90,0])
        self.assertEqual(migrated.strip(3)['size'],[811,12,5])
        self.assertEqual(migrated.strip(3)['xyz'],before)
        self.assertEqual(CaseGeometry.loads(migrated.dumps(),SIZES).dumps(),migrated.dumps())
        migrated.configure_strip(1,[150,44,30],[0,0,0])
        self.assertEqual(migrated.strip(1)['size'],[150,12,5])
        self.assertEqual(migrated.strip(2)['size'],[273,12,5])

    def test_invalid_extended_geometry(self):
        model=CaseGeometry.load('',LEGACY,SIZES);model.set_strip(1,True)
        old=model.dumps()
        for size in ([0,12,5],[1001,12,5],[200,12,101],[200,True,5]):
            with self.assertRaises(ValueError):model.configure_strip(1,size,[0,0,0])
        self.assertEqual(model.dumps(),old)
        for field,value in (('rotation',[0,0,-1]),('size',[200,0,1]),('xyz',[0,0,'10'])):
            raw=json.loads(old);raw['strips'][0][field]=value
            with self.assertRaises(ValueError):CaseGeometry.loads(json.dumps(raw),SIZES)

    def test_airflow_and_ring(self):
        m=CaseGeometry.load('',LEGACY,SIZES)
        for plane,(axis,sign) in PLANES.items():
            m.mount(1,plane,120);m.airflow(1,'in');self.assertEqual(m.air_vector(1)[axis],-sign)
            m.airflow(1,'out');self.assertEqual(m.air_vector(1)[axis],sign)
            for view in VIEWS:
                p=m.ring_point(1,view,45,0);q=m.ring_point(1,view,45,3.141592653589793)
                self.assertAlmostEqual(sum((a-b)**2 for a,b in zip(p,q))**.5,90)
