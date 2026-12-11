"""Drives the Brico68k Emulator window like a user and checks every function.
Usage: python3.12 guiverify.py Brico68k_Emulator.py OUTDIR   (needs a display, e.g. xvfb-run)
With the Python core the diagnosis step exceeds its 10 minute limit (4 checks fail): set
BRICO68K_CORE to a C core (emulator/build/libneocore_zig.so) for the full run."""
import importlib.util, json, re, subprocess, sys, time
from pathlib import Path

spec = importlib.util.spec_from_file_location("emu", sys.argv[1]); m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
OUT = Path(sys.argv[2]); OUT.mkdir(parents=True, exist_ok=True)
cfgp = Path(sys.argv[1]).resolve().parent / "brico68k_emulator" / "config.json"
if cfgp.exists():
    cfgp.unlink()                                   # start from default settings
root = m.main_gui()
b = root._b68k
st = b["state"]
tree = b["tree"]; nb = b["notebook"]; tabs = b["tabs"]
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))


def pump(seconds):
    t = time.time() + seconds
    while time.time() < t:
        root.update()
        time.sleep(0.003)


def wait_idle(timeout=20):
    t = time.time() + timeout
    while time.time() < t:
        pump(0.05)
        if st["host"] and not st["host"].pending and not st["plan"] and st["wait_until"] is None:
            return True
    return False


def console():
    return b["console"].get("1.0", "end-1c")


def report():
    return b["report_text"].get("1.0", "end-1c")


def badge(name):
    return tree.item(name, "values")[0] if tree.exists(name) else None


def shot(name):
    root.update()
    subprocess.run(["import", "-window", "root", "-crop",
                    f"{root.winfo_width()}x{root.winfo_height()}+{root.winfo_rootx()}+{root.winfo_rooty()}",
                    str(OUT / name)], check=False)


def all_inside(w):
    """Every mapped widget fully inside the window (nothing pushed out)."""
    bad = []
    W, H = root.winfo_width(), root.winfo_height()
    for c in w.winfo_children():
        if not c.winfo_ismapped():
            continue
        x = c.winfo_rootx() - root.winfo_rootx(); y = c.winfo_rooty() - root.winfo_rooty()
        if c.winfo_width() > 1 and (x < 0 or y < 0 or x + c.winfo_width() > W + 1 or y + c.winfo_height() > H + 1):
            bad.append(f"{c.winfo_class()} {x},{y} {c.winfo_width()}x{c.winfo_height()}")
        bad += all_inside(c)
    return bad


def buttons(w):
    out = []
    for c in w.winfo_children():
        if c.winfo_class() == "TButton" and c.winfo_ismapped():
            out.append(c)
        out += buttons(c)
    return out


def layout_checks(tag):
    bad = all_inside(root)
    check(f"{tag}: every widget inside the window", not bad, "; ".join(bad[:3]))
    sq = [c.cget("text") for c in buttons(root) if c.winfo_width() < c.winfo_reqwidth() - 2]
    check(f"{tag}: no button squeezed", not sq, ", ".join(sq))


pump(1.5)
ext_rows = [i for g in tree.get_children() for i in tree.get_children(g)]
groups = [tree.item(g, "text") for g in tree.get_children()]
check("auto power on", st["core"] is not None and st["running"])
check("36 extensions in the sidebar", len(ext_rows) == 36, str(len(ext_rows)))
check("CardInfo and CardDump are grouped with inputs", tree.parent("CardInfo") == "cat_Inputs and system"
      and tree.parent("CardDump") == "cat_Inputs and system")
check("grouped by category", groups == ["Overview", "Memory", "Video", "Sound", "Inputs and system", "Cartridge", "Tools"], str(groups))
check("Tools group collapsed", not tree.item("cat_Tools", "open"))
check("lamps", "running" in b["lamps"]["cpu"][1].cget("text") and "ready" in b["lamps"]["host"][1].cget("text"))
check("all badges empty before a run", all(badge(n) == "" for n in ext_rows))
shot("01_start.png")

