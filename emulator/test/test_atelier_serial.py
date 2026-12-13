"""BricoNeo connection regression tests with scripted USB serial endpoints."""

import sys
import unittest
from collections import deque, namedtuple
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import BricoNeo_Atelier as atelier
from Brico68k_Emulator import parse_extensions


PROMPT = b"\x1b[38;5;13m> \x1b[38;5;7m"
BANNER = (b"\x1b[2J\x1b[H\r\nWelcome to BricoNeo v1.11 - Compiled 2026/12/08 17:55 - Bouz/@AurelienBricole\r\n"
          b"SN: e6-62-60-87-97-18-4c-2c\r\nFound BricoNeo ROM version 1.36. Special mode flags: 0x0003\r\n")
CATALOG = (b"Available commands:\r\n"
           b"- SendROMPart bytes => Load ROM\r\n- ListRoms => Inspect ROM banks\r\n- ReadWords => Read buffer\r\n"
           b"Extensions:\r\n- Echo => Returns P1.\r\n- Version => Fork version 1.36-nic034-30: Nic034 fork.\r\n")
CART_CATALOG = (CATALOG.replace(b"nic034-30", b"nic034-32") +
                b"- CartDump P1 P2 P3 => Read the P ROM\r\n- CartBank P1 P2 P3 => Read a mapped P2 window\r\n")


class Console:
    def __init__(self, chunks, *, restart=None, responses=None):
        self.chunks = deque(chunks)
        self.restart = restart
        self.responses = responses or {}
        self.clock = 0.0
        self.writes = []
        self.dtr_changes = []

    @property
    def dtr(self):
        return self.dtr_changes[-1] if self.dtr_changes else True

    @dtr.setter
    def dtr(self, value):
        self.dtr_changes.append(value)
        if value and self.restart:
            self.chunks.extend(self.restart)

    @property
    def in_waiting(self):
        return len(self.chunks[0]) if self.chunks else 0

    def read(self, size):
        self.clock += 0.05
        if not self.chunks:
            return b""
        chunk = self.chunks.popleft()
        assert len(chunk) <= size
        return chunk

    def write(self, data):
        self.writes.append(data)
        self.chunks.extend(self.responses[data])
        return len(data)

    def close(self):
        pass


