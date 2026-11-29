import json
import unittest
from pc_app.game_sync import loads,default_config,command,config_text,decode_event,cs2_theme
class GameTests(unittest.TestCase):
    def test_process_config_and_command(self):
        c=default_config();c["executable"]="GAME.EXE"
        self.assertEqual(loads(json.dumps(c))["executable"],"game.exe")
        self.assertTrue(command(2,"victory").startswith("FXGAME SET 2 5 "))
        c["executable"]="../bad.exe"
        with self.assertRaises(ValueError):loads(json.dumps(c))
    def test_cs2_own_health_and_round(self):
        p={"provider":{"appid":730,"steamid":"local"},"map":{"phase":"live"},
           "player":{"activity":"playing","steamid":"local","team":"CT","state":{"health":25}},"round":{"phase":"live"}}
        self.assertEqual(cs2_theme(p),"danger")
        p["player"]["steamid"]="other"
        self.assertEqual(cs2_theme(p),"blue")
        p["round"]={"phase":"over","win_team":"CT"}
        self.assertEqual(cs2_theme(p),"victory")
        p["player"]["activity"]="menu"
        self.assertIsNone(cs2_theme(p))
    def test_local_event_auth_and_allowlist(self):
        secret="ab"*24
        data={"auth":{"token":secret},"event":"danger"}
        self.assertEqual(decode_event("/event",json.dumps(data),secret,"events"),"danger")
        data["event"]="FAN 1 0"
        with self.assertRaises(ValueError):decode_event("/event",json.dumps(data),secret,"events")
        data["auth"]["token"]="bad"
        with self.assertRaises(PermissionError):decode_event("/event",json.dumps(data),secret,"events")
        self.assertIn("127.0.0.1:8767/gsi",config_text(secret))