# --- Run all, healthy console, default settings (Z80 test M1, watchdog on), fast -----------------------------
b["speed"].set("fast")
b["run_all"](); pump(0.2)
check("Run all button shows progress", "Running" in str([w.cget("text") for w in b["key_widgets"][4:5]]))
check("Run all finished", wait_idle(60))
pump(0.3)
expect = {"TestChip": "PASS", "TestBus": "PASS", "TestWRAM": "PASS", "TestBRAM": "N/A", "TestPRAM": "PASS", "TestVRAM": "PASS",
          "TestLSPC": "PASS", "TestDecode": "PASS", "TestTiming": "PASS", "TestGfx": "LOOK", "TestDAC": "LOOK", "TestVectors": "PASS",
          "TestZ80": "PASS", "TestAudio": "PASS", "TestFM": "LOOK", "TestSsg": "LOOK", "TestGfxRom": "LOOK", "TestGfxAuto": "LOOK", "TestSnd": "LOOK", "TestInp": "INFO", "TestStatusA": "INFO",
          "TestSystype": "INFO", "TestWatchdog": "PASS", "StressRam": "PASS", "TestPad": "LOOK", "CardInfo": "N/A", "CardDump": "N/A"}
for n, e in expect.items():
    check(f"Run all badge {n} = {e}", badge(n) == e, str(badge(n)))
check("tools not run by Run all", all(badge(n) == "" for n in m.TOOLS))
check("watchdog on by default", b["wd"].get() is True)
check("summary line", b["summary"].get().startswith("13 pass") and "8 look" in b["summary"].get(), b["summary"].get())
check("console 'Run all done' with summary", "Run all done: 13 pass" in console())
check("TestDAC last: 16 colours on screen", len(set(st["colours"])) == 16, str(len(set(st["colours"]))))
check("report shows the last test", "TestDAC" in report() and "LOOK" in b["verdict"].cget("text"))
shot("02_runall.png")

nb.select(tabs["settings"])
b["memory_card"].current(2)
b["memory_card"].event_generate("<<ComboboxSelected>>")
b["send"]("CardInfo 0 1")
check("CIS card sample in the GUI", wait_idle() and badge("CardInfo") == "INFO"
      and "FF01 FFFF FF03 FFFF FF64" in console())
b["send"]("CardDump 0 1")
check("CIS card page in the GUI", wait_idle() and badge("CardDump") == "INFO"
      and "00800000 : 01 FF 03 FF 64 FF 01 FF" in console())
b["memory_card"].current(0)
b["memory_card"].event_generate("<<ComboboxSelected>>")

# report of one test, by selecting it
tree.selection_set("TestVRAM"); pump(0.2)
check("report verdict for selected test", b["verdict"].cget("text").startswith("PASS") and "success" in b["verdict"].cget("text"))
check("report raw output", "> TestVRAM" in report() and "ms emulated" in report())
tree.selection_set("TestWatchdog"); pump(0.1)
check("watchdog verdict after two passes", b["verdict"].cget("text").startswith("PASS"), b["verdict"].cget("text"))

# GUI result = text mode (--run), for every test and every tool
cmds = ["Echo $BEEF", "Read 0x320001", "Write $5A $100001", "WriteB $A5 $100000", "Dump $100000 8", "TestInp",
        "TestWRAM", "TestBRAM", "TestPRAM", "TestVRAM", "TestLSPC",
        "Color $7FFF", "TestStatusA", "TestSystype", "TestZ80", "TestTiming", "TestFM", "TestSsg", "TestDAC 1"]
b["send"]("Power"); pump(0.2)            # fresh RAM, like --run (Run all left test patterns in WRAM)
b["send"]("Clear"); pump(0.1)
for c in cmds:
    b["cmd"].set(c); b["send"](); wait_idle()
