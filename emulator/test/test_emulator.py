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

    core = emu.Core(None)
    host = emu.Host(core, ROM)
    image = bytearray(ROM)
    frames, words = [], []
    remaining = 0

    def watch(offset, _cycle):
        nonlocal remaining
        if remaining:
            remaining -= 1
            if not remaining:
                words.append((offset >> 1) & 0xFFFF)
        elif offset == 0x1FF02:
            remaining = 2
        elif offset == 0x1FF00:
            frames.append(words.copy())
            words.clear()

    def mailbox(command, ctr, arg0=0, arg1=0):
        struct.pack_into(">IIH", image, 0x1FFF0, arg0, arg1, 0)
        struct.pack_into(">HH", image, 0x1FFFC, command, ctr)
        core.load(image)

    def frame():
        core.lib.neo_run(60_000)
        assert len(frames) == 1, frames
        return frames.pop()

    def stopped(ctr):
        reply = frame()
        assert len(reply) == 5 and reply[0] == 0xDB02 and reply[4] == ctr, reply
        assert reply[1] & 0x8000
        return (reply[2] << 16) | reply[3]

    def healthy():
        assert host.run_blocking("Echo $1234")[:2] == ("eot", "0x1234\n")

    core.load(ROM)
    core.power_on()
    core.lib.neo_run_frame()
    healthy()

    # The stock Pico writes Continue/CTR=0 before forcing the reset.
    core.lib.neo_watch(watch)
    mailbox(1, 0)
    core.lib.neo_reset()
    first_pc = stopped(0)
    ssp = int.from_bytes(ROM[:4], "big")
    mailbox(2, 1)  # GET_REGS
    regs = frame()
    assert len(regs) == 37 and (regs[30] << 16) | regs[31] == ssp
    assert (regs[35] << 16) | regs[36] == first_pc

    address = 0x100100
    mailbox(5, 2, address, 0x8000ABCD)  # WRITE_MEM word
    assert frame() == []
    mailbox(5, 3, address + 1, 0xEF)  # WRITE_MEM byte
    assert frame() == []
    mailbox(3, 4, address, 1)  # READ_MEM
    assert frame() == [0xABEF]
    mailbox(3, 5, address, 256)
    assert frame() == [0xABEF] + [0] * 255
    mailbox(3, 6, address + 1, 1)
    assert frame() == []
    mailbox(3, 7, address, 257)
    assert frame() == []

    mailbox(0, 8)  # STEP into the watchdog/command polling loop
    step_pc = stopped(8)
    assert step_pc != first_pc
    target = step_pc + 12  # The 6-byte watchdog write and 6-byte command read.
    mailbox(4, 9, target, ssp)  # RUN_UNTIL must pass the intermediate trace.
    assert stopped(9) == target
    mailbox(4, 10, target, ssp + 4)  # The same target is filtered by the minimum SSP.
    core.lib.neo_run(60_000)
    assert not frames
    struct.pack_into(">H", image, 0x1FFF8, 1)  # BREAK keeps the request counter.
    core.load(image)
    stopped(10)

    mailbox(1, 11)  # CONTINUE clears T.
    core.lib.neo_run(60_000)
    assert not frames
    core.lib.neo_watch(None)
    healthy()
    status, output, _ = host.run_blocking("TestBus")
    assert status == "eot" and "=> Test success" in output, output
    core.lib.neo_reset()  # A later normal reset does not arm the debugger again.
    core.lib.neo_run_frame()
    healthy()
    print("TRACE v2: boot, all six commands, break, probe and normal reset verified")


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
    test_plans()
    test_sprite_pairing()
