#!/usr/bin/env python3
"""BricoNeo Atelier | Console série et banc de diagnostic Neo Geo AES / MVS.

Python 3.9+ avec Tkinter. pySerial s’installe automatiquement pour le matériel.
Démarrage : python BricoNeo_Atelier.py [--demo]
"""

import argparse
import binascii
import hashlib
import importlib.util
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional


APP_VERSION = "1.9"
PYSERIAL_VERSION = "3.5"
GITHUB_REPO = "nic034/brico68k-compiler-emulator-and-rom"
ROM_BYTES = 128 * 1024
ROM_MAGIC = b"BricoNeo"
ANSI = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")
ANSI_PROMPT = re.compile(rb"\x1b\[[0-9;]*m> \x1b\[[0-9;]*m\Z")
PLAIN_PROMPT = re.compile(r"(?:^|\n)>[ \t]*(?:\n)?\Z")
WELCOME = re.compile(r"(?im)^[ \t]*Welcome to BricoNeo\b([^\n]*)")
REMOTE_KEYBOARD = re.compile(r"(?im)^Remote keyboard mode\. Keys")
FORK_ROM_VERSION = re.compile(r"\bfork version\s+(\d+\.\d+(?:[.-][a-z0-9]+)*)\b", re.I)
ROM_ACK = re.compile(rb"(?:^|[\r\n])(OK|ERROR) ([^\r\n]*)[\r\n]")
ROM_LOAD_NOTICE = re.compile(r"(?im)^[ \t]*ROM received on (?:data port|mass storage):[ \t]*\d+ bytes\b")
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
NUMBER = re.compile(r"(?:-?[0-9]+|(?:\$|0x)[0-9a-fA-F]+)")
CATALOG_LINE = re.compile(r"^\s*-\s+([A-Za-z][A-Za-z0-9_]*|;)(.*)$")
FIRMWARE_ERROR = re.compile(
    r"(?im)^\s*(?:unknown command\.|wrong parameters count\b|"
    r"the command returned an error\.|\[timeout\]|error\b)"
)
ROM_READY = re.compile(r"(?im)^> Now send your file\s*$")
CART_DUMP_FRAME = re.compile(r"CD1 ([0-9A-F]{8}) ([0-9A-F]{4}) ([0-9A-F]{4}) ([0-9A-F]+) ([0-9A-F]{4})")
CART_DUMP_BLOCK = 1000
CART_HEADER = 0x100
CART_WINDOW_KIB = 1024
CART_MAX_BANKS = 8
P2_BASE = 0x200000
P2_BYTES = CART_WINDOW_KIB * 1024
PVC_TAIL = 0x2000
CART_SAMPLE_OFFSETS = (0, 0x1200, 0x11800)


@dataclass(frozen=True)
class BankingProfile:
    label: str
    max_banks: int
    sma_id: int = 0
    prng_words: tuple = ()
    command: str = "CartBank"

    @property
    def hidden_words(self):
        return (0x2FE446, *self.prng_words) if self.sma_id else ()

    def selector(self, bank):
        if bank is None:
            return 0
        if self.command == "CartDump":
            return bank + 1
        if self.sma_id:
            return self.sma_id << 8 | bank
        return 0x8000 | bank << 1

    def spans(self, bank, size):
        """Ordered (CPU address, byte count, selector); None address means padding."""
        selector = self.selector(bank)
        if bank is None or self.command == "CartDump":
            return ((P2_BASE, size, selector),)
        if not self.sma_id:
            return ((P2_BASE, size - PVC_TAIL, selector), (P2_BASE, PVC_TAIL, selector | 1))
        spans = []
        start = P2_BASE
        for word in self.hidden_words:
            spans.extend(((start, word - start, selector), (None, 2, selector)))
            start = word + 2
        spans.append((start, P2_BASE + size - start, selector))
        return spans


BANKING_PROFILES = (
    BankingProfile("Standard / fenêtre visible", CART_MAX_BANKS, command="CartDump"),
    BankingProfile("SMA · KOF ’99", 33, 1, (0x2FFFF8, 0x2FFFFA)),
    BankingProfile("SMA · Garou (garou)", 53, 2, (0x2FFFCC, 0x2FFFF0)),
    BankingProfile("SMA · Garou AES (garouh)", 55, 3, (0x2FFFCC, 0x2FFFF0)),
    BankingProfile("SMA · Metal Slug 3 (mslug3)", 49, 4, (0x2FFFF8, 0x2FFFFA)),
    BankingProfile("SMA · Metal Slug 3 (mslug3a)", 49, 5, (0x2FFFF8, 0x2FFFFA)),
    BankingProfile("SMA · KOF 2000", 36, 6, (0x2FFFD8, 0x2FFFDA)),
    BankingProfile("PVC · Metal Slug 5 / SVC Chaos", 7),
    BankingProfile("PVC · KOF 2003", 8),
)
# Two SMA revisions of the same title share a register. Each test index sets
# one selector bit that the other revision ignores (and thus leaves on bank 0).
SMA_SCAN = {0x0251: ((1, 1),), 0x0253: ((2, 1), (3, 1)),
            0x0256: ((4, 1), (5, 4)), 0x0257: ((6, 1),)}
PVC_SCAN = {0x0268: 7, 0x0269: 7, 0x0271: 8}


@dataclass(frozen=True)
class CartSample:
    address: int
    size: int
    sha256: str
    bank: Optional[int] = None
    same_as: Optional[int] = None


@dataclass(frozen=True)
class CartScan:
    ngh: int
    program_bytes: int
    profile_index: int
    sampled_banks: int
    distinct_samples: int
    note: str
    rows: tuple[CartSample, ...]


class AtelierError(Exception):
    """An operation failed with a message suitable for the bench operator."""


class LinkError(AtelierError):
    """The serial protocol state can no longer be trusted."""


@dataclass(frozen=True)
class RomImage:
    data: bytes  # Big-endian 68000 file representation
    name: str
    digest: str  # SHA-256 of the file as selected or downloaded
    commit: str
    version: str
    extensions: tuple


def inspect_rom(raw, name, commit=""):
    if len(raw) != ROM_BYTES:
        raise AtelierError(f"La ROM doit occuper 128 Kio ({ROM_BYTES} octets). Taille reçue : {len(raw)}.")
    data = raw
    if raw[4:6] == b"\xc0\x00":
        swapped = bytearray(len(raw))
        swapped[::2], swapped[1::2] = raw[1::2], raw[::2]
        data = bytes(swapped)
    if data[4:6] != b"\x00\xc0" or data[7] & 1:
        raise AtelierError("Le vecteur de démarrage 68000 ne correspond pas à une ROM système SP1.")

    names = []
    version = "ROM système SP1"
    if data[0x80:0x88] == ROM_MAGIC:
        major = int.from_bytes(data[0x88:0x8A], "big")
        minor = int.from_bytes(data[0x8A:0x8C], "big")
        flags = int.from_bytes(data[0x8C:0x8E], "big")
        fork = re.search(rb"\b[0-9]+\.[0-9]+-nic034-[0-9]+\b", data)
        version = f"Brico68k {fork[0].decode('ascii')}" if fork else f"BricoNeo {major}.{minor}"
        if flags & 1:
            offset = 0xA0
            # The firmware's extension table contains address, result type, name, description.
            for _ in range(129):
                address = int.from_bytes(data[offset:offset + 4], "big")
                if address == 0xFFFFFFFF:
                    break
                name_start = offset + 6
                name_end = data.find(b"\0", name_start, name_start + 16)
                if name_end < 0 or not 0xC00000 <= address < 0xC20000 or address & 1:
                    raise AtelierError("Table d’extensions BricoNeo invalide.")
                command = data[name_start:name_end].decode("ascii", errors="replace")
                desc_start = (name_end + 2) & ~1
                desc_end = data.find(b"\0", desc_start, desc_start + 4096)
                if not NAME.fullmatch(command) or desc_end < 0 or command.lower() in names:
                    raise AtelierError("Table d’extensions BricoNeo invalide.")
                names.append(command.lower())
                offset = (desc_end + 2) & ~1
            else:
                raise AtelierError("La table d’extensions BricoNeo dépasse la limite de lecture.")
    return RomImage(data, name, hashlib.sha256(raw).hexdigest(), commit, version, tuple(names))


def get_url(url, limit, accept="application/octet-stream"):
    request = urllib.request.Request(url, headers={"User-Agent": f"BricoNeo-Atelier/{APP_VERSION}", "Accept": accept})
    with urllib.request.urlopen(request, timeout=10) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise AtelierError("Réponse GitHub plus grande que prévu.")
    return data


def github_rom():
    try:
        ref_url = f"https://api.github.com/repos/{GITHUB_REPO}/git/ref/heads/main"
        ref = json.loads(get_url(ref_url, 24_000, "application/vnd.github+json"))
        commit = ref["object"]["sha"]
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise AtelierError("GitHub a renvoyé un identifiant de commit invalide.")
        base = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{commit}/rom/ROM.BIO"
        checksum = get_url(base + ".sha256", 1024).decode("ascii").strip()
        match = re.fullmatch(r"([0-9a-fA-F]{64})\s+\*?ROM\.BIO", checksum)
        if not match:
            raise AtelierError("Le fichier ROM.BIO.sha256 du dépôt est invalide.")
        image = inspect_rom(get_url(base, ROM_BYTES), "ROM.BIO", commit)
        if image.digest != match[1].lower():
            raise AtelierError("Le SHA-256 de la ROM GitHub diffère de la somme publiée.")
        if not image.extensions:
            raise AtelierError("La ROM GitHub ne contient aucune extension BricoNeo.")
        return image
    except (OSError, ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, urllib.error.HTTPError):
            detail = f"HTTP {exc.code}"
        else:
            detail = str(exc)
        raise AtelierError(f"Lecture GitHub impossible ({detail}). Tu peux ouvrir une ROM locale.") from exc


def local_rom(path):
    with path.open("rb") as file:
        return inspect_rom(file.read(ROM_BYTES + 1), path.name)


@dataclass(frozen=True)
class Port:
    device: str
    role: str
    description: str
    serial: str = ""
    location: str = ""

    @property
    def label(self):
        return f"{self.device}   ·   {self.description}"


def serial_dependency_dir():
    if sys.platform == "win32":
        data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        data = Path.home() / "Library" / "Application Support"
    else:
        data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return data / "BricoNeo Atelier" / f"pyserial-{PYSERIAL_VERSION}"


def run_dependency_command(command):
    subprocess.run(command, check=True, capture_output=True, encoding="utf-8", errors="replace",
                   timeout=90, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def install_pyserial(destination):
    python = Path(sys.executable)
    if sys.platform == "win32" and python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="install-", dir=destination.parent) as temp:
        staging = Path(temp)
        if importlib.util.find_spec("pip") is None:
            venv = staging / "venv"
            run_dependency_command([str(python), "-m", "venv", str(venv)])
            python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        packages = staging / "packages"
        run_dependency_command([
            str(python), "-m", "pip", "--disable-pip-version-check", "--no-input", "install",
            "--retries", "1", "--timeout", "10", "--only-binary=:all:", "--no-deps",
            "--target", str(packages), f"pyserial=={PYSERIAL_VERSION}",
        ])
        try:
            packages.rename(destination)
        except OSError:
            # Another launch may have finished the same installation first.
            if not (destination / "serial" / "tools" / "list_ports.py").is_file():
                raise


def import_serial_modules():
    import serial
    from serial.tools import list_ports

    if not callable(getattr(serial, "Serial", None)) or not callable(getattr(list_ports, "comports", None)):
        raise ImportError("Le module serial ne fournit pas l’interface de pySerial.")
    return serial, list_ports


def serial_modules(on_install=None):
    destination = serial_dependency_dir()
    package_path = str(destination)
    if destination.is_dir() and package_path not in sys.path:
        sys.path.insert(0, package_path)
    try:
        return import_serial_modules()
    except ImportError:
        pass

    if on_install is not None:
        on_install("Installation de pySerial pour les ports série…")
    try:
        install_pyserial(destination)
        if package_path not in sys.path:
            sys.path.insert(0, package_path)
        # A failed import can leave the unrelated 'serial' package cached.
        for name in tuple(sys.modules):
            if name == "serial" or name.startswith("serial."):
                sys.modules.pop(name, None)
        importlib.invalidate_caches()
        return import_serial_modules()
    except (ImportError, OSError, subprocess.SubprocessError) as exc:
        detail = str(exc)
        if isinstance(exc, subprocess.CalledProcessError):
            detail = (exc.stderr or exc.stdout or detail).strip()
        raise AtelierError("Installation de pySerial impossible. Vérifie la connexion, puis clique sur "
                           f"Rechercher pour réessayer ou sur Démo.\n{detail}") from exc


def serial_id(text):
    return re.sub(r"[^a-zA-Z0-9]", "", text).lower()


def windows_brico_interfaces():
    # usbser can report identical friendly names and pySerial can omit the location.
    command = r"""
Get-PnpDevice -Class Ports -PresentOnly |
    Where-Object { $_.InstanceId -match '^USB\\VID_CAFE&PID_(4002|4003)&MI_(00|02)\\' } |
    ForEach-Object { "$($_.FriendlyName)`t$($_.InstanceId)" }
"""
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                                check=True, capture_output=True, encoding="utf-8", errors="replace",
                                timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return {}
    matches = re.findall(r"\((COM\d+)\)[ \t]*\tUSB\\VID_CAFE&PID_(?:4002|4003)&MI_(00|02)\\",
                         result.stdout, re.I)
    return {port.upper(): int(interface) for port, interface in matches}