pump(0.3)
gui_text = console()
cli = subprocess.run([sys.executable, sys.argv[1], "--run", *cmds], capture_output=True, text=True).stdout
for c in cmds:
    seg_cli = cli.split(f"> {c}\n", 1)[1].split("[eot", 1)[0] if f"> {c}\n" in cli else None
    seg_gui = gui_text.split(f"> {c}\n", 1)[1].split("   (", 1)[0] if f"> {c}\n" in gui_text else None
    check(f"GUI = text mode: {c}", seg_cli is not None and seg_gui is not None and seg_cli.strip() == seg_gui.strip(),
          "" if seg_cli == seg_gui else f"cli={seg_cli!r:.80} gui={seg_gui!r:.80}")
check("typed command updates its badge", badge("Echo") == "INFO" and badge("TestWRAM") == "PASS")

# Run selected, from the sidebar
tree.selection_set("TestLSPC"); pump(0.05)
b["run_selected"](); pump(0.1)
check("Run selected opens the Report tab", nb.select() == str(tabs["report"]))
wait_idle()
check("Run selected result", badge("TestLSPC") == "PASS" and "> TestLSPC" in report())
tree.selection_set("Dump"); pump(0.05); b["run_selected"](); pump(0.1)
check("tool: Run selected goes to the console with the name typed", nb.select() == str(tabs["console"])
      and b["cmd"].get() == "Dump ")
b["cmd"].set("")

# command during TestAudio beeps: the beeps poll the BricoNeo command block, the command runs
b["send"]("TestAudio"); wait_idle()
t_end = time.time() + 6
while time.time() < t_end and not b["lamps"]["sound"][1].cget("text").startswith("♪"):
    pump(0.05)
check("TestAudio: the Z80 programs the SSG, sound lamp on", b["lamps"]["sound"][1].cget("text") in ("♪ 1000 Hz", "♪ 1506 Hz", "♪ 749 Hz"),
      b["lamps"]["sound"][1].cget("text"))
check("TestAudio: sound noted in the console", "♪ YM2610 SSG programmed by the Z80: tone A 1000 Hz vol 15" in console())
b["send"]("TestWRAM"); wait_idle()
check("command during the beeps runs", "[Timeout]" not in console()[-200:] and badge("TestWRAM") == "PASS")

b["send"]("TestWRAM"); wait_idle()
check("next run is PASS again", badge("TestWRAM") == "PASS")

# palette RAM: a byte write sets both bytes (UDS/LDS ignored, neogeodev wiki); WRAM keeps byte lanes
b["send"]("WriteB $12 $401FFE"); wait_idle(); b["send"]("Read $401FFE"); wait_idle()
check("palette byte write sets both bytes", console().rstrip().splitlines()[-2:][0].strip() == "0x1212", console()[-60:])
b["send"]("Write $0 $100000"); wait_idle(); b["send"]("WriteB $56 $100001"); wait_idle(); b["send"]("Read $100000"); wait_idle()
check("WRAM byte write keeps the other byte", "0x0056" in console()[-40:], console()[-60:])

# built-ins, errors, history
b["send"]("Help"); pump(0.2)
check("Help lists the extensions", "36 extensions in this ROM" in console())
b["send"]("Nope"); pump(0.2)
check("unknown command message", "Unknown command: Nope" in console())
b["cmd"].set(""); b["history"](-1)
check("history Up", b["cmd"].get() == "Nope", b["cmd"].get())
b["history"](-1)
check("history Up twice", b["cmd"].get() == "Help", b["cmd"].get())
b["history"](1); b["history"](1)
check("history back to empty", b["cmd"].get() == "", b["cmd"].get())

