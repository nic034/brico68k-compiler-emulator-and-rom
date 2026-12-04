"""Rebuild a memory card image from the CardDump pages of a BricoNeo console log.

Usage: python tools/card_dump.py CardFull|CardCompact LOG [--plane common|attribute]
                                 [--size 2048|4096|8192|16384] [--binary OUT.bin]

LOG is a text capture of the BricoNeo console (PuTTY "All session output", or the
emulator's output). Run `CardDump $0000 0`, `CardDump $0100 0`... first: one page is
256 card bytes. Only the rows of the chosen plane are used (each page starts with
"COMMON - low byte" or "ATTRIBUTE - low byte"); rows past --size are ignored. The same
row captured twice with different bytes stops the tool: the card read is not stable.
"""
import argparse
import re
import sys
from pathlib import Path

CARD_BASE = 0x800000
ROW_BYTES = 16
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
ROW = re.compile(r"\s*([0-9A-Fa-f]{8})\s*:\s*((?:[0-9A-Fa-f]{2}\s*){16})")
PLANES = {"COMMON - low byte": "common", "ATTRIBUTE - low byte": "attribute"}


def parse(text, size, plane="common"):
    """Rows of one plane, in address order: [(cpu_address, 16 bytes)].

    Returns (rows, notes). Raises ValueError when a row is missing or captured
    twice with different bytes."""
    rows = {}
    current = None
    checks = 0
    extra = set()
    for line in ANSI.sub("", text).splitlines():
        line = line.strip("\r")
        title = line.strip()
        if title in PLANES:
            current = PLANES[title]
            continue
        if title.startswith("=> CHECK:") and current == plane:
            checks += 1
            continue
        m = ROW.fullmatch(line)
        if not m or current != plane:
            continue
        address = int(m[1], 16)
        data = bytes.fromhex(m[2])
        if not CARD_BASE <= address < CARD_BASE + size * 2:
            extra.add(address)
            continue
        if address in rows and rows[address] != data:
            raise ValueError(f"{plane} row {address:08X} captured twice with different bytes:"
                             f" {rows[address].hex(' ').upper()} / {data.hex(' ').upper()}")
        rows[address] = data
    expected = range(CARD_BASE, CARD_BASE + size * 2, ROW_BYTES * 2)
    missing = [a for a in expected if a not in rows]
    if missing:
        pages = sorted({(a - CARD_BASE) // 2 & ~0xFF for a in missing})
        raise ValueError(f"{len(missing)} {plane} row(s) missing; run: "
                         + ", ".join(f"CardDump ${p:04X} {int(plane == 'attribute')}" for p in pages))
    notes = []
    if checks:
        notes.append(f"{checks} {plane} page(s) ended with a CHECK line: their complete rows are kept,"
                     " look at the log for the reason")
    if extra:
        notes.append(f"{len(extra)} {plane} row(s) past {size} bytes ignored")
    return [(a, rows[a]) for a in expected], notes


def period(data):
    """Smallest power-of-two period (>= 256 bytes) the image repeats with, or None.

    A repeat can come from the card's address decoding (a smaller card is seen
    again further on) or from the data itself: it is a hint, not a capacity."""
    if len(set(data)) < 2:
        return None
    p = 256
    while p < len(data):
        if all(data[i:i + p] == data[:p] for i in range(p, len(data), p)):
            return p
        p *= 2
    return None


def render(rows, compact=False):
    i = 0
    while i < len(rows):
        address, data = rows[i]
        hexpart = " ".join(f"{b:02X}" for b in data[:8]) + "  " + " ".join(f"{b:02X}" for b in data[8:])
        ascii_part = "".join(chr(b) if 32 <= b <= 126 else "." for b in data)
        yield f"{address:08X} : {hexpart}  |{ascii_part}|"
        j = i + 1
        if compact:
            while j < len(rows) and rows[j][1] == data:
                j += 1
        if j > i + 1:
            yield f"         * {j-i-1} identical rows ({rows[i+1][0]:08X}-{rows[j-1][0]:08X})"
        i = j


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("mode", choices=["CardFull", "CardCompact"])
    p.add_argument("log", type=Path)
    p.add_argument("--plane", choices=["common", "attribute"], default="common")
    p.add_argument("--size", type=int, default=2048, choices=[2048, 4096, 8192, 16384])
    p.add_argument("--binary", type=Path, help="write the bytes (one per card byte) to this file")
    a = p.parse_args(argv)
    try:
        rows, notes = parse(a.log.read_text(errors="replace"), a.size, a.plane)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print("\n".join(render(rows, a.mode == "CardCompact")))
    data = b"".join(d for _, d in rows)
    print(f"Bytes captured: {len(data)} ({a.plane})")
    for note in notes:
        print(f"Note: {note}")
    rep = period(data)
    if rep:
        print(f"Note: the {len(data)} bytes repeat every {rep} bytes (a smaller card seen again,"
              " or repeated data: not a capacity measure)")
    if a.binary:
        a.binary.write_bytes(data)
        print(f"Written: {a.binary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
