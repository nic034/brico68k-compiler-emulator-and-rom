"""Host recovery, TRACE v2, test planning and cartridge preview on the packaged emulator.

python emulator/test/test_emulator.py [C core]
"""
import binascii
import hashlib
import json
import struct
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import Brico68k_Emulator as emu
from BricoNeo_Atelier import (AtelierError, BANKING_PROFILES, BenchWorker, Port, SerialLink,
                            parse_cart_block, suggest_dump_sizes)

ROM = (ROOT / "rom" / "ROM.BIO").read_bytes()


def serial_fixture(worker, respond):
    class ConsoleEndpoint:
        response = b""

        def write(self, data):
            line = data.decode("ascii").removesuffix("\r")
            result = respond(line)
            self.response = f"{line}\r\n{result}\r\n\x1b[95m> \x1b[0m".encode("ascii")
            return len(data)

        @property
        def in_waiting(self):
            return min(len(self.response), 173)

        def read(self, size):
            chunk, self.response = self.response[:size], self.response[size:]
            return chunk

    worker.link = SerialLink(Port("TEST", "console", "Test"), worker.log)
    worker.link.endpoint = ConsoleEndpoint()
    worker.link.commands = {"cartdump": True, "cartbank": True}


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
    assert len(exts) == 38
    assert all(not desc.startswith(("NI - ", "BZ - ", "Nic034 - ")) for _, _, _, desc in exts)
    help_output = emu.help_text(emu.Host(emu.Core(), ROM))
    assert "TestVectors => Vector table switch, system ROM / cartridge (REG_SWPBIOS / REG_SWPROM). No WRAM." in help_output
    assert "Echo => Returns P1. No WRAM." in help_output
    print("Extension list: 38 plain descriptions")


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