# Settings: Z80 without program -> Run all explains the expected Z80 failures
b["z80"].set("No program (AES without cartridge)"); pump(0.1)
check("Z80 lamp follows the setting", "no program" in b["lamps"]["z80"][1].cget("text"))
b["run_all"](); wait_idle(60); pump(0.2)
check("no program: TestZ80 CHECK", badge("TestZ80") == "CHECK", str(badge("TestZ80")))
check("no program: TestAudio FAIL", badge("TestAudio") == "FAIL", str(badge("TestAudio")))
check("no program: TestChip CHECK (Z80 only)", badge("TestChip") == "CHECK", str(badge("TestChip")))
tree.selection_set("TestAudio"); pump(0.1)
check("no program: failure marked as expected", "Expected here" in b["verdict"].cget("text"))
b["z80"].set("Test M1 (handshake + SSG beeps)"); pump(0.1)

# tile layers: TestGfx draws the fix layer and the sprites with the test cartridge's tiles
L = st["layers"]
b["cart"].set("test")
if True:
    pump(0.5)
    b["send"]("TestGfx"); wait_idle(20); pump(0.6)
    check("TestGfx: tile layers shown on both screens", L["shown"] and all(it[1] is not None for it in L["items"]))
    big_img = L["items"][1][1]
    scr = st["screens"][1]
    check("TestGfx: layer image fits the big screen",
          big_img is not None and abs(big_img.width() - 320 * scr[1]) <= 1 and abs(big_img.height() - 224 * scr[1]) <= 1,
          f"{big_img.width() if big_img else 0} x {big_img.height() if big_img else 0}, scale {scr[1]}")
    shot("10_testgfx.png")
    b["send"]("TestGfx 0 1"); wait_idle(20); pump(0.6)
    shot("11_testgfx_whole_screen.png")
    b["send"]("TestDAC"); wait_idle(20); pump(0.6)
    check("TestDAC after TestGfx: tile layers gone", not L["shown"])
    b["fault_add"]("vec:stuck:bios"); pump(0.3)
    b["send"]("TestVectors"); wait_idle(20); pump(0.2)
    check("vector switch held: TestVectors FAIL", badge("TestVectors") == "FAIL", str(badge("TestVectors")))
    b["fault_clear"](); pump(0.3)
    b["send"]("TestVectors"); wait_idle(20); pump(0.2)
    check("vector switch free: TestVectors PASS", badge("TestVectors") == "PASS", str(badge("TestVectors")))
    b["cart"].set("none"); pump(0.5)

# Settings: watchdog off (like MAME's aes driver) -> TestWatchdog N/A, explained
b["wd"].set(False); pump(0.1)
b["run_all"](); wait_idle(60); pump(0.2)
check("watchdog off: TestWatchdog N/A", badge("TestWatchdog") == "N/A", str(badge("TestWatchdog")))
check("watchdog off: 12 pass", b["summary"].get().startswith("12 pass"), b["summary"].get())
tree.selection_set("TestWatchdog"); pump(0.1)
check("watchdog off explained", "switched off in Settings" in b["verdict"].cget("text"), b["verdict"].cget("text"))
b["wd"].set(True); pump(0.1)

# Stop during Run all
b["run_all"](); pump(0.15)
b["stop"](); wait_idle()
check("Stop ends Run all early", "Run all stopped" in console() and badge("TestDAC") == "", str(badge("TestDAC")))

# pause / reset / busy indicator
b["speed"].set("real")
b["pause"](); pump(0.3)
check("pause", not st["running"] and "paused" in b["lamps"]["cpu"][1].cget("text"))
b["send"]("TestVRAM"); pump(0.15)
check("sending while paused resumes", st["running"])
pump(0.35)
check("busy indicator shows the running test", "TestVRAM" in b["busy"].get(), repr(b["busy"].get()))
check("running badge", badge("TestVRAM") == "RUNNING", str(badge("TestVRAM")))
tree.selection_set("TestVRAM"); pump(0.1)
check("report says RUNNING, not the old result", b["verdict"].cget("text").startswith("RUNNING"), b["verdict"].cget("text"))
shot("03_busy.png")
wait_idle()
check("busy indicator cleared", b["busy"].get() == "")
seen_pct = set()
b["send"]("TestChip")
t_end = time.time() + 5
while time.time() < t_end and st["host"].pending:
    pump(0.02)
    if "%" in b["busy"].get():
        if not seen_pct:
            shot("03b_chipcheck_progress.png")
        seen_pct.add(b["busy"].get())
