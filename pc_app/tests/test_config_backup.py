import unittest

from pc_app.config_backup import export_settings, validate_backup, restore_settings


class Settings:
    def __init__(self, items=None):
        self.data = dict(items or {})
    def allKeys(self):
        return list(self.data)
    def value(self, key):
        return self.data[key]
    def setValue(self, key, value):
        self.data[key] = value
    def sync(self):
        pass


class BackupTests(unittest.TestCase):
    def test_exclude_credentials_and_untrusted_fields(self):
        src = Settings({
            "source1": "nwinfo/gpu/radeon/temperature",
            "groupWeights1": '{"gpu":1.0}',
            "mqttPassword": "secret",
            "wifiPassword": "secret2",
            "otaCredentialDpapiV1": "protected-ota-blob",
            "sacnEnabled": True,
            "fanGroupsV1": '{"version":1,"groups":[{"name":"Front","channels":[1,2]}]}',
            "appProfileRulesV1": '{"version":1,"rules":[{"executable":"game.exe","profile":"Performance","priority":50}]}',
            "appProfilesEnabled": False,
            "reactiveHostSourcesV1": '{"version":1,"slots":["metric:nwinfo/gpu/card/utilization","","","","","","",""]}',
            "startExe": "C:\\attacker.exe",
        })
        backup = export_settings(src)
        serialized = str(backup)
        self.assertNotIn("secret", serialized)
        self.assertNotIn("attacker", serialized)
        self.assertNotIn("protected-ota-blob", serialized)
        self.assertNotIn("otaCredentialDpapiV1", backup["settings"])
        dst = Settings()
        self.assertEqual(restore_settings(dst, backup), 7)
        self.assertEqual(dst.data["source1"], src.data["source1"])

    def test_installed_channel_mask_backup(self):
        source = Settings({"installedChannelMaskV1": 37})
        destination = Settings()
        self.assertEqual(restore_settings(destination, export_settings(source)), 1)
        self.assertEqual(destination.data["installedChannelMaskV1"], "37")
        for invalid in ("256", "-1", "true", ""):
            with self.assertRaises(ValueError):
                validate_backup(export_settings(Settings({"installedChannelMaskV1": invalid})))

    def test_physical_case_and_fan_sizes_backup(self):
        from pc_app.case_geometry import CaseGeometry
        from pc_app.case_layout import DEFAULT_POSITIONS
        sizes=[120,140,92,80,120,120,120,120]
        geometry=CaseGeometry.load("",DEFAULT_POSITIONS,sizes)
        geometry.mount(2,"cpu",140)
        geometry.rotate_fan(2,[12,90,20],140)
        geometry.set_strip(2,True)
        geometry.configure_strip(2,[277,14,6],[0,90,0])
        source=Settings({"caseGeometryV1":geometry.dumps(),"caseFanSizesV1":str(sizes)})
        destination=Settings()
        self.assertEqual(restore_settings(destination,export_settings(source)),2)
        self.assertEqual(CaseGeometry.loads(destination.data["caseGeometryV1"],sizes).dumps(),geometry.dumps())
        for key,value in (("caseGeometryV1",'{"version":1}'),("caseFanSizesV1","[1]")):
            with self.assertRaises(ValueError):validate_backup(export_settings(Settings({key:value})))

    def test_malformed_key_rejected_before_writes(self):
        destination = Settings({"autoProfiles": "false"})
        backup = {"schema": 1, "application": "FanARGBControl",
                  "settings": {"autoProfiles": "true", "exec": "bad"}}
        with self.assertRaises(ValueError):
            restore_settings(destination, backup)
        self.assertEqual(destination.data["autoProfiles"], "false")
        dangerous = {"schema":1,"application":"FanARGBControl","settings":{
            "appProfileRulesV1": '{"version":1,"rules":[{"executable":"C:/bad.exe","profile":"Performance","priority":50}]}'
        }}
        with self.assertRaises(ValueError):
            restore_settings(destination,dangerous)


if __name__ == "__main__":
    unittest.main()
