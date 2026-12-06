"""Host recovery, test planning and cartridge preview on the packaged emulator.

python emulator/test/test_emulator.py [C core]
"""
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
    test_plans()
    test_sprite_pairing()