def test_sma_pvc(full=False):
    """Run the assembled 68000 extension on a cartridge bus with mapper registers."""
    mib = 1 << 20
    data = hashlib.shake_128(b"SMA and PVC fixtures").digest(8 * mib)
    # Register, write-bit order from most to least significant, bank 1 and last LUT offsets.
    # NeoGeoDev NEO-SMA; MAME src/devices/bus/neogeo/prot_sma.cpp and src/mame/snk/neogeo.cpp.
    sma_cases = (
        (0x2FFFF0, (5, 12, 10, 8, 6, 14), 0x100000, 0x598000),
        (0x2FFFC0, (12, 14, 6, 7, 9, 5), 0x100000, 0x600000),
        (0x2FFFC0, (13, 11, 2, 14, 8, 4), 0x100000, 0x6E8000),
        (0x2FFFE4, (9, 3, 6, 15, 12, 14), 0x020000, 0x4C0000),
        (0x2FFFE4, (11, 12, 6, 1, 3, 15), 0x030000, 0x4C0000),
        (0x2FFFEC, (5, 10, 3, 7, 14, 15), 0x100000, 0x61A800),
    )

    def make_host(profile, case=None, ngh=0):
        api, attach, read16, read8, write16, write8, fast = emu._make_neo()
        fixture = SimpleNamespace(base=0, low=0, high=0, present=True, writes=[], prng_reads=0)
        if case:
            register, order, second, last = case
            offsets = {0: 0, 1: second, profile.max_banks - 1: last}
            if profile.sma_id == 3:  # Garou AES maps this pair to the same offset.
                offsets[profile.max_banks - 2] = last

        def mapped_read(address):
            if not 0x200000 <= address < 0x300000:
                return read16(address)
            if case:
                if address == 0x2FE446:
                    return 0x9A37 if fixture.present else 0xFFFF
                if address in profile.prng_words:
                    fixture.prng_reads += 1
                    return 0x2345
            elif address == 0x2FE446:
                return 0  # PVC RAM at the SMA identification address
            elif address >= 0x2FE000:
                raise AssertionError(f"PVC ROM read reached RAM at ${address:X}")
            pos = fixture.base + address - 0x200000
            return (data[pos] << 8) | data[pos + 1]

        def mapped_write(address, value):
            if not 0x200000 <= address < 0x300000:
                write16(address, value)
                return
            fixture.writes.append((address, value))
            if case:
                assert address == register
                index = 0
                for bit in order:
                    index = (index << 1) | ((value >> bit) & 1)
                fixture.base = offsets.get(index, index * 0x800)
            else:
                assert address in (0x2FFFF0, 0x2FFFF2)
                if address == 0x2FFFF0:
                    fixture.low = value
                else:
                    fixture.high = value
                fixture.base = (fixture.low >> 8) | (fixture.high << 8)
                fixture.low = (fixture.low & 0xFE00) | 0xA0
                fixture.high &= 0x7FFF

        def byte_write(address, value):
            assert not 0x200000 <= address < 0x300000, "mapper requires a word write"
            write8(address, value)

        attach(emu.M68K(mapped_read, read8, mapped_write, byte_write, fast=fast))
        core = emu.Core()
        core.lib = SimpleNamespace(**api)
        core.load(ROM)
        if ngh:
            header = bytearray(mib)
            header[0x100:0x108] = b"NEO-GEO\0"
            header[0x108:0x10A] = ngh.to_bytes(2, "big")
            header[0x10A:0x10E] = (mib * 9).to_bytes(4, "big")
            core.load_cart(emu.CartImage("game", bytes(header)))
        core.power_on()
        core.lib.neo_run_frame()
        return emu.Host(core, ROM), fixture

    def exchange(host, line):
        assert host.start(line) is None
        for _ in range(64):
            host.core.lib.neo_run(16000)
            result = host.poll()
            if result:
                status, response, _ = result
                assert status == "eot", (line, result)
                return response
        raise AssertionError(f"Missing EOT from {line}")

    def read(host, address, count, selector):
        response = exchange(host, f"CartBank ${address:X} {count // 2} ${selector:X}")
        return parse_cart_block(response, address, count, selector)

    def rejected(host, fixture, line):
        before = len(fixture.writes)
        assert exchange(host, line).startswith("ERROR:"), line
        assert len(fixture.writes) == before

    for profile, case in zip(BANKING_PROFILES[1:7], sma_cases):
        host, fixture = make_host(profile, case)
        selector = profile.sma_id << 8
        register, order, second, last = case
        for bank in range(profile.max_banks):
            offset = {0: 0, 1: second, profile.max_banks - 1: last}.get(bank, bank * 0x800)
            if profile.sma_id == 3 and bank == profile.max_banks - 2:
                offset = last
            value = sum(((bank >> n) & 1) << bit for n, bit in enumerate(reversed(order)))
            assert read(host, 0x200084, 8, selector | bank) == data[offset + 0x84:offset + 0x8C]
            assert fixture.writes[-2:] == [(register, value), (register, 0)] and fixture.base == 0
        assert read(host, 0x200000, 1000, selector | 1) == data[second:second + 1000]
        for address in profile.hidden_words:
            rejected(host, fixture, f"CartBank ${address - 2:X} 2 ${selector:X}")
            rejected(host, fixture, f"CartBank ${address:X} 1 ${selector:X}")
        rejected(host, fixture, f"CartBank $200000 1 ${selector | profile.max_banks:X}")
        fixture.present = False
        rejected(host, fixture, f"CartBank $200000 1 ${selector:X}")
        assert fixture.prng_reads == 0
        print(f"68000: {profile.label}, {profile.max_banks} selectors, overlays and return to bank 0")

    pvc_profile = BANKING_PROFILES[-1]
    host, fixture = make_host(pvc_profile)
    for bank in range(pvc_profile.max_banks):
        selector = 0x8000 | bank << 1
        before_tail = bank * mib + 0xFDFFE
        assert read(host, 0x2FDFFE, 2, selector) == data[before_tail:before_tail + 2]
        end = (bank + 1) * mib
        assert read(host, 0x201FFE, 2, selector | 1) == data[end - 2:end]
        assert fixture.writes[-4:] == [(0x2FFFF0, 0), (0x2FFFF2, (bank << 12) | 0xFE0),
                                       (0x2FFFF0, 0), (0x2FFFF2, 0)]
        assert fixture.base == 0
    for line in ("CartBank $2FDFFE 2 $8000", "CartBank $2FE000 1 $8000", "CartBank $201FFE 2 $8001",
                 "CartBank $200000 1 $8010", "CartBank $200000 1 $1008000", "CartBank $000000 1 $8000",
                 "CartBank $200001 1 $0100", "CartBank $200000 501 $8000", "CartBank $200000 0 $8000",
                 "CartBank $200000 1 $0700", "CartDump $200000 1 $8000"):
        rejected(host, fixture, line)
    print("68000: 8 PVC bank pairs, exact main/tail boundaries, invalid requests rejected before writes")

    if not full:
        nghs = (0x0251, 0x0253, 0x0253, 0x0256, 0x0256, 0x0257, 0x0268, 0x0271)
        for index, (case, ngh) in enumerate(zip((*sma_cases, None, None), nghs), start=1):
            profile = BANKING_PROFILES[index]
            scan_host, fixture = make_host(profile, case, ngh)
            worker = BenchWorker()
            serial_fixture(worker, lambda line: exchange(scan_host, line))
            worker.scan_cart()
            result, = (args[0] for kind, args in worker.events.queue if kind == "cart_scan")
            assert (result.ngh, result.profile_index, result.sampled_banks) == (ngh, index, profile.max_banks)
            assert result.distinct_samples > 1 and fixture.base == 0 and not fixture.prng_reads
            assert [(row.address, row.bank) for row in result.rows[:2]] == [(0, None), (0x200000, None)]
            assert [row.bank for row in result.rows[2:]] == list(range(profile.max_banks))
            assert all(row.size == (96 if case else 128) and len(row.sha256) == 64 for row in result.rows[2:])
            if profile.sma_id == 3:
                assert result.rows[-1].same_as == profile.max_banks - 2
                assert result.rows[-1].sha256 == result.rows[-2].sha256
        standard = emu.Core()
        standard.load(ROM)
        standard.load_cart("test")
        standard.power_on()
        standard.lib.neo_run_frame()
        scan_host = emu.Host(standard, ROM)
        serial_fixture(worker, lambda line: exchange(scan_host, line))
        worker.scan_cart()
        kind, args = tuple(worker.events.queue)[-1]
        assert kind == "cart_scan" and args[0].profile_index == 0 and args[0].sampled_banks == 0
        assert [(row.address, row.bank, row.size) for row in args[0].rows] == [(0, None, 96), (0x200000, None, 96)]
        assert standard.lib.neo_cart_writes() == 0
        print("Serial scan: six SMA variants and both PVC presets detected, unknown PCB read without writes")

    # The full switch exercises every 68000 block. The default CI run uses the 68000
    # for the first and last blocks of each span and keeps the file checks identical.
    for profile, case in ((BANKING_PROFILES[1], sma_cases[0]), (pvc_profile, None)):
        host, fixture = make_host(profile, case)
        edges = set()
        for address, size, selector in profile.spans(0, mib):
            if address is not None and size:
                edges.update(((address, selector), (address + (size - 1) // 1000 * 1000, selector)))

        def respond(line):
            name, address, count, selector = line.split()
            assert name == "CartBank"
            address, count, selector = int(address[1:], 16), int(count), int(selector)
            if full or (address, selector) in edges:
                return exchange(host, line)
            offset = address - 0x200000
            if not case and selector & 1:
                offset += 0xFE000
            block = data[offset:offset + 2 * count]
            return (f"CD1 {address:08X} {selector:04X} {count:04X} {block.hex().upper()} "
                    f"{binascii.crc_hqx(block, 0xFFFF):04X}")

        worker = BenchWorker()
        serial_fixture(worker, respond)
        with tempfile.TemporaryDirectory() as path:
            worker.dump_cart(path, 0, 1024, 1, profile)
            output, = Path(path).iterdir()
            rom_view = bytearray(data[:mib])
            if case:
                for address in profile.hidden_words:
                    offset = address - 0x200000
                    rom_view[offset:offset + 2] = b"\xFF\xFF"
                mapping = json.loads((output / "P2-map.json").read_text(encoding="utf-8"))
                assert list(profile.hidden_words) == mapping["padded_cpu_word_addresses"]
                assert mapping["banks"][0]["sha256"] == hashlib.sha256(rom_view).hexdigest()
                assert not (output / "P2.bin").exists()
            else:
                assert (output / "P2.bin").read_bytes() == rom_view
            assert (output / "P2-bank00.bin").read_bytes() == rom_view
            assert fixture.base == 0 and not fixture.prng_reads
        print(f"{profile.label}: verified 1 MiB export{' entirely from the 68000' if full else ''}")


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
    test_sma_pvc()
    test_plans()
    test_sprite_pairing()
