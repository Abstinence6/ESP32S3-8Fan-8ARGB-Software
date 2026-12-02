"""Actual loopback sockets: no reuse-port flags or timing-dependent ownership."""
import socket
import time
import unittest

from pc_app.e131_ownership import AgentE131Listener, ForegroundE131Listener


def free_port(kind):
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class E131OwnershipTests(unittest.TestCase):
    def setUp(self):
        self.udp = free_port(socket.SOCK_DGRAM)
        self.lease = free_port(socket.SOCK_STREAM)
        self.agent = None
        self.receivers = []

    def tearDown(self):
        for receiver in self.receivers:
            receiver.stop()
        if self.agent:
            self.agent.close()

    def make_agent(self):
        self.agent = AgentE131Listener(port=self.udp, lease_port=self.lease)
        self.agent.maintain(True)
        return self.agent

    def make_gui(self):
        gui = ForegroundE131Listener(port=self.udp, lease_port=self.lease)
        self.receivers.append(gui)
        gui.start()
        return gui

    def until(self, predicate, *, timeout=2):
        end = time.monotonic() + timeout
        while not predicate() and time.monotonic() < end:
            if self.agent:
                self.agent.maintain(True)
            for receiver in self.receivers:
                receiver.maintain()
            time.sleep(.002)
        self.assertTrue(predicate(), "ownership transition did not complete")

    def assert_exclusive(self, owner):
        self.assertIsNotNone(owner.sock)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            with self.assertRaises(OSError):
                sock.bind(("127.0.0.1", self.udp))

    def test_agent_releases_udp_before_gui_ack_and_reclaims_after_close(self):
        agent = self.make_agent()
        self.assert_exclusive(agent)
        gui = self.make_gui()
        self.until(lambda: gui.leased and gui.sock is not None)
        self.assertIsNone(agent.sock)
        self.assert_exclusive(gui)
        from pc_app.tests.test_sacn import make_sacn
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            sender.sendto(make_sacn(3, b"\x01\x02\x03"), ("127.0.0.1", self.udp))
        self.assertEqual(gui.read_latest(), {3: b"\x01\x02\x03"})
        self.assertEqual(agent.read_latest(), {})
        gui.stop()
        self.until(lambda: agent.sock is not None)
        self.assertFalse(agent.leased)
        self.assertIsNone(gui.sock)
        self.assert_exclusive(agent)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            sender.sendto(make_sacn(4, b"\x04\x05\x06"), ("127.0.0.1", self.udp))
        self.assertEqual(agent.read_latest(), {4: b"\x04\x05\x06"})

    def test_agent_can_start_while_gui_already_owns_udp(self):
        gui = self.make_gui()
        self.until(lambda: gui.sock is not None)
        agent = self.make_agent()
        self.assertIsNone(agent.sock)
        self.until(lambda: gui.leased, timeout=3)
        self.assertIsNone(agent.sock)
        self.assert_exclusive(gui)

    def test_busy_udp_keeps_agent_alive_and_recovers(self):
        blocker = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        blocker.bind(("127.0.0.1", self.udp))
        try:
            agent = self.make_agent()
            self.assertIsNone(agent.sock)
            self.assertTrue(agent.error)
        finally:
            blocker.close()
        self.until(lambda: agent.sock is not None)
        self.assertEqual(agent.error, "")

    def test_busy_lease_port_pauses_only_rgb_and_recovers(self):
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", self.lease))
        blocker.listen(1)
        try:
            agent = self.make_agent()
            self.assertIsNone(agent.sock)
            self.assertTrue(agent.error)
        finally:
            blocker.close()
        self.until(lambda: agent.sock is not None)
        self.assertEqual(agent.error, "")

    def test_second_gui_cannot_take_first_gui_lease(self):
        agent = self.make_agent()
        first = self.make_gui()
        self.until(lambda: first.leased and first.sock is not None)
        second = self.make_gui()
        for _ in range(20):
            agent.maintain(True)
            first.maintain()
            second.maintain()
        self.assertIsNone(second.sock)
        self.assert_exclusive(first)

    def test_disabled_receiver_does_not_reacquire(self):
        agent = self.make_agent()
        gui = self.make_gui()
        self.until(lambda: gui.leased and gui.sock is not None)
        gui.stop()
        for _ in range(10):
            agent.maintain(True)
            gui.maintain()
        self.assertIsNone(gui.sock)
        self.assertFalse(gui.leased)
        self.assert_exclusive(agent)
        agent.maintain(False)
        self.assertIsNone(agent.sock)

    def test_abandoned_lease_releases_on_process_socket_close(self):
        agent = self.make_agent()
        gui = self.make_gui()
        self.until(lambda: gui.leased and gui.sock is not None)
        # Kernel closes both sockets when the GUI process is killed.
        gui.sock.close()
        gui.sock = None
        gui._lease.close()
        gui._lease = None
        gui.enabled = False
        self.until(lambda: agent.sock is not None)
        self.assert_exclusive(agent)


if __name__ == "__main__":
    unittest.main()
