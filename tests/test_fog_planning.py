import unittest
from unittest.mock import patch
from types import SimpleNamespace
from game import visibility, waters
from game.field import Field


class SightTests(unittest.TestCase):
    def setUp(self):
        self.land={i:dict(id=i,house=h,units={"militia":200+i}) for i,h in enumerate(
            ["Dusk","Neutral","Rowan","Rowan","Fen","Rowan"])}
        self.graph={i:{j for j in self.land if abs(i-j)==1} for i in self.land}
        self.wars=[dict(sides=[["Dusk","Fen"],["Rowan"]])]
        self.attack=dict(owner_house="Rowan",current_province_id=3,route=[3,2,1,0],
                         route_step=0,attack=True,destination_province_id=0,target_house="Dusk")

    def info(self,*more):
        return visibility.Intelligence(self.land,self.graph,[self.attack,*more],{0:10},self.wars)

    def test_same_sight_and_hidden_garrison(self):
        info=self.info()
        self.assertEqual(info.view("Dusk"),visibility.sight({"Dusk"},self.land,self.graph,
            {0:10},[{"owner":"Rowan","pid":3}],self.wars))
        self.assertEqual(list(info.orders("Dusk")),[])
        self.assertFalse(info.sees("Dusk",self.attack))
        p=self.land[3]
        estimate=info.town("Dusk",p)
        p["units"]={"militia":2000}
        self.assertEqual(estimate,info.town("Dusk",p))
        self.assertEqual(info.town("Rowan",p)["units"]["militia"],2000)
        self.assertNotIn(4,info.view("Dusk")[0])

    def test_allied_banners_and_no_permanent_exploration(self):
        self.land[4]["formations"]=[dict(owner_house="Fen",force={"militia":50})]
        info=self.info()
        self.assertTrue(info.sees("Dusk",self.attack))
        self.assertIs(info.town("Dusk",self.land[3]),self.land[3])
        self.land[4]["formations"]=[]
        self.assertFalse(self.info().sees("Dusk",self.attack))
        self.assertTrue(self.info(dict(owner_house="Fen",current_province_id=2)).sees("Dusk",self.attack))
        self.assertFalse(self.info(dict(owner_house="Fen",current_province_id=2,loose=True)).sees("Dusk",self.attack))

    def test_foreign_paths_and_cargo(self):
        info=self.info()
        wagons=[dict(sender="Rowan",path=[3,2,1,0],step=0),
                dict(owner="Fen",path=[1,2,3],step=0),
                dict(sender="Dusk",path=[3,4,5],step=0)]
        self.assertEqual(list(info.cargo("Dusk",wagons)),wagons[1:])
        self.assertEqual(info.traffic("Dusk",wagons),{2:1,4:1,5:1})
        m=dict(owner_house="Rowan",current_province_id=1,route=[1,2,3])
        self.assertEqual(visibility.army_path(m,*info.view("Dusk")),[1])
        self.assertEqual(visibility.army_path(m,*info.view("Rowan")),[1,2,3])

    def test_hidden_raider_still_intercepts(self):
        f=Field()
        f.borders={frozenset((3,4)):[dict(owner="Rowan",pid=3)]}
        f.garrisons=self.land
        f._sight={"Dusk":{0,1}}
        f.relation=lambda a,b:"war"
        f.power=lambda a:50
        f.risks={}
        f.crossing_power={}
        self.assertEqual(f.known_risk(3,4,"Dusk"),0)
        self.assertEqual(f.crossing(3,4,"Dusk")[1],1)

    def test_sea_route_only_learns_charted_or_encountered_blockades(self):
        coast=SimpleNamespace(state={},_intel=self.info())
        with patch.object(waters,"guards",return_value={10:["Rowan"],12:["Rowan"],13:["Rowan"]}):
            self.assertEqual(set(waters.known_guards(coast,"Dusk")),{10})
            self.assertEqual(set(waters.known_guards(coast,"Dusk",0,[11,12])),{10,12})
