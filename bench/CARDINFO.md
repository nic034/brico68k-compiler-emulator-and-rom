# CardInfo

Brico68k `1.35-nic034-24` samples memory cards on Neo Geo AES and MVS systems with a
card slot. The command reports the raw bus words for comparison between cards and runs.
The firmware leaves serial number and CIS interpretation to the operator.

## On a console

1. Copy `rom/ROM.BIO` to the root of the BricoNeo USB drive to load it in RAM. Open the
   BricoNeo serial console with logging enabled. Run `Version` and confirm `1.35-nic034-24`.
2. Without a card, run `CardInfo 0 0` and expect `N/A`. Insert the card fully, run
   `TestInp` and check that both card-detect bits read 0. Record the card model and console
   revision with the raw output.
3. Run the sequence below twice for each card. Keep the normal write-protect switch engaged
   when available. If the probe is interrupted by a 68000 exception, reset before continuing.

```text
CardInfo 0 0
CardInfo 64 0
CardInfo 192 0
CardInfo 256 0
CardInfo 0 1
CardInfo 64 1
CardInfo 128 1
CardInfo 0 0
```

P1 selects the starting word at `$800000 + 2 × P1` and accepts 0–16320. P2 selects common
(0) or attribute (1). The command reads each of 64 words twice and checks the card-detect
bits throughout the sample. An unstable word or removal returns `CHECK`. The probe locks
both write gates, issues no writes in the card data window, and returns to common mode
after a sample or a detected read error. Both write gates stay locked.

For an 8-bit NEO-IC8, use the low byte of each common word. The common header can contain
the formatted size, username and region. Those fields can be rewritten and do not identify
the hardware. A uniform attribute sample can result from an undriven bus, so record it as
an observation. The attribute lane and stride of each physical card remain to be measured.

## Emulator profiles

Choose **Settings → Test memory card** or pass `--card none`, `--card snk` or
`--card cis`. The emulator can switch profiles without resetting the console. Both inserted
profiles assert CD1/CD2 and set the WP bit. The common image is synthetic and read-only.

| Item | Emulated behavior |
|---|---|
| Slot select | Word or upper-byte access enables the card via `/UDS`. Common and attribute data are on D7–D0 and the undriven high byte reads `$FF` in the model. |
| Address lines | The AES 3.5 schematic routes CPU A1 to card A0. The NEO-IC8 profile models 11 SRAM address lines and repeats its 2 KiB common contents accordingly. |
| Common bytes `$000–$03F` | Header with `CARD_SIZE=$1000` (CPU address span of 2 KiB on an 8-bit card), username `BRICO68K TEST`, `NEO-GEO` signature and region 2. |
| Common bytes `$040–$13F` | 32 directory entries and two 64-byte FAT copies. The one test save has NGH `$0999`, sub-number 0 and first block 5. Both FAT sums are `$0B`. |
| Common bytes `$140–$17F` | Block 5 contains the synthetic title `BRICO68K TEST SAVE`. |
| SNK attribute | `$FFFF` throughout this profile. The documented NEO-IC8 parts provide a battery-backed SRAM with no published CIS image. This is the emulator's assumed response. |
| CIS attribute | Synthetic `DEVICE`, `NO_LINK` and `END` tuples. Bytes `01 03 64 01 FF 14 00 FF` are supplied at even card addresses on D7–D0. In the CPU window they appear every four bytes. There is no manufacturer ID or serial in the fixture. |
| Latch | Odd-byte writes `$3A0015` and `$3A0007` lock, `$3A0009` selects attribute, and `$3A0019` selects common. |

The virtual cards cover the ROM's detect, word access and selection paths. They do not
measure physical bus timing, the state of a battery or the behavior of a specific
commercial JEIDA card.

## Reproduce

