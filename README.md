# Brico68k Compiler, Emulator and ROM

A one-file tool that builds the **Brico68k** Neo Geo diagnostic ROM, a one-file emulator that tests it
without a console, and a ready-to-use build
of an extended Brico68k 1.36 with the 68000 debugger v2 and additional diagnostics.

The ROM runs on the **BricoNeo** board, driven by the **Brico16Bits** host firmware (stock
firmware works; `brico16bits/` holds an optional patch so 68000 exceptions are reported cleanly).
It is a BIOS-socket diagnostic for Neo Geo AES and MVS consoles. Its 68000 code follows what the
Brico16Bits code expects (see "How the ROM must talk to the BricoNeo" below).

| Path | What it is |
|---|---|
| `Brico68k_Compiler.py` | Brico68k Compiler 1.8 (Python 3.8+, standard library only, Tk window) |
| `Brico68k_Emulator.py` | Brico68k Emulator 1.31: AES diagnostics, virtual cartridges, memory card profiles and a TRACE v2 debugger |
| [`BricoNeo_Atelier.py`](BricoNeo_Atelier.py) | Pixel-art desktop interface for BricoNeo serial diagnostics, ROM uploads, flash banks and cartridge P ROM dumps |
| `rom/ROM.BIO` | Ready-to-use ROM, 128 KB, loaded whole by the BricoNeo: the code, each 32 KB quarter padded with its own byte, and the TestBus CRC table filled by Brico68k Compiler (SHA-256 in `rom/ROM.BIO.sha256`) |
| `brico16bits/` | Optional Brico16Bits patch (EXCPT: 68000 exception reports). Syntax-checked only, not built for the Pico, not run |
| `source/` | Firmware source used to build that ROM (vasm Motorola syntax) |
| `tools/` | MAME test bench and its synthetic test cartridge (game header + security code) |
| `emulator/` | Emulator core source (Neo Geo model + host) and its build script |
| `bench/` | BricoNeo console session, expected healthy output and [CardInfo test procedure](bench/CARDINFO.md) |
| `CHANGELOG.md` | What changed, release by release, with checksums and checks |
| `LICENSE` | MIT, as Aurelien34/Brico68k; third-party exceptions in `THIRD_PARTY_LICENSES.md` |

## Quick start

1. Install Python 3.8 or newer (python.org; on Windows tick "Add to PATH").
2. Double-click `Brico68k_Compiler.py`, or run `python Brico68k_Compiler.py`.
3. Click **Build**. The result is `output/ROM.BIO`.
4. Plug the BricoNeo in over USB, then click **Detect** and **Copy ROM.BIO**.
   `BANK0` is saved and loaded at start-up; the drive root loads into RAM only.

The vasm assembler and the vlink linker are taken care of automatically:

- **Windows x64 and Linux x64**: vasm 1.9d and vlink 0.17a are embedded in the script, so
  nothing is downloaded.
- **Other systems** (macOS...): the tool downloads their sources and builds them with gcc or
  clang. Without a C compiler, it installs the zig compiler through pip.

Everything the tool creates stays in `brico68k_compiler/` next to the script.

At start-up the window lists anything that is missing in a red box: source files, includes,
the embedded tools, or a writable output folder. It refuses to build until the list is empty.

Text mode:

```
python Brico68k_Compiler.py --check                      # only list missing files
python Brico68k_Compiler.py --cli                        # build ./source into ./output
python Brico68k_Compiler.py --cli --source github        # latest Aurelien34/Brico68k release
python Brico68k_Compiler.py --cli --source github:main   # upstream development branch
```

The GitHub sources are Aurelien's original code, **without** the fixes and tests of this
repository.

## BricoNeo Atelier

BricoNeo Atelier controls a BricoNeo board over USB serial. The French-language GUI reads the
extensions advertised by the active ROM, runs individual tests or a quick AES/MVS check, and
exports the serial log. It requires Python 3.9 or newer with Tkinter.

On Windows, run this command from the directory containing the script.

```powershell
py BricoNeo_Atelier.py
```

Atelier installs pySerial in its per-user application directory during the first port scan if
the module is missing. The first download needs an internet connection and runs in the background.
If the installation fails, click **Rechercher** to try again. On Windows, enable Tcl/Tk in the
Python installer. On Debian/Ubuntu, install `python3-tk` for the GUI and `python3-venv` if your
Python has no pip.

1. Select **BricoNeo Console** and click **Connecter**. Close any terminal using that COM port
   first. Atelier can recognise the Console and Data interfaces even when Windows lists both
   under a generic USB serial name.
2. In **ROM et banques**, fetch this repository's `rom/ROM.BIO` or open a local image. Atelier verifies
   the GitHub download against `ROM.BIO.sha256` from the same commit.
3. Click **Charger la ROM en RAM**. Atelier uses the BricoNeo Data COM port when it can identify it,
   or the console's `SendROMPart` command. Use **Écrire en flash** to save the active image to one of
   the four flash banks. The BricoNeo loads bank 0 at startup.

Click **Démo** or pass `--demo` to try the interface with simulated diagnostics. Starting with
`--demo` works offline and skips the installation.

### Cartridge program ROM dump

In **Cartouche**, **Dumper la cartouche** becomes available when the connected console
advertises `CartDump`. Atelier refreshes the command list when the firmware reports a ROM
loaded over USB storage or COM Data. If the button stays disabled, click **Actualiser les
commandes** and check **ROM active** at the top of the window.

With the fork ROM loaded, open **Cartouche** and click **Lire l’en-tête** to read the NGH
and declared program size at `$000108–$00010D`. Atelier proposes P1 and P2 sizes in KiB
and, above 2 MiB, the number of full P2 windows needed for a standard bank latch. The
header can disagree with the actual board layout. Check the proposed values against the
cartridge and edit the fields as needed. Enter 0 as a size to skip that window.

Click **Scanner P1/P2** to sample the fixed and currently mapped windows over the
BricoNeo console COM port. With `CartBank` available, the scan combines the NGH, the
SMA ID register where applicable, and changes in ROM data when switching banks. It
proposes the matching SMA or PVC profile when the tests agree and samples each window
in that profile. The **Résultats du scan** table lists the windows read, their base
addresses, sampled byte counts, SHA-256 prefixes and matching samples. The full dump
compares complete banks. The scan leaves an unidentified board in the visible-window
mode and uses the header for size hints.

