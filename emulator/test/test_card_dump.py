"""CardDump test bench: the ROM's memory card hex dump, run in the emulator, and tools/card_dump.py.

python emulator/test/test_card_dump.py [ROM] [C core]
ROM defaults to rom/ROM.BIO. Checks: no card (N/A), parameter bounds, every byte of
the SNK fixture's common plane against the bus, the CIS attribute plane, mirrors past
the card, the plane titles, card removal during a page, an unstable read, the card
register writes (locked, never unlocked, common mode restored, no write in the card
window), the Brico16Bits rules (rule check), and the log parser on the real output.
"""
import contextlib
import io
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import Brico68k_Emulator as emu
import card_dump

ROM_PATH = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "rom" / "ROM.BIO"
ROM = ROM_PATH.read_bytes()
ROW = re.compile(r"([0-9A-F]{8}) : ((?:[0-9A-F]{2} {1,2}){16})")
CARD_REGS = range(0x3A0000, 0x3A0020)


def boot(core):
    core.load(ROM)
    core.power_on()
    for _ in range(60):
        core.lib.neo_run_frame()
    return emu.Host(core, ROM)


def rows_of(output):
    rows = []
    for line in output.splitlines():
        m = ROW.fullmatch(line.rstrip("\r"))
        if m:
            rows.append((int(m[1], 16), bytes.fromhex(m[2])))
    return rows


def run_profile(core_path):
    core = emu.Core(core_path)
    core.load_card("none")
    host = boot(core)

    def run(line, verdict):
        state, output, elapsed = host.run_blocking(line)
        assert state == "eot" and elapsed < 3, (line, state, elapsed, output)
        assert output.rstrip().splitlines()[-1].startswith(f"=> {verdict}"), (line, output)
        return output

    def bus_bytes(start, count):
        return bytes(core.lib.neo_peek16(0x800000 + 2 * (start + i)) & 0xFF for i in range(count))

    # No card, and every bad parameter (checked before the card).
    run("CardDump 0 0", "N/A")
    for line in ("CardDump $80 0", "CardDump $4000 0", "CardDump -1 0", "CardDump $100 2"):
        assert "P1=$0000..$3F00 step $100; P2=0 or 1" in run(line, "ERROR"), line

    # SNK fixture: the eight common pages are the bus bytes, 16 rows each, CPU addresses.
    core.load_card("snk")
    log = []
    for page in range(0, 0x800, 0x100):
        out = run(f"CardDump ${page:04X} 0", "INFO: 256 bytes read")
        assert out.splitlines()[0] == "COMMON - low byte", out
        rows = rows_of(out)
        assert [a for a, _ in rows] == [0x800000 + 2 * page + 32 * r for r in range(16)], rows
        assert b"".join(d for _, d in rows) == bus_bytes(page, 256), page
        log.append(f"> CardDump ${page:04X} 0\n{out}")
    image = bus_bytes(0, 2048)
    assert image[0x20:0x30:2] == b"NEO-GEO\x80"
    # Past the 2 KiB card: the decoding repeats it, as in CardInfo.
    assert rows_of(run("CardDump $3F00 0", "INFO"))[0][1] == image[0x700:0x710]

    # CIS profile: attribute plane, then common mode is back.
    core.load_card("cis")
    out = run("CardDump 0 1", "INFO: 256 bytes read")
    assert out.splitlines()[0] == "ATTRIBUTE - low byte", out
    attr = b"".join(d for _, d in rows_of(out))
    assert attr[:13] == bytes([1, 0xFF, 3, 0xFF, 0x64, 0xFF, 1, 0xFF, 0xFF, 0xFF, 0x14, 0xFF, 0]), attr[:16]
    assert core.lib.neo_peek16(0x800000) == 0xFF00
    log.append(f"> CardDump $0000 1\n{out}")

    # Card pulled out in the middle of an attribute page.
    assert host.start("CardDump 0 1") is None
    for _ in range(1000):
        core.lib.neo_run(128)
        if core.lib.neo_peek16(0x800000) == 0xFF01:
            break
    else:
        raise AssertionError("CardDump did not select attribute memory")
    core.load_card("none")
    core.lib.neo_run_frame()
    result = host.poll()
    for _ in range(200):
        if result:
            break
        core.lib.neo_run_frame()
        result = host.poll()
    assert result and result[0] == "eot" and "=> CHECK: card removed" in result[1], result
    core.load_card("cis")
    assert core.lib.neo_peek16(0x800000) == 0xFF00

    # The parser rebuilds the same bytes from the console text.
    text = "\n".join(log)
    rows, notes = card_dump.parse(text, 2048, "common")
    assert b"".join(d for _, d in rows) == image and not notes, notes
    rows, _ = card_dump.parse(text, 256, "attribute")
    assert b"".join(d for _, d in rows) == attr
    try:
        card_dump.parse(text, 4096, "common")
    except ValueError as e:
        assert "CardDump $0800 0" in str(e), e
    else:
        raise AssertionError("missing pages not reported")
    bad = text.replace("00800020 : 42", "00800020 : 43", 1) + "\n" + log[0].split("\n", 1)[1]
    try:
        card_dump.parse(bad, 2048, "common")
    except ValueError as e:
        assert "captured twice" in str(e), e
    else:
        raise AssertionError("conflicting rows not reported")
    print(f"{core.kind}: CardDump pages, bounds, planes, removal and parser OK")