```sh
python Brico68k_Emulator.py --card snk --run "CardInfo 0 0" "CardInfo 64 0" "CardInfo 0 1"
python Brico68k_Emulator.py --card cis --test "CardInfo 0 0" "CardInfo 0 1"
python emulator/test/test_card_info.py
```

To compare common data against MAME 0.276, export the 2 KiB fixture and give the bench
your own `000-lo.lo` dump. The bench mounts a temporary copy of the card image.

```sh
python -c "from pathlib import Path; from Brico68k_Emulator import TEST_CARD_IMAGE; Path('testcard.neo').write_bytes(TEST_CARD_IMAGE)"
BRICO_SOUND_ROM=/path/to/000-lo.lo BRICO_MEMCARD=testcard.neo python tools/mame_bench.py rom/ROM.BIO CardInfo:0:0 CardInfo:0:1 CardInfo:64:0
```

MAME returned the same common words and blank attribute words as the SNK fixture. Its
inserted-card status was `$0F` because MAME models the card as write-enabled. The bundled
fixture reports `$4F` with write protection enabled. The synthetic CIS path is checked
separately in Brico68k Emulator.

## Technical references

- Card geometry, detection, byte lanes and BIOS format. [NeoGeo Development Wiki · Memory card](https://wiki.neogeodev.org/index.php/Memory_card), [SNK development manual · Memory card](https://db.hfsplay.fr/files/2019/07/05/Neo-Geo_Development_Manual_uuts5xr.pdf).
- Original NEO-IC8 board and SRAM capacity. [C10075-X2-2](https://wiki.neogeodev.org/index.php/C10075-X2-2), [Sharp LH5116/H data sheet](https://media.digikey.com/pdf/Data%20Sheets/Sharp%20PDFs/LH511610.pdf).
- Address and control lines. [Board-Folk AES 3.5 schematic · ROM and Card Interface sheets](https://github.com/Board-Folk/NeoGeoAES-3.5/blob/75ef966/NeoGeoAES3_5-Schematics.pdf), [NeoGeo Development Wiki · Memory card pinout](https://wiki.neogeodev.org/index.php/Memory_card_pinout), [Memory-mapped registers](https://wiki.neogeodev.org/index.php/Memory_mapped_registers).
- FAT geometry and checksum cross-check. [neogeo-memcard](https://docs.rs/neogeo-memcard/latest/src/neogeo_memcard/lib.rs.html).
- Attribute spacing and tuple encoding. [AMD PCMCIA Training Manual, volume 1](https://bitsavers.org/pdf/amd/pcmcia/AMD_PCMCIA_Training_Manual_Vol_1_1993.pdf), [Vikant SRAM card technical note](https://vikant.com/PCMCIA-SRAM-Card.pdf), [Linux PCMCIA tuple constants](https://kernel.googlesource.com/pub/scm/linux/kernel/git/efi/efi/+/refs/heads/bootloader-info/include/pcmcia/cistpl.h).
- Reference emulator for the common image. [MAME Neo Geo driver](https://github.com/mamedev/mame/blob/master/src/mame/snk/neogeo.cpp).

## CardDump (experimental source extension)

16 low-lane bytes per row, grouped 8+8, with the physical CPU address at left.
Each command returns 256 bytes (16 rows, under the 2048-word host buffer).
P1 is a card byte offset aligned to $100, P2 selects common (0) or attribute (1).
The complete 2 KiB NEO-IC8 common image requires eight commands:

```text
CardDump $0000 0
CardDump $0100 0
CardDump $0200 0
CardDump $0300 0
CardDump $0400 0
CardDump $0500 0
CardDump $0600 0
CardDump $0700 0
```

For larger cards, continue through $3F00 to cover the mapped 16 KiB low-lane window. This does not establish actual capacity or bank support. Attribute samples preserve the low-lane spacing; use CardInfo for raw bus words. CPU addresses increase by $20 per row. No card data writes. Compilation and emulator execution of this new extension are pending; rebuild ROM before use.
