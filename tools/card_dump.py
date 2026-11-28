"""Convert a complete set of CardDump pages from a PuTTY text log."""
import argparse
import re
from pathlib import Path

def parse(text, size):
    rows = {}
    for line in text.splitlines():
        m = re.fullmatch(r"\s*([0-9A-Fa-f]{8})\s*:\s*((?:[0-9A-Fa-f]{2}\s*){16})", line)
        if not m:
            continue
        address = int(m[1], 16)
        data = bytes.fromhex(m[2])
        if address in rows and rows[address] != data:
            raise ValueError(f"Conflicting samples at {address:08X}")
        rows[address] = data
    expected = list(range(0x800000, 0x800000 + size * 2, 32))
    if set(rows) != set(expected):
        raise ValueError("Missing or unexpected rows; capture one complete plane only")
    return [(a, rows[a]) for a in expected]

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

def main():
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["CardFull", "CardCompact"])
    p.add_argument("log", type=Path)
    p.add_argument("--size", type=int, default=2048, choices=[2048,4096,8192,16384])
    p.add_argument("--binary", type=Path)
    a = p.parse_args()
    rows = parse(a.log.read_text(errors="replace"), a.size)
    print("\n".join(render(rows, a.mode == "CardCompact")))
    print(f"Bytes captured: {a.size}")
    if a.binary:
        a.binary.write_bytes(b"".join(data for _, data in rows))

if __name__ == "__main__":
    main()
