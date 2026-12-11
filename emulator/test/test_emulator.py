"""Host recovery, TRACE v2, test planning and cartridge preview on the packaged emulator.

python emulator/test/test_emulator.py [C core]
"""
import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import Brico68k_Emulator as emu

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


def test_fork_labels():
    exts = emu.parse_extensions(ROM)
    upstream = {name for name, _, _, desc in exts if desc.startswith("BZ - ")}
    assert upstream == {"Echo", "Color", "TestFM", "TestSsg"}
    assert len(exts) == 36 and sum(desc.startswith("NI - ") for _, _, _, desc in exts) == 32
    help_output = emu.help_text(emu.Host(emu.Core(), ROM))
    assert "TestVectors => NI - Vector table switch, system ROM / cartridge (REG_SWPBIOS / REG_SWPROM). No WRAM." in help_output
    assert "Echo => BZ - Returns P1. No WRAM." in help_output
    print("Extension list: 32 NI labels and four BZ labels")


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
    test_trace_v2()
    test_fork_labels()
    test_plans()
    test_sprite_pairing()
