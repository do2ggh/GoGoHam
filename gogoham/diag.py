"""Diagnose aufzeichnen (ab 0.10.48.2): was GoGoHam und das Funkgerät miteinander reden.

Gedacht für Fehler, die sich aus der Ferne nicht nachstellen lassen (Beispiel: die Betriebsart
springt zurück). Der Nutzer startet die Aufzeichnung (Hilfe → „Diagnose aufzeichnen …“), macht
den Fehler einmal nach und beendet sie – das Ergebnis kommt in den Fehlerbericht.

Aufgezeichnet wird **nur gelesen**: Befehle, die GoGoHam an rigctld schickt, mit Antwort; bei
Icom über LAN/WLAN zusätzlich jedes CI-V-Paket zwischen rigctld und Funkgerät (die Brücke läuft
als eigener Prozess und schreibt in eine eigene Datei, solange die Merker-Datei da ist). Die
Aufzeichnung sendet nichts und ändert nichts am Gerät.

Damit die Datei klein bleibt (GoGoHam fragt bis zu 50-mal pro Sekunde), steht eine Abfrage nur
dann in der Aufzeichnung, wenn sich ihre Antwort geändert hat; wie oft sie dazwischen
unverändert kam, steht dabei. Befehle, die etwas einstellen, stehen immer drin.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from .i18n import tr

MAX_SECONDS = 300            # höchstens 5 Minuten, dann hört die Aufzeichnung von selbst auf
MAX_LINES = 20000            # Sicherheitsgrenze, falls sich ständig etwas ändert

# CI-V-Befehle mit Unterbefehl: das Byte danach gehört zum Schlüssel (0x25/0x26: Haupt/Unter)
_CIV_SUB = frozenset({0x0F, 0x10, 0x14, 0x15, 0x16, 0x18, 0x19, 0x1A, 0x1B, 0x1C, 0x1E,
                      0x21, 0x25, 0x26, 0x27})


def stamp(t: float) -> str:
    """Uhrzeit (UTC) mit Millisekunden."""
    return time.strftime("%H:%M:%S", time.gmtime(t)) + f".{int(t * 1000) % 1000:03d}"


class Recorder:
    """Sammelt Zeilen; Wiederholungen mit gleicher Antwort werden nur gezählt."""

    def __init__(self, clock=time.time, sink=None, max_lines: int = MAX_LINES):
        self.clock = clock
        self.sink = sink                 # sink(zeile): sofort weitergeben (Brücke → Datei)
        self.max_lines = max_lines
        self.lock = threading.Lock()
        self.on = False
        self.until = 0.0
        self.lines: list[str] = []
        self._last: dict[str, str] = {}  # Schlüssel → letzter Inhalt
        self._same: dict[str, int] = {}  # Schlüssel → wie oft seitdem unverändert

    def start(self, seconds: float = MAX_SECONDS) -> None:
        with self.lock:
            self.lines, self._last, self._same = [], {}, {}
            self.until = self.clock() + seconds
            self.on = True

    def active(self) -> bool:
        if self.on and self.clock() > self.until:
            self.stop()
        return self.on

    def stop(self) -> list[str]:
        with self.lock:
            if self.on:
                for key, n in self._same.items():
                    if n:
                        self._add(f"{stamp(self.clock())}  {key}: "
                                  + tr("danach noch {n}× unverändert", n=n))
            self.on = False
            self._same = {}
            return list(self.lines)

    def _add(self, line: str) -> None:
        if len(self.lines) >= self.max_lines:
            return
        self.lines.append(line)
        if len(self.lines) == self.max_lines:
            self.lines.append(tr("… (Grenze erreicht, Rest nicht aufgezeichnet)"))
        if self.sink is not None:
            try:
                self.sink(line)
            except OSError:
                pass

    def note(self, key: str, text: str, always: bool = False) -> None:
        """Eine Beobachtung. key = was es ist (z. B. „f“), text = Inhalt mit Antwort."""
        if not self.active():
            return
        with self.lock:
            if not always and self._last.get(key) == text:
                self._same[key] = self._same.get(key, 0) + 1
                return
            n = self._same.pop(key, 0)
            self._last[key] = text
            extra = "   " + tr("(davor {n}× unverändert)", n=n) if n else ""
            self._add(f"{stamp(self.clock())}  {text}{extra}")


REC = Recorder()                       # GoGoHam selbst (rigctld-Befehle)


def rigctld_command(cmd: str, answer: list[str] | None, error: str = "") -> None:
    """Von RigctldClient.command aufgerufen – kostet nichts, solange nicht aufgezeichnet wird."""
    if not REC.on:
        return
    word = cmd.split(" ", 1)[0]
    setting = word[:1].isupper() or word.startswith("\\set") or word in ("\\stop_morse", "\\send_raw")
    shown = cmd if len(cmd) < 80 else cmd[:77] + "…"
    if error:
        REC.note(word, f"GoGoHam → rigctld: {shown}  ✘ {error}", always=True)
    else:
        REC.note(word, f"GoGoHam → rigctld: {shown}  → {' | '.join(answer or [])}",
                 always=setting)


def event(text: str) -> None:
    """Etwas, das in GoGoHam passiert ist (z. B. Betriebsart in der Liste gewählt)."""
    if REC.on:
        REC.note("event", f"GoGoHam: {text}", always=True)


# ------------------------------------------------------------------ Icom-Brücke (CI-V)
def _dir() -> Path:
    from .icomlan import runtime_dir
    return runtime_dir()


def flag_path() -> Path:
    """Solange diese Datei da ist, zeichnet die Icom-Brücke CI-V auf (Inhalt: Endzeit)."""
    return _dir() / "diag-on"


def civ_log_path(port: int) -> Path:
    return _dir() / f"diag-civ-{int(port)}.log"


def flag_start(seconds: float = MAX_SECONDS) -> None:
    try:
        for old in _dir().glob("diag-civ-*.log"):
            old.unlink()
        flag_path().write_text(str(time.time() + seconds))
    except OSError:
        pass


def flag_stop() -> None:
    try:
        flag_path().unlink()
    except OSError:
        pass


def collect_civ() -> list[str]:
    """Aufzeichnungen der Icom-Brücken einsammeln (und löschen)."""
    out: list[str] = []
    try:
        files = sorted(_dir().glob("diag-civ-*.log"))
    except OSError:
        return out
    for f in files:
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
            f.unlink()
        except OSError:
            continue
        out.append("-- " + tr("CI-V über das Netzwerk (rigctld-Port {port})",
                             port=f.stem.rsplit("-", 1)[-1]) + " --")
        out += lines or [tr("(nichts)")]
    return out


def civ_frames(buf: bytes, data: bytes) -> tuple[list[bytes], bytes]:
    """CI-V-Datenstrom in Pakete (FE FE … FD) zerlegen. Gibt (Pakete, Rest) zurück."""
    buf += data
    frames = []
    while True:
        end = buf.find(b"\xfd")
        if end < 0:
            break
        frame, buf = buf[:end + 1], buf[end + 1:]
        start = frame.find(b"\xfe\xfe")
        if start >= 0:
            frames.append(frame[start:])
    if len(buf) > 4096:                   # Müll ohne FD nicht endlos sammeln
        buf = b""
    return frames, buf


def civ_key(direction: str, frame: bytes) -> str:
    """Schlüssel fürs Zählen: Richtung, Empfänger, Absender, Befehl (+ Unterbefehl)."""
    body = frame[2:-1]
    key = body[:3]
    if len(body) > 3 and body[2] in _CIV_SUB:
        key = body[:4]
    return direction + " " + key.hex(" ")


class CivTap:
    """In der Icom-Brücke: CI-V mitschreiben, solange GoGoHam die Merker-Datei angelegt hat."""

    CHECK_EVERY = 1.0

    def __init__(self, port: int, clock=time.time, mono=time.monotonic,
                 flag: Path | None = None, log: Path | None = None):
        self.port = int(port)
        self.clock, self.mono = clock, mono
        self._flag, self._log = flag, log
        self.rec: Recorder | None = None
        self._fh = None
        self._next = 0.0
        self._buf = {"→": b"", "←": b""}

    def _paths(self) -> tuple[Path, Path]:
        return (self._flag or flag_path(), self._log or civ_log_path(self.port))

    def tick(self) -> None:
        now = self.mono()
        if now < self._next:
            return
        self._next = now + self.CHECK_EVERY
        flag, log = self._paths()
        try:
            until = float(flag.read_text().strip() or 0)
        except (OSError, ValueError):
            until = 0.0
        want = until > self.clock()
        if want and self.rec is None:
            try:
                self._fh = open(log, "w", encoding="utf-8", buffering=1)
            except OSError:
                return
            self.rec = Recorder(clock=self.clock, sink=lambda ln: self._fh.write(ln + "\n"))
            self.rec.start(max(1.0, until - self.clock()))
        elif not want and self.rec is not None:
            self.close()

    def close(self) -> None:
        if self.rec is not None:
            self.rec.stop()
            self.rec = None
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    def data(self, direction: str, data: bytes) -> None:
        """direction: „→“ = rigctld zum Funkgerät, „←“ = Funkgerät zu rigctld."""
        if self.rec is None:
            return
        frames, self._buf[direction] = civ_frames(self._buf[direction], data)
        who = tr("rigctld → Funkgerät") if direction == "→" else tr("Funkgerät → rigctld")
        for fr in frames:
            self.rec.note(civ_key(direction, fr), f"CI-V {who}: {fr.hex(' ').upper()}")


def wait_s() -> float:
    """So lange nach dem Beenden warten, bis die Brücken ihre Datei geschlossen haben."""
    return CivTap.CHECK_EVERY + 0.5

