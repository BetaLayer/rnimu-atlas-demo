import unittest
import math
import site_map

CAM=(120.5,4.0)
AIM=(120.5,11.0)

def sample(i,x,*,actor=None,family=None,status='verified',level='2',z=4.0):
    return {'id':str(i),'status':status,'verified_level':level,'level':level,
            'contributor_hash':actor or str(i),'family':family or str(i),
            'verified_x':x,'verified_z':z,'verified_target_x':AIM[0],'verified_target_z':AIM[1],'quality':1.}

def front(rows):
    return next(c for c in site_map.coverage('2',rows)['cells'] if c['id']=='mural-2')

class Coverage(unittest.TestCase):
    def test_all_stations_physically_on_their_layer(self):

        layers=site_map.get_map()['layers']
        assert [l['id'] for l in layers]==['outside','1','2','3','4']
        for l in layers:
            for c in site_map.coverage(l['id'],[])['cells']:
                assert site_map.position_allowed(l['id'],c['x'],c['z'])
                assert math.hypot(c['target_x']-c['x'],c['target_z']-c['z'])>.5
        assert site_map.position_allowed('2',*CAM)
        assert not site_map.position_allowed('2',50,40) # open courtyard
        assert not site_map.position_allowed('outside',17,12)
        assert site_map.position_allowed('outside',50,40)

    def test_independent_angles_reduce_priority(self):
        rows=[sample(i,x) for i,x in enumerate((118,120.5,123),1)]
        a,b,c=front([]),front(rows[:1]),front(rows)
        assert a['state']=='needed' and b['state']=='partial' and c['state']=='covered'
        assert a['priority']>b['priority']>c['priority'] and c['angular_spread_deg']>15

    def test_claims_wrong_floor_and_reverse_view_never_cover(self):
        b=front([])
        for status in ('unverified','review','duplicate','rejected'):
            assert front([sample(1,120.5,status=status)])==b
        assert front([sample(1,120.5,level='3')])==b
        reversed_ray=sample(1,120.5); reversed_ray['verified_target_z']=-10
        assert front([reversed_ray])==b
        adopted=sample(2,120.5);adopted['level']='3'
        assert front([adopted])['count']==1

    def test_duplicate_families_members_and_single_optical_centre(self):
        cases=[[sample(i,x,actor='same') for i,x in enumerate((118,120.5,123))],
               [sample(i,x,family='copy') for i,x in enumerate((118,120.5,123))],
               [sample(i,120.5) for i in range(50)]]
        for rows in cases:assert front(rows)['count']==1 and front(rows)['state']=='partial'

    def test_sparse_floor_without_known_photos_is_prioritized(self):
        cells=site_map.coverage('outside',[])['cells']
        assert any(c['priority']==1 for c in cells)
        assert any(c['archive_evidence'] and c['priority']<1 and c['count']==0 for c in cells)
