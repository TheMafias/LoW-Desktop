import unittest
from collections import Counter
from unittest.mock import patch

import test_seasons_and_wardens as kingdom
from game import deals, regional_market as market, roundtrip
from game.storage import db


class MarketTests(unittest.TestCase):
    setUp=kingdom.KingdomTests.setUp
    naval_towns=kingdom.KingdomTests.naval_towns
    url="/api/regional-market"

    def board(self):
        places={p["id"]:p for p in db.province_details.find() if not p.get("is_sea")}
        houses={h["name"]:h for h in db.houses.find()}
        return market.Board(0,places,houses,*deals.roads(places))

    def test_weighted_and_empty(self):
        self.assertIsNone(market.summary([])["year"])
        rows=[(1,dict(amount=100,gold=10)),(3,dict(amount=300,gold=6)),(20,dict(amount=400,gold=32))]
        self.assertEqual(market.summary(rows)["recent"],4)
        self.assertEqual(market.summary(rows)["year"],6)

    def test_listing_and_rollback(self):
        info=self.client.get(self.url).json
        data=dict(action="post",amount=100,price=7,side="buy",board=info["home"],town=info["towns"][0]["id"],
                  resource="Food",ttl=12,duration=10)
        r=self.client.post(self.url,data=data).json
        self.assertEqual(r["sales"],[])
        key=r["orders"][0]["_id"]
        self.assertEqual(self.client.post(self.url,data=dict(data,id=key,action="edit",duration=9)).status_code,400)
        self.assertTrue(db.board_orders.find_one({"_id":key}))
        self.assertFalse(self.client.post(self.url,data=dict(action="remove",id=key)).json["orders"])

    def test_sea_partial_payment_and_return(self):
        a,b,_,name=self.naval_towns()
        db.province_details.update_one({"id":a},{"house":"Fen","fleet":{"trade1":1}})
        board=self.board()
        region=board.regions[name]
        board.graph={}
        self.assertIn(region,board.access("Fen"))
        with patch("game.regional_market.SEA",0):
            board.connections.clear()
            if board.regions["Fen"]!=region:self.assertNotIn(region,board.access("Fen"))
        data=dict(resource="Food",amount=300,price=9,duration=52,board=region,ttl=12)
        board=self.board()
        s=board.post("Fen",dict(data,side="sell",town=a))
        bid=board.post(name,dict(data,side="buy",town=b))
        stock={a:Counter(board.places[a]["stockpiles"])}
        cash={name:2000}
        before=board.houses["Fen"]["treasury"]
        offer,contract=board.trade(s,bid,stock,cash)
        self.assertEqual(offer["ships"],1)
        self.assertEqual((s["amount"],bid["amount"]),(200,200))
        self.assertEqual(board.houses[name]["treasury"],1991)
        self.assertEqual(board.houses["Fen"]["treasury"],before+9)
        self.assertEqual(contract["next_due"],offer["interval"]*7)
        self.assertTrue(roundtrip.busy(a,b,board.places))
        self.assertIsNone(board.trade(s,bid,stock,cash))
        self.assertEqual(len(db.board_sales.snapshot()),1)
        self.assertEqual(db.province_details.find_one({"id":b})["stockpiles"]["Food"],1000)

    def test_land_distance_and_embargo(self):
        m=self.board()
        m.places={str(i):dict(id=str(i),name=str(i),house=n,terrain="Forest")
                  for i,n in enumerate(["Briar","Fen","Ash","Rowan"])}
        m.graph={"0":["1"],"1":["2"],"2":["3"]}
        m.owned={"Briar":["0"]}
        m.ports=[]
        m.regions={n:n for n in ("Briar","Fen","Ash","Rowan")}
        m.rules=[]
        m.wars={}
        self.assertEqual(m.access("Briar")["Ash"][0],12)
        self.assertNotIn("Rowan",m.access("Briar"))
        m.connections.clear()
        m.rules=[dict(kind="embargo",actor="Briar",target="Ash")]
        self.assertNotIn("Ash",m.access("Briar"))


    def test_direct_fill_and_resale_requires_arrival(self):
        a,b,_,name=self.naval_towns()
        db.province_details.update_one({"id":a},{"house":"Fen","fleet":{"trade1":1}})
        m=self.board()
        region=m.regions[name]
        s=m.post("Fen",dict(side="sell",board=region,town=a,amount=200,resource="Food",ttl=10,price=6,duration=0))
        r=self.client.post(self.url,data=dict(action="fill",id=s["_id"],town=b,amount=100)).json
        self.assertEqual(r["gold"],1994)
        self.assertEqual(r["orders"][0]["amount"],100)
        self.assertEqual(len(r["sales"]),1)
        self.assertFalse(r["contracts"])
        from game.commerce import delivery
        trip=db.caravans.find_one({"destination":b})
        trip["resale"]={"board":region,"price":12}
        delivery(trip,7)
        sale=db.board_orders.find_one({"resale":True})
        self.assertEqual((sale["town"],sale["amount"],sale["price"]),(b,100,12))

    def test_multiple_sellers(self):
        a,b,c,name=self.naval_towns()
        db.province_details.update_one({"id":a},{"house":"Fen","fleet":{"trade1":1}})
        db.province_details.update_one({"id":c},{"house":"Ash","stockpiles":{"Food":100,"Mounts":40}})
        db.houses.update_one({"name":"Ash"},{"region":db.houses.find_one({"name":name})["region"]})
        m=self.board()
        data=dict(board=m.regions[name],resource="Food",price=5,ttl=5,duration=0)
        bid=m.post(name,dict(data,side="buy",town=b,amount=200))
        for owner,pid in (("Fen",a),("Ash",c)):
            m.post(owner,dict(data,side="sell",town=pid,amount=100))
        stock={p:Counter(m.places[p]["stockpiles"]) for p in (a,c)}
        m.match(stock,{name:2000},{b:{"Food":200}},[])
        self.assertEqual(bid["amount"],0)
        self.assertEqual(len(db.board_sales.snapshot()),2)
        self.assertEqual(stock[c]["Mounts"],6)

    def test_merchant_buys_for_other_board(self):
        a,b,c,name=self.naval_towns()
        db.province_details.update_one({"id":a},{"house":"Fen","fleet":{"trade1":1}})
        db.province_details.update_one({"id":b},{"house":"Ash","stockpiles":{"Mounts":300}})
        db.houses.update_one({"name":"Ash"},{"treasury":500})
        m=self.board()
        m.owned["Ash"]=[b]
        m.connections={n:{"East":(1,"Land","A"),"West":(2,"Sea","B")} for n in ("Ash","Fen",name)}
        data=dict(resource="Food",ttl=12,duration=0,amount=100)
        m.post("Fen",dict(data,side="sell",board="East",town=a,price=4))
        m.post(name,dict(data,side="buy",board="West",town=c,price=15))
        stocks={pid:Counter(m.places[pid]["stockpiles"]) for pid in (a,b,c)}
        m.resell({m.houses["Ash"]["id"]:{"traits":{"greed":90}}},stocks,{"Ash":500})
        trip=db.caravans.find_one({"destination":b})
        self.assertEqual(trip["resale"],{"board":"West","price":15})
        self.assertFalse(db.board_orders.find_one({"owner":"Ash"}))
        self.assertEqual(m.houses["Ash"]["treasury"],496)
