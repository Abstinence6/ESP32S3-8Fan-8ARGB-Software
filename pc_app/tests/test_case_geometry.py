import unittest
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
            for size in [80,92,120,140]:
                m.mount(1,plane,size);m.move(1,[-300,900,5000],size)
                for vertex in m.fan_box(1,size):self.assertTrue(all(0<=v<=d for v,d in zip(vertex,m.dimensions)))
                for view in VIEWS:self.assertGreaterEqual(len(hull([project(view,p) for p in m.fan_box(1,size)])),4)
                self.assertTrue(40<=m.legacy_xy(1)[0]<=515 and 40<=m.legacy_xy(1)[1]<=453)
        m.resize([600,250,520],SIZES)
        self.assertEqual(m.dimensions,(600,250,520))

    def test_airflow_and_ring(self):
        m=CaseGeometry.load('',LEGACY,SIZES)
        for plane,(axis,sign) in PLANES.items():
            m.mount(1,plane,120);m.airflow(1,'in');self.assertEqual(m.air_vector(1)[axis],-sign)
            m.airflow(1,'out');self.assertEqual(m.air_vector(1)[axis],sign)
            for view in VIEWS:
                p=m.ring_point(1,view,45,0);q=m.ring_point(1,view,45,3.141592653589793)
                self.assertAlmostEqual(sum((a-b)**2 for a,b in zip(p,q))**.5,90)