check("TestChip shows a progress percentage", len(seen_pct) >= 2, str(sorted(seen_pct)))
wait_idle()
b["reset"](); pump(0.3)
b["send"]("Echo 3"); wait_idle()
check("works after Reset", "0x0003" in console()[-40:])

# simulated faults, from the Faults tab
b["speed"].set("fast")
nb.select(tabs["faults"]); pump(0.3)
b["fault_add"]("wram:lane:upper"); pump(0.1)
check("fault lamp red with 1 fault", "1 fault" in b["lamps"]["fault"][1].cget("text"), b["lamps"]["fault"][1].cget("text"))
check("Faults tab title shows the count", nb.tab(tabs["faults"], "text") == "Faults (1)")
shot("06_faults.png")
b["run_all"](); wait_idle(60); pump(0.2)
check("WRAM chip dead -> TestWRAM FAIL in Run all", badge("TestWRAM") == "FAIL", str(badge("TestWRAM")))
check("other tests still pass", badge("TestPRAM") == "PASS" and badge("TestVRAM") == "PASS")
check("68000 exception in TestAudio (stack in dead WRAM) -> FAIL", badge("TestAudio") == "FAIL", str(badge("TestAudio")))
tree.selection_set("TestAudio"); pump(0.1)
check("exception verdict points to TestWRAM", "EXCEPTION" in b["verdict"].cget("text").upper() and "TestWRAM" in b["verdict"].cget("text"))
reg, kind, bit, lvl, add_form, ferr = b["fault_form"]
reg.set("Palette RAM"); pump(0.05); kind.set("Data bit stuck"); pump(0.05)
bit.set("11"); lvl.set("0"); add_form(); pump(0.1)
fl = b["fault_list"]
check("form adds 'Palette RAM: data bit D11 stuck at 0'", any("D11 stuck at 0" in fl.get(i) for i in range(fl.size())))
b["send"]("TestDAC"); wait_idle(); pump(0.5)
check("palette D11 stuck at 0 -> R4 band black on screen", st["core"].lines()[7] == 0, hex(st["core"].lines()[7]))
bit.set("99"); add_form(); pump(0.05)
check("out-of-range bit refused with a message", "data bits" in ferr.get(), ferr.get())
reg.set("WRAM"); pump(0.05); kind.set("Address line stuck"); pump(0.05)
check("WRAM address line range shown", bit.get() == "1")
fl.selection_set(0); b["fault_remove"](); pump(0.1)
check("remove selected", len(st["faults"]) == 1)
b["fault_clear"](); pump(0.1)
check("clear all", not st["faults"] and "No fault" in b["lamps"]["fault"][1].cget("text"))
b["send"]("TestWRAM"); wait_idle()
check("healthy again -> TestWRAM PASS", badge("TestWRAM") == "PASS")
b["fault_add"]("vramlo:addr:3:0"); pump(0.1)
check("faults saved in the settings", "vramlo:addr:3:0" in json.loads(cfgp.read_text()).get("faults", []))
b["fault_clear"](); pump(0.1)