def port_from_info(info, interface_number=None):
    desc = info.description or "Port série"
    identity = " ".join((desc, info.product or "", info.interface or "")).lower()
    known = (interface_number is not None or "briconeo" in identity
             or (info.vid == 0xCAFE and info.pid in (0x4002, 0x4003)))
    location = info.location or ""
    suffix = re.search(r":[\dx]+\.(\d+)$", location)
    itf = int(suffix[1]) if suffix else interface_number
    if itf is None and known and sys.platform == "darwin" and info.device.startswith("/dev/cu.usbmodem"):
        if info.device[-1] in "13":
            itf = int(info.device[-1]) - 1
    role = "inconnu"
    if known:
        if itf == 0:
            role = "console"
        elif itf == 2 or "briconeo data" in identity:
            role = "data"
        elif "briconeo console" in identity or info.pid == 0x4003:
            role = "console"
        desc = {"console": "BricoNeo Console", "data": "BricoNeo Data",
                "inconnu": "BricoNeo · interface à identifier"}[role]
    return Port(info.device, role, desc, serial_id(info.serial_number or ""),
                location[:suffix.start()] if suffix else location)


def discover_ports(on_install=None):
    _, list_ports = serial_modules(on_install)
    infos = [info for info in sorted(list_ports.comports()) if not info.device.startswith("/dev/tty.usbmodem")]
    ports = [port_from_info(info) for info in infos]
    if sys.platform == "win32" and any(port.role == "inconnu" and info.vid == 0xCAFE
                                       for port, info in zip(ports, infos)):
        interfaces = windows_brico_interfaces()
        ports = [port_from_info(info, interfaces[port.device.upper()])
                 if port.role == "inconnu" and port.device.upper() in interfaces else port
                 for port, info in zip(ports, infos)]
    return tuple(ports)


def matching_data_port(ports, console, banner_serial):
    if not console:
        return None
    candidates = [p for p in ports if p.role == "data" and p.device != console.device]
    identity = serial_id(banner_serial) or console.serial
    by_serial = [p for p in candidates if identity and p.serial == identity]
    if len(by_serial) == 1:
        return by_serial[0]
    by_location = [p for p in candidates if console.location and p.location == console.location
                   and (not identity or not p.serial or p.serial == identity)]
    return by_location[0] if len(by_location) == 1 else None


@dataclass(frozen=True)
class Command:
    name: str
    parameters: str = ""
    description: str = ""
    extension: bool = False


def parse_catalog(output):
    commands = {}
    is_extension = False
    for line in output.splitlines():
        if line.strip().lower() == "extensions:":
            is_extension = True
        if line.strip().lower() == "remote keyboard:":
            is_extension = False
        before, _, desc = line.partition("=>")
        match = CATALOG_LINE.fullmatch(before)
        if match:
            cmd = Command(match[1], match[2].strip(), desc.strip(), is_extension)
            commands[cmd.name.lower()] = cmd
    return commands


