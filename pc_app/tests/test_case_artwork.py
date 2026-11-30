"""Physical artwork invariants, independent of Qt and USB."""
import unittest
from pc_app.case_artwork import build_artwork, vertices, visible_faces


class CaseArtworkTests(unittest.TestCase):
    def test_reference_components_and_cpu(self):
        dims=(450,210,450);cpu=(100,204,205)
        shell,parts=build_artwork(dims,cpu,False)
        roles={part.role for part in parts}
        self.assertTrue({"board","ram","cpu","gpu","psu","metal","heatsink","port","slot"}<=roles)
        board=next(p for p in parts if p.role=="board")
        self.assertEqual(board.high[0]-board.low[0],244)
        self.assertEqual(board.high[2]-board.low[2],244)
        self.assertEqual(board.high[1]-board.low[1],2)
        shell2,cooler=build_artwork(dims,cpu,True)
        self.assertEqual(shell,shell2)
        self.assertEqual(cooler[:len(parts)],parts)
        self.assertGreater(len(cooler),len(parts))

    def test_parts_bounded_for_small_and_large_enclosures(self):
        for dims in ((160,160,160),(264,160,294),(390,160,350),
                     (450,210,450),(600,350,700),(1000,1000,1000)):
            cpu=(min(100,dims[0]//2),dims[1]-6,min(205,dims[2]//2))
            for cooler in (False,True):
                shell,hardware=build_artwork(dims,cpu,cooler)
                self.assertGreaterEqual(len(shell),14)
                for part in shell+hardware:
                    self.assertTrue(all(0<=a<b<=d for a,b,d in zip(part.low,part.high,dims)))
                    self.assertEqual(len(set(vertices(part))),8)
                if dims[0]<264 or dims[2]<294:self.assertEqual(hardware,[])

    def test_faces_for_orthogonal_and_iso_views(self):
        for direction,expected in (((1,-1,1),3),((1,0,0),1),((0,-1,0),1),((0,0,1),1)):
            faces=visible_faces(direction)
            self.assertEqual(len(faces),expected)
            for axis,sign,indices in faces:
                self.assertEqual(len(set(indices)),4)
                self.assertGreater(sign*direction[axis],0)
                self.assertTrue(all(bool(i&(1<<axis))==(sign>0) for i in indices))
