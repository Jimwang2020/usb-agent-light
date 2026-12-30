import os
import pty
import select
import threading
import unittest
from unittest import mock

from usb_agent_light.light import (
    LightAmbiguous,
    LightNotFound,
    UsbLight,
    build_frame,
    crc16_modbus,
    discover_port,
)


class FrameTests(unittest.TestCase):
    def test_crc_matches_manual_sample(self):
        # 说明书正常响应样本：01 10 00 02 00 07 -> CRC 20 0B
        self.assertEqual(crc16_modbus(bytes.fromhex("01 10 00 02 00 07")), b"\x20\x0b")

    def test_verified_frames(self):
        cases = {
            0x0060: "01 06 00 C2 00 60 28 1E",  # 只回显，不执行关闭
            0x0061: "01 06 00 C2 00 61 E9 DE",  # 实灯有效关闭
            0x0011: "01 06 00 C2 00 11 E8 3A",
            0x0012: "01 06 00 C2 00 12 A8 3B",
            0x0013: "01 06 00 C2 00 13 69 FB",
            0x0031: "01 06 00 C2 00 31 E9 E2",
            0x0022: "01 06 00 C2 00 22 A8 2F",
        }
        for value, expected in cases.items():
            with self.subTest(value=hex(value)):
                self.assertEqual(build_frame(value).hex(" ").upper(), expected)


class DiscoveryTests(unittest.TestCase):
    def test_explicit_missing(self):
        with self.assertRaises(LightNotFound):
            discover_port("/no/such/port", env={})

    def test_env_missing(self):
        with self.assertRaises(LightNotFound):
            discover_port(env={"USB_AGENT_LIGHT_PORT": "/no/such/port"})

    def test_no_candidates(self):
        with mock.patch("usb_agent_light.light.glob.glob", return_value=[]):
            with self.assertRaises(LightNotFound):
                discover_port(env={})

    def test_one_candidate(self):
        with mock.patch(
            "usb_agent_light.light.glob.glob", return_value=["/dev/cu.usbserial-1"]
        ):
            self.assertEqual(discover_port(env={}), "/dev/cu.usbserial-1")

    def test_multiple_candidates_refused(self):
        with mock.patch(
            "usb_agent_light.light.glob.glob",
            return_value=["/dev/cu.usbserial-1", "/dev/cu.usbserial-2"],
        ):
            with self.assertRaises(LightAmbiguous):
                discover_port(env={})


class PtyRoundTripTests(unittest.TestCase):
    def test_set_state_round_trip(self):
        master, slave = pty.openpty()
        name = os.ttyname(slave)
        stop = threading.Event()

        def echo():
            while not stop.is_set():
                try:
                    readable, _, _ = select.select([master], [], [], 0.05)
                    if not readable:
                        continue
                    data = os.read(master, 4096)
                    if not data:
                        break
                    os.write(master, data)
                except OSError:
                    break

        thread = threading.Thread(target=echo, daemon=True)
        thread.start()
        try:
            with UsbLight(port=name, timeout=0.5) as light:
                frame, response = light.send_value(0x0031)
                self.assertEqual(frame, response[: len(frame)])
        finally:
            stop.set()
            thread.join(timeout=1)
            os.close(slave)
            os.close(master)


if __name__ == "__main__":
    unittest.main()