# cartridge: one choice at a time (Settings), changing it power-cycles the console
import os
b["speed"].set("fast")
b["cart"].set("test"); pump(0.3)
check("test cartridge inserted (lamp)", "Test cartridge" in b["lamps"]["cart"][1].cget("text"), b["lamps"]["cart"][1].cget("text"))
check("insert = power cycle", "Cartridge changed" in console() and "Power on" in console()[-2000:])
b["send"]("TestGfx $12345"); wait_idle()
check("test cartridge: TestGfx draws its tiles", badge("TestGfx") == "LOOK", str(badge("TestGfx")))
b["send"]("CartTest"); wait_idle()
check("test cartridge: CartTest PASS", badge("CartTest") == "PASS", str(badge("CartTest")))
reg, kind, bit, lvl, add_form, ferr = b["fault_form"]
reg.set("Cartridge slot (P bus)"); pump(0.05); kind.set("Data bit stuck"); pump(0.05)
bit.set("3"); lvl.set("0"); add_form(); pump(0.1)
check("slot fault from the form (CartTest)", any("D3 stuck at 0" in d for d in [b["fault_list"].get(i) for i in range(b["fault_list"].size())]))
b["send"]("CartTest"); wait_idle()
check("slot D3 stuck -> CartTest FAIL naming D3", badge("CartTest") == "FAIL" and "D3  never 1" in console()[-900:], console()[-600:])
b["fault_clear"](); pump(0.1)
b["send"]("Version"); wait_idle()
check("Version shows the fork version", re.search(r"\b\d+\.\d+-nic034-\d+\b", console()[-400:]), console()[-300:])
b["cart"].set("diag"); pump(0.3)
check("PROG board inserted (lamp)", "PROG board" in b["lamps"]["cart"][1].cget("text"))
b["send"]("CartDiag"); wait_idle()
check("PROG board: CartDiag PASS (write/read test)", badge("CartDiag") == "PASS" and "p-bus test (diag cart)" in console()[-1500:])
reg, kind, bit, lvl, add_form, ferr = b["fault_form"]
reg.set("Cartridge slot (P bus)"); pump(0.05); kind.set("Data bit stuck"); pump(0.05)
bit.set("3"); lvl.set("0"); add_form(); pump(0.1)
check("slot fault from the form", any("D3 stuck at 0" in describe for describe in [b["fault_list"].get(i) for i in range(b["fault_list"].size())]))
b["send"]("CartDiag"); wait_idle()
check("slot D3 stuck -> CartDiag FAIL naming D3", badge("CartDiag") == "FAIL" and "D3" in console()[-900:], console()[-600:])
b["fault_clear"](); pump(0.1)
kind.set("Strobe dead"); pump(0.05); lvl.set("ROMOEU"); add_form(); pump(0.1)
b["send"]("CartDiag"); wait_idle()
check("PROG board, /ROMOEU dead -> FAIL on the output enable test", badge("CartDiag") == "FAIL" and "P1 D8-D15: output dead" in console()[-400:], console()[-400:])
b["fault_clear"](); pump(0.1)
fs = os.environ.get("GV_FAKESETS")
if fs:
    b["cart_set"].set(str(Path(fs) / "gameb.zip")); b["cart_list"].set(str(Path(fs) / "neogeo.xml"))
    b["cart"].set("game"); pump(0.5)
    check("game set + official list: every chip OK", "every chip OK" in b["cart_info"].get(), b["cart_info"].get()[:300])
    b["send"]("CartTest"); wait_idle()
    check("game set: CartTest PASS", badge("CartTest") == "PASS")
    b["cart_set"].set(str(Path(fs) / "missing.zip")); b["cart"].set("game"); pump(0.3)
    check("bad set path: readable error, console kept", "cartridge:" in console()[-300:] and st["core"] is not None, console()[-300:])
b["cart"].set("none"); pump(0.3)
check("cartridge removed (lamp)", "No cartridge" in b["lamps"]["cart"][1].cget("text"))
check("cartridge choice saved", json.loads(cfgp.read_text()).get("cart") == "none")

# screen: thumbnail click opens the Screen tab, big screen scaled
b["thumb"].event_generate("<Button-1>", x=10, y=10); pump(0.3)
check("thumbnail opens the Screen tab", nb.select() == str(tabs["screen"]))
shot("07_screen.png")