def readable(raw):
    text = ANSI.sub(b"", raw).decode("utf-8", errors="replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(c for c in text if c >= " " or c in "\n\t")


def without_prompt(output):
    return PLAIN_PROMPT.sub("", output).strip("\n ")


def parse_cart_block(output, address, size, selector):
    match = CART_DUMP_FRAME.fullmatch(output.strip())
    if match is None:
        raise AtelierError(f"Trame CartDump invalide à ${address:06X} ({output[:120]}).")
    block_address, bank, words, payload, checksum = match.groups()
    if (int(block_address, 16), int(bank, 16), 2 * int(words, 16), len(payload)) != (
            address, selector, size, size * 2):
        raise AtelierError(f"Adresse, banque ou taille inattendue à ${address:06X}.")
    data = bytes.fromhex(payload)
    if binascii.crc_hqx(data, 0xFFFF) != int(checksum, 16):
        raise AtelierError(f"CRC16 incorrect à ${address:06X}.")
    return data


def validate_dump_sizes(p1_kib, p2_kib, banks, profile=BANKING_PROFILES[0]):
    if not (0 <= p1_kib <= CART_WINDOW_KIB and 0 <= p2_kib <= CART_WINDOW_KIB):
        raise AtelierError("Indique 0 à 1 024 Kio par fenêtre.")
    first_bank_count = 0 if profile.command == "CartDump" else 1
    if not first_bank_count <= banks <= profile.max_banks:
        raise AtelierError(f"Ce profil accepte {first_bank_count} à {profile.max_banks} banques P2.")
    if not (p1_kib or p2_kib):
        raise AtelierError("Sélectionne au moins une ROM à dumper.")
    if banks and p2_kib != CART_WINDOW_KIB:
        raise AtelierError("Un dump avec sélection de banque utilise des fenêtres P2 de 1 024 Kio.")


def suggest_dump_sizes(program_bytes):
    total_kib, extra_bytes = divmod(program_bytes, 1024)
    if extra_bytes or not 1 <= total_kib <= CART_WINDOW_KIB * (1 + CART_MAX_BANKS):
        return None
    p1_kib = min(total_kib, CART_WINDOW_KIB)
    p2_total = total_kib - p1_kib
    if p2_total <= CART_WINDOW_KIB:
        return p1_kib, p2_total, 0
    banks = (p2_total + CART_WINDOW_KIB - 1) // CART_WINDOW_KIB
    return p1_kib, CART_WINDOW_KIB, banks


class SerialLink:
    """Single owner of the COM console and command/response framing."""

    def __init__(self, port, log, open_port=None):
        self.port = port
        self.log = log
        self.open_port = open_port or self._open
        self.endpoint = None
        self.commands = {}
        self.firmware = ""
        self.serial = ""
        self.rom = ""
        self.idle_buffer = bytearray()
        self.catalog_stale = False

    @staticmethod
    def _open(device):
        serial, _ = serial_modules()
        return serial.Serial(device, baudrate=115200, timeout=0.05, write_timeout=3)

    @staticmethod
    def _read(endpoint):
        return endpoint.read(max(1, min(8192, endpoint.in_waiting)))

    @staticmethod
    def _write(endpoint, data):
        if endpoint.write(data) != len(data):
            raise LinkError("Le port série a accepté un nombre d’octets incomplet.")

    def connect(self):
        if self.port.role == "data":
            raise LinkError(f"{self.port.device} est le port Data. Choisis le COM console.")
        self.endpoint = self.open_port(self.port.device)
        try:
            banner = self.read_startup()
        except LinkError as exc:
            raise LinkError(
                f"Aucune invite BricoNeo sur {self.port.device}. Choisis le COM console et ferme PuTTY."
            ) from exc
        welcome = WELCOME.search(banner)
        if not welcome and self.port.role != "console":
            raise LinkError(f"Le port {self.port.device} a répondu sans bannière BricoNeo.")
        self.firmware = "BricoNeo"
        if welcome:
            build = re.search(r"^(.*?)\s*-\s*Compiled\s+(.+?)(?:\s+-|$)", welcome[1], re.I)
            label = build.groups() if build else (welcome[1],)
            self.firmware = " · ".join(part.strip() for part in label if part.strip()) or self.firmware
        match = re.search(r"(?im)^SN:[ \t]*([^\n]+)", banner)
        self.serial = match[1].strip() if match else self.port.serial
        match = re.search(r"(?im)^Found BricoNeo ROM version\s+(\d+\.\d+)", banner)
        boot_version = match[1] if match else ""
        if banner:
            self.log("usb", banner)
        commands = parse_catalog(banner) if welcome else {}
        if commands:
            self.set_catalog(commands, boot_version)
        else:
            commands = self.refresh(boot_version)
            if not welcome and not {"sendrompart", "listroms", "readwords"}.issubset(commands):
                raise LinkError(f"Le catalogue sur {self.port.device} n’a pas confirmé le BricoNeo.")

    def read_startup(self):
        if self.port.role != "console":
            return self._frame(7.0, remote=True)
        banner = None
        try:
            banner = self._frame(2.5, remote=True)
        except LinkError:
            pass
        if banner is not None and WELCOME.search(banner):
            return banner

        # A fresh DTR assertion asks the firmware to print its startup banner again.
        self.endpoint.dtr = False
        time.sleep(0.15)
        self.endpoint.dtr = True
        try:
            return self._frame(4.5, remote=True)
        except LinkError:
            if banner is None:
                raise
            return banner

    def close(self):
        if self.endpoint is not None:
            self.endpoint.close()
            self.endpoint = None

    def idle(self):
        count = self.endpoint.in_waiting
        if not count:
            return self.catalog_stale
        self.idle_buffer.extend(self.endpoint.read(min(count, 8192)))
        end = self.idle_buffer.rfind(b"\n")
        if end < 0 and len(self.idle_buffer) < 8192:
            return self.catalog_stale
        end = end + 1 if end >= 0 else len(self.idle_buffer)
        text = without_prompt(readable(bytes(self.idle_buffer[:end])))
        del self.idle_buffer[:end]
        if text:
            self.log("usb", text)
            if ROM_LOAD_NOTICE.search(text):
                self.catalog_stale = True
        return self.catalog_stale

    def _frame(self, timeout, echo="", ready=None, remote=False):
        """Wait for the prompt, or for the distinct SendROMPart upload marker."""
        limit = time.monotonic() + timeout
        last_rx = time.monotonic()
        raw = bytearray(self.idle_buffer)
        self.idle_buffer.clear()
        while time.monotonic() < limit:
            chunk = self._read(self.endpoint)
            now = time.monotonic()
            if chunk:
                raw.extend(chunk)
                last_rx = now
                if len(raw) > 160_000:
                    raise LinkError("La réponse série a dépassé 160 Ko avant le retour de l’invite.")
            if not raw:
                continue
            # A bare prompt must be stable. A split '> Test …' line is not a prompt.
            tail = readable(bytes(raw[-192:]))
            plain_ready = not chunk and now - last_rx >= 0.14 and PLAIN_PROMPT.search(tail)
            if ready is not None or plain_ready or ANSI_PROMPT.search(raw[-80:]) or remote:
                body = readable(raw)
                if remote and REMOTE_KEYBOARD.search(body):
                    if self.port.role == "console" or WELCOME.search(body):
                        self._write(self.endpoint, b"\t")
                    remote = False
                if echo and not any(line.strip() in (echo, "> " + echo) for line in body.splitlines()):
                    continue
                if ready is not None:
                    if ready.search(body):
                        return body.strip()
                    if plain_ready or ANSI_PROMPT.search(raw[-80:]):
                        raise LinkError(without_prompt(body))
                elif plain_ready or ANSI_PROMPT.search(raw[-80:]):
                    lines = without_prompt(body).splitlines()
                    response_start = 0
                    if echo:
                        # Output preceding the echoed command is asynchronous console text.
                        response_start = 1 + next(i for i, line in enumerate(lines)
                                                  if line.strip() in (echo, "> " + echo))
                    result = "\n".join(lines[response_start:]).strip("\n")
                    # The firmware can redraw its prompt while the echoed ? is still being typed.
                    if echo == "?" and not (parse_catalog(result) or FIRMWARE_ERROR.search(result)):
                        continue
                    if ROM_LOAD_NOTICE.search(body):
                        self.catalog_stale = True
                    if response_start > 1:
                        self.log("usb", "\n".join(lines[:response_start - 1]))
                    return result
        partial = without_prompt(readable(raw))
        if partial:
            self.log("usb", partial)
        if echo == "?":
            raise LinkError("Le BricoNeo n’a pas rendu de catalogue exploitable après « ? ».")
        raise LinkError("Le BricoNeo n’a pas rendu l’invite dans le délai prévu.")

    def command(self, line, timeout=7.0, *, quiet=False):
        if not quiet:
            self.log("in", line)
        self._write(self.endpoint, line.encode("ascii") + b"\r")
        result = self._frame(timeout, echo=line)
        if result and not quiet:
            self.log("out", result)
        return result

    def refresh(self, boot_version=""):
        self.catalog_stale = False
        commands = parse_catalog(self.command("?", 9.0))
        if not commands:
            raise LinkError("La réponse à « ? » ne contient aucune commande BricoNeo reconnue.")
        self.set_catalog(commands, boot_version)
        return commands

    def set_catalog(self, commands, boot_version=""):
        self.commands = commands
        version = commands.get("version")
        match = FORK_ROM_VERSION.search(version.description) if version and version.extension else None
        self.rom = f"Brico68k {match[1]}" if match else boot_version

    def upload(self, image, data_port, progress):
        if data_port:
            # The dedicated interface finalizes after the firmware sees 300 ms of silence.
            with self.open_port(data_port.device) as endpoint:
                endpoint.reset_input_buffer()
                self._send_image(endpoint, image.data, progress)
                received = bytearray()
                deadline = time.monotonic() + 6.0
                ack = None
                while time.monotonic() < deadline:
                    received.extend(self._read(endpoint))
                    ack = ROM_ACK.search(received)
                    if ack or len(received) > 2048:
                        break
                if not ack:
                    raise LinkError("Le COM Data ne confirme pas le transfert. L’état de la RAM est indéterminé.")
                status = ack[0].decode("ascii", errors="replace").strip()
                self.log("usb", status)
                if status.startswith("ERROR "):
                    raise AtelierError(status)
                if not re.fullmatch(r"OK 131072 bytes(?:, byteswapped)?(?:, NeoDiag)?", status):
                    raise LinkError(f"Le COM Data ne confirme pas 128 Kio complets. Réponse reçue : {status}")
        else:
            if "sendrompart" not in self.commands:
                raise AtelierError("COM Data introuvable et commande SendROMPart absente du firmware.")
            if image.data[0] == 0x0A:
                raise AtelierError("SendROMPart ignore le premier octet $0A. Utilise le COM Data pour cette image.")
            line = f"SendROMPart -{ROM_BYTES}"
            self.log("in", line)
            try:
                self._write(self.endpoint, line.encode("ascii") + b"\r")
                self._frame(6.0, echo=line, ready=ROM_READY)
                self._send_image(self.endpoint, image.data, progress)
                result = self._frame(8.0)
            except (OSError, LinkError) as exc:
                raise LinkError(
                    f"Transfert sur le COM console interrompu. Redémarre le BricoNeo avant de réessayer. {exc}"
                ) from exc
            self.log("out", result)
            if not re.search(r"(?im)^\s*Done\s*$", result) or FIRMWARE_ERROR.search(result):
                raise LinkError("Le BricoNeo ne confirme pas la fin de SendROMPart.")

        self.refresh()
        actual = {name for name, cmd in self.commands.items() if cmd.extension}
        if actual != set(image.extensions):
            raise LinkError("Les extensions annoncées après le transfert diffèrent de la ROM envoyée.")
        self.rom = image.version

    def _send_image(self, endpoint, data, progress):
        for start in range(0, len(data), 4096):
            chunk = data[start:start + 4096]
            self._write(endpoint, chunk)
            progress(start + len(chunk), len(data))


# Descriptions and example arguments for the Brico68k commands most used on the bench.
# The console's live catalog is the source of availability.
TESTS = {
    "testchip": ("Système", "Contrôle des puces", "Contrôle rapide des RAM, du LSPC2, des IRQ, du Z80 et de certaines horloges.", ""),
    "chipcheck": ("Système", "Contrôle des puces", "Contrôle rapide des principaux composants de la carte.", ""),
    "testbus": ("Système", "Bus du BIOS", "Contrôle le chemin entre le 68000 et le BricoNeo par CRC, lignes A1–A16 et D0–D15.", ""),
    "testwram": ("Mémoire", "Work RAM", "Vérifie les données, les écritures octet et les lignes d’adresse de la Work RAM.", ""),
    "testbram": ("Mémoire", "Backup RAM MVS", "Efface les scores et réglages stockés en backup RAM sur MVS.", ""),
    "testpram": ("Mémoire", "Palette RAM", "Vérifie les deux banques de palette et l’indépendance de leur sélection.", ""),
    "testvram": ("Mémoire", "VRAM rapide et lente", "Vérifie la VRAM rapide et lente et signale les bits ou les lignes en défaut.", ""),
    "stressram": ("Mémoire", "Endurance des RAM", "Teste Work RAM, Palette RAM et VRAM avec un motif pseudo-aléatoire.", ""),
    "testlspc": ("Vidéo", "Registres LSPC2", "Contrôle les registres d’adresse, de données et d’incrémentation de la VRAM.", ""),
    "testdac": ("Vidéo", "DAC RGB", "Affiche une mire sur la Neo Geo. P1 peut sélectionner le bit sombre ou une bande.", ""),
    "testgfx": ("Vidéo", "Sprites et FIX", "Affiche une mire de sprites et de tuiles FIX à partir de la cartouche.", ""),
    "testgfxrom": ("Vidéo", "C-ROM et S-ROM", "Affiche les tuiles de la cartouche pour contrôler leurs lignes d’adresse et plans graphiques.", ""),
    "testgfxauto": ("Vidéo", "Défilement des C-ROM", "Fait défiler les tuiles de la cartouche jusqu’à la commande suivante.", ""),
    "color": ("Vidéo", "Couleur plein écran", "Affiche la couleur de palette Neo Geo spécifiée par P1.", "$CF00"),
    "testtiming": ("Vidéo", "Timing vidéo", "Mesure les lignes par trame, les cycles CPU par trame et l’auto-animation.", ""),
    "testz80": ("Audio", "Dialogue Z80", "Vérifie les réponses du pilote son. Sur AES, insère une cartouche de jeu avec son M1.", ""),
    "testaudio": ("Audio", "Stéréo gauche / droite", "Déclenche des bips gauche, droite et centre. Écoute la console avant d’envoyer une autre commande.", ""),
    "testfm": ("Audio", "Musique de démarrage", "Déclenche la commande sonore $02. Écoute la sortie de la console.", ""),
    "playeyesnd": ("Audio", "Musique de démarrage", "Déclenche la commande sonore $02. Écoute la sortie de la console.", ""),
    "testssg": ("Audio", "Signal sonore SSG", "Déclenche la commande $7F. Le son dépend du programme M1 sur AES.", ""),
    "testsnd": ("Audio", "Commandes sonores", "Joue les commandes P1 à P2. P3 indique la durée par son en dixièmes de seconde.", ""),
    "testinp": ("Entrées", "Entrées Neo Geo", "Lit les contrôleurs, les entrées système et la détection de la carte mémoire.", ""),
    "testpad": ("Entrées", "Manettes P1 / P2", "Affiche les boutons pressés. Clique sur Répéter pour suivre les entrées en direct.", ""),
    "teststatusa": ("Entrées", "Port STATUS_A", "Affiche les états de pièces, service et RTC sur MVS.", ""),
    "testsystype": ("Système", "Type AES / MVS", "Décode le registre SYSTYPE et les entrées spécifiques au MVS.", ""),
    "testvectors": ("Système", "Basculer les vecteurs", "Contrôle la sélection de la table des vecteurs entre BIOS et cartouche.", ""),
    "testdecode": ("Système", "Décodage des adresses", "Vérifie les miroirs de la Work RAM, de la palette et des registres LSPC.", ""),
    "testwatchdog": ("Système", "Watchdog", "Le premier passage arme le test et provoque un reset. Relance le test pour lire le résultat.", ""),
    "carttest": ("Cartouche", "Bus P de la cartouche", "Contrôle le bus de la cartouche de jeu en lecture, sans écriture.", ""),
    "cartbank": ("Cartouche", "Lecture d’une banque SMA ou PVC", "Sélectionne le profil du PCB et exporte ses fenêtres P2 depuis l’onglet Cartouche.", ""),
    "cartdiag": ("Cartouche", "Cartouche de diagnostic", "Écrit dans la SRAM d’une carte PROG de diagnostic compatible.", ""),
    "cardinfo": ("Cartouche", "Infos carte mémoire", "Lit la carte mémoire. P1 est le décalage en mots, P2 sélectionne l’espace (0 commun, 1 attributs).", "0 0"),
    "carddump": ("Cartouche", "Dump carte mémoire", "Lit 256 octets. P1 est un décalage multiple de $100, P2 sélectionne l’espace (0 ou 1).", "0 0"),
    "echo": ("Outils", "Écho 68000", "Renvoie le mot P1 pour vérifier le dialogue avec le 68000.", "$1234"),
    "read": ("Outils", "Lire une adresse", "Lit un mot à l’adresse P1, ou un octet si cette adresse est impaire.", "$100000"),
    "dump": ("Outils", "Dump mémoire", "Lit P2 mots à partir de l’adresse paire P1, dans la limite de 2045 mots.", "$100000 16"),
    "write": ("Outils", "Écrire un mot", "Écrit la valeur P1 à l’adresse P2. Une adresse impaire écrit un octet.", ""),
    "writeb": ("Outils", "Écrire un octet", "Écrit l’octet bas de P1 à l’adresse P2, paire ou impaire.", ""),
    "version": ("Outils", "Version de la ROM", "Affiche la version déclarée par la ROM active.", ""),
}
GROUPS = ("Tous les groupes", "Système", "Mémoire", "Vidéo", "Audio", "Entrées", "Cartouche", "Outils", "Autres")
QUICK_CHECKS = ("testchip", "chipcheck", "testbus", "testwram", "testpram", "testvram", "testlspc")
VISUAL = {"testdac", "color", "testgfx", "testgfxrom", "testgfxauto"}
AUDIO = {"testaudio", "testfm", "playeyesnd", "testssg", "testsnd"}
DANGEROUS = {
    "testbram": "TestBRAM efface les réglages et scores stockés dans la backup RAM du MVS.",
    "cartdiag": "CartDiag écrit dans la SRAM. Vérifie que la cartouche installée est une carte PROG de diagnostic compatible.",
    "cartbank": "CartBank écrit au sélecteur. Vérifie le profil et la révision du PCB avant de continuer.",
    "write": "Write modifie la mémoire ou le registre 68000 à l’adresse indiquée.",
    "writeb": "WriteB modifie la mémoire ou le registre 68000 à l’adresse indiquée.",
    "setromw": "SetRomW remplace un mot de la ROM active en RAM.",
    "reset": "Reset redémarre la Neo Geo par le watchdog.",
    "testwatchdog": "Le premier passage provoque un redémarrage de la Neo Geo.",
    "clearbuffer": "ClearBuffer efface les données du tampon BricoNeo.",
}
REPEATABLE = {"testpad", "testinp", "teststatusa", "stressram", "freq", "echo", "read"}
HANDLED_IN_GUI = {"sendrom", "sendrompart", "bootsel", "dbg"}


def test_details(command):
    return TESTS.get(command.name.lower(), ("Autres", command.name, command.description, ""))


def prepare_command(typed, catalog):
    fields = typed.split()
    if not fields:
        raise AtelierError("Saisis une commande.")
    first = fields[0]
    name = first.lstrip("*").lower()
    repeat = first.startswith("*")
    args = fields[1:]
    if name == "?" and not args and not repeat:
        return name, "?", False
    if name in HANDLED_IN_GUI or name.startswith("@"):
        raise AtelierError("Cette commande demande un mode interactif ou binaire. Utilise l’onglet ROM pour le transfert.")
    command = catalog.get(name)
    if command is None:
        raise AtelierError(f"Commande {name} absente de la liste de la ROM active. Consulte « ? ».")
    if repeat and name not in REPEATABLE:
        raise AtelierError(f"{command.name} s’exécute ici une fois par envoi.")
    if name == ";":
        return name, "", False
    if command.extension:
        if len(args) > 3 or any(not NUMBER.fullmatch(arg) for arg in args):
            raise AtelierError("Indique jusqu’à trois entiers, en décimal ou en hexadécimal ($ ou 0x).")
        if name in {"write", "writeb"} and len(args) != 2:
            raise AtelierError("L’écriture exige deux paramètres explicites, la valeur P1 et l’adresse P2.")
        # BricoExt takes three integers. Explicit zero defaults also work on firmware
        # that parses omitted parameters using raw pointers.
        args += ["0"] * (3 - len(args))
    elif name in {"loadbank", "storebank"}:
        if len(args) != 1 or args[0] not in {"0", "1", "2", "3"}:
            raise AtelierError("Indique une seule banque entre 0 et 3.")
    elif name == "trace":
        if len(args) != 1 or args[0].lower() not in {"on", "off"}:
            raise AtelierError("Utilise Trace on ou Trace off.")
        args[0] = args[0].lower()
    elif name == "delay":
        if len(args) != 1 or not re.fullmatch(r"[0-9]{1,5}", args[0]) or int(args[0]) > 60_000:
            raise AtelierError("Indique une durée de 0 à 60 000 ms.")
    elif name == "setromw":
        if len(args) != 2 or any(not NUMBER.fullmatch(arg) for arg in args):
            raise AtelierError("Indique l’adresse ROM et le mot à écrire, en décimal ou en hexadécimal.")
    elif len(args) != len(command.parameters.split()):
        raise AtelierError(f"Usage attendu : {command.name} {command.parameters}".rstrip())
    line = " ".join((command.name, *args))
    if len(line) > 100 or not line.isascii():
        raise AtelierError("La console accepte au maximum 100 caractères ASCII par commande.")
    return name, line, repeat


@dataclass(frozen=True)
class Result:
    line: str
    output: str
    elapsed: float
    verdict: str
    summary: str


def read_verdict(name, output):
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if "[timeout]" in output.lower():
        return "Délai dépassé", "Le firmware a attendu 3 s sans fin de transmission du 68000."
    if FIRMWARE_ERROR.search(output):
        return "Erreur", next(line for line in lines if FIRMWARE_ERROR.match(line))
    exception = next((line for line in lines if "***" in line and "exception" in line.lower()), "")
    if exception:
        return "Erreur", exception
    if name == "testwatchdog" and any("armed" in line.lower() for line in lines):
        return "Armé", "Relance TestWatchdog pour lire le résultat."
    verdict = next((line.removeprefix("=>").strip() for line in reversed(lines) if line.startswith("=>")), "")
    low = verdict.lower()
    if "n/a" in low:
        return "Sans objet", verdict
    if any(word in low for word in ("inconclusive", "check", "cannot run")):
        return "À vérifier", verdict
    if re.search(r"\bfail(?:ed|ure)?\b|\berror\b", low):
        return "Échec", verdict
    if name in VISUAL:
        return "À observer", "Observe la sortie vidéo de la Neo Geo."
    if name in AUDIO:
        return "À écouter", "Z80 ACK reçu. Écoute la sortie audio." if "ACK $01 received" in output else "Écoute la sortie audio de la Neo Geo."
    if "success" in low or re.search(r"\bpassed\b", low):
        return "OK", verdict
    return "Info", verdict or (lines[0] if lines else "Le firmware a rendu l’invite.")


def bank_headers(output):
    sections = {}
    index = None
    for line in output.splitlines():
        match = re.fullmatch(r"Bank #(\d+):", line.strip())
        if line.strip() == "Current ROM:" or match:
            index = int(match[1]) if match else -1
            sections[index] = bytearray()
        hex_line = re.match(r"^\s*([0-9a-f]{6}):\s+((?:[0-9a-f]{4}\s+)+)\|", line, re.I)
        if index is not None and hex_line and int(hex_line[1], 16) == len(sections[index]):
            sections[index].extend(bytes.fromhex(hex_line[2]))
    return {i: bytes(header) for i, header in sections.items() if header}


def bank_label(header):
    if not header:
        return "En-tête non lu"
    if all(byte == 0xFF for byte in header):
        return "En-tête FF"
    vector = header[4:8].hex().upper()
    if len(header) >= 0x8C and header[0x80:0x88] == ROM_MAGIC:
        major = int.from_bytes(header[0x88:0x8A], "big")
        minor = int.from_bytes(header[0x8A:0x8C], "big")
        return f"BricoNeo {major}.{minor} · ${vector}"
    return f"Vecteur reset ${vector}"


class DemoLink:
    """Local UI rehearsal with no serial I/O."""

    def __init__(self, log):
        self.log = log
        self.port = Port("SIM", "console", "Simulation")
        self.firmware, self.rom, self.serial = "Simulation", "Brico68k (démo)", ""
        native = {"Freq": "", "LoadBank": "x", "StoreBank": "x", "ListRoms": "", "Reset": "",
                  "Trace": "on/off", "ReadWords": "", "ReadWord": "", "Free": "", "ClearBuffer": "", "Delay": "x"}
        self.native = {n.lower(): Command(n, p) for n, p in native.items()}
        demo_names = "TestChip TestBus TestWRAM TestBRAM TestPRAM TestVRAM TestLSPC TestTiming TestZ80 TestAudio TestInp TestPad TestWatchdog TestDAC TestGfx CartTest CartDiag CardInfo CardDump Echo Read Write WriteB Dump".split()
        extensions = {n.lower(): Command(n, extension=True) for n in demo_names}
        self.commands = self.native | extensions
        self.bank_extensions = {0: extensions}
        demo_head = bytes.fromhex("0010f30000c01158") + bytes(120) + ROM_MAGIC + bytes.fromhex("000100230003") + bytes(130)
        blank = b"\xff" * len(demo_head)
        self.headers = {-1: demo_head, 0: demo_head, 1: blank, 2: blank, 3: blank}

    def close(self):
        pass

    def idle(self):
        pass

    def refresh(self):
        self.log("in", "?")
        self.log("out", "Catalogue simulé\n" + "\n".join(f"- {cmd.name}" for cmd in self.commands.values()))
        return self.commands

    def command(self, line, timeout=7.0):
        self.log("in", line)
        words = line.split()
        key = words[0].lower()
        time.sleep(0.35 if key in QUICK_CHECKS else 0.14)
        if key == "listroms":
            lines = []
            for i, head in self.headers.items():
                lines.append("Current ROM:" if i == -1 else f"Bank #{i}:")
                for offset in range(0, len(head), 16):
                    row = head[offset:offset + 16].hex(" ", 2)
                    lines.append(f"{offset:06x}: {row} | ")
            output = "\n".join(lines)
        elif key in {"loadbank", "storebank"}:
            index = int(words[1])
            if key == "storebank":
                self.headers[index] = self.headers[-1]
                self.bank_extensions[index] = {n: cmd for n, cmd in self.commands.items() if cmd.extension}
            else:
                self.headers[-1] = self.headers[index]
                self.commands = self.native | self.bank_extensions.get(index, {})
            output = ""
        elif key in QUICK_CHECKS:
            samples = {
                "testchip": "Work RAM          OK\nPalette RAM       OK\nVRAM rapide       OK\nLSPC2             OK\nZ80               OK",
                "testbus": "A1–A16            OK\nD0–D15            OK",
                "testwram": "Données           OK\nLignes d’adresse  OK\nMarch C-          OK",
            }
            output = "[Simulation]\n" + samples.get(key, "Motifs de test    OK") + "\n\n=> Test success"
        elif key == "echo":
            output = words[1] if len(words) > 1 else "$0000"
        elif key == "freq":
            output = "Frequency: 12.000000 MHz [simulation]"
        elif key == "testaudio":
            output = "[Simulation] Z80 ACK $01 received"
        else:
            output = "[Simulation] Commande reçue."
        if output:
            self.log("out", output)
        return output

    def upload(self, image, data_port, progress):
        for step in (0, 1, 2, 3, 4):
            time.sleep(0.11)
            progress(ROM_BYTES * step // 4, ROM_BYTES)
        self.headers[-1] = image.data[:272]
        self.rom = image.version
        old = self.commands
        self.commands = self.native | {key: old.get(key) or Command(key, extension=True) for key in image.extensions}
        self.log("usb", "Chargement simulé de 128 Kio en RAM.")


class BenchWorker(threading.Thread):
    """Serialize COM operations while Tk handles UI events on its main thread."""

    def __init__(self):
        super().__init__(daemon=True)
        self.jobs = queue.Queue()
        self.events = queue.Queue()
        self.cancel = threading.Event()
        self.link = None
        self.ports = ()

    def emit(self, event, *args):
        self.events.put((event, args))

    def log(self, kind, message):
        self.emit("log", kind, message)

    def run(self):
        while True:
            try:
                task, args = self.jobs.get(timeout=0.15)
            except queue.Empty:
                if self.link:
                    try:
                        if self.link.idle():
                            self.refresh_catalog()
                    except (OSError, LinkError) as exc:
                        self.disconnect()
                        self.emit("fault", f"Catalogue ou liaison série indisponible. {exc}")
                continue
            if task is None:
                self.disconnect()
                return
            try:
                task(*args)
            except LinkError as exc:
                self.disconnect()
                self.emit("fault", str(exc))
            except (OSError, AtelierError) as exc:
                if isinstance(exc, OSError) and task in (self.execute, self.upload, self.banks, self.bank_action,
                                                         self.connect, self.refresh_catalog):
                    self.disconnect()
                self.emit("fault", str(exc))
            finally:
                self.emit("done")

    def scan(self):
        self.ports = discover_ports(lambda message: self.emit("message", message))
        self.emit("ports", self.ports)
        self.snapshot()

    def connect(self, port):
        link = SerialLink(port, self.log)
        try:
            link.connect()
        except (AtelierError, OSError):
            link.close()
            raise
        self.link = link
        self.snapshot()
        self.emit("message", f"BricoNeo connecté sur {port.device}.")

    def demo(self):
        self.link = DemoLink(self.log)
        self.snapshot()
        self.log("app", "Mode démo activé. Les réponses affichées sont simulées.")
        self.emit("message", "Simulation locale active.")

    def disconnect(self):
        if self.link:
            try:
                self.link.close()
            except OSError:
                pass
        self.link = None
        self.snapshot()

    def snapshot(self):
        if not self.link:
            self.emit("session", None, "", "", "", {}, None)
            return
        self.emit("session", self.link.port, self.link.firmware, self.link.rom, self.link.serial,
                  self.link.commands.copy(), matching_data_port(self.ports, self.link.port, self.link.serial))

    def pick_rom(self, path=None):
        self.emit("rom", local_rom(path) if path else github_rom())

    def require_link(self):
        if self.link is None:
            raise AtelierError("Reconnecte le COM console pour reprendre l’opération.")
        return self.link

    def refresh_catalog(self):
        self.require_link().refresh()
        self.snapshot()
        self.emit("message", "Catalogue des commandes actualisé.")

    def upload(self, image, force_console):
        link = self.require_link()
        data = matching_data_port(self.ports, link.port, link.serial)
        data = None if force_console else data
        if isinstance(self.link, DemoLink):
            self.log("app", f"Simulation du chargement de {image.name}.")
        else:
            method = data.device if data else f"{self.link.port.device} (SendROMPart)"
            self.log("app", f"Chargement RAM par {method} · SHA-256 {image.digest}")
        try:
            link.upload(image, data, lambda sent, total: self.emit("progress", sent, total))
        except OSError as exc:
            raise LinkError(f"Liaison interrompue pendant le transfert. L’état de la RAM est indéterminé. {exc}") from exc
        self.snapshot()
        self.emit("clear_results")
        self.emit("message", "ROM reçue en RAM. Catalogue des extensions vérifié.")

    def banks(self):
        output = self.require_link().command("ListRoms")
        if FIRMWARE_ERROR.search(output):
            raise AtelierError(output)
        headers = bank_headers(output)
        if not headers:
            raise AtelierError("Aucun en-tête exploitable dans la réponse à ListRoms.")
        self.emit("banks", headers)
        return headers

    def bank_action(self, name, index):
        line = f"{name} {index}"
        output = self.link.command(line)
        if FIRMWARE_ERROR.search(output):
            raise AtelierError(output)
        if name == "LoadBank":
            self.link.rom = ""
            self.link.refresh()
            self.snapshot()
            self.emit("clear_results")
            self.emit("message", f"Banque {index} chargée en RAM. Catalogue actualisé.")
        else:
            self.emit("message", f"Le firmware a terminé StoreBank {index}.")
        if "listroms" in self.link.commands:
            headers = self.banks()
            if name == "StoreBank":
                ram, saved = headers.get(-1), headers.get(index)
                if ram and saved and ram == saved:
                    self.emit("message", f"Banque {index} écrite. Extrait ROM identique à la RAM ({len(ram)} octets).")
                else:
                    raise AtelierError(f"L’extrait de la banque {index} ne correspond pas à la RAM.")

    def require_cart_dump(self):
        link = self.require_link()
        if "cartdump" not in link.commands or isinstance(link, DemoLink):
            raise AtelierError("Charge une ROM Brico68k qui inclut CartDump sur le BricoNeo.")
        return link

    def probe_cart(self):
        link = self.require_cart_dump()
        self.emit("cart_header", *self.read_cart_header(link))

    def read_cart_header(self, link):
        header = self.read_cart_block(link, CART_HEADER, 14, 0)
        if header[:7] != b"NEO-GEO":
            raise AtelierError("Signature NEO-GEO absente à $000100. Vérifie la cartouche ou saisis les tailles manuellement.")
        return int.from_bytes(header[8:10], "big"), int.from_bytes(header[10:14], "big")

    def sample_cart(self, link, base, selector=0, command="CartDump"):
        return b"".join(self.read_cart_block(link, base + offset, 32, selector, command)
                        for offset in CART_SAMPLE_OFFSETS)

    def scan_cart(self):
        link = self.require_cart_dump()
        ngh, program_bytes = self.read_cart_header(link)
        rows = []
        for label, base in (("P1", 0), ("P2 visible", P2_BASE)):
            data = self.sample_cart(link, base)
            digest = hashlib.sha256(data).hexdigest()
            rows.append(CartSample(base, len(data), digest))
            self.log("app", f"Scan {label} · SHA-256 des échantillons {digest}")
        profile_index, note = self.identify_banking(link, ngh)
        profile = BANKING_PROFILES[profile_index]
        samples = {}
        count = profile.max_banks if profile_index else 0
        for bank in range(count):
            if self.cancel.is_set():
                break
            selector = profile.selector(bank)
            data = self.sample_cart(link, P2_BASE, selector, profile.command)
            if not profile.sma_id:
                data += self.read_cart_block(link, P2_BASE + PVC_TAIL - 32, 32, selector | 1, profile.command)
            digest = hashlib.sha256(data).hexdigest()
            previous = samples.get(digest)
            samples.setdefault(digest, bank)
            rows.append(CartSample(P2_BASE, len(data), digest, bank, previous))
            label = f" · mêmes échantillons que la banque {previous}" if previous is not None else ""
            self.log("app", f"Scan P2 · banque {bank:02d} · {digest[:16]}{label}")
            self.emit("scan_progress", bank + 1, count)
        if self.cancel.is_set():
            self.emit("message", "Scan interrompu.")
            return
        self.emit("cart_scan", CartScan(ngh, program_bytes, profile_index, count, len(samples), note, tuple(rows)))

    def identify_banking(self, link, ngh):
        if "cartbank" not in link.commands:
            return 0, "CartBank est requis pour sonder les banques SMA ou PVC."
        if self.cancel.is_set():
            return 0, ""
        # This is the SMA ID word. It avoids probing PRNG addresses. The same CPU
        # address is ordinary ROM on standard carts and RAM on PVC carts.
        if self.read_cart_block(link, 0x2FE446, 2, 0) == b"\x9A\x37" and ngh in SMA_SCAN:
            detected = []
            for index, probe_bank in SMA_SCAN[ngh]:
                profile = BANKING_PROFILES[index]
                base = self.sample_cart(link, P2_BASE, profile.selector(0), profile.command)
                probe = self.sample_cart(link, P2_BASE, profile.selector(probe_bank), profile.command)
                if base != probe:
                    detected.append(index)
            if len(detected) == 1:
                return detected[0], "Signature SMA et commutation vérifiées."
            return 0, "Signature SMA présente. Sélectionne la révision du PCB manuellement."
        if ngh in PVC_SCAN:
            profile = BANKING_PROFILES[PVC_SCAN[ngh]]
            base = self.sample_cart(link, P2_BASE, profile.selector(0), profile.command)
            probe = self.sample_cart(link, P2_BASE, profile.selector(1), profile.command)
            if base != probe:
                return PVC_SCAN[ngh], "Profil PVC proposé d’après le NGH et la commutation observée."
            return 0, "Le NGH correspond à un titre PVC. La commutation n’a pas été vérifiée."
        return 0, "Fenêtre visible lue. Choisis le profil d’après le PCB pour sonder d’autres banques."

    def dump_cart(self, directory, p1_kib, p2_kib, bank_count, profile=BANKING_PROFILES[0]):
        link = self.require_cart_dump()
        validate_dump_sizes(p1_kib, p2_kib, bank_count, profile)
        if profile.command.lower() not in link.commands:
            raise AtelierError("Charge la ROM Brico68k avec l’extension CartBank pour utiliser SMA ou PVC.")
        p1_size, p2_size = p1_kib * 1024, p2_kib * 1024
        total = p1_size + p2_size * max(1, bank_count)
        transferred = 0
        parent = Path(directory)
        sections = []
        if p1_size:
            sections.append(("P1.bin", "CartDump", ((None, ((0, p1_size, 0),)),)))
        if p2_size:
            banks = range(bank_count) if bank_count else (None,)
            windows = tuple((bank, profile.spans(bank, p2_size)) for bank in banks)
            sections.append((None if profile.sma_id else "P2.bin", profile.command, windows))
        digests = []
        seen_banks = {}
        bank_map = []
        self.log("app", f"Dump P · {profile.label} · {total // 1024} Kio par {link.port.device}")
        with tempfile.TemporaryDirectory(prefix=".briconeo-", dir=parent) as pending:
            stage = Path(pending) / "dump"
            stage.mkdir()
            for name, command, windows in sections:
                digest = hashlib.sha256()
                aggregate = (stage / name).open("wb") if name else nullcontext()
                with aggregate as target:
                    for bank, spans in windows:
                        bank_name = f"P2-bank{bank:02d}.bin" if bank is not None else None
                        bank_output = (stage / bank_name).open("wb") if bank_name else nullcontext()
                        bank_digest = hashlib.sha256()
                        with bank_output as bank_target:
                            for address, size, selector in spans:
                                for offset in range(0, size, CART_DUMP_BLOCK):
                                    if self.cancel.is_set():
                                        self.emit("message", "Dump arrêté. Le dossier temporaire a été supprimé.")
                                        return
                                    count = min(CART_DUMP_BLOCK, size - offset)
                                    block = (b"\xff" * count if address is None else
                                             self.read_cart_block(link, address + offset, count, selector, command))
                                    if target is not None:
                                        target.write(block)
                                        digest.update(block)
                                    if bank_target is not None:
                                        bank_target.write(block)
                                        bank_digest.update(block)
                                    transferred += count
                                    self.emit("progress", transferred, total)
                        if bank_name:
                            fingerprint = bank_digest.hexdigest()
                            digests.append((bank_name, fingerprint))
                            if fingerprint in seen_banks:
                                self.log("app", f"P2 · banque {bank} identique à la banque "
                                                f"{seen_banks[fingerprint]} (les deux sont exportées).")
                            seen_banks.setdefault(fingerprint, bank)
                            if profile.sma_id:
                                bank_map.append({"bank": bank, "file": bank_name, "sha256": fingerprint})
                if name:
                    digests.append((name, digest.hexdigest()))
            if self.cancel.is_set():
                self.emit("message", "Dump arrêté. Le dossier temporaire a été supprimé.")
                return
            if bank_map:
                mapping = {"profile": profile.label, "sma_profile": profile.sma_id,
                           "cpu_window_start": P2_BASE, "bank_bytes": P2_BYTES,
                           "padded_cpu_word_addresses": list(profile.hidden_words), "padding_byte": 255,
                           "banks": bank_map}
                (stage / "P2-map.json").write_text(json.dumps(mapping, ensure_ascii=False, indent=2) + "\n",
                                                   encoding="utf-8")
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            suffix = Path(pending).name.removeprefix(".briconeo-")
            destination = parent / f"BricoNeo-{stamp}-{suffix}"
            stage.rename(destination)
        for name, digest in digests:
            self.log("app", f"{name} · SHA-256 {digest}")
        self.log("app", f"Dump enregistré dans {destination}")
        self.emit("message", f"Dump terminé · {destination}")

    def read_cart_block(self, link, address, count, selector, command="CartDump"):
        line = f"{command} ${address:06X} {count // 2} {selector}"
        for attempt in range(2):
            try:
                result = link.command(line, quiet=True)
            except OSError as exc:
                raise LinkError(f"Liaison interrompue pendant le dump. {exc}") from exc
            try:
                return parse_cart_block(result, address, count, selector)
            except AtelierError as exc:
                if attempt or FIRMWARE_ERROR.search(result):
                    raise
                self.log("app", f"{exc} Relance du bloc.")

    def execute(self, batch, repeat=False):
        link = self.require_link()
        while True:
            for name, line in batch:
                if self.cancel.is_set():
                    self.emit("message", "Séquence arrêtée.")
                    return
                self.emit("active", line)
                start = time.monotonic()
                if name == "?":
                    self.refresh_catalog()
                    continue
                if name in {"loadbank", "storebank"}:
                    self.bank_action("LoadBank" if name == "loadbank" else "StoreBank", int(line.split()[1]))
                    continue
                timeout = max(7, int(line.split()[1]) / 1000 + 5) if name == "delay" else 7
                output = link.command(line, timeout)
                verdict, summary = read_verdict(name, output)
                result = Result(line, output, time.monotonic() - start, verdict, summary)
                self.emit("result", name, result)
            if not repeat:
                return
            if self.cancel.wait(0.20):
                self.emit("message", "Répétition arrêtée.")
                return


try:
    import tkinter as tk
    from tkinter import filedialog, font, messagebox, ttk
except ImportError:
    tk = None


BG = "#121c29"
PANEL = "#1c2a3a"
WELL = "#111a26"
EDGE = "#35495e"
INK = "#f6ead7"
MUTED = "#abc0d2"
AMBER = "#ffb461"
MINT = "#84e5c7"
RED = "#ff9b94"
BLUE = "#a9c5ff"

PIXEL_LETTERS = {
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "I": ("111", "010", "010", "010", "010", "010", "111"),
    "C": ("01111", "10000", "10000", "10000", "10000", "10000", "01111"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "N": ("10001", "11001", "11001", "10101", "10011", "10011", "10001"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
}
TAB_PIXELS = {
    "diag": ("00100100", "01111110", "11000011", "01001010", "01010010", "11000011", "01111110", "00100100"),
    "rom":  ("11111110", "10000011", "10111001", "10111001", "10000001", "10101101", "10101101", "11111111"),
    "cart": ("01111110", "11111111", "10000001", "10111101", "10111101", "10000001", "11111111", "01111110"),
    "com":  ("11111111", "11000011", "10100001", "10010001", "10100101", "10000001", "10000001", "11111111"),
}


def pixel_rect(canvas, scale, x, y, width, height, color, **options):
    return canvas.create_rectangle(x * scale, y * scale, (x + width) * scale,
                                   (y + height) * scale, fill=color, width=0, **options)


def pixel_glyph(canvas, scale, x, y, grid, color):
    for row, pattern in enumerate(grid):
        for column, cell in enumerate(pattern):
            if cell == "1":
                pixel_rect(canvas, scale, x + column, y + row, 1, 1, color)


def pixel_logo(parent):
    canvas = tk.Canvas(parent, width=198, height=34, bg=BG, highlightthickness=0)
    x = 1
    for letter in "BRICONEO":
        glyph = PIXEL_LETTERS[letter]
        pixel_glyph(canvas, 4, x, 1, glyph, INK)
        x += len(glyph[0]) + 1
    return canvas


def pixel_icon(master, kind, color):
    pixels = TAB_PIXELS[kind]
    image = tk.PhotoImage(master=master, width=16, height=16)
    for y, row in enumerate(pixels):
        for x, bit in enumerate(row):
            if bit == "1":
                image.put(color, to=(2 * x, 2 * y, 2 * x + 2, 2 * y + 2))
    return image


def pixel_board(parent):
    canvas = tk.Canvas(parent, width=225, height=84, bg=BG, highlightthickness=0)
    rect = lambda x, y, w, h, color, **kw: pixel_rect(canvas, 3, x, y, w, h, color, **kw)
    rect(3, 5, 65, 20, "#0c1520")
    rect(6, 3, 60, 22, "#304a62")
    rect(7, 4, 58, 20, "#20374b")
    # Connector, socket and the routed signal lines linking them.
    rect(2, 10, 11, 9, "#657e94")
    rect(2, 12, 8, 5, "#b0c1ca")
    rect(2, 13, 6, 3, "#152130")
    for offset in range(3):
        y = 11 + 3 * offset
        elbow = 19 + 3 * offset
        rect(13, y, elbow - 12, 1, "#45959a")
        rect(elbow, 9, 1, y - 8, "#45959a")
        rect(elbow, 9, 31 - elbow, 1, "#45959a")
        rect(50, y, 8 + offset * 2, 1, "#45959a")
    for x in range(31, 51, 3):
        rect(x, 6, 1, 4, AMBER)
        rect(x, 19, 1, 4, AMBER)
    rect(29, 9, 23, 11, "#111c28")
    rect(30, 10, 21, 1, "#657e94")
    rect(31, 12, 2, 2, AMBER)
    for x, y in ((17, 7), (15, 21), (58, 6), (62, 22)):
        rect(x, y, 2, 2, "#728ba1")
    rect(37, 13, 11, 3, "#263b4f")
    rect(37, 17, 7, 1, "#263b4f")
    for x, tag in ((57, "link"), (63, "rom")):
        rect(x - 1, 11, 5, 6, "#0c1520")
        rect(x, 12, 3, 4, EDGE, tags=tag)
    return canvas


class Atelier:
    def __init__(self, root):
        self.root = root
        self.worker = BenchWorker()
        self.worker.start()
        self.busy = False
        self.operation = ""
        self.started = 0.0
        self.port = None
        self.data_port = None
        self.catalog = {}
        self.ports = {}
        self.image = None
        self.results = {}
        self.selected = ""
        self.raw_log = deque(maxlen=1500)
        self.history = []
        self.history_pos = 0
        self.page = "diag"
        self.pages = {}
        self.tabs = {}
        self.quick_actions = []
        self.bank_actions = []
        self.icons = {}
        self.port_text = tk.StringVar()
        self.link_status = tk.StringVar(value="Hors ligne")
        self.fw_label = tk.StringVar(value="—")
        self.active_rom = tk.StringVar(value="—")
        self.session_info = tk.StringVar(value="Branche le BricoNeo puis choisis son COM console.")
        self.status = tk.StringVar(value="Prêt")
        self.clock = tk.StringVar()
        self.filter = tk.StringVar()
        self.group = tk.StringVar(value=GROUPS[0])
        self.params = tk.StringVar()
        self.command_text = tk.StringVar()
        self.force_console = tk.BooleanVar()
        self.bank_status = [tk.StringVar(value="—") for _ in range(4)]
        self.rom_file = tk.StringVar(value="Sélectionne la ROM de ton dépôt ou une image locale.")
        self.rom_origin = tk.StringVar()
        self.rom_digest = tk.StringVar()
        self.rom_route = tk.StringVar(value="En attente du COM console")
        self.dump_p1 = tk.StringVar(value="1024")
        self.dump_p2 = tk.StringVar(value="1024")
        self.dump_banks = tk.StringVar(value="0")
        self.dump_status = tk.StringVar()
        self.cart_header = tk.StringVar()
        self.colors = {"OK": MINT, "Échec": RED, "Erreur": RED, "Délai dépassé": RED,
                       "À vérifier": AMBER, "Armé": AMBER, "À observer": BLUE, "À écouter": BLUE}
        self.setup_styles()
        self.build()
        self.render_buttons()
        self.root.after(40, self.poll)

    def setup_styles(self):
        self.root.title("BricoNeo Atelier")
        screen_w, screen_h = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        width, height = min(1360, screen_w - 48), min(850, screen_h - 80)
        self.root.geometry(f"{max(width, 975)}x{max(height, 650)}")
        self.root.minsize(975, 650)
        self.root.configure(bg=BG)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        body_family = font.nametofont("TkDefaultFont").actual("family")
        mono_family = font.nametofont("TkFixedFont").actual("family")
        self.body = (body_family, 10)
        self.small = (body_family, 9)
        self.bold = (body_family, 10, "bold")
        self.h2 = (body_family, 18, "bold")
        self.h3 = (body_family, 13, "bold")
        self.mono = (mono_family, 10)
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TCombobox", fieldbackground=WELL, background=PANEL, bordercolor=EDGE,
                        arrowcolor=INK, foreground=INK, selectbackground=EDGE, selectforeground=INK,
                        lightcolor=EDGE, darkcolor=EDGE, padding=(8, 4))
        style.map("TCombobox", fieldbackground=[("readonly", WELL), ("disabled", PANEL)],
                  foreground=[("disabled", MUTED)], bordercolor=[("focus", MINT)])
        self.root.option_add("*TCombobox*Listbox.background", WELL)
        self.root.option_add("*TCombobox*Listbox.foreground", INK)
        self.root.option_add("*TCombobox*Listbox.selectBackground", EDGE)
        style.configure("Treeview", background=WELL, fieldbackground=WELL, foreground=INK,
                        bordercolor=EDGE, rowheight=31, font=self.body, relief="flat")
        style.map("Treeview", background=[("selected", "#324d66")], foreground=[("selected", INK)])
        style.configure("Treeview.Heading", background=PANEL, foreground=MUTED,
                        bordercolor=EDGE, lightcolor=EDGE, darkcolor=EDGE,
                        font=self.bold, padding=(7, 7))
        style.map("Treeview.Heading", background=[("active", PANEL)])
        for orientation in ("Vertical", "Horizontal"):
            name = f"{orientation}.TScrollbar"
            style.configure(name, background=EDGE, troughcolor=WELL, bordercolor=WELL,
                            lightcolor=EDGE, darkcolor=EDGE, arrowcolor=MUTED, gripcount=0)
            style.map(name, background=[("active", "#527086")])
        style.configure("Horizontal.TProgressbar", background=MINT, troughcolor=WELL, bordercolor=EDGE,
                        lightcolor=MINT, darkcolor=MINT, thickness=8)

    @staticmethod
    def panel(parent, bg=PANEL, outlined=True):
        return tk.Frame(parent, bg=bg, highlightbackground=EDGE, highlightthickness=int(outlined))

    def label(self, parent, text=None, *, var=None, color=INK, face=None, bg=None, **options):
        return tk.Label(parent, text=text, textvariable=var, font=face or self.body,
                        fg=color, bg=bg or parent.cget("bg"), anchor="w", **options)

    def button(self, parent, text, action, *, accent=False, image=None):
        return tk.Button(parent, text=text, command=action, image=image or "", compound="left",
                         padx=12, pady=5, relief="flat", bd=0, highlightthickness=1,
                         highlightbackground=EDGE, highlightcolor=MINT, takefocus=True,
                         font=self.bold, fg=BG if accent else INK, bg=AMBER if accent else "#293f54",
                         activebackground="#ffd29d" if accent else "#3a526a",
                         activeforeground=BG if accent else INK, disabledforeground="#8797a8")

    def entry(self, parent, var, width=20):
        return tk.Entry(parent, textvariable=var, width=width, bg=WELL, fg=INK, insertbackground=MINT,
                        font=self.mono, highlightthickness=1, highlightbackground=EDGE,
                        highlightcolor=MINT, relief="flat", bd=6, disabledbackground=PANEL,
                        disabledforeground=MUTED, selectbackground=EDGE, selectforeground=INK)

    def text_area(self, parent):
        frame = self.panel(parent, WELL)
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        box = tk.Text(frame, width=1, height=1, bg=WELL, fg=INK, insertbackground=MINT,
                      font=self.mono, bd=0, padx=10, pady=9, wrap="none", state="disabled",
                      selectbackground=EDGE, selectforeground=INK)
        vertical = ttk.Scrollbar(frame, command=box.yview)
        horizontal = ttk.Scrollbar(frame, orient="horizontal", command=box.xview)
        box.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        box.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        return frame, box

    def build(self):
        tk.Frame(self.root, height=4, bg=AMBER).pack(fill="x")
        header = self.panel(self.root, BG, False)
        header.pack(fill="x", padx=24, pady=(13, 11))
        brand = self.panel(header, BG, False)
        brand.pack(side="left", pady=5)
        pixel_logo(brand).pack(anchor="w")
        self.label(brand, "Atelier AES / MVS", face=self.h3, color=AMBER).pack(anchor="w", padx=3)
        self.board = pixel_board(header)
        self.board.pack(side="right", padx=(14, 0))
        status = self.panel(header, BG, False)
        status.pack(side="right", fill="y", padx=(22, 4), pady=8)
        status.columnconfigure(1, weight=1)
        for row, (label, var) in enumerate((("Liaison", self.link_status), ("Firmware", self.fw_label), ("ROM active", self.active_rom))):
            self.label(status, label, face=self.small, color=MUTED).grid(row=row, column=0, sticky="w", padx=(0, 16), pady=2)
            self.label(status, var=var, face=self.mono, width=32).grid(row=row, column=1, sticky="w", pady=2)

        connect = self.panel(self.root)
        connect.pack(fill="x", padx=24, pady=(0, 11))
        self.label(connect, "COM console", face=self.bold).pack(side="left", padx=(13, 9), pady=10)
        self.port_select = ttk.Combobox(connect, textvariable=self.port_text, width=29, font=self.mono)
        self.port_select.pack(side="left", pady=10)
        self.port_select.bind("<Return>", lambda _event: self.connect_action())
        self.scan_button = self.button(connect, "Rechercher", self.scan)
        self.scan_button.pack(side="left", padx=8)
        self.connect_button = self.button(connect, "Connecter", self.connect_action, accent=True)
        self.connect_button.pack(side="left")
        self.demo_button = self.button(connect, "Démo", self.start_demo)
        self.demo_button.pack(side="right", padx=10)
        self.label(connect, var=self.session_info, color=MUTED, face=self.small, justify="left",
                   wraplength=300).pack(side="left", padx=(13, 0), fill="x", expand=True)

        nav = self.panel(self.root, BG, False)
        nav.pack(fill="x", padx=24)
        for kind, title in (("diag", "Diagnostics"), ("rom", "ROM et banques"),
                            ("cart", "Cartouche"), ("com", "Console série")):
            self.icons[kind] = pixel_icon(self.root, kind, MINT)
            button = self.button(nav, "  " + title, lambda name=kind: self.show_page(name), image=self.icons[kind])
            button.pack(side="left", padx=(0, 5), pady=(0, 3))
            self.tabs[kind] = button
        tk.Frame(self.root, bg=EDGE, height=1).pack(fill="x", padx=24)
        body = self.panel(self.root, BG, False)
        body.pack(fill="both", expand=True, padx=24, pady=(12, 10))
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        for kind in self.tabs:
            page = self.panel(body, BG, False)
            page.grid(row=0, column=0, sticky="nsew")
            self.pages[kind] = page
        self.build_diagnostics(self.pages["diag"])
        self.build_rom(self.pages["rom"])
        self.build_cart(self.pages["cart"])
        self.build_console(self.pages["com"])
        self.show_page("diag")

        footer = self.panel(self.root, WELL, False)
        footer.pack(fill="x", side="bottom", before=body)
        self.stop_button = self.button(footer, "Arrêter", self.stop)
        self.stop_button.pack(side="right", padx=(0, 23), pady=8)
        self.label(footer, var=self.clock, color=MUTED, face=self.mono, width=10).pack(side="right", padx=(8, 3))
        self.progress = ttk.Progressbar(footer, length=118, maximum=100, mode="determinate")
        self.progress.pack(side="right")
        self.footer_text = self.label(footer, var=self.status, face=self.small, justify="left", wraplength=660)
        self.footer_text.pack(side="left", padx=25, pady=6, fill="x", expand=True)
        self.root.bind("<Configure>", self.reflow)
        self.root.bind("<F5>", lambda _event: self.scan())
        self.root.bind("<Escape>", lambda _event: self.stop())
        self.root.bind("<Control-l>", self.focus_console)

    def build_diagnostics(self, page):
        page.columnconfigure(0, weight=11, uniform="bench")
        page.columnconfigure(1, weight=10, uniform="bench")
        page.rowconfigure(0, weight=1)
        listing = self.panel(page)
        listing.grid(row=0, column=0, padx=(0, 7), sticky="nsew")
        report = self.panel(page)
        report.grid(row=0, column=1, padx=(7, 0), sticky="nsew")
        heading = self.panel(listing, outlined=False)
        heading.pack(fill="x", padx=15, pady=(12, 8))
        self.label(heading, "Extensions actives", face=self.h2).pack(side="left")
        self.quick_button = self.button(heading, "Bilan rapide", self.bilan, accent=True)
        self.quick_button.pack(side="right")
        filters = self.panel(listing, outlined=False)
        filters.pack(fill="x", padx=15, pady=(2, 10))
        self.label(filters, "Filtrer", color=MUTED).pack(side="left", padx=(0, 7))
        self.group_menu = ttk.Combobox(filters, textvariable=self.group, values=GROUPS, state="readonly", width=16, font=self.body)
        self.group_menu.pack(side="right", padx=(7, 0))
        self.entry(filters, self.filter, 12).pack(side="left", fill="x", expand=True)
        tree_area = self.panel(listing, WELL)
        tree_area.pack(fill="both", expand=True, padx=15, pady=(0, 8))
        self.tree = ttk.Treeview(tree_area, columns=("command", "group", "verdict"),
                                 show="headings", selectmode="browse", height=7)
        self.tree.heading("command", text="Commande", anchor="w")
        self.tree.heading("group", text="Groupe", anchor="w")
        self.tree.heading("verdict", text="Résultat", anchor="w")
        self.tree.column("command", width=172, minwidth=115)
        self.tree.column("group", width=88, minwidth=77)
        self.tree.column("verdict", width=103, minwidth=90)
        for verdict, color in self.colors.items():
            self.tree.tag_configure(verdict, foreground=color)
        scroll = ttk.Scrollbar(tree_area, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.empty_tests = self.label(tree_area, "Connecte le BricoNeo ou ouvre la démo.", color=MUTED, bg=WELL,
                                     wraplength=295, justify="center")
        self.test_count = self.label(listing, color=MUTED, face=self.small)
        self.test_count.pack(side="bottom", anchor="w", padx=15, pady=(1, 10), before=tree_area)
        self.tree.bind("<<TreeviewSelect>>", self.select_test)
        self.tree.bind("<Double-1>", lambda _event: self.run_selected())
        self.tree.bind("<Return>", lambda _event: self.run_selected())
        self.filter.trace_add("write", self.populate_tests)
        self.group.trace_add("write", self.populate_tests)

        self.test_title = self.label(report, "Résultat du test", face=self.h2)
        self.test_title.pack(anchor="w", padx=15, pady=(12, 1))
        self.test_name = self.label(report, color=MINT, face=self.mono)
        self.test_name.pack(fill="x", padx=15)
        self.description = self.label(report, "Sélectionne une extension pour lire son résultat.", color=MUTED, justify="left", wraplength=470)
        self.description.pack(fill="x", padx=15, pady=(4, 8))
        controls = self.panel(report, outlined=False)
        controls.pack(fill="x", padx=15, pady=(0, 9))
        self.label(controls, "P1 P2 P3", face=self.mono, color=MUTED).pack(side="left", padx=(0, 7))
        self.param_entry = self.entry(controls, self.params, 5)
        self.param_entry.pack(side="left", fill="x", expand=True)
        self.param_entry.bind("<Return>", lambda _event: self.run_selected())
        self.run_button = self.button(controls, "Lancer", self.run_selected, accent=True)
        self.run_button.pack(side="left", padx=(8, 0))
        self.repeat_button = self.button(controls, "Répéter", lambda: self.run_selected(True))
        self.repeat_button.pack(side="left", padx=(6, 0))
        result_header = self.panel(report, outlined=False)
        result_header.pack(fill="x", padx=15, pady=(0, 6))
        self.verdict = self.label(result_header, "En attente", face=self.bold, color=MUTED)
        self.verdict.pack(side="left")
        self.copy_result = self.button(result_header, "Copier", self.copy_report)
        self.copy_result.pack(side="right")
        self.result_summary = self.label(report, "", face=self.small, color=MUTED, justify="left", wraplength=470)
        self.result_summary.pack(fill="x", padx=15, pady=(0, 5))
        result_frame, self.result_text = self.text_area(report)
        result_frame.pack(fill="both", expand=True, padx=15, pady=(0, 14))
        self.populate_tests()

    def build_rom(self, page):
        page.columnconfigure(0, weight=10, uniform="rom")
        page.columnconfigure(1, weight=11, uniform="rom")
        page.rowconfigure(0, weight=1)
        image_box = self.panel(page)
        image_box.grid(row=0, column=0, sticky="nsew", padx=(0, 7))
        banks = self.panel(page)
        banks.grid(row=0, column=1, sticky="nsew", padx=(7, 0))

        self.label(image_box, "ROM Brico68k", face=self.h2).pack(anchor="w", padx=16, pady=(14, 8))
        source = self.panel(image_box, outlined=False)
        source.pack(fill="x", padx=16, pady=(0, 12))
        self.fetch_button = self.button(source, "Récupérer depuis GitHub", lambda: self.begin("GitHub", self.worker.pick_rom), accent=True)
        self.fetch_button.pack(side="left")
        self.local_button = self.button(source, "Ouvrir un fichier...", self.load_local)
        self.local_button.pack(side="right")
        file_box = self.panel(image_box, WELL)
        file_box.pack(fill="x", padx=16, pady=(0, 15))
        self.image_title = self.label(file_box, var=self.rom_file, face=self.h3, wraplength=385, justify="left")
        self.image_title.pack(fill="x", padx=12, pady=(13, 4))
        self.label(file_box, var=self.rom_origin, face=self.small, color=MINT, wraplength=365, justify="left").pack(fill="x", padx=12)
        self.image_sha = self.label(file_box, var=self.rom_digest, face=self.small, color=MUTED, justify="left", wraplength=365)
        self.image_sha.pack(fill="x", padx=12, pady=(5, 14))
        self.label(image_box, "Chemin série", face=self.bold).pack(anchor="w", padx=16)
        self.label(image_box, var=self.rom_route, face=self.mono, color=MINT, wraplength=390, justify="left").pack(fill="x", padx=16, pady=(5, 2))
        self.force_check = tk.Checkbutton(image_box, text="Utiliser le COM console avec SendROMPart",
                                          variable=self.force_console, command=self.transfer_label, bg=PANEL,
                                          fg=INK, activebackground=PANEL, activeforeground=INK,
                                          disabledforeground=MUTED, selectcolor=WELL, font=self.small,
                                          highlightcolor=MINT, highlightbackground=PANEL)
        self.force_check.pack(anchor="w", padx=13, pady=(7, 9))
        self.upload_button = self.button(image_box, "Charger la ROM en RAM", self.upload_rom, accent=True)
        self.upload_button.pack(anchor="w", padx=16)
        self.label(image_box, "Le chargement redémarre la Neo Geo.", color=MUTED, face=self.small).pack(anchor="w", padx=16, pady=(6, 12))

        title = self.panel(banks, outlined=False)
        title.pack(fill="x", padx=15, pady=(13, 10))
        self.label(title, "Banques flash", face=self.h2).pack(side="left")
        self.list_banks_button = self.button(title, "Lire les en-têtes", lambda: self.begin("Lecture des banques", self.worker.banks))
        self.list_banks_button.pack(side="right")
        for i in range(4):
            row = self.panel(banks, WELL)
            row.pack(fill="x", padx=15, pady=(0, 7))
            digit = self.label(row, f"0{i}", face=self.h3, color=AMBER, bg=WELL)
            digit.pack(side="left", padx=(10, 8), pady=10)
            labels = self.panel(row, WELL, False)
            labels.pack(side="left", fill="x", expand=True, pady=5)
            if i == 0:
                self.label(labels, "Démarrage", face=self.bold).pack(anchor="w")
            self.label(labels, var=self.bank_status[i], face=self.small, color=MUTED, wraplength=155, justify="left").pack(fill="x")
            store = self.button(row, "Écrire en flash", lambda index=i: self.run_line(f"StoreBank {index}"))
            store.pack(side="right", padx=(4, 7), pady=6)
            load = self.button(row, "Charger", lambda index=i: self.run_line(f"LoadBank {index}"))
            load.pack(side="right", pady=6)
            self.bank_actions.extend(((store, "storebank"), (load, "loadbank")))

    def build_cart(self, page):
        box = self.panel(page)
        box.pack(fill="both", expand=True)
        self.label(box, "Dump de la ROM programme", face=self.h2).pack(anchor="w", padx=16, pady=(14, 8))
        catalog_row = self.panel(box, outlined=False)
        catalog_row.pack(fill="x", padx=16)
        self.label(catalog_row, var=self.dump_status, color=MINT, face=self.small,
                   wraplength=520, justify="left").pack(side="left", anchor="w")
        self.cart_refresh_button = self.button(catalog_row, "Actualiser les commandes", self.refresh_cart_commands)
        self.cart_refresh_button.pack(side="right", padx=(10, 0))
        probe = self.panel(box, outlined=False)
        probe.pack(fill="x", padx=16, pady=(10, 0))
        self.probe_button = self.button(probe, "Lire l’en-tête", self.probe_cart)
        self.probe_button.pack(side="left", anchor="n", padx=(0, 10))
        self.scan_cart_button = self.button(probe, "Scanner P1/P2", self.scan_cart)
        self.scan_cart_button.pack(side="left", anchor="n", padx=(0, 10))
        self.label(probe, var=self.cart_header, color=MUTED, wraplength=500,
                   justify="left").pack(side="left", anchor="w")

        body = self.panel(box, outlined=False)
        body.pack(fill="both", expand=True, padx=16, pady=(12, 14))
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        settings = self.panel(body, WELL)
        settings.grid(row=0, column=0, padx=(0, 10), sticky="nsew")
        self.label(settings, "Profil P2", face=self.bold, bg=WELL).pack(anchor="w", padx=12, pady=(10, 4))
        self.profile_menu = ttk.Combobox(settings, values=[profile.label for profile in BANKING_PROFILES],
                                         state="readonly", width=31, font=self.body)
        self.profile_menu.pack(fill="x", padx=12, pady=(0, 10))
        self.profile_menu.current(0)
        self.profile_menu.bind("<<ComboboxSelected>>", self.select_banking_profile)
        fields = self.panel(settings, WELL, False)
        fields.pack(fill="x", padx=12)
        for column, (label, var) in enumerate((("P1 (Kio)", self.dump_p1), ("P2 (Kio)", self.dump_p2),
                                               ("Banques P2", self.dump_banks))):
            self.label(fields, label, face=self.small, bg=WELL).grid(row=0, column=column, sticky="w", padx=(0, 8))
            self.entry(fields, var, width=7).grid(row=1, column=column, sticky="w", padx=(0, 8), pady=(3, 0))
        self.label(settings, "0 Kio ignore la zone. En mode standard, 0 banque lit la fenêtre P2 active.",
                   bg=WELL, color=MUTED, face=self.small, wraplength=250,
                   justify="left").pack(anchor="w", padx=12, pady=(8, 10))
        self.dump_button = self.button(settings, "Dumper la cartouche…", self.dump_cart, accent=True)
        self.dump_button.pack(anchor="w", padx=12, pady=(0, 10))
        self.label(settings, "Choisis le profil d’après la révision du PCB. La lecture revient à la banque 0 après chaque sélection.",
                   bg=WELL, color=MUTED, face=self.small, wraplength=250,
                   justify="left").pack(anchor="w", padx=12, pady=(0, 8))

        results = self.panel(body)
        results.grid(row=0, column=1, sticky="nsew")
        self.label(results, "Résultats du scan", face=self.h3).pack(anchor="w", padx=10, pady=(8, 6))
        table = self.panel(results, WELL, False)
        table.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.cart_scan_table = ttk.Treeview(table, columns=("zone", "address", "bytes", "digest", "duplicate"),
                                            show="headings", selectmode="browse", height=4)
        for key, title, width, minimum in (("zone", "Zone", 86, 74), ("address", "Base CPU", 85, 72),
                                            ("bytes", "Octets lus", 81, 69), ("digest", "SHA-256 (extrait)", 166, 145),
                                            ("duplicate", "Mêmes échantillons", 158, 130)):
            self.cart_scan_table.heading(key, text=title, anchor="w")
            self.cart_scan_table.column(key, width=width, minwidth=minimum, anchor="w")
        self.cart_scan_table.tag_configure("duplicate", foreground=AMBER)
        vertical = ttk.Scrollbar(table, orient="vertical", command=self.cart_scan_table.yview)
        horizontal = ttk.Scrollbar(table, orient="horizontal", command=self.cart_scan_table.xview)
        self.cart_scan_table.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.cart_scan_table.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")

    def build_console(self, page):
        box = self.panel(page)
        box.pack(fill="both", expand=True)
        header = self.panel(box, outlined=False)
        header.pack(fill="x", padx=15, pady=(12, 8))
        self.label(header, "Journal série", face=self.h2).pack(side="left")
        self.button(header, "Exporter...", self.export_log).pack(side="right")
        self.button(header, "Effacer", self.clear_log).pack(side="right", padx=(0, 7))
        menus = self.panel(box, outlined=False)
        menus.pack(fill="x", padx=15, pady=(0, 8))
        for text, line in (("Commandes (?)", "?"), ("Fréquence", "Freq"), ("Trace ON", "Trace on"),
                           ("Trace OFF", "Trace off"), ("Lire le tampon", "ReadWords"), ("Reset Neo Geo", "Reset")):
            button = self.button(menus, text, lambda cmd=line: self.run_line(cmd))
            button.pack(side="left", padx=(0, 6))
            self.quick_actions.append((button, line.split()[0].lower()))
        frame, self.log_text = self.text_area(box)
        frame.pack(fill="both", expand=True, padx=15, pady=(0, 9))
        self.log_text.tag_configure("in", foreground=AMBER)
        self.log_text.tag_configure("usb", foreground=MINT)
        self.log_text.tag_configure("app", foreground=MUTED)
        self.log_text.tag_configure("error", foreground=RED)
        command = self.panel(box, outlined=False)
        command.pack(fill="x", padx=15, pady=(0, 13))
        self.label(command, ">", face=self.h3, color=MINT).pack(side="left", padx=(0, 9))
        self.console_entry = self.entry(command, self.command_text, 10)
        self.console_entry.pack(side="left", fill="x", expand=True)
        self.console_entry.bind("<Return>", lambda _event: self.send_console())
        self.console_entry.bind("<Up>", lambda _event: self.recall(-1))
        self.console_entry.bind("<Down>", lambda _event: self.recall(1))
        self.send_button = self.button(command, "Envoyer", self.send_console, accent=True)
        self.send_button.pack(side="left", padx=(8, 0))

    def reflow(self, event):
        if event.widget is self.root:
            self.footer_text.configure(wraplength=max(400, event.width - 360))
            panel_width = max(335, (event.width - 130) // 2)
            for label in (self.description, self.result_summary, self.image_title, self.image_sha):
                label.configure(wraplength=panel_width - 35)

    def show_page(self, name):
        self.page = name
        self.pages[name].tkraise()
        for kind, button in self.tabs.items():
            button.configure(bg="#375469" if kind == name else BG,
                             fg=MINT if kind == name else INK,
                             highlightbackground=MINT if kind == name else EDGE)

    def focus_console(self, _event):
        self.show_page("com")
        self.console_entry.focus_set()
        return "break"

    def populate_tests(self, *_):
        query = self.filter.get().strip().casefold()
        group_filter = self.group.get()
        extensions = [cmd for cmd in self.catalog.values() if cmd.extension]
        visible = []
        self.tree.delete(*self.tree.get_children())
        for cmd in extensions:
            group, title, description, _ = test_details(cmd)
            if group_filter != GROUPS[0] and group != group_filter:
                continue
            if query not in f"{cmd.name} {title} {description}".casefold():
                continue
            key = cmd.name.lower()
            result = self.results.get(key)
            verdict = result.verdict if result else "—"
            self.tree.insert("", "end", iid=key, values=(cmd.name, group, verdict), tags=(verdict,))
            visible.append(key)
        self.test_count.configure(text=f"{len(visible)} / {len(extensions)} extensions affichées")
        if visible:
            self.empty_tests.place_forget()
            selected = self.selected if self.selected in visible else next((key for key in QUICK_CHECKS if key in visible), visible[0])
            self.tree.selection_set(selected)
            self.tree.focus(selected)
        else:
            text = "Connecte le BricoNeo ou ouvre la démo."
            if self.port:
                text = "Aucun résultat pour ce filtre." if extensions else "La ROM active n’annonce aucune extension. Charge Brico68k dans l’onglet ROM."
            self.empty_tests.configure(text=text)
            self.empty_tests.place(relx=0.5, rely=0.45, anchor="center")
        self.select_test()

    def select_test(self, _event=None):
        selection = self.tree.selection()
        name = selection[0] if selection else ""
        cmd = self.catalog.get(name)
        if cmd:
            _, title, description, default = test_details(cmd)
            self.test_title.configure(text=title)
            self.test_name.configure(text=cmd.name)
            self.description.configure(text=description)
            if self.selected != name:
                self.params.set(default)
        else:
            self.test_title.configure(text="Résultat du test")
            self.test_name.configure(text="")
            self.description.configure(text="Sélectionne une extension pour lire son résultat.")
            self.params.set("")
        self.selected = name
        self.display_result()
        if hasattr(self, "progress"):
            self.render_buttons()

    @staticmethod
    def fill_text(widget, text):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
        widget.configure(state="disabled")

    def display_result(self):
        result = self.results.get(self.selected)
        if result:
            self.verdict.configure(text=f"{result.verdict}  ·  {result.elapsed:.2f} s",
                                   fg=self.colors.get(result.verdict, MUTED))
            self.result_summary.configure(text=result.summary)
            self.fill_text(self.result_text, result.output)
        else:
            self.verdict.configure(text="En attente", fg=MUTED)
            self.result_summary.configure(text="")
            self.fill_text(self.result_text, "")

    def render_buttons(self):
        idle = not self.busy
        connected = self.port is not None
        ready = idle and connected
        selected = ready and self.selected in self.catalog
        self.connect_button.configure(text="Déconnecter" if connected else "Connecter")
        self.scan_button.configure(state="normal" if idle else "disabled")
        self.connect_button.configure(state="normal" if idle else "disabled")
        self.port_select.configure(state="normal" if idle and not connected else "disabled")
        self.demo_button.configure(state="normal" if idle and not connected else "disabled")
        self.run_button.configure(state="normal" if selected else "disabled")
        self.param_entry.configure(state="normal" if selected else "disabled")
        self.repeat_button.configure(state="normal" if selected and self.selected in REPEATABLE else "disabled")
        self.copy_result.configure(state="normal" if self.selected in self.results else "disabled")
        self.quick_button.configure(state="normal" if ready and any(key in self.catalog for key in QUICK_CHECKS) else "disabled")
        for button in (self.fetch_button, self.local_button):
            button.configure(state="normal" if idle else "disabled")
        self.force_check.configure(state="normal" if ready and self.data_port and "sendrompart" in self.catalog else "disabled")
        can_upload = ready and self.image and (self.port.device == "SIM" or self.data_port or "sendrompart" in self.catalog)
        self.upload_button.configure(state="normal" if can_upload else "disabled")
        self.list_banks_button.configure(state="normal" if ready and "listroms" in self.catalog else "disabled")
        console_connected = connected and self.port.device != "SIM"
        dump_available = console_connected and "cartdump" in self.catalog
        has_mapper = dump_available and "cartbank" in self.catalog
        if connected and not has_mapper and self.profile_menu.current() > 0:
            self.profile_menu.current(0)
            self.select_banking_profile()
        self.profile_menu.configure(state="readonly" if idle and has_mapper else "disabled")
        self.cart_refresh_button.configure(state="normal" if idle and console_connected else "disabled")
        self.probe_button.configure(state="normal" if idle and dump_available else "disabled")
        self.scan_cart_button.configure(state="normal" if idle and dump_available else "disabled")
        self.dump_button.configure(state="normal" if idle and dump_available else "disabled")
        if not console_connected:
            dump_status = "Connecte le port BricoNeo Console pour lire la cartouche."
        elif not idle:
            dump_status = f"{self.port.device} · opération en cours"
        elif dump_available:
            dump_status = f"{self.port.device} · CartDump disponible"
        else:
            dump_status = f"{self.port.device} · CartDump absent. Actualise les commandes après le chargement de la ROM en RAM."
        self.dump_status.set(dump_status)
        for button, name in self.bank_actions + self.quick_actions:
            button.configure(state="normal" if ready and (name in self.catalog or name == "?") else "disabled")
        self.send_button.configure(state="normal" if ready else "disabled")
        self.console_entry.configure(state="normal" if ready else "disabled")
        self.stop_button.configure(state="normal" if self.busy and self.operation in ("sequence", "dump", "cart_scan") else "disabled")
        self.board.itemconfigure("link", fill=AMBER if self.busy else (MINT if connected else EDGE))
        self.board.itemconfigure("rom", fill=MINT if any(cmd.extension for cmd in self.catalog.values()) else EDGE)

    def begin(self, label, work, *args, operation="job"):
        if self.busy:
            return False
        self.busy = True
        self.operation = operation
        self.started = time.monotonic()
        self.worker.cancel.clear()
        self.status.set(label + "…")
        self.progress.stop()
        show_progress = operation in ("upload", "dump", "cart_scan")
        self.progress.configure(value=0, mode="determinate" if show_progress else "indeterminate")
        if not show_progress:
            self.progress.start(18)
        self.render_buttons()
        self.worker.jobs.put((work, args))
        return True

    def poll(self):
        for _ in range(90):
            try:
                kind, args = self.worker.events.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self.append_log(*args)
            elif kind == "fault":
                self.status.set(args[0])
                self.append_log("error", args[0])
            elif kind == "message":
                self.status.set(args[0])
            elif kind == "ports":
                self.set_ports(args[0])
            elif kind == "session":
                self.set_session(*args)
            elif kind == "rom":
                self.set_image(args[0])
            elif kind == "cart_header":
                self.set_cart_header(*args)
            elif kind == "cart_scan":
                self.set_cart_scan(args[0])
            elif kind == "scan_progress":
                done, total = args
                self.progress.configure(value=100 * done / total)
                if not self.worker.cancel.is_set():
                    self.status.set(f"Scan P2 · {done} / {total} banques échantillonnées")
            elif kind == "banks":
                for i, var in enumerate(self.bank_status):
                    var.set(bank_label(args[0].get(i)))
                self.status.set(f"En-tête de la RAM : {bank_label(args[0].get(-1))}.")
            elif kind == "active":
                self.status.set(f"Exécution de {args[0]}…")
            elif kind == "result":
                self.set_result(*args)
            elif kind == "clear_results":
                self.results.clear()
                self.clear_cart_scan()
                self.populate_tests()
            elif kind == "progress":
                sent, total = args
                if self.operation == "upload":
                    self.progress.configure(value=100 * sent / total)
                    self.status.set(f"ROM · {sent // 1024} / {total // 1024} Kio envoyés"
                                    if sent < total else "Vérification de la réponse du BricoNeo…")
                elif self.operation == "dump":
                    self.progress.configure(value=100 * sent / total)
                    if not self.worker.cancel.is_set():
                        self.status.set(f"Cartouche · {sent // 1024} / {total // 1024} Kio vérifiés")
            elif kind == "done":
                self.busy = False
                self.operation = ""
                self.clock.set("")
                self.progress.stop()
                self.progress.configure(mode="determinate", value=0)
                self.render_buttons()
        if self.busy:
            self.clock.set(f"{time.monotonic() - self.started:.1f} s")
        self.root.after(40, self.poll)

    def set_ports(self, ports):
        consoles = [port for port in ports if port.role != "data"]
        self.ports = {port.device: port for port in ports}
        self.port_select.configure(values=[port.label for port in consoles])
        known = [port for port in consoles if port.role == "console"]
        if not self.port and len(known) == 1 and not self.port_text.get():
            self.port_text.set(known[0].label)
        if consoles:
            self.status.set(f"{len(consoles)} port(s) série disponible(s).")
        else:
            self.status.set("Aucun COM console trouvé. Branche le BricoNeo puis clique sur Rechercher.")

    def set_session(self, port, firmware, rom, serial, catalog, data):
        changed = port != self.port
        changed_catalog = catalog != self.catalog
        self.port, self.catalog, self.data_port = port, catalog, data
        self.link_status.set("Simulation" if port and port.device == "SIM" else port.device if port else "Hors ligne")
        self.fw_label.set(firmware or "—")
        count = sum(cmd.extension for cmd in catalog.values())
        self.active_rom.set(rom or (f"{count} extensions détectées" if count else "—"))
        if port is None:
            self.session_info.set("Branche le BricoNeo puis choisis son COM console.")
        elif port.device == "SIM":
            self.session_info.set("Démo locale · réponses simulées")
        else:
            serial_note = f" · S/N {serial}" if serial else ""
            self.session_info.set(f"Console vérifiée{serial_note}")
        if changed:
            self.results.clear()
            self.force_console.set(False)
            for item in self.bank_status:
                item.set("—")
        if changed or changed_catalog:
            self.clear_cart_scan()
        self.transfer_label()
        if changed or changed_catalog:
            self.populate_tests()
        self.render_buttons()

    def set_result(self, name, result):
        self.results[name] = result
        if self.tree.exists(name):
            self.tree.set(name, "verdict", result.verdict)
            self.tree.item(name, tags=(result.verdict,))
        if name == self.selected:
            self.display_result()
        self.status.set(f"{result.line} · {result.verdict} · {result.elapsed:.2f} s")
        self.render_buttons()

    def transfer_label(self):
        if not self.port:
            route = "En attente du COM console"
        elif self.port.device == "SIM":
            route = "Simulation locale"
        elif self.data_port and not self.force_console.get():
            route = f"{self.data_port.device}  /  BricoNeo Data"
        elif "sendrompart" in self.catalog:
            route = f"{self.port.device}  /  SendROMPart"
        else:
            route = "Aucun chemin de transfert détecté"
        self.rom_route.set(route)

    def scan(self):
        self.begin("Recherche des ports", self.worker.scan)

    def start_demo(self):
        if self.port is None:
            self.begin("Ouverture de la démo", self.worker.demo)

    def connect_action(self):
        if self.busy:
            return
        if self.port:
            self.begin("Déconnexion", self.worker_disconnect)
            return
        choice = self.port_text.get().strip().split(maxsplit=1)
        device = choice[0] if choice else ""
        if re.fullmatch(r"COM\d+", device, re.I):
            device = device.upper()
        elif not re.fullmatch(r"/dev/[A-Za-z0-9._/-]+", device):
            self.status.set("Choisis le port console ou saisis son nom, par exemple COM4.")
            return
        port = self.ports.get(device) or Port(device, "inconnu", device)
        self.begin(f"Connexion à {device}", self.worker.connect, port)

    def worker_disconnect(self):
        self.worker.disconnect()
        self.worker.emit("message", "Console déconnectée.")

    def load_local(self):
        name = filedialog.askopenfilename(parent=self.root, title="Ouvrir une ROM système",
                                          filetypes=(("ROM BIOS", "*.BIO *.bio *.BIN *.bin *.ROM *.rom"), ("Tous les fichiers", "*")))
        if name:
            self.begin("Lecture de la ROM", self.worker.pick_rom, Path(name))

    def set_image(self, image):
        self.image = image
        self.rom_file.set(f"{image.name}   /   {image.version}")
        source = f"GitHub {image.commit[:8]} · SHA-256 vérifié" if image.commit else "Fichier local"
        self.rom_origin.set(f"{source} · 128 Kio · {len(image.extensions)} extensions")
        self.rom_digest.set(image.digest)
        self.status.set("Image prête pour le chargement en RAM.")

    def upload_rom(self):
        if self.port and self.image:
            force = self.force_console.get() and "sendrompart" in self.catalog
            self.begin("Chargement de la ROM en RAM", self.worker.upload, self.image, force, operation="upload")

    def refresh_cart_commands(self):
        self.begin("Actualisation des commandes de la cartouche", self.worker.refresh_catalog)

    def probe_cart(self):
        if self.begin("Lecture de l’en-tête cartouche", self.worker.probe_cart):
            self.clear_cart_scan()

    def scan_cart(self):
        if self.begin("Scan P1/P2 par le COM console", self.worker.scan_cart, operation="cart_scan"):
            self.clear_cart_scan()

    def clear_cart_scan(self):
        self.cart_header.set("")
        self.cart_scan_table.delete(*self.cart_scan_table.get_children())

    def set_cart_scan(self, result):
        for row in result.rows:
            if row.bank is None:
                zone = "P1 fixe" if row.address == 0 else "P2 visible"
            else:
                zone = f"P2 · {row.bank:02d}"
            duplicate = "—" if row.same_as is None else f"Banque {row.same_as:02d}"
            self.cart_scan_table.insert("", "end", values=(zone, f"${row.address:06X}", row.size, row.sha256[:16], duplicate),
                                        tags=() if row.same_as is None else ("duplicate",))
        self.profile_menu.current(0)
        self.set_cart_header(result.ngh, result.program_bytes)
        self.profile_menu.current(result.profile_index)
        self.select_banking_profile()
        detail = result.note
        if result.sampled_banks:
            detail += f" {result.sampled_banks} fenêtres P2 · {result.distinct_samples} signatures d’échantillons distinctes."
        self.cart_header.set(f"NGH ${result.ngh:04X} · taille P déclarée ${result.program_bytes:08X}\n{detail}")
        self.status.set("Scan terminé · résultats dans l’onglet Cartouche.")

    def set_cart_header(self, ngh, program_bytes):
        summary = f"NGH ${ngh:04X} · taille P déclarée ${program_bytes:08X}"
        sizes = suggest_dump_sizes(program_bytes)
        if self.profile_menu.current() > 0:
            detail = "Nombre de banques défini par le profil PCB sélectionné."
        elif sizes is None:
            detail = "Saisis les tailles à partir du PCB ou de la référence de la cartouche."
        else:
            for field, value in zip((self.dump_p1, self.dump_p2, self.dump_banks), sizes):
                field.set(str(value))
            detail = "Tailles proposées à vérifier."
            if sizes[2]:
                detail += f" {sizes[2]} banques proposées pour un PCB à banking standard."
        self.cart_header.set(f"{summary}\n{detail}")
        self.status.set("En-tête de la cartouche lu.")

    def select_banking_profile(self, _event=None):
        profile = BANKING_PROFILES[self.profile_menu.current()]
        if profile.command == "CartBank":
            self.dump_p2.set(str(CART_WINDOW_KIB))
            self.dump_banks.set(str(profile.max_banks))
            self.status.set(f"{profile.label} · {profile.max_banks} fenêtres P2 documentées.")
        else:
            self.dump_banks.set("0")

    def dump_cart(self):
        try:
            p1_kib, p2_kib, banks = (int(field.get()) for field in (self.dump_p1, self.dump_p2, self.dump_banks))
        except ValueError:
            self.status.set("Indique les tailles et le nombre de banques en nombres entiers.")
            return
        profile = BANKING_PROFILES[self.profile_menu.current()]
        try:
            validate_dump_sizes(p1_kib, p2_kib, banks, profile)
        except AtelierError as exc:
            self.status.set(str(exc))
            return
        if banks and not messagebox.askokcancel(
                "Sélection de banques P2",
                f"Confirme le profil {profile.label} pour les {banks} fenêtres P2 du PCB. "
                "La lecture remet le sélecteur sur la banque 0 après chaque bloc.",
                parent=self.root):
            return
        directory = filedialog.askdirectory(parent=self.root, title="Dossier de destination du dump")
        if directory:
            self.begin("Lecture de la cartouche", self.worker.dump_cart, directory, p1_kib, p2_kib,
                       banks, profile, operation="dump")

    def confirm(self, name, line):
        caution = DANGEROUS.get(name)
        if name == "storebank":
            index = line.split()[1]
            caution = f"Le contenu actuel de la banque {index} sera remplacé par la ROM en RAM."
            if index == "0":
                caution += " La banque 0 est chargée au démarrage du BricoNeo."
        if caution:
            return messagebox.askyesno("Confirmer l’action", caution, parent=self.root, default="no")
        return True

    def run_line(self, typed, *, remember=False):
        if self.busy or not self.port:
            return False
        port = self.port
        try:
            name, line, repeat = prepare_command(typed, self.catalog)
        except AtelierError as exc:
            self.status.set(str(exc))
            if self.page == "com":
                self.append_log("error", str(exc))
            return False
        if not line:
            self.append_log("app", typed)
            return True
        if not self.confirm(name, line) or self.port != port:
            return False
        if remember:
            if not self.history or self.history[-1] != typed:
                self.history.append(typed)
                del self.history[:-100]
            self.history_pos = len(self.history)
        return self.begin("Commande série", self.worker.execute, ((name, line),), repeat,
                          operation="sequence" if repeat else "job")

    def run_selected(self, repeat=False):
        cmd = self.catalog.get(self.selected)
        if cmd:
            prefix = "*" if repeat else ""
            self.run_line(f"{prefix}{cmd.name} {self.params.get()}".strip())

    def bilan(self):
        plan = []
        for name in QUICK_CHECKS:
            if name in self.catalog and not (name == "chipcheck" and "testchip" in self.catalog):
                command = prepare_command(self.catalog[name].name, self.catalog)
                plan.append(command[:2])
        if plan:
            self.begin("Bilan rapide", self.worker.execute, plan, operation="sequence")

    def stop(self):
        if self.busy and self.operation in ("sequence", "dump", "cart_scan"):
            self.worker.cancel.set()
            self.status.set("Arrêt après la commande en cours…")

    def send_console(self):
        if self.run_line(self.command_text.get().strip(), remember=True):
            self.command_text.set("")
        return "break"

    def recall(self, direction):
        self.history_pos = max(0, min(len(self.history), self.history_pos + direction))
        line = self.history[self.history_pos] if self.history_pos < len(self.history) else ""
        self.command_text.set(line)
        self.console_entry.icursor("end")
        return "break"

    def copy_report(self):
        result = self.results.get(self.selected)
        if result:
            text = f"> {result.line}\n{result.output}\n{result.verdict} · {result.elapsed:.2f} s\n"
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.status.set("Résultat copié.")

    def append_log(self, kind, message):
        prefix = "> " if kind == "in" else ""
        entry = f"[{datetime.now():%H:%M:%S}] {prefix}{message}\n"
        self.raw_log.append(entry)
        follow = self.log_text.yview()[1] > 0.97
        self.log_text.configure(state="normal")
        self.log_text.insert("end", entry, kind)
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > 5000:
            self.log_text.delete("1.0", f"{lines - 5000 + 1}.0")
        self.log_text.configure(state="disabled")
        if follow:
            self.log_text.see("end")

    def clear_log(self):
        self.raw_log.clear()
        self.fill_text(self.log_text, "")
        self.status.set("Journal effacé.")

    def export_log(self):
        target = filedialog.asksaveasfilename(parent=self.root, title="Exporter le journal série",
                                             initialfile=f"BricoNeo_{datetime.now():%Y-%m-%d_%H%M}.txt",
                                             defaultextension=".txt", filetypes=(("Texte UTF-8", "*.txt"),))
        if target:
            try:
                Path(target).write_text("".join(self.raw_log), encoding="utf-8")
                self.status.set(f"Journal exporté · {Path(target).name}")
            except OSError as exc:
                self.status.set(f"Écriture du journal impossible. {exc}")

    def close(self):
        if self.busy:
            self.stop()
            self.status.set("Attends la fin de l’opération série pour fermer l’atelier.")
            return
        self.worker.jobs.put((None, ()))
        self.worker.join(timeout=0.5)
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description="BricoNeo Atelier · diagnostic Neo Geo sur port série")
    parser.add_argument("--demo", action="store_true", help="ouvrir une session simulée sans carte")
    args = parser.parse_args()
    if tk is None:
        parser.exit(1, "Tkinter est requis. Sous Windows, active l’option Tcl/Tk dans l’installateur Python. "
                       "Sur Debian/Ubuntu, installe python3-tk.\n")
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        parser.exit(1, f"Impossible d’ouvrir la fenêtre Tkinter. {exc}\n")
    app = Atelier(root)
    root.after(100, app.start_demo if args.demo else app.scan)
    root.mainloop()


if __name__ == "__main__":
    main()