def run_unstable_and_writes():
    core = emu.Core()
    api, attach, read16, read8, write16, write8, fast = emu._make_neo()
    reads = []
    writes = []

    def unstable_word(address):
        word = read16(address)
        if address == 0x800020:          # second row, first byte
            reads.append(address)
            if len(reads) == 2:
                return word ^ 0x10
        return word

    def watch_word(address, value):
        writes.append(address)
        write16(address, value)

    def watch_byte(address, value):
        writes.append(address)
        write8(address, value)

    attach(emu.M68K(unstable_word, read8, watch_word, watch_byte, fast=fast))
    core.lib.__dict__.update(api)
    core.load_card("snk")
    host = boot(core)
    writes.clear()
    state, output, _ = host.run_blocking("CardDump 0 0")
    assert state == "eot" and output.rstrip().endswith("=> CHECK: unstable read"), output
    assert len(rows_of(output)) == 1 and len(reads) == 2, output
    assert [a for a in writes if a in CARD_REGS] == [0x3A0015, 0x3A0007, 0x3A0019, 0x3A0019]
    assert not any(0x800000 <= a < 0xC00000 for a in writes)
    # A complete attribute page: locked, register select, common mode back, nothing else.
    writes.clear()
    state, output, _ = host.run_blocking("CardDump $100 1")
    assert state == "eot" and "=> INFO: 256 bytes read" in output, output
    assert [a for a in writes if a in CARD_REGS] == [0x3A0015, 0x3A0007, 0x3A0019, 0x3A0009, 0x3A0019]
    assert not any(0x800000 <= a < 0xC00000 for a in writes)
    print("python: unstable read reported, card locked, common mode restored, no card writes")


def run_putty_log():
    """A log as PuTTY writes it (colours, echo, CR LF: make_fake_console_log.py) gives the same image."""
    core = emu.Core()
    core.load_card("snk")
    host = boot(core)
    host.run_blocking("CardDump 0 0")   # common mode (the plane select is not set at power-on)
    image = bytes(core.lib.neo_peek16(0x800000 + 2 * i) & 0xFF for i in range(2048))
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "pages.txt"
        script.write_text("".join(f"CardDump ${page:04X} 0\n" for page in range(0, 0x800, 0x100)))
        log = Path(tmp) / "putty.log"
        subprocess.run([sys.executable, str(ROOT / "emulator" / "make_fake_console_log.py"),
                        str(ROOT / "Brico68k_Emulator.py"), str(script), str(log), "--card", "snk"],
                       check=True, capture_output=True)
        raw = log.read_bytes()
        assert b"\x1b[" in raw and b"\r\n" in raw
        rows, notes = card_dump.parse(raw.decode(errors="replace"), 2048, "common")
        assert b"".join(d for _, d in rows) == image and not notes, notes
        out = Path(tmp) / "card.bin"
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            assert card_dump.main(["CardFull", str(log), "--binary", str(out)]) == 0
        assert "Bytes captured: 2048 (common)" in shown.getvalue()
        assert out.read_bytes() == image
    print("python: PuTTY-style log (colours, echo, CR LF) -> the same 2048 bytes, --binary file too")


def run_rule_check():
    """The Brico16Bits rules as the emulator models them (Python core): no finding."""
    core = emu.Core()
    host = boot(core)
    for card in ("none", "snk", "cis"):
        core.load_card(card)
        for line in ("CardDump 0 0", "CardDump $3F00 0", "CardDump $100 1", "CardDump $80 0"):
            st, text, secs, findings = emu.check_command(host, line)
            assert st == "eot" and not findings, (card, line, findings, text)
    print("python: Brico16Bits rule check, no finding (3 cards x 4 commands)")


if __name__ == "__main__":
    run_profile(None)
    run_unstable_and_writes()
    run_putty_log()
    run_rule_check()
    if len(sys.argv) > 2:
        run_profile(sys.argv[2])
