import socket
import threading
import unittest
from unittest.mock import patch

from pc_app.lan_discovery import (SERVICE_TYPE, LanCandidate, candidate_from_service,
                                  discover_controllers, find_identity)


class LanDiscoveryTests(unittest.TestCase):
    def info(self, **changes):
        from zeroconf import ServiceInfo
        values = dict(id="aabbccddeeff", api="2", target="FANARGB-OTA-V1:N16R8-LC25-LOCKED",
                      version="development", web_port="8080", ota_port="8765")
        values.update(changes)
        return ServiceInfo(SERVICE_TYPE, "fanargb-test." + SERVICE_TYPE,
                           addresses=[socket.inet_aton("192.168.1.15")], port=8766,
                           properties=values, server="fanargb-test.local.")

    def test_real_service_info_decodes_stable_id_and_target(self):
        candidate = candidate_from_service(self.info())
        self.assertEqual(candidate.device_id, "aabbccddeeff")
        self.assertEqual(candidate.ip, "192.168.1.15")
        self.assertEqual(candidate.target, "FANARGB-OTA-V1:N16R8-LC25-LOCKED")

    def test_invalid_or_incompatible_advertisements_are_ignored(self):
        for changes in (dict(api="1"), dict(id="bad"), dict(target="unknown"),
                        dict(id="a" * 100), dict(api="2\x00")):
            with self.subTest(changes=changes):
                self.assertIsNone(candidate_from_service(self.info(**changes)))

    def test_c6_control_advertisement_with_no_ota_port(self):
        for connector in ("CDC", "UART"):
            target = f"FANARGB-OTA-V1:ESP32C6-LIGHT-{connector}"
            with self.subTest(connector=connector):
                candidate = candidate_from_service(self.info(target=target, web_port="0", ota_port="0"))
                self.assertIsNotNone(candidate)
                assert candidate is not None
                self.assertEqual(candidate.target, target)

    def test_duplicate_id_with_different_addresses_is_not_selected(self):
        first = candidate_from_service(self.info())
        other = LanCandidate(first.device_id, "192.168.1.16", first.target, "development")
        with self.assertRaisesRegex(OSError, "неоднознач"):
            find_identity([first, other], first.device_id)
        self.assertEqual(find_identity([first, first], first.device_id), first)

    def test_cancelled_search_creates_no_network_resources(self):
        cancelled = threading.Event()
        cancelled.set()
        with patch("zeroconf.Zeroconf") as constructor:
            self.assertEqual(discover_controllers(cancelled), [])
            constructor.assert_not_called()

    def test_empty_search_closes_browser_and_sockets(self):
        with patch("zeroconf.Zeroconf") as constructor, patch("zeroconf.ServiceBrowser") as browser:
            self.assertEqual(discover_controllers(threading.Event(), timeout=.02), [])
            browser.return_value.cancel.assert_called_once()
            constructor.return_value.close.assert_called_once()

    def test_mdns_library_failure_closes_resources_and_is_reportable(self):
        from zeroconf import Error
        with patch("zeroconf.Zeroconf") as constructor, \
                patch("zeroconf.ServiceBrowser", side_effect=Error("event loop unavailable")):
            with self.assertRaises(OSError):
                discover_controllers(threading.Event(), timeout=.02)
            constructor.return_value.close.assert_called_once()

    def test_callback_resolves_advertisement_and_coalesces_identity(self):
        from zeroconf import ServiceStateChange
        info = self.info()
        def browser(zeroconf, service_type, *, handlers):
            handlers[0](zeroconf, service_type, info.name, ServiceStateChange.Added)
            handlers[0](zeroconf, service_type, info.name, ServiceStateChange.Updated)
            return unittest.mock.Mock()
        with patch("zeroconf.Zeroconf") as constructor, patch("zeroconf.ServiceBrowser", side_effect=browser):
            constructor.return_value.get_service_info.return_value = info
            candidates = discover_controllers(threading.Event(), timeout=.03)
            self.assertEqual(candidates, [candidate_from_service(info)])
            for call in constructor.return_value.get_service_info.call_args_list:
                self.assertLessEqual(call.kwargs["timeout"], 250)
            constructor.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
