"""Release notes for one fork version, read from the repository (used by .github/workflows/release.yml).

python .github/release_notes.py VERSION      e.g. 1.35-nic034-25

Prints: the files of the release with their versions and the ROM's SHA-256, then the
CHANGELOG.md section whose title names VERSION. Fails when the ROM, the source or the
changelog disagree with VERSION, so a release cannot carry the wrong files."""
import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def app_version(script):
    m = re.search(r'^APP_VERSION = "([^"]+)"', (ROOT / script).read_text(encoding="utf-8"), re.M)
    if not m:
        sys.exit(f"no APP_VERSION in {script}")
    return m[1]


def main(version):
    define = (ROOT / "source" / "inc" / "define.inc").read_text(encoding="utf-8")
    fork = re.search(r'macro FORK_VERSION\s+dc\.b "([^"]+)"', define)
    if not fork or fork[1] != version:
        sys.exit(f"FORK_VERSION in source/inc/define.inc is {fork[1] if fork else '?'}, not {version}")
    rom = (ROOT / "rom" / "ROM.BIO").read_bytes()
    if version.encode() not in rom:
        sys.exit(f"rom/ROM.BIO does not contain {version}: rebuild it")
    sha = hashlib.sha256(rom).hexdigest()
    listed = (ROOT / "rom" / "ROM.BIO.sha256").read_text(encoding="utf-8").split()[0]
    if listed != sha:
        sys.exit("rom/ROM.BIO.sha256 does not match rom/ROM.BIO")

    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    sections = re.split(r"(?m)^(?=## )", changelog)
    mine = [s for s in sections if s.startswith("## ") and re.search(rf"\b{re.escape(version)}\b", s.splitlines()[0])]
    if not mine:
        sys.exit(f"no CHANGELOG.md section titled with {version}")

    compiler, emulator = app_version("Brico68k_Compiler.py"), app_version("Brico68k_Emulator.py")
    out = [
        f"Brico68k ROM **{version}** for the BricoNeo (Brico16Bits host firmware), with "
        f"**Brico68k Compiler {compiler}** and **Brico68k Emulator {emulator}**.",
        "",
        "| File | What it is |",
        "|---|---|",
        f"| `ROM.BIO` | 128 KB image, loaded whole by the BricoNeo. SHA-256 `{sha}` (also in `ROM.BIO.sha256`) |",
        f"| `Brico68k_Compiler.py` | Brico68k Compiler {compiler}: builds `ROM.BIO` from the repository's `source/` |",
        f"| `Brico68k_Emulator.py` | Brico68k Emulator {emulator}: tests the ROM without a console |",
        "",
        "Python 3.8+, standard library only. Drop `ROM.BIO` at the root of the BricoNeo drive (RAM only) "
        "or in a bank folder; `Version` on the console must print the version above.",
        "",
        mine[0].rstrip(),
        "",
    ]
    print("\n".join(out))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
