import unittest

from pc_app.device_config_protocol import (
    decode_value, encode_value, fan_pwm_command, fields, mqtt_commands,
    mqtt_transaction_commands, parse_fan_pwm_config, wifi_command,
)


class DeviceConfigurationTests(unittest.TestCase):
    def test_fan_supply_pwm_accepts_advertised_ranges_and_build_default(self):
        for minimum, maximum, values in (
            (250, 2000, (250, 1000, 2000)),  # Previous firmware remains supported.
            (153, 156555, (153, 200, 1000, 25000, 156250, 156555)),
            (1, 2147483647, (1, 2147483647)),
        ):
            for hz in values:
                with self.subTest(minimum=minimum, maximum=maximum, hz=hz):
                    self.assertEqual(fan_pwm_command(hz), f"FANPWM {hz}")
                    self.assertEqual(fan_pwm_command(hz, min_hz=minimum, max_hz=maximum),
                                     f"FANPWM {hz}")
                    actual = parse_fan_pwm_config(
                        f"FANPWM HZ={hz} MIN={minimum} MAX={maximum} DEFAULT=1000")
                    self.assertEqual(actual.hz, hz)
                    self.assertEqual(actual.default_hz, 1000)
                    self.assertEqual((actual.min_hz, actual.max_hz), (minimum, maximum))

    def test_fan_supply_pwm_rejects_non_integer_or_out_of_range_commands(self):
        for value in (0, -1, 2147483648, 1000.0, "1000", True, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                fan_pwm_command(value)
        for minimum, maximum, hz in (
            (250, 2000, 249), (250, 2000, 2001),
            (153, 156555, 152), (153, 156555, 156556),
            (0, 2000, 1000), (2000, 250, 1000),
            (True, 2000, 1000), (250, 2000.0, 1000),
        ):
            with self.subTest(minimum=minimum, maximum=maximum, hz=hz), self.assertRaises(ValueError):
                fan_pwm_command(hz, min_hz=minimum, max_hz=maximum)

    def test_fan_supply_pwm_rejects_malformed_or_inconsistent_readback(self):
        for line in (
            "FANPWM HZ=249 MIN=250 MAX=2000 DEFAULT=250",
            "FANPWM HZ=2001 MIN=250 MAX=2000 DEFAULT=250",
            "FANPWM HZ=500 MIN=250 MAX=2000 DEFAULT=3000",
            "FANPWM HZ=500 MIN=0 MAX=25000 DEFAULT=250",
            "FANPWM HZ=500 MIN=2000 MAX=250 DEFAULT=250",
            "FANPWM HZ=500 MIN=1 MAX=2147483648 DEFAULT=250",
            "FANPWM HZ=500.0 MIN=250 MAX=2000 DEFAULT=250",
            "FANPWM HZ=500 MIN=250 MAX=2000",
            "FANPWM HZ=500 HZ=1000 MIN=250 MAX=2000 DEFAULT=250",
            "FANPWM HZ=500 MIN=250 MAX=2000 DEFAULT=250 extra",
            "OTHER HZ=500 MIN=250 MAX=2000 DEFAULT=250",
        ):
            with self.subTest(line=line), self.assertRaises(ValueError):
                parse_fan_pwm_config(line)

    def test_utf8_space_wifi_and_password_transport(self):
        command = wifi_command("Мій Wi-Fi 5G", "секретний ключ 123")
        parts = command.split()
        self.assertEqual(parts[:2], ["WIFI", "SETHEX"])
        self.assertEqual(decode_value(parts[2], 32), "Мій Wi-Fi 5G")
        self.assertEqual(decode_value(parts[3], 64), "секретний ключ 123")
        self.assertNotIn("секрет", command)
        self.assertEqual(
            wifi_command("Мій Wi-Fi 5G", "", previous_ssid="Мій Wi-Fi 5G", configured=True),
            f"WIFI SETHEX {encode_value('Мій Wi-Fi 5G', 32)} KEEP",
        )
        with self.assertRaises(ValueError):
            wifi_command("new WiFi", "", previous_ssid="old", configured=True)
        self.assertEqual(wifi_command("Cafe WiFi", "", open_network=True).split()[-1], "-")

    def test_reject_invalid_hex_length_nul_and_utf8(self):
        for item in ("XYZ", "AA0", "00", "FFFF" * 20, "FF"):
            with self.assertRaises(ValueError):
                decode_value(item, 32)
        with self.assertRaises(ValueError):
            encode_value("abc\x00def", 32)
        with self.assertRaises(ValueError):
            wifi_command("x", "short")

    def test_mqtt_disabled_does_not_enable_by_setting_broker(self):
        cmds = mqtt_commands(
            host="192.168.1.7", port=1883, username="home assist",
            password="secret key!", enabled=False, discovery=False,
            current={"enabled": False, "discovery": True},
        )
        self.assertEqual(cmds[0], "MQTT BROKER 192.168.1.7 1883")
        self.assertIn("MQTT AUTHHEX", cmds[1])
        self.assertNotIn("secret key!", " ".join(cmds))
        self.assertEqual(cmds[-1], "MQTT HA OFF")
        self.assertNotIn("MQTT ON", cmds)

    def test_mqtt_password_keep_and_enable(self):
        cmd = mqtt_commands(
            host="mqtt.local", port=1883, username="ha", password="",
            enabled=True, discovery=True,
            current={"host": "mqtt.local", "port": 1883, "username": "ha",
                     "enabled": False, "discovery": True},
        )
        self.assertEqual(cmd, ["MQTT ON"])
        with self.assertRaises(ValueError):
            mqtt_commands(host="mqtt.local", port=1883, username="new",
                          password="", enabled=True, discovery=True)
        self.assertEqual(
            mqtt_commands(host="", port=1883, username="", password="",
                          enabled=False, discovery=True, current={}), ["MQTT HA ON", "MQTT OFF"],
        )

    def test_mqtt_transaction_stages_without_partial_nvs_updates(self):
        previous = {"host": "old.local", "port": 1883, "username": "user",
                    "enabled": True, "discovery": True, "allow_temperatures": False}
        commands = mqtt_transaction_commands(
            host="new.local", port=1884, username="user", password="new secret",
            enabled=True, discovery=False, allow_temperatures=True, current=previous)
        self.assertEqual(commands[0], "MQTT TX START")
        self.assertIn("MQTT TX BROKER new.local 1884", commands)
        self.assertTrue(any(c.startswith("MQTT TX AUTHHEX ") for c in commands))
        self.assertEqual(commands[-2], "MQTT TX FLAGS 1 0 1")
        self.assertEqual(commands[-1], "MQTT TX COMMIT")
        self.assertFalse(any("new secret" in c for c in commands))
        self.assertEqual(mqtt_transaction_commands(
            host="old.local", port=1883, username="user", password="",
            enabled=True, discovery=True, allow_temperatures=False,
            current=previous), [])

    def test_mqtt_temperature_opt_in_and_legacy_default(self):
        base = dict(host="mqtt.local", port=1883, username="", password="",
                    enabled=True, discovery=True)
        previous = {"host": "mqtt.local", "port": 1883, "enabled": True,
                    "discovery": True, "allow_temperatures": False}
        self.assertEqual(mqtt_commands(**base, current=previous, allow_temperatures=True),
                         ["MQTT TEMP ON"])
        self.assertEqual(mqtt_commands(**base, current=previous), [])

    def test_parses_machine_readable_status(self):
        data = fields("WIFI_CONFIG ENABLED=1 SSID_HEX=4D792057696669 IP=1.2.3.4", "WIFI_CONFIG")
        self.assertEqual(decode_value(data["SSID_HEX"], 32), "My Wifi")


if __name__ == "__main__":
    unittest.main()
