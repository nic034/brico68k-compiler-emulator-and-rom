"""Host recovery, TRACE v2, test planning and cartridge preview on the packaged emulator.

python emulator/test/test_emulator.py [C core]
"""
import binascii
import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import Brico68k_Emulator as emu
from BricoNeo_Atelier import AtelierError, BenchWorker, Port, SerialLink, parse_cart_block, suggest_dump_sizes

ROM = (ROOT / "rom" / "ROM.BIO").read_bytes()


def test_host_reset(core_path):
    core = emu.Core(core_path)
    core.load(ROM)
    core.power_on()
    core.lib.neo_set_options(1, 1)
    core.lib.neo_run_frame()
    host = emu.Host(core, ROM)

    assert host.start("Echo $1234") is None
    core.lib.neo_reset()
    assert host.poll()[0] == "reset"
    assert host.last_values == []
    core.lib.neo_run_frame()
    assert host.run_blocking("Echo $5678")[:2] == ("eot", "0x5678\n")

    assert host.start("Write $1234 $100000") is None
    core.power_on()
    assert host.poll()[0] == "reset"
    assert all(core.lib.neo_peek16(a) == 0 for a in range(0xC00090, 0xC000A0, 2))
    core.lib.neo_run_frame()
    assert host.run_blocking("Read $100000")[:2] == ("eot", "0x0000\n")

    assert host.start("TestWatchdog") is None
    core.lib.neo_run(emu.CPU_HZ // 2)
    assert core.lib.neo_watchdog_resets() == 1
    status, output, _ = host.poll()
    assert status == "eot" and "ARMED" in output
    assert host.run_blocking("Echo $9abc")[:2] == ("eot", "0x9abc\n")
    print(f"{core.kind}: pending command cancelled, EOT survives a later watchdog reset")


def test_trace_v2():
    # The boot probe must read an immutable long in all four quarters.
    table = ROM.index(b"BUSCRC32")
    probe = struct.unpack_from(">I", ROM, table + 24)[0]
    assert 0x100 <= probe <= 0x7EFC and probe % 4 == 0

    debug = emu.TraceDebugger(ROM)
    host = emu.Host(debug.core, ROM)
    sr, first_pc = debug.stop
    assert sr & 0x8000
    ssp = int.from_bytes(ROM[:4], "big")
    registers = debug.registers()
    assert registers["SSP"] == ssp and registers["PC"] == first_pc

    address = 0x100100
    debug.write(address, 0xABCD, True)
    debug.write(address + 1, 0xEF, False)
    assert debug.read(address, 1) == [0xABEF]
    assert debug.read(address, 256) == [0xABEF] + [0] * 255
    # The ROM rejects malformed requests even when the host-side checks are bypassed.
    assert debug._exchange(debug.READ_MEM, 0, address + 1, 1) == []
    assert debug._exchange(debug.READ_MEM, 0, address, 257) == []
    for invalid in (lambda: debug.read(0xC3FF00, 1), lambda: debug.read(0x300000, 1),
                    lambda: debug.write(ssp - 2, 0, True)):
        try:
            invalid()
        except ValueError:
            continue
        raise AssertionError("Accepted an invalid debugger memory access")

    debug.step()
    _, step_pc = debug.poll()
    assert step_pc != first_pc
    target = step_pc + 12  # The 6-byte watchdog write and 6-byte command read.
    debug.run_until(target, ssp)
    assert debug.poll()[1] == target
    debug.run_until(target, ssp + 4)
    assert debug.poll() is None
    debug.request_break()
    assert debug.poll() is not None

    debug.resume()
    assert debug.poll() is None
    debug.core.lib.neo_watch(None)
    assert host.run_blocking("Echo $1234")[:2] == ("eot", "0x1234\n")
    status, output, _ = host.run_blocking("TestBus")
    assert status == "eot" and "=> Test success" in output, output
    debug.core.lib.neo_reset()
    debug.core.lib.neo_run_frame()
    assert host.run_blocking("Echo $5678")[:2] == ("eot", "0x5678\n")
    print("TRACE v2: boot, all six commands, break, probe and normal reset verified")


def test_extension_descriptions():
    exts = emu.parse_extensions(ROM)
    assert len(exts) == 37
    assert all(not desc.startswith(("NI - ", "BZ - ", "Nic034 - ")) for _, _, _, desc in exts)
    help_output = emu.help_text(emu.Host(emu.Core(), ROM))
    assert "TestVectors => Vector table switch, system ROM / cartridge (REG_SWPBIOS / REG_SWPROM). No WRAM." in help_output
    assert "Echo => Returns P1. No WRAM." in help_output
    print("Extension list: 37 plain descriptions")


def test_cart_dump(core_path=None):
    core = emu.Core(core_path)
    core.load(ROM)
    cart = emu.make_cart("test")
    core.load_cart(cart)
    core.power_on()
    core.lib.neo_run_frame()
    host = emu.Host(core, ROM)
    mib = 1 << 20
    for address, count, bank, offset in (
            (0, 500, 0, 0), (0x7E, 1, 0, 0x7E), (0, 1, 0, 0),
            (0xFFFFE, 1, 0, 0xFFFFE), (0x200000, 500, 0, mib),
            (0x200000, 500, 1, mib), (0x200000, 500, 2, 2 * mib),
            (0x2FFFFE, 1, 2, 3 * mib - 2)):
        status, result, _ = host.run_blocking(f"CartDump ${address:06X} {count} {bank}")
        assert status == "eot" and core.lib.neo_cart_bank() == 0
        assert parse_cart_block(result, address, count * 2, bank) == cart.data[offset:offset + 2 * count]
        assert core.lib.neo_peek16(6) == int.from_bytes(ROM[6:8], "big")
    for args in ("0 0 0", "0 501 0", "0 1 1", "3 1 0", "$100000 1 0",
                 "$FFFFFE 1 0", "$FFFFE 2 0", "$2FFFFE 2 1", "$200000 1 9"):
        writes = core.lib.neo_cart_writes()
        status, result, _ = host.run_blocking(f"CartDump {args}")
        assert status == "eot" and result.startswith("ERROR: CartDump"), (args, status, result)
        assert core.lib.neo_cart_writes() == writes

    class ConsoleEndpoint:
        response = b""
        corrupt_once = True

        def write(self, data):
            line = data.decode("ascii").removesuffix("\r")
            status, result, _ = host.run_blocking(line)
            assert status == "eot"
            if self.corrupt_once:
                self.corrupt_once = False
                head, checksum = result.strip().rsplit(" ", 1)
                result = f"{head} {int(checksum, 16) ^ 1:04X}"
            self.response = f"{line}\r\n{result}\r\n\x1b[95m> \x1b[0m".encode("ascii")
            return len(data)

        @property
        def in_waiting(self):
            return min(len(self.response), 173)

        def read(self, size):
            chunk, self.response = self.response[:size], self.response[size:]
            return chunk

    worker = BenchWorker()
    worker.link = SerialLink(Port("TEST", "console", "Test"), worker.log)
    worker.link.endpoint = ConsoleEndpoint()
    worker.link.commands = {"cartdump": True}
    writes = core.lib.neo_cart_writes()
    worker.probe_cart()
    assert ("cart_header", (0x0999, 3 * mib)) in tuple(worker.events.queue)
    assert core.lib.neo_cart_writes() == writes
    assert any("Relance du bloc" in str(item) for item in tuple(worker.events.queue))
    with tempfile.TemporaryDirectory() as path:
        worker.dump_cart(path, 1, 1, 0)
        output, = Path(path).iterdir()
        assert (output / "P1.bin").read_bytes() == cart.data[:1024]
        assert (output / "P2.bin").read_bytes() == cart.data[mib:mib + 1024]
        assert not list(output.glob("P2-bank*.bin"))
        assert core.lib.neo_cart_writes() == writes
    with tempfile.TemporaryDirectory() as path:
        worker.cancel.set()
        worker.dump_cart(path, 1, 1, 0)
        assert not list(Path(path).iterdir())
    try:
        parse_cart_block("CD1 00000000 0000 0001 0000 0000", 0, 2, 0)
    except AtelierError:
        pass
    else:
        raise AssertionError("CartDump accepted a wrong CRC16")
    core.load_cart("none")
    try:
        worker.probe_cart()
    except AtelierError as exc:
        assert "Signature NEO-GEO absente" in str(exc)
    else:
        raise AssertionError("CartDump accepted a missing header")
    print(f"{core.kind}: P1 vectors, P2 banks, bounds, serial frames, header and CRC retry verified")


def test_cart_banked_export():
    mib = 1 << 20
    assert suggest_dump_sizes(mib // 2) == (512, 0, 0)
    assert suggest_dump_sizes(mib + mib // 2) == (1024, 512, 0)
    assert suggest_dump_sizes(2 * mib) == (1024, 1024, 0)
    assert suggest_dump_sizes(3 * mib) == (1024, 1024, 2)
    assert suggest_dump_sizes(3 * mib + 1024) == (1024, 1024, 3)
    assert suggest_dump_sizes(9 * mib) == (1024, 1024, 8)
    for unsupported in (0, mib + 1, 9 * mib + 1024, 0xFFFFFFFF):
        assert suggest_dump_sizes(unsupported) is None

    cart = emu.make_cart("test")
    bank_0, bank_1 = cart.data[mib:2 * mib], cart.data[2 * mib:]
    banks = (bank_0, bank_1, bank_0)
    worker = BenchWorker()

    class BankedLink:
        commands = {"cartdump": True}
        port = Port("TEST", "console", "Test")
        cancel_on_bank = None

        def command(self, line, *, quiet):
            name, address, count, selector = line.split()
            assert quiet and name == "CartDump"
            address, count, selector = int(address[1:], 16), int(count), int(selector)
            if selector == self.cancel_on_bank:
                worker.cancel.set()
            offset = address - 0x200000
            data = banks[selector - 1][offset:offset + 2 * count]
            crc = binascii.crc_hqx(data, 0xFFFF)
            return f"CD1 {address:08X} {selector:04X} {count:04X} {data.hex().upper()} {crc:04X}"

    worker.link = BankedLink()
    with tempfile.TemporaryDirectory() as path:
        worker.dump_cart(path, 0, 1024, len(banks))
        output, = Path(path).iterdir()
        assert (output / "P2.bin").read_bytes() == b"".join(banks)
        for index, bank in enumerate(banks):
            assert (output / f"P2-bank{index:02d}.bin").read_bytes() == bank
        assert not (output / "P1.bin").exists()
        assert any("banque 2 identique à la banque 0" in str(item) for item in worker.events.queue)
        assert ("progress", (3 * mib, 3 * mib)) in worker.events.queue
    with tempfile.TemporaryDirectory() as path:
        worker.link.cancel_on_bank = 2
        worker.dump_cart(path, 0, 1024, len(banks))
        assert not list(Path(path).iterdir())
    print("Banked export: size hints, first and last blocks, mirrored banks and cancellation verified")


def test_plans():
    host = emu.Host(emu.Core(), ROM)
    assert emu.test_plan(host, ["testwatchdog"], True) == [
        ("cmd", "testwatchdog", True), ("wait", 2.0), ("cmd", "testwatchdog", True),
    ]
    for kind, run, skip in (("test", "CartTest", "CartDiag"), ("diag", "CartDiag", "CartTest")):
        host.core.load_cart(kind)
        plan = emu.test_plan(host, [], True)
        assert ("cmd", run, False) in plan
        assert any(step[:3] == ("skip", skip, "NA") for step in plan)
        assert emu.test_plan(host, [skip], True) == [("cmd", skip, False)]
    print("Test plans: case-insensitive watchdog, appropriate cartridge test")


def test_sprite_pairing():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        p1 = bytearray(0x200)
        p1[0x100:0x107] = b"NEO-GEO"
        (path / "test-p1.p1").write_bytes(p1)
        (path / "test-c1.c1").write_bytes(b"\x01" * 64)
        (path / "test-c3.c3").write_bytes(b"\x02" * 64)
        cart = emu.load_cartridge(path)
        assert cart.tiles.sprite(0) is None
        assert "sprite preview disabled" in cart.report()
        (path / "test-c3.c3").rename(path / "test-c2.c2")
        cart = emu.load_cartridge(path)
        assert cart.tiles.c == b"\x01\x02" * 64
        assert cart.tiles.sprite(0) is not None
    print("Sprite preview: consecutive C ROM pairs interleave, incomplete pairs are reported")


if __name__ == "__main__":
    test_host_reset(None)
    if len(sys.argv) > 1:
        test_host_reset(sys.argv[1])
        test_cart_dump(sys.argv[1])
    test_trace_v2()
    test_extension_descriptions()
    test_cart_dump()
    test_cart_banked_export()
    test_plans()
    test_sprite_pairing()