# save log
lp = OUT / "log.txt"
b["save_log"](str(lp))
check("Save log writes the console", lp.is_file() and "TestVRAM" in lp.read_text(encoding="utf-8"))

# console script (same file as on the real BricoNeo console): ; comments, Delay
b["speed"].set("fast")
b["send"]("Clear"); pump(0.1)
b["send"]("; just a comment"); pump(0.1)
check("typed ; comment is ignored", "Unknown command" not in console())
b["speed"].set("real")                      # fast mode would finish a short Delay before the check
b["send"]("Delay 500"); pump(0.1)
check("typed Delay waits", st["wait_until"] is not None)
wait_idle()
check("typed Delay ends", st["wait_until"] is None)
b["speed"].set("fast")
b["run_script"](str(Path(sys.argv[1]).resolve().parent / "bench" / "real_aes_session.txt")); pump(0.1)
check("Run script opens the Console tab", nb.select() == str(tabs["console"]))
check("script finished", wait_idle(90))
pump(0.3)
c = console()
check("script ran every command", all(f"> {n}" in c for n in ("TestWRAM", "TestVRAM", "TestAudio", "TestDAC")))
check("script Delay steps shown", "> Delay 4000" in c and "> Delay 2000" in c)
check("no timeout in the script (Delay after TestAudio works)", "[Timeout]" not in c)
check("script done line", "--- Script done ---" in c)
check("script updates the badges", badge("TestVRAM") == "PASS" and badge("TestZ80") == "PASS")
b["send"]("Help"); pump(0.2)
check("Help mentions Delay and Run script", "Delay ms" in console() and "Run script" in console())
b["speed"].set("real")

# Compare tab: logs of a (simulated) real console, replayed in a separate process
here = Path(__file__).resolve().parent
emu_file = str(Path(sys.argv[1]).resolve())
script = str(Path(sys.argv[1]).resolve().parent / "bench" / "real_aes_session.txt")
for name, extra in (("fake_healthy.log", []), ("fake_wram.log", ["--fault", "wram:lane:upper"])):
    subprocess.run([sys.executable, str(here / "make_fake_console_log.py"), emu_file, script, str(OUT / name)] + extra,
                   check=True, capture_output=True)


def wait_job(timeout):
    t = time.time() + timeout
    pump(0.3)
    while time.time() < t and st["job"] is not None:
        pump(0.2)
    pump(0.3)
    return st["job"] is None


ct = b["compare_tree"]
b["compare_open"](str(OUT / "fake_healthy.log"))
check("compare: healthy log replayed", wait_job(120) and len(ct.get_children()) == 30, str(len(ct.get_children())))
check("compare: healthy log all same", all(ct.item(i, "values")[3] == "same" for i in ct.get_children()))
check("compare: summary shown", "30 same" in b["compare_info"].get(), b["compare_info"].get())
b["compare_open"](str(OUT / "fake_wram.log"))
wait_job(120)
diffs = [ct.item(i, "values")[0] for i in ct.get_children() if ct.item(i, "values")[3] == "DIFFERENT"]
check("compare: dead WRAM chip log -> 6 different", diffs == ["TestChip", "TestWRAM", "TestDecode", "TestAudio", "TestWatchdog", "TestWatchdog"],
      str(diffs))
pump(0.2)
ctext = b["compare_text"].get("1.0", "end")
check("compare: first difference shown as a diff", "TestChip" in ctext and "+Work RAM         FAIL" in ctext, ctext[:300])
shot("08_compare.png")
b["compare_diagnose"]()
check("diagnosis finished", wait_job(600))
ctext = b["compare_text"].get("1.0", "end")
check("diagnosis: dead upper WRAM chip found first", "1. WRAM: upper (D8-D15) chip dead" in ctext, ctext[:400])
shot("09_diagnosis.png")
b["compare_apply"](); pump(0.2)
check("Apply to Faults adds the fault", any("upper (D8-D15) chip dead" in b["fault_list"].get(i)
                                          for i in range(b["fault_list"].size())))