class AtelierSerialTest(unittest.TestCase):
    def setUp(self):
        self.console_port = atelier.Port("COM7", "console", "BricoNeo Console", "e662608797184c2c")

    def attach(self, console, port=None):
        timing = patch.object(atelier, "time", Mock(monotonic=lambda: console.clock))
        timing.start()
        self.addCleanup(timing.stop)
        return atelier.SerialLink(port or self.console_port, Mock(), open_port=Mock(return_value=console))

    def test_v111_transcript_with_plain_or_ansi_prompt(self):
        for prompt in (b">", b"> \r\n", PROMPT):
            with self.subTest(prompt=prompt):
                console = Console([BANNER, CATALOG, prompt], responses={
                    b"Echo 123\r": [b"Echo 123\r\n>", b" Text in output\r\n0x007b\r\n", prompt],
                })
                link = self.attach(console)
                link.connect()
                self.assertEqual(link.firmware, "v1.11 · 2026/12/08 17:55")
                self.assertEqual(link.rom, "Brico68k 1.36-nic034-30")
                self.assertEqual(link.serial, "e6-62-60-87-97-18-4c-2c")
                self.assertTrue(link.commands["echo"].extension)
                self.assertEqual(link.command("Echo 123"), "> Text in output\n0x007b")
                self.assertEqual(console.dtr_changes, [])

    def test_restart_recovers_banner_and_switches_from_remote_keyboard(self):
        console = Console([], restart=[BANNER, CATALOG, b"\r\nRemote keyboard mode. Keys are transferred\r\n"],
                          responses={b"\t": [b"\r\nCommand mode\r\n", PROMPT]})
        link = self.attach(console)
        link.connect()
        self.assertTrue(link.firmware.startswith("v1.11"))
        self.assertEqual(console.dtr_changes, [False, True])
        self.assertEqual(console.writes, [b"\t"])

    def test_welcome_accepts_older_banners_and_other_firmware_versions(self):
        cases = ((b" - Compiled 2026-10-22 - Bouz", "2026-10-22"), (b" v2.4.1", "v2.4.1"))
        for suffix, expected in cases:
            with self.subTest(suffix=suffix):
                console = Console([b"Welcome to BricoNeo" + suffix + b"\r\n", CATALOG, PROMPT])
                link = self.attach(console, atelier.Port("COM9", "inconnu", "USB serial"))
                link.connect()
                self.assertEqual(link.firmware, expected)
                self.assertEqual(console.writes, [])

    def test_prompt_without_banner_verifies_live_catalog(self):
        console = Console([PROMPT], restart=[PROMPT], responses={b"?\r": [b"?\r\n", CATALOG, PROMPT]})
        link = self.attach(console)
        link.connect()
        self.assertEqual(link.firmware, "BricoNeo")
        self.assertEqual(link.rom, "Brico68k 1.36-nic034-30")
        self.assertEqual(console.writes, [b"?\r"])

    def test_external_rom_load_publishes_new_cartridge_commands(self):
        for transport in (b"mass storage", b"data port"):
            with self.subTest(transport=transport):
                console = Console([BANNER, CATALOG, PROMPT], responses={b"?\r": [b"?\r\n", CART_CATALOG, PROMPT]})
                link = self.attach(console)
                link.connect()
                self.assertNotIn("cartdump", link.commands)
                console.chunks.extend([b"\r\nROM received on ", transport + b": 131072 bytes, byteswapped\r\n", PROMPT])
                worker = atelier.BenchWorker()
                worker.link = link
                worker.start()
                try:
                    kind, args = worker.events.get(timeout=3)
                    self.assertEqual(kind, "session")
                    self.assertEqual(args[2], "Brico68k 1.36-nic034-32")
                    self.assertTrue({"cartdump", "cartbank"} <= args[4].keys())
                    self.assertEqual(console.writes, [b"?\r"])
                    self.assertFalse(link.catalog_stale)
                finally:
                    worker.jobs.put((None, ()))
                    worker.join(timeout=3)

    def test_load_notice_in_reply_and_manual_refresh_clear_previous_rom(self):
        without_extensions = CATALOG.split(b"Extensions:", 1)[0]
        console = Console([BANNER, CART_CATALOG, PROMPT], responses={
            b"Echo 123\r": [b"Echo 123\r\n0x007b\r\nROM received on mass storage: 131072 bytes\r\n", PROMPT],
            b"?\r": [b"?\r\n", without_extensions, PROMPT],
        })
        link = self.attach(console)
        link.connect()
        self.assertEqual(link.rom, "Brico68k 1.36-nic034-32")
        self.assertFalse(link.idle())
        link.command("Echo 123")
        self.assertTrue(link.idle())
        link.refresh()
        self.assertFalse(link.idle())
        self.assertNotIn("cartdump", link.commands)
        self.assertEqual(link.rom, "")

    def test_fragmented_full_rom_catalog_after_prompt_redraw(self):
        rom = atelier.local_rom(ROOT / "rom" / "ROM.BIO")
        raw_catalog = (CATALOG.split(b"Extensions:", 1)[0] +
                       b"\x1b[38;5;14mExtensions\x1b[38;5;7m:\r\n")
        for name, _, _, description in parse_extensions(rom.data):
            line = f"\x1b[38;5;12m- {name}\x1b[38;5;7m => {description}\r\n"
            raw_catalog += line.encode("ascii")
        chunks = [raw_catalog[i:i + 127] for i in range(0, len(raw_catalog), 127)]
        console = Console([BANNER, CATALOG, PROMPT], responses={
            b"?\r": [b"?\r\nROM received on mass storage: 131072 bytes\r\n", PROMPT,
                      b"?\r\n", *chunks, PROMPT],
        })
        link = self.attach(console)
        link.connect()
        self.assertNotIn("cartdump", link.commands)
        commands = link.refresh()
        self.assertEqual(set(rom.extensions), {key for key, cmd in commands.items() if cmd.extension})
        self.assertEqual(link.rom, rom.version)
        self.assertEqual(commands["cartdump"].parameters, "")
        self.assertIn("CRC16", commands["cartdump"].description)
        self.assertEqual(commands["cartbank"].name, "CartBank")

    def test_missed_banner_rejects_foreign_catalog(self):
        console = Console([PROMPT], responses={b"?\r": [b"?\r\n- Help => Commands\r\n", PROMPT]})
        link = self.attach(console)
        with self.assertRaisesRegex(atelier.LinkError, "catalogue"):
            link.connect()

    def test_data_and_unknown_ports_are_not_probed(self):
        for role in ("data", "inconnu"):
            with self.subTest(role=role):
                console = Console([PROMPT])
                link = self.attach(console, atelier.Port("COM8", role, "USB serial"))
                with self.assertRaises(atelier.LinkError):
                    link.connect()
                self.assertEqual(console.writes, [])
                self.assertEqual(console.dtr_changes, [])
                if role == "data":
                    link.open_port.assert_not_called()

    def test_windows_uses_usb_interface_when_names_and_locations_are_missing(self):
        UsbPort = namedtuple("UsbPort", "device description product interface vid pid location serial_number")

        def usb_port(device):
            return UsbPort(device, f"USB Serial Device ({device})", None, None, 0xCAFE, 0x4002, None,
                           self.console_port.serial)

        data, console = usb_port("COM7"), usb_port("COM8")
        response = SimpleNamespace(stdout=(
            "USB Serial Device (COM7)\tUSB\\VID_CAFE&PID_4002&MI_02\\board\n"
            "USB Serial Device (COM8)\tUSB\\VID_CAFE&PID_4002&MI_00\\board\n"
        ))
        with patch.object(atelier.sys, "platform", "win32"), \
             patch.object(atelier, "serial_modules", return_value=(None, Mock(comports=lambda: [data, console]))), \
             patch.object(atelier.subprocess, "run", return_value=response):
            ports = atelier.discover_ports()
        self.assertEqual([(port.device, port.role) for port in ports], [("COM7", "data"), ("COM8", "console")])
        self.assertEqual(atelier.matching_data_port(ports, ports[1], self.console_port.serial), ports[0])

    def test_macos_uses_interface_number_when_usb_names_disagree(self):
        info = SimpleNamespace(device="/dev/cu.usbmodem1231", description="BricoNeo Data", product="BricoNeo",
                               interface="BricoNeo Data", vid=0xCAFE, pid=0x4002, location="1-2",
                               serial_number=self.console_port.serial)
        with patch.object(atelier.sys, "platform", "darwin"):
            self.assertEqual(atelier.port_from_info(info).role, "console")
            info.device = "/dev/cu.usbmodem1233"
            info.interface = info.description = "BricoNeo Console"
            self.assertEqual(atelier.port_from_info(info).role, "data")


if __name__ == "__main__":
    unittest.main()
