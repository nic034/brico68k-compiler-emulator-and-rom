"""Run CardInfo from the packaged ROM with the Python core and, optionally, a C core."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import Brico68k_Emulator as emu


ROM = (ROOT / "rom" / "ROM.BIO").read_bytes()


def run_profile(core_path):
    core = emu.Core(core_path)
    core.load(ROM)
    core.load_card("none")
    core.power_on()
    host = emu.Host(core, ROM)
    for _ in range(60):
        core.lib.neo_run_frame()

    def run(line):
        state, output, elapsed = host.run_blocking(line)
        assert state == "eot" and elapsed < 3, (line, state, elapsed, output)
        return output

    def sample(line, verdict="INFO"):
        output = run(line)
        assert f"=> {verdict}:" in output, output
        return [int(word, 16) for row in output.splitlines()
                if re.fullmatch(r"(?:[0-9A-F]{4} ){1,64}", row.upper()) for word in row.split()]

    assert "card absent or partially inserted" in run("CardInfo 0 0")
    assert "P1=0..16320" in run("CardInfo 16321 0")
    assert "P1=0..16320" in run("CardInfo -1 0")
    assert "P2=0 common or 1 attribute" in run("CardInfo 0 2")
    core.load_card("snk")
    assert "STATUS_B=$004F" in run("CardInfo 0 0")
    assert "card WRITE PROTECTED" in run("TestInp")
    header = bytes(word & 0xFF for word in sample("CardInfo 0 0"))
    assert len(header) == 64 and header[0x0A:0x0C] == b"\x10\x00"
    assert header[0x20:0x30:2] == b"NEO-GEO\x80" and header[0x30] == 2
    assert sample("CardInfo 0 1") == [0xFFFF] * 64
    assert bytes(word & 0xFF for word in sample("CardInfo 64 0"))[:8] == b"\x00\x09\x99\x05\xFF\x00\x00\x00"
    fat = bytes(word & 0xFF for word in sample("CardInfo 192 0"))
    assert fat == bytes(word & 0xFF for word in sample("CardInfo 256 0"))
    assert fat[:6] == b"\x02\x02\x02\x02\x02\x01" and header[0x0D] == header[0x0E] == sum(fat) & 0xFF
    assert sample("CardInfo 16320 0") == sample("CardInfo 1984 0")

    core.load_card("cis")
    expected = [0xFF01, 0xFFFF, 0xFF03, 0xFFFF, 0xFF64, 0xFFFF, 0xFF01, 0xFFFF,
                0xFFFF, 0xFFFF, 0xFF14, 0xFFFF, 0xFF00]
    assert sample("CardInfo 0 1") == expected + [0xFFFF] * (64 - len(expected))
    assert core.lib.neo_peek16(0x800000) == 0xFF00  # switched back to common without another CardInfo
    assert sample("CardInfo 2 1")[:4] == expected[2:6]
    assert sample("CardInfo 16320 1") == [0xFFFF] * 64

    # A slice is short enough to eject after attribute selection and before EOT.
    assert host.start("CardInfo 0 1") is None
    for _ in range(1000):
        core.lib.neo_run(128)
        if core.lib.neo_peek16(0x800000) == 0xFF01:
            break
    else:
        raise AssertionError("CardInfo did not select attribute memory")
    core.load_card("none")
    core.lib.neo_run_frame()
    result = host.poll()
    assert result and result[0] == "eot" and "=> CHECK: card detect changed" in result[1], result
    core.load_card("cis")
    assert core.lib.neo_peek16(0x800000) == 0xFF00
    print(f"{core.kind}: CardInfo media, bounds, removal and latch cleanup OK")


def run_unstable_read():
    core = emu.Core()
    api, attach, read16, read8, write16, write8, fast = emu._make_neo()
    card_reads = []
    writes = []

    def unstable_word(address):
        word = read16(address)
        if address == 0x800000:
            card_reads.append(address)
            if len(card_reads) == 2:
                return word ^ 1
        return word

    def watch_word(address, value):
        writes.append(address)
        write16(address, value)

    def watch_byte(address, value):
        writes.append(address)
        write8(address, value)

    attach(emu.M68K(unstable_word, read8, watch_word, watch_byte, fast=fast))
    core.lib.__dict__.update(api)
    core.load(ROM)
    core.load_card("cis")
    core.power_on()
    for _ in range(60):
        core.lib.neo_run_frame()
    writes.clear()
    state, output, _ = emu.Host(core, ROM).run_blocking("CardInfo 0 1")
    assert state == "eot" and "=> CHECK: repeated word differs" in output, output
    assert len(card_reads) == 2
    assert [a for a in writes if 0x3A0000 <= a < 0x3A0020] == [
        0x3A0015, 0x3A0007, 0x3A0019, 0x3A0009, 0x3A0019]
    assert all(not 0x800000 <= a < 0xC00000 for a in writes)
    assert core.lib.neo_peek16(0x800000) == 0xFF00
    print("python: unstable double read reported, no card writes or unlocks")


if __name__ == "__main__":
    run_profile(None)
    run_unstable_read()
    if len(sys.argv) > 1:
        run_profile(sys.argv[1])