Choose **Profil P2** in **Cartouche**. In the standard profile, use 0 for the currently
mapped window or 1–8 banks of 1,024 KiB for a standard latch. `CartDump` writes its
selector at `$2FFFF1` when a bank is selected. [Standard bank switching](https://wiki.neogeodev.org/index.php/Bankswitching)

For **SMA** or **PVC**, load ROM `1.36-nic034-32` or later and choose the matching PCB
revision. Atelier fills in the documented bank count. The game header gives a size hint,
and the PCB revision determines which register and bank table to use.

| Profile | Maximum P2 files |
|---|---:|
| SMA · KOF ’99 | 33 |
| SMA · Garou (`garou`) | 53 |
| SMA · Garou AES (`garouh`) | 55 |
| SMA · Metal Slug 3 (`mslug3` or `mslug3a`, select the matching revision) | 49 |
| SMA · KOF 2000 | 36 |
| PVC · Metal Slug 5 / SVC Chaos | 7 |
| PVC · KOF 2003 | 8 |

`CartBank` reads each SMA window separately. Some windows overlap in ROM. `P2-map.json`
lists the bank files and their SHA-256 hashes, and identifies the three CPU word addresses
where the chip ID or PRNG hide the ROM. Those six bytes are `$FF` in each 1 MiB file.
For PVC, `CartBank` reads the last 8 KiB through a second mapping to avoid the PVC register
area. The resulting 1 MiB files also form a contiguous `P2.bin`. [SMA banking](https://wiki.neogeodev.org/index.php/NEO-SMA) · [PVC banking](https://wiki.neogeodev.org/index.php/NEO-PVC)

Atelier verifies the CRC16 of each block received over the console COM port and logs the
SHA-256 of every export. Banked commands restore bank 0 after each block. The fixed window
is `P1.bin`, including its cartridge vectors. Standard banking exports `P2-bank00.bin` and
following bank files plus the combined `P2.bin`. These files contain the program data visible
to the 68000. Exact physical chip contents and interleaving depend on the cartridge PCB.

`CartDump $200000 16 0` reads 16 words from the visible P2 window in the serial console or
emulator. The response is `CD1 ADDRESS SELECTOR COUNT DATA CRC16` in hexadecimal.
`CartBank $200000 16 $0101` selects bank index 1 on SMA KOF ’99.
`CartBank $200000 16 $8001` reads from the last 8 KiB of PVC bank 0. Both use the same frame.

PC-2-NEO on UniBIOS uses the player 2 port and its USB or parallel adapter. Atelier uses the
BricoNeo COM port. C and S graphics, M1 sound program and V samples are on dedicated cartridge
buses. Reading those as ROM dumps requires access to the CHA and PROG buses.
[PC-2-NEO documentation](http://unibios.free.fr/pc2neo.html)
· [AES cartridge pinout](https://wiki.neogeodev.org/index.php/AES_cartridge_pinout)

## Brico68k Emulator

Tests the ROM without a BricoNeo, a Brico16Bits or MAME. Double-click `Brico68k_Emulator.py`, or
run `python Brico68k_Emulator.py [ROM]`. It opens `rom/ROM.BIO` by default. Then type the
same commands as on the Brico16Bits console: `Help`, `Echo 1234`, `TestWRAM`, `TestDAC 1`,
`Dump $100000 16`.

The file is pure Python (standard library only, any OS with Python 3.8+): no DLL, nothing to
extract or install. Its core is a Python port of the Musashi 68000 (exact cycle counts), the part
of the superzazu/z80 Z80 that the model's Z80 programs use, and a Neo Geo AES model written from
MAME's driver. The port gives the same results as the C Musashi word for word (see "Checking the
Python core" below).

Speed (one core of a cloud x86 server, Python 3.11 to 3.13): 88 to 102 frames/s idle and 68 to 79
during TestWRAM / TestVRAM, for 59.2 in real time. Slow with this core: `--diagnose` (and the same search in the window), which replays a log on 290 simulated
faults: much longer than with the C core, so use the C core for it. For speed, the
C build of the same core is still supported: put `neocore.dll` (Windows) or `libneocore.so`
(Linux) built by `emulator/build_core.py` next to the script, or give its path in the
`BRICO68K_CORE` environment variable (`BRICO68K_CORE=python` forces the Python core). The first
line of the window says which core runs.

- **Emulated**: BIOS ROM, WRAM, both palette banks, the system latch, LSPC registers and VRAM,
  the line counter and frame timing, the auto-animation counter, AES inputs with nothing
  plugged in, and open bus.
- **Host**: modelled on the Brico16Bits code. The command and P1-P3 are cleared after 1 ms
  (`sleep_ms(1)` in `CommandExtension.cpp`), the timeout is 3 s. The port watcher is modelled
  access by access (`PioBusWatcherPort.pio`): the read at `$C1FF02` arms it, one more socket access
  goes by (the opcode prefetch) and the next one is the value, so an interrupt in between would
  corrupt the value as on the board. The input buffer is a ring of 2048 words: past 2047 words
  only the tail is left, as on the BricoNeo. An exception report (`EXCPT`) is shown the way the
  patched Brico16Bits shows it.
- **Z80**: 4 MHz, wired as on the board: sound latch on port `$00` (NMI when a command is
  pending and the NMI is enabled with `out ($08)` / `out ($18)`), reply latch on port `$0C`,
  2 KB RAM. It runs a built-in test M1 that answers the standard handshake
  (`$03` silence + reset gives `$00`, `$01` gives `$01`) and programs the YM2610 SSG for the
  sound commands: `$5C` / `$5D` / `$5E` (TestAudio's left / right / centre beeps) give a
  1000 / 1506 / 749 Hz tone until the next command, `$02` (TestFM) a short jingle (C E G C)
  standing in for a cartridge's eyecatcher music, `$7F` (TestSsg) a two-note chime standing in
  for the coin chime. Its listing is in `emulator/neo_py.py`
  (`TEST_M1_PARTS`); the MAME bench cartridge (`tools/make_test_cart.py`) carries the same M1. It
  can also run without any program, like an AES with no cartridge.
- **Sound**: the SSG square-wave tones the Z80 programmed (ports `$04` / `$05`, registers
  `$00`-`$0F`) are played through the PC speakers: winsound on Windows, `paplay` / `pw-play` /
  `aplay` / `afplay` elsewhere (Settings > Sound to switch off). The status bar shows the tone
  (`♪ 1000 Hz`) and the console notes each change. So a sound is heard only when the 68000 sent the
  command, the Z80 took the NMI, read the latch and wrote the sound chip. The beeps are mono: the
  SSG has no panning (left / right on a real board come from the driver's FM / ADPCM channels).
- **Watchdog**: on by default. Real AES and MVS boards both have it, in NEO-B1 (kicked by any
  write to `REG_DIPSW` `$300001`, about 135 ms, it resets the whole system, Z80 included).
  MAME's `aes` driver has none: switch it off in Settings, or `--no-watchdog`, to compare with it.
- **Palette RAM byte writes** set both bytes of the word, as on the board (UDS/LDS are ignored
  for palette writes and the 68000 puts the byte on both halves of the bus; neogeodev wiki,
  "Palettes"). MAME writes one byte only. The ROM tests use word accesses; only `WriteB` to the
  palette shows the difference.
- **Memory card**. In **Settings → Test memory card**, select an empty slot, a 2 KiB SNK
  NEO-IC8 test image or a synthetic JEIDA/PC Card CIS. Both cards expose the same formatted
  common image with one sample save. Run `CardInfo 0 0` for the header and `CardInfo 0 1` for
  attribute space. In text mode use `--card snk` or `--card cis`. The default is an empty slot.
  [Card layout, bus mapping and validation](bench/CARDINFO.md).
- **Options**: the watchdog, the Z80 program, the memory card and the cartridge.
- **Cartridge** (Cartridge tab, one choice at a time; `--cart` in text mode). Changing it powers the
  console off and on, as you would with a real cartridge:
  - **No cartridge**: P1 and P2 read `$FFFF`.
  - **Built-in test cartridge**: a generated 3 MB P ROM (NEO-GEO header, NGH `0999`, the
    security code at `$186`, two P2 banks), the same bytes as the MAME bench cartridge.
  - **Game cartridge**: a ROM set, as a folder or a MAME zip. P1 and P2 go on the 68000 bus.
    The P2 bank latch follows the wiki ("Bankswitching"): a word or odd-byte write anywhere in
    `$200000-$2FFFFF` (/PORTWEL) latches the bank, and the slot reset brings back bank 0. MAME
    decodes only `$2FFFF0-$2FFFFF`; the ROM writes there, so both agree. S, C, V and M1 are
    loaded, and their size and CRC32 are listed. Give the official MAME list
    (`hash/neogeo.xml`, **Official MAME list** in the Cartridge tab or `--cart-list`) and the set is
    identified by its CRC32s, loaded with the list's layout (word swap, `ROM_CONTINUE` halves),
    and every chip is marked OK, BAD CRC, MISSING or "not in the list". Without the list, P1/P2 are found by name, and the byte
    order and layout by the NEO-GEO header. The sprite preview requires consecutive C ROM pairs
    of matching sizes when the layout is inferred from filenames.
  - **Diagnostic PROG board** (jwestfall69 `neogeo-diag-aes-prog`): one 1 MiB 16-bit SRAM read
    in both P windows and written through P2, with the board's byte-lane decoding from its
    KiCad netlist (UB, LB, OE, WE from /ROMOEU-L, /PORTOEU-L, /PORTWEU-L).
- **Screen**: the backdrop colour of each line (TestDAC, Color), and over it the fix
  layer and the sprites drawn from VRAM (TestGfx). The tiles are the cartridge's S and C ROMs when
  the ROM set has them (not decrypted: a CMC / PCM set shows noise); the built-in test cartridge
  has generated tiles (a 5 x 7 font at the ASCII codes, numbered sprite tiles with an F); no
  cartridge or the PROG board: no tile. It is a drawing for the ROM's test screens, not a game
  renderer: vertical shrink is approximated (the real table is the L0 ROM, SNK's, not included),
  no auto-animation, no 96 sprites per line limit. With the same tiles and the same table, MAME
  gives the same picture pixel for pixel (`emulator/compare_mame_gfx.py`).
  `--png FILE` saves the screen after `--run` / `--script`.
- **Not emulated**: the rest of the YM2610 (FM, ADPCM, SSG noise and envelopes, status reads
  0), Z80 ROM banking,
  protected cartridges (SMA, PVC, CMC, encrypted P: their extra registers read
  as P ROM) and physical memory card timing or persistence. V and M1 are checked, not used: the cartridge's M1 does
  not replace the built-in test M1.
- **Interrupts**: VBLANK (level 1, line `$F0` + 58 mclk), LSPC timer (level 2, 6 MHz
  pixel clock, `REG_LSPCMODE` bits 4-7, `REG_TIMERHIGH/LOW`, reloads as in MAME) and level 3
  pending from power-on, acknowledged through `REG_IRQACK`. Taken from MAME `neogeo.cpp`.
- **TestChip progress**: while TestChip runs, the status bar shows its percentage (the test
  writes it in WRAM, `$10FFF0`). The real BricoNeo console cannot show it: Brico16Bits displays
  an extension's output only once it has ended.
- **Not modelled either, in MAME or here**: the LSPC VRAM access delays of real boards (a read
  is valid 16 CPU cycles after the address write; 12 cycles between two writes). Code that
  accesses VRAM too fast passes in both and can fail on a real console.
- **Scripts**: the console accepts `; comment` and `Delay ms` like the BricoNeo console, and
  **Run script...** (or `--script FILE` in text mode) plays a whole file, such as
  `bench/real_aes_session.txt`.

`emulator/compare_mame.py` runs the same commands in MAME and in the emulator and compares the
words: 38 out of 38 identical, on `aes` without a cartridge (Z80 without a program) and with the
bench test cartridge (same M1 on both sides). Last full run on 1.35-nic034-09; the tests added
since were compared one by one (see CHANGELOG.md).

Nothing to install with pip: the emulator uses only the Python standard library. The window needs Tkinter. It comes with Python on Windows (python.org installer); on
Linux it may be a separate package (`sudo apt install python3-tk`), and the tool says so if it is
missing.

The window (light theme) is a diagnostic dashboard:

- **Sidebar**: the tests grouped by Memory, Video, Sound, Inputs and system, Cartridge and Tools, each with a
  result badge, plus a live thumbnail of the screen (click it to enlarge).
- **Check rules** runs the same sequence in a separate Python core and checks every test against
  the Brico16Bits rules (see "Writing and testing a new extension"); the findings go to each
  test's report and badge.
- **Run all tests** chains every test in a sensible order: memory, video, Z80 and audio (with a
  4 s wait for the beeps), inputs, TestWatchdog in two passes (only when the watchdog option is
  on), then TestDAC last so its pattern stays on screen. CartDiag runs only with the diagnostic
  PROG board selected, where CartTest is skipped. The tools (Echo, Read, Write, Dump...)
  need parameters and are not part of it. **Stop** ends the sequence.
- **Report** tab: the verdict of the selected test in a coloured banner, its description, its
  raw output and its emulated duration, with Run again and Copy.
- **Console** tab: the Brico16Bits-like terminal. Commands typed there also update the badges.
- **Screen** tab: the screen, scaled to the window and keeping the 320:224 ratio.
- **Cartridge** tab: what is in the slot (see above), with the chip list.
- **Faults** and **Settings** tabs: see below; Settings also holds the ROM path, the Z80 program,
  the watchdog and the speed.
- A status bar with lamps (68000, host, Z80, cartridge, faults), a busy indicator that counts the emulated
  time against the 3 s host limit, and the frame rate.

Badges are read from the text the ROM prints, the way a technician would read it:

| Badge | Meaning |
|---|---|
| PASS | the last `=>` line says success; TestAudio got its Z80 ACK |
| FAIL | failure line, `ERROR` line, 68000 exception, or timeout |
| CHECK | inconclusive, out of tolerance, or the test could not run |
| N/A | not applicable here: TestBRAM on AES, TestWatchdog with the watchdog off |
| LOOK | TestDAC and TestGfx: only your eyes can judge the screen; TestFM and TestSsg: your ears |
| INFO | report only (TestInp, TestStatusA, TestSystype, tools): read the output |
| ARMED | first TestWatchdog pass; run it again for the result |

A badge is a reading aid, not a second opinion: the raw output in the Report tab is what the ROM
said. With the Z80 option set to no program, the Z80 failures are marked as expected.
Keys: Enter sends, Up/Down browses the history, F5 resets, F8 pauses, Ctrl+L clears the console.

### Which chip? References on the AES (RAM tests and TestDecode)

TestWRAM, TestPRAM and TestVRAM name the chip of the bad data bits and, for TestDecode and address
lines, the parts in the path. The references come from the **Board-Folk NeoGeoAES-3.5** KiCad
schematic (BF1.5, a recreation of the AES main board: sheets CPU, GRAPHICS, VIDEO, ROM), read pin by
pin and checked against the rendered PDF pages and the neogeodev wiki (NEO-C1, NEO-G0, NEO-E0,
NEO-B1, LSPC2-A2, Palettes, VRAM, Memory mapped registers). Per Nic034 it is valid for the AES 3-3, 3-5 and 3-6
boards (his message listed 3-5 twice: 3-4 is not confirmed). The messages say "AES" and never a
revision; on an MVS the references do not apply (backup RAM prints none).

| Data bits | WRAM | Palette RAM | Slow VRAM | Fast VRAM |
|---|---|---|---|---|
| D0-D7 (lower chip) | U1 | U7 (PC0-7) | U17 (E0-7) | U19 (F0-7) |
| D8-D15 (upper chip) | U2 | U6 (PC8-15) | U18 (E8-15) | U20 (F8-15) |

Read off the schematic:
- WRAM U1/U2 (43256): data pins on the 68000 D0-D7 / D8-D15, address pins on the 68000 A1-A15 (chip
  pin A(k-1) = 68000 Ak), CE to ground; OE/WE from NEO-C1 U4: RAOL/RAWL to U1, RAOU/RAWU to U2. The
  D bus is shared with the LSPC2 U21, NEO-G0 U5, the ROM U36 (27C1024) and the cartridge slot.
- NEO-C1 U4 has address inputs A17-A21 and A22' / A23' (NEO-E0 U34 makes them: on the wiki, "altered address lines for the 68k vector table swap");
  no A16. The WRAM chips see A1-A15 only, so A16 reaches neither of them.
- Palette RAM U6/U7 (4364): addresses PA0-PA11 from NEO-B1 U13, A12 = PALBNK (74HC259 U35 output Q7),
  data PC8-15 / PC0-7. PC goes to NEO-G0 U5 (also on the D bus and the cartridge data bus) and to the
  74LS273 U9/U10; the RAMs' WE is shared with NEO-G0's WE pin, and NEO-C1's PAL output goes to NEO-G0's G1.
- VRAM: slow U17/U18 (43256) addresses B0-B14, data E0-E7 / E8-E15; fast U19/U20 (5863 / 5814)
  addresses C0-C10, data F0-F7 / F8-F15; all of it only to/from the LSPC2 U21. The LSPC2 has
  address inputs A1-A3 only; its OE/WE come from NEO-C1 (LSPOE, LSPWE).

Cross-check with an independent source, the Delta Island "NeoGeo Pinouts" workbook (traced from a
board, French labels): it agrees on the nets above (NEO-C1 RAOU/RAWU to the WRAM chip on D8-D15,
RAOL/RAWL to the one on D0-D7, no A16 on NEO-C1, LSPC2 address inputs A1-A3, LSPOE/LSPWE from NEO-C1,
palette PA0-PA11 from NEO-B1, A12 from the 74HC259 pin 12, palette WE shared with NEO-G0 pin 41, PC0-7 /
PC8-15 on the two palette chips). It has no U-numbers: it calls the WRAM chips "WORK RAM 1" (D8-D15,
the upper one) and "WORK RAM 2" (D0-D7), the opposite order of U1 / U2, so do not read "1" as "U1". It
also holds a few evident typos (VRAM pins in the LSPC2 sheet), so only its nets were used.

The wiki adds: NEO-G0 is a quad 245 bidirectional buffer (a 245 keeps the bit order), with a lower palette
bus PALD0-7 and an upper one PAUD0-7, and makes the palette /WE as PAL OR R/W; NEO-C1's WRU/WRL/WWU/WWL
cover `$100000-$1FFFFF` (the schematic names the same pins RAOU/RAOL/RAWU/RAWL), PAL `$400000-$7FFFFF`,
LSPOE/LSPWE `$3C0000-$3DFFFF`; slow VRAM is 2x 62256/43256, fast VRAM 2x 5814/5863/6116. The messages use the
wiki's strobe names.

**Not proven**: the bit pairing inside NEO-G0 (D0-D7 = PC0-PC7: the 245 structure and the wiki's lower /
upper buses say so, no source lists it pin by pin); that E0 / F0 are VRAM data bit 0 (pin names only); that the
U-numbers of a given board are those of the KiCad file (it is a reproduction); that A17-A19 are really
ignored for WRAM, palette and LSPC (inside NEO-C1). The messages show the net names (PC0-7, E0-7...)
so that each reference can be probed on the board. A bad data bit still points at the chip, its pin,
its track, or the other parts on that bus: the message cannot tell which.

### Writing and testing a new extension

**Space first.** The code uses the whole 128 KB image the BricoNeo serves
(Brico16Bits `FLASH_IMAGE_SIZE`; Aurelien confirmed the 128 KB limit). It must end before `$1FF00`:
`$1FF00` and `$1FF02` are the BricoNeo output ports (a read there is an EOT / arms an output word).
With the 38 extensions of 1.36-nic034-32, **86,124 bytes are free**. Brico68k Compiler prints the
free space after each build. Calls between files are absolute (`JsrA6`, `PrintText`, `jmp
EOT_AND_WAIT`...): a PC-relative jump only reaches +/-32 KB, and vlink stops with "doesn't fit
into 16 bits" if one is too far. `source/Brico68k.ld` puts the header, the print and screen
routines, Trace, TestBus and Echo in the first 32 KB (see TestBus).

Nothing to add to the emulator: it reads the extension table of the ROM. A new extension:
1. `source/ExtMyTest.s` + a `DECLARE_EXTENSION` line in `source/Brico68k.s`, then build.
2. `python Brico68k_Emulator.py --test MyTest` (or `--test "MyTest 3"` with parameters, several
   lines at once, `--test` alone for everything): verdict, emulated time and rule check of each,
   exit code 1 on a FAIL. Add `--fault ...` (see below) to see that the test catches the fault it is
   written for, `--cart test|diag|<set>` for cartridge tests. In the window: **Check rules**.
3. It shows in the window's "Other" group, Run all runs it once, and its badge comes from its last
   `=> ...` line (`Test success` / `Test Failure` / `CHECK` / `N/A`, as the other tests print).
   Only to change that (group, a wait after it, a LOOK note...), add one line to `TESTS` in
   `emulator/emulator_main.py`.

The rule check (`emu_host.check_command`, Python core) watches the bus while the command runs:

| Finding | Rule |
|---|---|
| FAIL output with interrupts enabled | port writes with the IRQ mask at 3 or more (`$2700`) |
| FAIL output from code outside the ROM | the BricoNeo skips the next socket access, the opcode fetch only from ROM code |
| WARN P1-P3 read after the 1 ms clear | read the parameters first |
| FAIL no EOT / watchdog reset before the EOT | one EOT within 3 s; `WatchDog` in every loop > ~100 ms |
| WARN several EOTs, output after the EOT | one EOT, nothing after it |
| FAIL more than 2047 words | the ring buffer wraps |
| WARN result does not fit the declared type | word = 1 word, void = none, dump = address + data |
| WARN over 1.5 s | half of the 3 s timeout |
| FAIL / WARN command block not read for 1 ms / 0.75 ms after the EOT | a command is held 1 ms: code that keeps running polls it |
| FAIL loop-mode repeat missed | the same command sent 20 us after the EOT (`*MyTest`) must run |

`emulator/test/test_ext_check.py` builds the ROM with `test/ExtCheckBad.s` (one broken rule per
P1) and shows that each finding fires, and that the real ROM gives none. Limits:
the rules are the Brico16Bits code as modelled here, and the 20 us loop-mode delay is an
assumption, not measured on a BricoNeo; only a real console confirms a finding.

### Simulated faults

The **Faults** tab, and `--fault` in text mode, inject faults. You can break the console
in the ways real boards fail, then see how each test reports it:

- **data bit stuck** at 0 or 1: WRAM D0-D15, palette RAM D0-D15, VRAM lower or upper D0-D15,
  LSPC line counter bits 0-8. A palette fault also changes the colours on screen, so TestDAC
  shows the dead band.
- **address line stuck** at 0 or 1: WRAM A1-A15, palette A1-A12 plus the bank select (13), VRAM
  lower 0-14 and upper 0-10.
- **WRAM chip dead**, lower (D0-D7) or upper (D8-D15) byte lane: writes are lost and reads give
  `$FF`.
- **address decoding** (what TestDecode checks): `wram:sel:17:0`, `pal:sel:15:0`, `lspc:sel:6:0`.
  The decoder of that chip uses an address line it should ignore (WRAM A16-A19, palette A13-A21,
  LSPC registers A4-A16), so the chip answers only when the line is at the given level; elsewhere
  reads give the open bus and writes are lost. At level 1 the chip never answers at its normal
  addresses. `wram:leak`: every WRAM write also changes the palette RAM cell with the same A1-A12
  (a decoder output selecting both chips).
- **BIOS socket address line** A1-A16 between the 68000 and the BricoNeo, stuck at 0 or 1
  (`bios:addr:15:1`) or unstable (`bios:float:15`, a random level on each access). The BricoNeo
  sees the faulty address too (command block, port, EOT). A1-A14 stop the boot, as on a board.
- **Cartridge slot** (needs a cartridge or the PROG board): data line D0-D15 stuck
  (`cart:data:3:0`) or unstable (`cart:float:7`), address line A1-A19 stuck (`cart:addr:19:0`),
  or a strobe dead (`cart:strobe:portwel`, `portweu`, `romoel`, `romoeu`, `portoel`, `portoeu`; for an
  output enable the 68000 then reads the word it prefetched, which is what the diag BIOS assumes).
  With the suffix `245` (`romoel245` ... `portoeu245`) the dead output sits behind a 245 / NEO-G0 /
  NEO-BUF: the lane gives back the last value written to the cartridge side. The same pins serve
  P1, P2 and the PROG board, reads and writes.
- **Vector table switch** held on the system ROM (`vec:stuck:bios`) or on the cartridge
  (`vec:stuck:cart`): `$000000-$00007F` is always read from that side, whatever the 68000 writes
  to `REG_SWPBIOS` / `REG_SWPROM`. TestVectors names it. Held on the cartridge **at power-on**,
  the console does not start with a game inserted: the 68000 takes the cartridge's reset vector
  (`$C00402`, an entry of SNK's system ROM), and this ROM has no code there. The built-in test
  cartridge has vectors like a game's, so the emulator shows the same thing.

The tab also has presets for typical AES faults. Faults stay active across power cycles, like
a real hardware fault; a red lamp and the tab title show how many are active. Example:

```
python Brico68k_Emulator.py --fault wram:lane:upper --fault pal:data:11:0 --run TestWRAM TestPRAM
python Brico68k_Emulator.py --fault help
```

Checked against the MAME bench with the same fault injected (`emulator/compare_mame_faults.py`):
27 out of 28 outputs are identical without a cartridge, 24 out of 25 with the test cartridge,
TestChip included. That covers WRAM data bits, a dead chip and address lines, palette data and
address lines, the line counter, VRAM data, cartridge slot data lines (CartTest on the test
cartridge, in 1.35-nic034-09), and the PROG board (CartDiag): MAME has no such board, so the bench's shadow RAM over
`$000080-$2FFFFF` with A21 masked off plays it (one RAM seen at `$0xxxxx` and `$2xxxxx`, written
by byte lanes), healthy and with slot A5 or A19 stuck at 0. MAME's probes cannot model the
palette bank select, VRAM address lines or the on-screen effect, so those were checked by hand:
TestPRAM reports bank independence, TestVRAM names the zone and the line, and the R4
band turns black. The one difference: the bench's palette address fault shares one store
between both banks, so MAME's TestChip also reports a bank-select fault that a real board
would not have.

Text mode: `python Brico68k_Emulator.py --run "TestWRAM" "Echo 1234"` and `--check`.
Optional C core: `python3 emulator/build_core.py` (needs git and `pip install ziglang`; clones
already at the pinned commits in `emulator/build/` are reused, so a rebuild works offline). It
fetches Musashi and the Z80 core at pinned commits; the build is reproducible. The C core is not
embedded in `Brico68k_Emulator.py` any more (`emulator/package_emulator.py` builds the one file
from `emulator_main.py`, `m68k_tables.py`, `m68k_py.py`, `neo_py.py` and `emu_host.py`).

Checking the Python core:
- `emulator/build_m68k_tables.py` writes `m68k_tables.py` from Musashi itself (which handler and
  how many cycles for each of the 65536 opcodes), so the Python decode cannot drift from it.
- `emulator/test/test_m68k_py.py` runs the Python 68000 and the C Musashi side by side on the
  same random memory: random opcodes (every one of the 1704 handlers is hit), random registers,
  supervisor or user mode, trace bit, interrupt requests, odd addresses (address errors, double
  faults), STOP, one or several instructions per call. It compares the cycles, every register and
  the full ordered list of bus accesses. 1 million cases, 0 differences.
- `emulator/test/test_neo_py.py` runs the Python and C AES models in lockstep (commands, reset
  button, Z80 options, cartridges, faults, test inputs) and compares cycles, PC, output words,
  screen lines, VRAM and palette after every slice: 0 differences.
- `emulator/regress_rom.py` with `CORE=python` against the C core: 0 differences (last run on
  -14, 474 scenarios; about 45 minutes on 2 cores). The scenarios it sets apart as chaotic (random
  unstable lines, a crashed 68000) are not word for word between two runs: the C library keeps its
  random generator and CPU registers from one scenario to the next in a worker.
- `emulator/test/test_chip_hints.py`: the chip references and hint lines of TestWRAM, TestPRAM and
  TestVRAM under data and address faults (U1/U2, U7/U6, U17/U18, U19/U20), and none on a healthy console.
- `emulator/test/test_decode.py`: TestDecode under every decoding fault (`wram:sel`, `pal:sel`,
  `lspc:sel` at both levels, `wram:leak`) and a few faults of the RAMs themselves: each one must
  give exactly the expected line and no other, healthy must say "Test success". 0 failures.
- `emulator/test/test_ext_check.py`: the rule check sees each of 12 broken cases (see "Writing and
  testing a new extension").
- `emulator/test/bench_fuzz.py` (bug hunt / unexpected input): every command with extreme and random
  parameters (0, $FFFF, $FFFFFFFF, odd addresses, mirrors, unmapped space, counts over the buffer),
  random sequences, random combinations of 1-3 faults; after each command: an EOT or an exception
  report (never the 3 s timeout), at most 2047 words, a result that fits its type, and `Echo` answers
  right after (the 68000 is back in the dispatcher). `--check N` adds N random lines under the
  Brico16Bits rule check (Python core). `--seed` replays a failure. C test core by default (`--core python`).
- `emulator/guiverify.py`: the window, check by check (`BRICO68K_CORE=emulator/build/libneocore_test.so
  xvfb-run python3.12 emulator/guiverify.py Brico68k_Emulator.py OUTDIR`); with the Python core the
  diagnosis step exceeds its 10 minute limit and the checks after it fail with it.

ROM regression check, for a source change meant to keep every output (a size or speed change):
`python3 emulator/regress_rom.py run OLD.BIO old.json`, the same for the new ROM, then
`python3 emulator/regress_rom.py compare old.json new.json`. 570 scenarios (no cartridge, test
cartridge, PROG board, every single fault the core models, every slot fault), each command's
output words, screen lines, Z80 commands and cartridge writes; a few minutes with the C core.
Commands appended to a scenario shift the ones after them: set them apart before comparing.
`python3 emulator/build_test_core.py` (Linux, gcc) builds a test-only C core with settable joypad,
DIP, STATUS_A/B and SYSTYPE ports and an MVS backup RAM; the Python core has the same test hook.
With `CORE=python` or `CORE=emulator/build/libneocore_test.so` the check adds 10 input sets (MVS,
buttons, memory card states), which the AES model never reaches otherwise. With the Python core
the check takes much longer than with the C core.

## ROM contents: 38 extensions

Commands are typed on the Brico16Bits console; any command is repeated with `*Command` (the
BricoNeo's loop mode), so no test has a loop option of its own. "No WRAM" means the test never relies on
work RAM (no stack), so it still runs on a board with dead WRAM.

The BricoNeo `?` list and the emulator's `Help` show each command name and its description.

| Command | No WRAM | What it does |
|---|:-:|---|
| **TestChip** | partly | Quick state of the board, one line per part, < 1 s (see below) |
| Echo, Read, Write, WriteB, Dump | yes | Link check and raw memory access. Odd addresses are handled. Dump: at most 2045 words (BricoNeo buffer: 2048 words, address included). |
| TestInp | yes | Controllers, memory card detect, AES/MVS mode |
| **CardInfo** | yes | Read-only sample of 64 raw words from memory card common or attribute space. P1 is a word offset (0–16320). P2 is 0 for common, 1 for attribute. [Procedure and output](bench/CARDINFO.md) |
| **CardDump** | yes | Memory card hex dump, read only: one page of 256 card bytes (low byte lane), 16 rows of 16, each led by its CPU address. P1 = byte offset `$0000`-`$3F00` in steps of `$100`, P2 = 0 common or 1 attribute. Same safeguards as CardInfo. `tools/card_dump.py` rebuilds the card image (`.bin`) from the pages of a PuTTY log. [Procedure](bench/CARDINFO.md#carddump) |
| TestWRAM / TestBRAM / TestPRAM | yes | One suite (see below): data bus walking 1/0, byte writes (not palette), each address line named, March C- $5555/$AAAA on every word. PRAM: both banks + bank select. TestBRAM is MVS only and destructive. |
| **TestVRAM** | yes | All VRAM in one test, replaces TestVRAML/U and MarchVRAML/U (see below) |
| TestLSPC | yes | LSPC2-A2 registers, VRAM auto-increment |
| **TestDecode** | yes | Address decoding: the mirrors of WRAM (A16-A19), palette RAM (A13-A21) and the LSPC registers (A4-A16) name the line a decoder does not ignore; WRAM and palette RAM must not change each other (see below). Every word is put back |
| Color | yes | Whole screen in one colour (upstream) |
| TestStatusA / TestSystype | yes | Coin, service and RTC bits / TEST and JAMMA sense, AES/MVS aware |
| TestAudio | no | Z80 handshake, then left / right / centre beeps (upstream, reworked). A new command stops the beeps and runs. |
| TestFM | yes | Eyecatcher music, sound command `$02`, FM1-FM4 (upstream; was PlayEyeSnd) |
| TestSsg | yes | Coin chime, sound command `$7F`: timer A, SSG A-C, noise (upstream). On an AES the cartridge M1 decides what `$7F` plays |
| **TestZ80** | yes | Z80 handshake 03/01/03: needs 16 stable fresh replies, flags a latch echo |
| **TestDAC** | yes | RGB DAC pattern: 16 bands, one colour bit each. `P1=1` adds the dark bit; `P1=$10+n` fills the screen with band n for a scope or multimeter. |
| **TestTiming** | yes | LSPC line counter (+1 steps, range, lines per frame, stuck bits named), CPU cycles per frame, auto-animation counter |
| **TestWatchdog** | no | First run starves the watchdog; the second run reports the reset and its delay |
| **CartDiag** | yes | "p-bus test (diag cart)" on the jwestfall69 PROG board, **writes** its SRAM: /ROMOE and /PORTOE (prefetch, bus hold), write/read test of D0-D15, both byte lanes, A1-A19 (see below) |
| **TestVectors** | yes | Vector table switch `$000000-$00007F`, system ROM / cartridge (`REG_SWPBIOS`, `REG_SWPROM`): compares the 32 vectors with `$C00000` in both positions and back. Read only |
| **TestBus** | yes | BIOS socket, 68000 -> BricoNeo: CRC-32 of each 32 KB quarter of the image (table written by Brico68k Compiler), A15 / A16 probes; checked at boot too, 16 screen bands on an A15 / A16 fault (see below) |
| **CartTest** | yes | Game cartridge P bus D0-D15, read only (never writes): P1 by the security code (names stuck / open lines), P2 activity |
| **CartDump** | yes | Cartridge program ROM P1 (`$000000–$0FFFFF`) and P2 (`$200000–$2FFFFF`), CRC16 and optional standard P2 bank selection |
| **CartBank** | yes | Profiled P2 reads for SMA and PVC, with CRC16 and bank-zero restore |
| **Version** | yes | The fork version (`1.36-nic034-32`), the upstream base and the source. Also in the `?` list |
| **TestGfxRom** | yes | The game's graphics ROMs through the cartridge port: one row per C ROM chip pair, one column per tile address bit (base tile, then bit 0-15 flipped), the S ROM tile bits 0-11 below, colours coded per bit plane. No pass / fail (the 68000 cannot read the C, S or V ROMs): compare the TV with the emulator's picture of the same game set (`--cart SET --run TestGfxRom --png ref.png`). P1 tile bits per pair (16 = 4 MB chips), P2 pairs (8), P3 blank fix tile. **Picture mode**: `TestGfxRom $10E000` after the console script of `tools/gfxrom_scan.py` (see below): one band per chip pair, pictures of the game in a palette of its P ROM |
| **TestGfxAuto** | yes | Scrolls through the game's C ROMs until the BricoNeo sends another command: pages of 20 columns of 14 consecutive tiles, 1 s each, 20 pages per chip pair, pair after pair, again and again. Fixed ramp palette (the 68000 cannot find the game's palettes reliably). No PC needed; empty or colourless pages = that chip pair. P1 tile bits per pair (16), P2 pairs (8), P3 blank fix tile |
| **TestSnd** | yes | The game's M1 / V ROMs through its own sound driver: Z80 commands P1 to P2 (default `$20-$2F`), P3 tenths of a second each (up to 600: a whole piece of music), after the EOT, then again (driver reset `$03` between rounds) until another command; listen (a sound silent, cut or noisy: its V ROM area). A new command stops it. Not heard in the emulator |
| **TestGfx** | yes | Test screen for the fix layer and the sprites, with the cartridge tiles (first C tile = P1): labels, fix tiles `$00-$FF`, flips, 8 x 4 tiles, H and V shrink. P2 = 1: the whole screen in tiles, by rows; P2 = N (2-64): by columns of N consecutive tiles, so pieces of the game's characters and scenery come out (8, 16 or 32: try; in TestGfx colours). P3: the fix tile for empty cells (`$20`; World Heroes Perfect needs `$FF`, its `$20` is solid and hides the sprites). Read on the screen (see below) |
| **TestPad** | yes | Both controllers drawn in ASCII on the console (d-pad, A B C D, start, select; pressed = `[^]`, `(A)`, `START`), raw P1 / P2 / STATUS_B. Repeated (`*TestPad`): a live view. On screen after the EOT: 16 bands, P1 (green) then P2 (blue), up down left right A B C D, lit while pressed, until another command (start / select: console only). No verdict |
| **StressRam** | yes | Endurance: WRAM `$100000-$10FFFF`, palette RAM (both banks), VRAM `$0000-$87FF` (slow and fast, but `$8600-$86FF`: the sprite lists the LSPC2 rewrites while it draws, as in TestVRAM) written with a 16-bit LFSR pattern and read back, ~1.1 s a pass. New seed each pass (line counter mixed with the previous pass's last WRAM word); the pattern is complemented when the seed is odd. Endurance = `*StressRam`, one report per pass. On an error: count and first bad word (address, expected, read, bad bits) per region. No WRAM used (it is under test). Not covered: Z80 RAM, memory card, MVS backup RAM (TestBRAM) |

Bold entries are new in this repository.

The code ends before `$1FF00` (fork 1.36-nic034-32, 128 KB image, no NeoDiag flag `$0004`).

**TestBus** (the image has no NeoDiag copies of the first 32 KB to read A15 / A16 from):
- **at boot** (`busCheck`, 4 reads, < 1 ms): Brico68k Compiler stores, for one offset where the
  four quarters differ, the long word of each quarter. Compiler 1.8 keeps the probe below
  the output ports and the debugger mailbox in quarter 3. A quarter that reads as another one means
  A15 / A16 stuck at 0. Then the BricoNeo output ports (`$1FF00`, A15 = A16 = 1) are out of reach
  and no text can come back, so the screen shows 16 bands, A1 at the top, the bad line in red,
  until a command arrives;
- **the command**: CRC-32 of each 32 KB quarter against the table the Compiler wrote (a marginal
  line A1-A16 / D0-D15, NEO-E0 or a patched image), then the same probes; about 1.1 s;
- **not covered**: a line stuck at 1 on A15 / A16, or any cut on A1-A14 / D0-D15: the console
  does not boot (quarter 0 holds the vectors): BricoNeo `Trace`, continuity meter.

### TestDecode

The March tests walk the lines the RAM chips are wired to (WRAM A1-A15, one palette bank A1-A12).
The upper lines never reach a RAM chip: the decoders use them to pick which chip answers (on the
AES, NEO-C1 U4 sees A17-A23 and NEO-E0 U34 sees A1-A23, see the schematic notes below), and ignore some on purpose, so a RAM also answers at mirror addresses. A line
the decoder ignores badly is invisible to every other test. TestDecode checks the mirrors:

| Region | Mirrors | Lines |
|---|---|---|
| Work RAM | `$100000-$10FFFF` up to `$1FFFFF` | A16-A19 |
| Palette RAM (bank 0) | `$400000-$401FFF` up to `$7FFFFF` | A13-A21 |
| LSPC registers (`REG_VRAMMOD`) | `$3C0000-$3C000F` up to `$3DFFFF` | A4-A16 |

For each line, a word written at the base address must read back at base + 2^n, and a word written
there must read back at the base (`> Work RAM ... FAIL: not a mirror on A17`: this address answers
somewhere else). A base word that does not hold a value at all is reported as "the word itself is
bad" (a RAM fault, not a decoder one: run TestWRAM, TestPRAM or TestLSPC). The last line writes a
WRAM word and a palette word that share A1-A12, in both orders: neither may change the other (a
decoder output selecting two chips at once). Every word is saved and put back; the palette word is
colour 3072 (palette 192), not the reference colour or the backdrop. No WRAM, no stack, 2 ms.

**What it cannot see**: the lines the decoder uses to choose the region (A20-A23): a fault there
sends the access to another chip and stops the console much earlier. **Not verified on a real
console, nor against MAME yet**: the ranges (WRAM `$100000-$1FFFFF`, palette `$400000-$7FFFFF`, LSPC
`$3C0000-$3DFFFF`) are those of the wiki's NEO-C1 page, the LSPC mirrors follow its decode mask `$FE0001`
(the wiki says its decode masks are not verified), and the emulator models them after MAME's `neogeo`
address map (not re-read from MAME's source; `emulator/compare_mame.py` now runs TestDecode in MAME to
settle it).
If a healthy AES reports a mirror, the assumption is wrong, not the console: tell which line and on
which board.

### Pictures of a game's C ROMs (TestGfxRom picture mode)

The 68000 cannot read the C, S or V ROMs, so pictures are prepared on the PC:

    python tools/gfxrom_scan.py whp.zip -o whp_pictures.txt          # the game set (zip or folder)
    python Brico68k_Emulator.py --cart whp.zip --script whp_pictures.txt --png ref.png

The script (about 140 `Write` commands, then `TestGfxRom $10E000`) is pasted into the BricoNeo
console with the same game in the slot; the TV is compared with `ref.png`, band by band (C1/C2,
C3/C4...). What the tool does:
- **C ROMs**: a game stores its sprites as columns of consecutive tiles, each picture with its own
  height (no common height: measured on whp and samsho3). A column ends where the bottom row of a
  tile and the top row of the next are both transparent; the tool cuts there (14 tiles at most)
  and picks, per pair, the stretch whose columns look most like sprites (4-13 tiles, ending with
  a gap; full 14-tile columns are mostly scenery textures).
- **P ROM**: palettes are runs of 16-word blocks (colour 0 = `$0000`/`$8000`, many colours); the
  best candidate is used (`--list` shows them, `--palette N` picks another). One palette for the
  whole screen: the right one for some sprites, not all (the game chooses per sprite in code
  that is not decoded).
- **S ROM**: the blank fix tile (`$20` if blank, else `$FF`, else the first empty tile).
The table is in WRAM (`$10E000`, below the stack; `--addr`): run TestWRAM first if in doubt.
TestGfxRom refuses a table outside `$100000-$10EFFF` (an address in I/O or the BricoNeo ports
would be read).

### TestVectors and TestGfx

**TestVectors**: the 68000 reads its 32 exception vectors at `$000000-$00007F` from the system ROM
or from the cartridge; system latch output Q1 chooses (wiki "Memory mapped registers"). A system
ROM starts a game by switching to the cartridge, so a dead switch gives a console that shows its
start-up screen and a game that hangs. Three steps, each comparing the 32 long words with
`$C00000`: system ROM (all equal), cartridge (must differ: without a cartridge the open bus is
read, which differs as well), system ROM again. It prints the cartridge's SP, reset and VBLANK
vectors. The table is back on the system ROM before anything is printed; during the cartridge
step (under 1 ms, interrupts masked) an exception would use the cartridge vectors and would not be
reported as `EXCPT`: that is the test itself, nothing in that step can raise one on a sound board.

**TestGfx** shows what no other test shows: tiles. LSPC2, cartridge S ROM (fix) and C ROMs
(sprites), line buffers, palette. The tiles are the cartridge's (an AES has none on board), so
their content is not known to the ROM: the labels need the ASCII font that S ROMs hold, and the
sprites show the C tiles from P1 up through 15 different colours. On screen: `FLIP 0 H V HV` (one
tile, mirrored / upside down / both), `SPRITES 8X4` (32 tiles in reading order), `H SHRINK F-0`
(16 down to 1 pixel wide), `V SHRINK FF-3F` (a column of 16 tiles squeezed through the L0 ROM
table: 4 to 16 tiles show), and the fix tiles `$00-$FF`, 16 per row. Blank tiles: try another P1.
The screen stays until TestDAC. Uses sprites 1-35, palettes 0 and 1.
`TestGfx <tile> 1` fills the whole screen instead: 20 sprites of 14 tiles (320 x 224), no label.
The zones only cover parts of the screen; a fault that depends on the position (a line buffer
bit, a column of pixels) shows wherever it is in this mode.

### CartDiag: the cartridge P bus on the PROG board

**CartDiag, diagnostic PROG board** (the "p-bus test (diag cart)", destroys its content). A
command of its own, no automatic detection. Do not run `CartDiag` on a game cartridge: it writes,
and a word written in P2 latches the bank. The test prints its name and the board's address,
<https://github.com/jwestfall69/neogeo-diag-aes-prog> (jwestfall69, the board and the diag BIOS
whose P bus tests it follows). Its SRAM answers in both windows, so the test can write. It starts at once, without
probing, and the bad lines or a dead strobe it finds are named. In order:

1. **output enable (prefetch)**, the BIOS's method: a byte read three times, each time followed
   by another opcode, and compared with that opcode's byte on the same lane; a chip that drives
   nothing leaves the 68000 reading the word it prefetched, so all three agree (dead after 50
   rounds). P1 D0-D7, P1 D8-D15, P2 D0-D7, P2 D8-D15, in the BIOS order;
2. **output behind a 245 (bus hold)**: `$5555` written at +4, `$AAAA` at +8, each followed by a
   read at +0 under the lane mask; a dead output behind a 245 / NEO-G0 / NEO-BUF gives back the
   last value written, dead only if it does both times;
3. the RAM suite of TestWRAM on `$200000`: data lines walking 1/0, each byte written alone
   (/PORTWEU, /PORTWEL), each address line A1-A19 named, March C- on 64 KB;
4. 32 words written through P2 and read back through P1 (`$000200`): /ROMOEU, /ROMOEL.

Fidelity to the diag BIOS P bus tests (`sp1/p_rom_bus.asm`, read for the method; the code is our
own, that repository has no licence): the two output enable tests use the same method and order.
The other tests (data patterns, byte write, address lines) are equivalent or stronger than the
BIOS's (walking 1/0, March C-, every address line named). The BIOS labels its lanes LOWER/UPPER
the other way round from the 68000 lanes (D0-D7 = odd byte = LDS) as far as I can tell, but I
have not confirmed it; this ROM names the lanes by their data lines (D0-D7, D8-D15) and by the
signal (/ROMOEL = D0-D7), as the wiki does.

Every case was run in the emulator (each data line, A1-A19 at 0 and 1, each strobe) and the
healthy board, A5 and A19 in MAME too. **The PROG board itself has not been run with this ROM.**
The two output enable tests can only be checked against the assumption they make (the prefetched
word, the held value): the emulator models exactly that, MAME models neither, and no real board
has confirmed it. A healthy board that failed them would mean the assumption is wrong on your
hardware, not necessarily the board. 

### RAM and VRAM tests: what each step finds

Every memory is two 8-bit chips on the 16-bit bus: upper byte D8-D15 and lower byte D0-D7
(neogeodev wiki: two CXK5814 for the fast VRAM, two CXK5864 for the palette RAM; 64 KiB on a
16-bit bus for WRAM and slow VRAM). On an error the test prints the address, expected and read
words, the bad bits by name (`D3 D12`) and **which chip**: upper, lower or both.

| Step | Finds | Where |
|---|---|---|
| Data bus walking 1/0 on the first word (the complement goes to the next word before each read, so a floating bus cannot fake a pass) | Data line stuck, open or shorted to another | all |
| Byte writes: `$A5` to the upper byte alone, `$5A` to the lower byte alone, then the same to `$00` | A chip written by the other byte's write, or not written: write strobes (NEO-C1 WWU/WWL, 68000 UDS/LDS) | WRAM, BRAM. Not palette RAM or VRAM: there a byte write sets both bytes (wiki "Palettes", "Memory mapped registers") |
| Address lines: word at base + 2^k holds k; the base write must not change them (line stuck at 1); writing them must not change the base (stuck at 0) | Each bad line named (A9) | WRAM A1-A15, palette A1-A12 per bank, slow VRAM A0-A14, fast VRAM A0-A10 |
| March C- on every word, data background $5555/$AAAA: up(w B) up(r B,w ~B) up(r ~B,w B) dn(r B,w ~B) dn(r ~B,w B) up(r B) | Stuck cells, transition faults, coupling between cells, address decoder faults, and shorts between neighbouring data lines (always opposite values) | all |
| Bank 0 / bank 1 independence | Palette bank select (system latch, palette RAM A12) | palette |

The former fixed patterns ($0000/$FFFF/$AAAA/$5555) and the increment test are covered by the
March C- and the named address lines. Durations (3 s host limit): TestWRAM 0.38 s, TestPRAM
0.15 s, TestVRAM 1.47 s.

TestVRAM follows the wiki's VRAM rules with at least 8 cycles of margin: a read 24 CPU cycles
or more after the address write (16 required), a new address 24 cycles after a data write (16),
the next data write 20 cycles after the previous one (12). These are worst cases, counting only
the instructions in between (`lsl.l` on a free register as a 2-byte wait). The address is set before every read
(the wiki does not describe a read buffer, so none is relied on). It covers $0000-$7FFF,
$8000-$85FF and $8700-$87FF; $8600-$86FF holds the sprite lists the LSPC2 rewrites during the
display and cannot be tested from the 68000. Each zone is cleared to 0 afterwards.

### TestChip: quick state of the board

One line per part, what to suspect when it fails, and the test to run next. About 0.35 s
(0.6 s when the Z80 does not answer). The long tests stay the reference for a failing line.

| Line | How it is checked | A failure points to |
|---|---|---|
| Work RAM | Walking 1/0 on both bytes, then each address line A1-A15 (stuck at 0 and at 1) | The bits (D3, D8-D15...) or lines (A9) named; upper/lower chip or NEO-C1 WRU/WRL/WWU/WWL |
| WRAM byte writes | Each byte written alone must change only its own chip | That chip's write strobe: NEO-C1 WWU/WWL, 68000 UDS/LDS |
| Palette RAM | Same on both banks (A1-A12), plus bank select | Data bits: that palette RAM chip, or NEO-G0 (palette data buffer and write enable); address lines: NEO-B1 address switch; bank: system latch |
| VRAM slow / fast | Same through the LSPC2 (A0-A14 / A0-A10), with the LSPC access delays | The VRAM chip, LSPC2-A2 B/E or C/F bus |
| LSPC2 registers | `REG_VRAMMOD` write and read-back | LSPC2-A2, NEO-C1 LSPOE/LSPWE |
| NEO-C1 ports | P1, P2, STATUS_B, SOUND/STATUS_A each read from two places followed by different opcodes: a port nobody drives returns the open bus (the next opcode) | NEO-C1 input buffers |
| VBLANK / timer IRQ | The 68000 takes level 1 and level 2 interrupts (needs WRAM for the stack: skipped if WRAM fails) | LSPC2-A2 interrupt outputs IP0/IP1, its timer |
| Z80 | Standard sound driver handshake, as TestZ80 | No cartridge (inconclusive), else Z80, M1, Z80 RAM, latches |
| NEO-D0: 68KCLK 12 MHz | `n/a`: the 68000 has no time reference of its own (the BricoNeo's 1 ms command hold is not a clock). Measure it with the BricoNeo `Freq` command, probe on the extension input pin | - |
| NEO-D0: 24 MHz > LSPC2 | CPU cycles per video frame, 202,752 expected (same crystal: checks the dividers) | LSPC2 line counter or the 24 MHz path |
| NEO-D0: 6 MHz pixel | CPU cycles per LSPC timer tick, 2.00 expected | Pixel clock |
| NEO-D0: Z80 control | Shown by the Z80 answer | - |

Not visible from the 68000, so not in the table: the YM2610 interface, the 12 MHz to the
cartridge (NEO-ZMC2), the memory card bank select (needs a multi-bank card), the joypad
outputs, the LSPC2 -> NEO-B1 pixel pipeline (sprites, fix: TestDAC covers palette RAM to the
DAC only), the watchdog (TestWatchdog; the wiki notes it can be disabled by jumper J2) and the
sound itself (TestAudio). A part that stops the console from booting cannot be checked at all:
then nothing answers.

Limits: the floating-port check can only miss a dead port, not flag a healthy one (a bus pulled
to a fixed value would hide it). Absolute frequencies: BricoNeo `Freq`. Failures of several parts at once (e.g. WRAM chip or NEO-C1 select) are listed
together: the test cannot tell them apart.

### How the ROM must talk to the BricoNeo

Read from the Brico16Bits code (and Aurelien's review):

- **Command block** (`$90` address, `$94-$9F` P1-P3): written by the BricoNeo in 32-bit stores,
  held **1 ms**, then cleared. An extension reads its parameters first; code that keeps running
  after its EOT (TestDAC, TestAudio's beeps) must poll the block at least every ms or the
  next command is lost and times out. No re-read loops on the 68000 side: the BricoNeo is in
  charge of that timing; `*command` (loop mode) is how a test is repeated.
- **Output port**: a read at `$C1FF02` arms the watcher, one socket access goes by, the next
  one's address is the value (`InlinePortWriteD0`). Back to back, from code in the socket, with
  interrupts masked. EOT = a read at `$C1FF00`. One EOT per command, within **3 s**.
- **Buffer**: a ring of **2048 words**; more than 2047 words in one command and the start is lost.
- **Exceptions**: reported as the 68k command `EXCPT` (vector, SR, PC, access address) + EOT,
  through the "68k sends commands" channel (flag `$0002`), like `PRTXT`. Stock Brico16Bits does
  not know `EXCPT`: idle it ignores it, during an extension the raw words end the output. With
  the patch in `brico16bits/`, the output before the exception is shown, then the report.
- **Reset**: Brico16Bits `Reset` stops answering for 500 ms and relies on the watchdog: the ROM
  kicks it in every loop.
- **Image**: 128 KB, loaded whole; a shorter file only overwrites the start of the previous
  image, hence the full 128 KB `ROM.BIO`. Without flag `$0004` the BricoNeo serves it as it is
  (`NeoDiagImageBuilder` does nothing).
- **Absolute frequencies**: BricoNeo `Freq` on the extension input pin, not the 68000.

### 68000 debugger

In **Brico68k Emulator**, open the **Console** tab and click **Debugger v2** or type `Dbg`.
The debugger opens a separate Python-core session using the current ROM and console settings.
It shows 68000 registers at each stop and supports **Step**, **Run to**, **Break**, **Continue**,
and memory reads and writes. The address and write value fields use hexadecimal. **Restart**
starts a fresh debug session at the ROM's command loop. Use fork `1.36-nic034-27` or newer.

With Brico16Bits v1.6 or newer, load `ROM.BIO` and run `Dbg` or `Dbg tui` in a terminal on
the BricoNeo console port. The firmware resets the Neo Geo and the ROM stops at the command
loop when it sees the debugger's startup mailbox. The TRACE handler uses the 68000 supervisor
stack and needs working Work RAM. It supports the debugger's register view, memory reads and
writes, step, continue and run to an address. Use the debugger's on-screen keys to resume or exit.

The handler in the ROM is byte-identical to the 252-byte handler shipped in Brico16Bits v1.11.
See the [protocol documentation](https://github.com/Aurelien34/Brico68k/blob/v1.36/HARDWARE_NOTES.md#6-protocole-debugger-v2-commande-dbg-de-brico16bits).
The fork's regression test exercises it through the emulated 68000 and BricoNeo port watcher.
Physical validation of the debugger on AES/MVS is pending.

### Changes compared with upstream Brico68k

- **Exceptions**: every 68000 exception vector used to point to address 0. They now send an
  `EXCPT` report to the BricoNeo (see above) and return to the command loop. Vector 9 stays
  the upstream TRACE debugger.
- **Command dispatch**: as upstream (`jmp JUMP_TO_COMMAND`). A re-read loop added earlier was
  removed: the torn read it fixed came from the MAME test host, not from the BricoNeo.
- **Header flag `$0004`** (NeoDiag CRC32 + mirrors) is not set, so the code can use the 128 KB.
- **Palette bank registers**: `$3A000F` selects bank 0 and `$3A001F` bank 1. This was checked
  in MAME (`snk/neogeo.cpp`, `write_a3`); upstream 1.35 still has them swapped.
- **TestAudio**: the Brico16Bits host waits for one EOT with a fixed 3 s timeout. The 1.35
  version sent an EOT after its first line, so its later messages were lost. It now sends
  one EOT before the beeps, polls the command block during them (a new command stops them),
  and no longer leaks stack on the error path.
- **Dump**: limited to 2045 words, the BricoNeo buffer.
- **Read / Dump**: the two BricoNeo output port words (`$C1FF00-$C1FF03`, and the same offsets in every
  128 KB mirror of `$C00000-$CFFFFF`) are sent as `$0000`, not read: reading `$1FF00` is the end of the
  command (EOT) for the BricoNeo and `$1FF02` arms an output word, so the rest of the answer used to land
  in the next command.
- **Write**: odd addresses no longer crash with a 68000 address error.
- **VRAM tests**: merged into TestVRAM, which follows the wiki's access delays with margin (the
  1.35 tests read 12 cycles after the end of the address write, 16 required; MAME does not
  model this delay, so only a real board could show it). Upper data bits are now exercised
  (the old increment pattern never set D11-D15 in the fast VRAM, D15 in the slow one) and
  $8700-$87FF is tested.
- **RAM tests**: byte writes, named address lines, March C-; reports name the bad bits and
  the chip.
- **TestTiming**: a line counter change is confirmed by a second read before the step is
  judged, so a read landing during the change cannot report a false bad step.

## References

| Component | Version used |
|---|---|
| Brico16Bits host firmware | [Aurelien34/Brico16Bits v1.11](https://github.com/Aurelien34/Brico16Bits/releases/tag/v1.11) (`3378382`). Debugger v2 first shipped in v1.6 (`bf426f9`). Output ports `$1FF00` / `$1FF02` and the 128 KB image are unchanged. The optional `brico16bits/` patch improves exception reports. |
| Brico68k upstream | [Aurelien34/Brico68k v1.36](https://github.com/Aurelien34/Brico68k/releases/tag/v1.36) (`3ecc7ab`), source of the TRACE v2 handler and protocol constants. |
| This ROM | fork version **1.36-nic034-32** (also shown by the `Version` command), header version **1.36**, 38 extensions, flags `$0003`, SHA-256 `dcbb3b5301ff5bfff62e52b9f61af95972cf9c9b12a4bbed4ead0160cc43c6a6` |
| vasm / vlink | vasm 1.9d (Volker Barthelmann, Frank Wille), vlink 0.17a (Frank Wille), built from source with zig 0.17.0 |
| Emulation | MAME 0.264, drivers `aes` and `neogeo` (MVS) |

**Releases**: the [GitHub releases](https://github.com/nic034/brico68k-compiler-emulator-and-rom/releases)
carry `ROM.BIO`, its SHA-256, `Brico68k_Compiler.py` and `Brico68k_Emulator.py`, with the
`CHANGELOG.md` section of that version as notes. They are published by `.github/workflows/release.yml`:
push a tag named like the fork version (`git tag 1.36-nic034-32 && git push origin 1.36-nic034-32`)
or run **Actions > Release > Run workflow**. It publishes nothing unless the ROM rebuilt from
`source/` is byte-identical to `rom/ROM.BIO`, the packaged emulator matches its sources, the card
tests pass and the tag equals `FORK_VERSION`.

**Versioning**: the fork version is `1.36-nic034-NN` (upstream base 1.36, fork build NN, +1 for
every published ROM). The `Version` command prints it; the SHA-256 identifies a build. The header keeps the upstream base, so Brico16Bits shows "Found BricoNeo ROM
version 1.36" (it prints two numbers, `%d.%d`, and has no room for a suffix). The string is
`FORK_VERSION` in `source/inc/define.inc`; the Compiler checks that the header
(`BRICONEO_VERSION` in `source/Brico68k.s`) equals its base.

The ROM keeps the BricoNeo header and the BricoExt layout (magic at `$80`, flags at `$8C`,
`jmp` at `$8E`, extension table at `$A0`). The reset vector upper word is `$00C0`, so
Brico16Bits recognises the byte order.

## Testing on a real console (BricoNeo running Brico16Bits)

1. Console off. Put the BricoNeo in the SP1 (BIOS) socket, pin 1 the right way. Insert a game
   cartridge: on an AES the Z80 program comes from the cartridge, so TestZ80 and TestAudio need one.
2. Connect the USB cable. Open the first serial port with PuTTY or Tera Term and **turn session
   logging on** (PuTTY: Session > Logging > All session output).
3. Drop `rom/ROM.BIO` at the root of the `BricoNeo` USB drive. The root loads it in RAM only
   and resets the console: your bank 0 is untouched, and the next power cycle brings it back.
   (Put it in a bank folder to keep it.)
4. Type `?`. The Extensions section must list 36 commands, including `CardInfo` and `CardDump`.
5. Paste the whole of `bench/real_aes_session.txt` into the terminal. The `;` lines are comments
   and `Delay` waits, both built into the BricoNeo console.
6. In the emulator, **Compare** tab > **Open real console log...** (or
   `python Brico68k_Emulator.py --compare putty.log`). Every command of the log is replayed in the
   emulator and the outputs are compared, command by command: `same`, `varies` (CardInfo,
   TestInp, TestStatusA and TestSystype depend on what is plugged in), `same verdict` (TestTiming: cycle
   counts may differ slightly) or `DIFFERENT`, with the diff. Look at the screen for TestDAC.
   `bench/expected_healthy_aes.txt` (and `..._no_cartridge.txt`) give the same reference as text.
7. If something differs: **Find the fault** (or `--diagnose putty.log`). The log is replayed under
   each of the 343 single faults the emulator models (data bit or address line stuck at 0 or 1 in
   WRAM, palette RAM, VRAM and the line counter, WRAM chip dead, BIOS socket A1-A16, decoding of
   WRAM, palette RAM and the LSPC registers), and the faults are ranked by how
   many commands they explain. **Apply to Faults** puts the best one in the emulator. It takes
   about 1.5 min on 2 cores, much less with more cores (the work is spread over processes).
   Limits: one stuck-at fault at a time, modelled chips only. Intermittent faults, shorts between
   lines, timing faults and the other chips are not in the dictionary, so "no candidate" does not
   mean "no fault".

## Testing

`tools/mame_bench.py` runs the ROM in a real MAME, with a simulated Brico16Bits host written
in Lua. It needs your own BIOS dumps: `000-lo.lo`, plus `sm1.sm1` and `sfix.sfix` for MVS.

```
python3 tools/make_test_cart.py /tmp/testcart          # synthetic cartridge (header, security code, tiny Z80 M1), nothing copyrighted
BRICO_SOUND_ROM=000-lo.lo python3 tools/mame_bench.py rom/ROM.BIO
BRICO_SOUND_ROM=000-lo.lo BRICO_CART=/tmp/testcart python3 tools/mame_bench.py rom/ROM.BIO TestZ80 TestAudio
BRICO_SOUND_ROM=000-lo.lo BRICO_DRIVER=neogeo BRICO_MVS_DIR=dumps/ python3 tools/mame_bench.py rom/ROM.BIO TestWatchdog Echo:1 TestWatchdog
BRICO_SOUND_ROM=000-lo.lo BRICO_GAME=/path/whp.zip BRICO_WAV=testsnd.wav python3 tools/mame_bench.py rom/ROM.BIO TestSnd
```

`BRICO_GAME` (a MAME-named game zip) is copied to `roms/neogeo/` and inserted with `-cart`
(`-cart1` on `neogeo`): TestSnd then plays the game's own sound driver, recorded by `BRICO_WAV`
(the first second is the boot).

Verified in MAME, on `aes`, `aes` with the test cartridge, and `neogeo`: all extensions up to -24,
each well under the 3 s host limit (CardDump, new in -25: emulator only so far).

`python emulator/test/test_card_dump.py [ROM] [C core]` is the CardDump bench: every byte of the
NEO-IC8 fixture's eight pages against the bus, the CIS attribute plane, parameter bounds, a card
pulled out during a page, an unstable read, the card register writes (locked, never unlocked,
common mode back, no write in the card window), the rule check, and `tools/card_dump.py` on a
PuTTY-style log (`emulator/make_fake_console_log.py --card snk`).

- TestChip: identical to MAME (`aes`, with and without the test cartridge), and under every
  bench fault but one: the bench's palette address fault shares one store between both banks,
  so MAME also reports a bank-select fault that a real board would not have.

- TestDAC: 16 exact colours on screenshots.
- TestTiming: 202,724 cycles per frame against 202,752 expected (within the resolution of its 58-cycle measuring loop). Injected stuck counter bits,
  at 0 and at 1, are named exactly.
- TestWatchdog: reset after ~133 ms on MVS (MAME: 135 ms).
- TestZ80: passes with a real SM1 and with the test M1.

### Known limits (read before trusting a result)

- **Real hardware**: fork 1.35-nic034-06 was run on a real AES by Nicolas (2026-11-10): reported
  working, and **CartDiag** passes on the jwestfall69 PROG board (its /ROMOE and /PORTOE prefetch
  and bus hold tests exist nowhere else: MAME and the emulator cannot check them). No console log
  was compared word for word, and no board with a known fault has been tested yet: that the tests
  name a real fault correctly is still shown in simulation only. MAME stays the reference.
  **Everything added after -06 has not run on real hardware yet** (TestVectors, TestGfx,
  TestDecode, the chip references, TestBus, TestGfxRom / TestGfxAuto, TestSnd, TestPad,
  StressRam): emulator and MAME 0.264 only. CardInfo was checked in the emulator and MAME 0.276;
  CardDump in the emulator only (Python and C cores, `emulator/test/test_card_dump.py`).
  TestGfx gives the same picture as MAME pixel for
  pixel with the test cartridge. Not shown by that: the real L0 ROM (vertical shrink), real S and C
  tiles, and what a real LSPC does with sprite 0 (MAME draws it in the unused sprite slots of
  each line, 1 pixel wide at x = 0, even with a height of 0: the screen tests now put it off
  screen, as SNK's system ROM does for every sprite).
- **CartDiag**: MAME has no PROG board (the bench plays it with a shadow RAM) and no
  slot address faults on a ROM. The test cartridge's softlist entry needs `<feature name="slot"
  value="rom"/>`: without it MAME 0.264 maps `$000100-$000103` to a protection handler that reads
  `$FFFF`.
- **TestVectors**: the wiki ("Vector table swap") says that while the system ROM vectors are
  mapped at `$000000`, `$C00000-$C0007F` shows the cartridge's P ROM instead, and that MAME (0.273)
  does not emulate it. TestVectors compares `$000000` with `$C00000`: if the wiki is right, its
  steps 1 and 3 report FAIL on a real console although the switch works. Not checked on hardware yet.
- **TestWatchdog**: MAME emulates the watchdog on MVS only, although the AES has the same
  NEO-B1 watchdog (Brico16Bits' own `Reset` command relies on it). On AES in MAME the test
  reports "no reset"; on a real AES it must pass. Commands sent during the 1.5 s starve window
  are lost. The reset is modelled as instant, as in MAME; on the board /RESET then stays low a
  while (about 200 ms by Charles MacDonald's measures, unverified per the wiki).
- **TestTiming** on PAL boards: the expected 312 lines is not verified (MAME is NTSC only).
  The CPU cycle check assumes no bus wait states, so it reports CHECK, not FAIL, when it is
  off by more than 0.5 %.
- **MAME bench port model**: the Lua host takes the first `$C2xxxx` read after the arm, not
  "skip one access, take the next" like the BricoNeo PIO (the emulator does the latter). Both give
  the same values for `InlinePortWriteD0`.
- **Brico16Bits patch** (`brico16bits/`): only syntax-checked with stub headers; not built with
  the Pico SDK, not run on a BricoNeo.
- **TestDAC levels** (100 / 47 / 22 / 10 / 6 %) come from MAME's resistor model
  (220 / 470 / 1k / 2k2 / 3k9 ohm). Real boards will differ slightly.

## Licences

This repository: **MIT**, the same licence as Aurelien34/Brico68k (`LICENSE`: © 2024 Aurelien34,
© 2026 Nicolas / Nic034). The third-party parts below keep their own terms (`THIRD_PARTY_LICENSES.md`).

- Brico68k Emulator core: Musashi 68000, MIT, © Karl Stenerud (`emulator/MUSASHI_LICENSE.txt`),
  ported to Python in `emulator/m68k_py.py` (its tables generated from Musashi); Z80 core
  superzazu/z80, MIT, © Nicolas Allemand (`emulator/Z80_LICENSE.txt`), the part used ported in
  `emulator/neo_py.py`; `emulator/neocore.c` and its Python port `neo_py.py` are written from
  MAME's Neo Geo driver behaviour (no MAME code is copied).
- Brico68k firmware source: MIT, © Aurelien34. See `source/LICENSE`; the changes in this
  repository are under the same licence.
- vasm and vlink: their authors' terms. They are free for non-commercial use; ask the authors
  before any commercial redistribution of the embedded binaries.
- MAME, BIOS and cartridge dumps are **not** included. Use your own.