b["compare_open"](str(OUT / "fake_wram.log")); wait_job(120)
# TestAudio needs the stack in WRAM: with a dead WRAM chip the 68000 runs wild and what it prints depends on
# the timing of the host's reads, so it is the one command that cannot be compared exactly
check("with the fault applied the log matches", all(ct.item(i, "values")[3] == "same" for i in ct.get_children()
                                                  if ct.item(i, "values")[0] != "TestAudio"))
b["fault_clear"](); pump(0.1)

# Check rules: Run all in a separate Python core with the Brico16Bits rule check (--test)
b["cart"].set("none"); pump(0.3)
b["rules"](); pump(0.5)
check("Check rules button shows progress", "Checking" in b["b_rules"].cget("text"), b["b_rules"].cget("text"))
t_end = time.time() + 300
while time.time() < t_end and b["b_rules"].cget("text") != "Check rules":
    pump(0.5)
check("Check rules finished", b["b_rules"].cget("text") == "Check rules")
# Since 1.35-nic034-12 no extension of the ROM has a rule finding (TestVRAM went from 1.77 s to
# 1.47 s): the findings themselves are checked by emulator/test/test_ext_check.py.
check("Check rules: TestVRAM PASS (1.47 s of the 3 s)", badge("TestVRAM") == "PASS", str(badge("TestVRAM")))
check("Check rules: TestWRAM PASS", badge("TestWRAM") == "PASS", str(badge("TestWRAM")))
tree.selection_set("TestVRAM"); pump(0.2)
check("Check rules: report has the rule check", "Brico16Bits rule check" in report())
tree.selection_set("TestWRAM"); pump(0.2)
check("Check rules: clean test says so", "rule check: nothing found" in report())

# window sizes, every tab
b["speed"].set("real")
for geo in ("1000x660", "1280x820", "1600x1000"):
    root.geometry(geo); pump(0.6)
    for tname in ("report", "console", "compare", "screen", "faults", "cartridge", "settings"):
        nb.select(tabs[tname]); pump(0.25)
        layout_checks(f"{geo} {tname}")
        if tname == "screen":
            cw, ch = int(b["big"].cget("width")), int(b["big"].cget("height"))
            check(f"{geo}: screen ratio 320:224", abs(cw * 224 - ch * 320) <= 320, f"{cw}x{ch}")
            need = {"1000x660": 1.0, "1280x820": 1.5, "1600x1000": 2.0}[geo]
            check(f"{geo}: screen scale >= {need}", cw >= 320 * need, f"{cw}x{ch}")
        shot(f"04_{geo}_{tname}.png")
    hidden = [w.winfo_class() + ":" + (w.cget("text") if "text" in w.keys() else "") for w in b["key_widgets"]
              if not w.winfo_viewable()]
    check(f"{geo}: header and sidebar widgets visible", not hidden, ", ".join(hidden))
    check(f"{geo}: sidebar tree at least 8 rows high", tree.winfo_height() >= 8 * 24, str(tree.winfo_height()))
nb.select(tabs["report"])

# missing ROM box
bad_rom = OUT / "bad.bin"; bad_rom.write_bytes(b"\0" * 4096)
good = b["rom"].get()
b["rom"].set(str(bad_rom)); pump(0.3)
check("bad ROM: red box + Power disabled", "Missing" in b["missing"].get()
      and str(b["key_widgets"][0].cget("state")) == "disabled")
shot("05_missing.png")
b["rom"].set(good); pump(0.2)
check("good ROM again: box gone", not b["missing"].get() or str(b["key_widgets"][0].cget("state")) == "normal")

root.destroy()
fails = [r for r in results if not r[1]]
for n, ok, d in results:
    print(("PASS " if ok else "FAIL ") + n + (f"  [{d}]" if d and not ok else ""))
print(f"{len(results) - len(fails)}/{len(results)} checks passed")
