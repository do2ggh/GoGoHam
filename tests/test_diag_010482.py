"""0.10.48.2: Diagnose aufzeichnen + ehrlicherer Verbindungstest."""

import json
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from gogoham import bugreport, diag, hamlib
from gogoham.rig import RigctldClient

HERE = Path(__file__).parent
ROOT = HERE.parent


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def test_recorder_counts_repeats_and_keeps_settings():
    c = Clock()
    r = diag.Recorder(clock=c)
    r.note("f", "f → 1")                      # nicht gestartet: nichts
    r.start(60)
    for _ in range(5):
        r.note("f", "f → 145500000")
        c.t += 0.02
    r.note("f", "f → 145510000")
    r.note("M", "M FM 0 → RPRT 0", always=True)
    r.note("M", "M FM 0 → RPRT 0", always=True)
    r.note("m", "m → USB")
    r.note("m", "m → USB")
    lines = r.stop()
    text = "\n".join(lines)
    assert sum("145500000" in ln for ln in lines) == 1
    assert "145510000   (davor 4× unverändert)" in text
    assert sum("M FM 0" in ln for ln in lines) == 2
    assert "m: danach noch 1× unverändert" in text
    assert not r.on
    r.note("f", "f → 2")
    assert len(r.lines) == len(lines)          # nach dem Beenden kommt nichts mehr dazu


def test_recorder_stops_by_itself_and_has_limit():
    c = Clock()
    r = diag.Recorder(clock=c, max_lines=3)
    r.start(10)
    for i in range(10):
        r.note("x", f"x {i}")
    assert len(r.lines) == 4 and "Grenze" in r.lines[-1]
    c.t += 11
    assert not r.active()


def test_civ_frames_and_keys():
    frames, rest = diag.civ_frames(b"", bytes.fromhex("FEFEA2E003FD FEFEE0A2 0300"))
    assert [f.hex() for f in frames] == ["fefea2e003fd"] and rest == bytes.fromhex("fefee0a20300")
    frames, rest = diag.civ_frames(rest, bytes.fromhex("00451401FD"))
    assert frames == [bytes.fromhex("fefee0a2030000451401fd")] and rest == b""
    # 0x26 = Betriebsart Haupt/Unter: Unterbefehl gehört zum Schlüssel
    assert diag.civ_key("←", bytes.fromhex("fefee0a2260005 01 01fd".replace(" ", ""))) == "← e0 a2 26 00"
    assert diag.civ_key("←", bytes.fromhex("fefee0a2260105 01 01fd".replace(" ", ""))) == "← e0 a2 26 01"
    assert diag.civ_key("→", bytes.fromhex("fefea2e003fd")) == "→ a2 e0 03"


def test_civ_tap_follows_flag_file(tmp_path):
    c, m = Clock(5000.0), Clock(0.0)
    flag, log = tmp_path / "diag-on", tmp_path / "diag-civ-4532.log"
    tap = diag.CivTap(4532, clock=c, mono=m, flag=flag, log=log)
    tap.tick()
    tap.data("→", bytes.fromhex("fefea2e003fd"))
    assert tap.rec is None and not log.exists()
    flag.write_text(str(c.t + 60))
    m.t += 2
    tap.tick()
    assert tap.rec is not None
    for _ in range(3):
        tap.data("→", bytes.fromhex("fefea2e004fd"))
        tap.data("←", bytes.fromhex("fefee0a204 01 01 fd".replace(" ", "")))
    tap.data("←", bytes.fromhex("fefee0a204 05 01 fd".replace(" ", "")))   # FM
    flag.unlink()
    m.t += 2
    tap.tick()
    assert tap.rec is None
    text = log.read_text()
    assert text.count("FE FE A2 E0 04 FD") == 1
    assert "FE FE E0 A2 04 05 01 FD   (davor 2× unverändert)" in text
    assert "Funkgerät → rigctld" in text and "rigctld → Funkgerät" in text


def test_flag_and_collect(tmp_path, monkeypatch):
    monkeypatch.setattr(diag, "_dir", lambda: tmp_path)
    (tmp_path / "diag-civ-4532.log").write_text("alt\n")
    diag.flag_start(30)
    assert not (tmp_path / "diag-civ-4532.log").exists()         # Reste vom letzten Mal weg
    assert float(diag.flag_path().read_text()) > 0
    diag.civ_log_path(4532).write_text("12:00:00.000  CI-V …\n")
    diag.flag_stop()
    assert not diag.flag_path().exists()
    out = diag.collect_civ()
    assert out[0].startswith("-- CI-V über das Netzwerk (rigctld-Port 4532)")
    assert out[1].startswith("12:00:00.000") and not list(tmp_path.glob("*.log"))


class FakeRigctld:
    """Winziger rigctld: f → Frequenz, m → Mode + Filter, M … → RPRT 0."""

    def __init__(self):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        conn, _ = self.srv.accept()
        f = conn.makefile("rwb", buffering=0)
        for raw in f:
            cmd = raw.decode().strip()
            if cmd == "f":
                f.write(b"145500000\n")
            elif cmd == "m":
                f.write(b"USB\n3000\n")
            elif cmd.startswith("M "):
                f.write(b"RPRT 0\n")
            else:
                f.write(b"RPRT -11\n")


def test_client_commands_are_recorded():
    srv = FakeRigctld()
    cl = RigctldClient("127.0.0.1", srv.port)
    diag.REC.start(30)
    try:
        for _ in range(4):
            cl.get_freq()
        cl.set_mode("FM")
        assert cl.get_mode() == "USB"
        with pytest.raises(RuntimeError):
            cl.command("\\get_unbekannt")
    finally:
        lines = diag.REC.stop()
        cl.close()
    text = "\n".join(lines)
    assert sum("rigctld: f  → 145500000" in ln for ln in lines) == 1
    assert "f: danach noch 3× unverändert" in text
    assert "rigctld: M FM 0  → RPRT 0" in text and "rigctld: m  → USB" in text
    assert "RPRT -11" in text


def test_nothing_recorded_when_off():
    srv = FakeRigctld()
    cl = RigctldClient("127.0.0.1", srv.port)
    cl.get_freq()
    cl.close()
    assert not diag.REC.on


def test_failure_detail_instead_of_unknown():
    assert hamlib.failure_detail(1, "", "rig_open: error = IO error\n") == "rig_open: error = IO error"
    t = hamlib.failure_detail(2, "Frequency: x\n", "")
    assert "Rückgabewert 2" in t and "Frequency: x" in t and "unbekannt" not in t
    assert "nichts geantwortet" in hamlib.failure_detail(1, "", "")


def test_read_via_rigctld_retries_once_without_cable_hint():
    calls = []

    def tester(model, dev, baud, timeout, cable_hint):
        calls.append(cable_hint)
        return hamlib.TestResult(len(calls) > 1, f"Versuch {len(calls)}")
    res = hamlib._read_via_rigctld("127.0.0.1", 4532, retry_wait=0, tester=tester)
    assert res.ok and res.text == "Versuch 2" and calls == [False, False]

    calls.clear()
    bad = hamlib._read_via_rigctld("127.0.0.1", 4532, retry_wait=0,
                                   tester=lambda *a, **k: (calls.append(1),
                                                           hamlib.TestResult(False, "weg"))[1])
    assert not bad.ok and len(calls) == 2 and "Diagnose aufzeichnen" in bad.text
    calls.clear()
    once = hamlib._read_via_rigctld("127.0.0.1", 4532, retry_wait=0, retry=False,
                                    tester=lambda *a, **k: (calls.append(1),
                                                            hamlib.TestResult(False, "weg"))[1])
    assert len(calls) == 1 and once.text == "weg"


def test_cable_hint_only_for_cable(monkeypatch, tmp_path):
    fake = tmp_path / "rigctl"
    fake.write_text("#!/bin/sh\nexit 3\n")
    fake.chmod(0o755)
    monkeypatch.setattr(hamlib, "rigctl_exe", lambda: str(fake))
    monkeypatch.setattr(hamlib, "port_problem", lambda d: "")
    with_hint = hamlib.test_connection(3073, "", 0)
    without = hamlib.test_connection(2, "127.0.0.1:4532", 0, cable_hint=False)
    assert not with_hint.ok and "DTR/RTS" in with_hint.text and "Rückgabewert 3" in with_hint.text
    assert not without.ok and "DTR/RTS" not in without.text and "unbekannter Fehler" not in without.text


def test_report_has_diag_section():
    r = bugreport.build({}, log_lines=[], ports=[], diag_lines=["12:00:00.000  GoGoHam: x"])
    assert "== Diagnose: GoGoHam und Funkgerät (Zeiten in UTC) ==" in r and "GoGoHam: x" in r
    assert "Diagnose" not in bugreport.build({}, log_lines=[], ports=[])


SCRIPT = r'''
import json, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from PySide6.QtWidgets import QApplication, QMessageBox
app = QApplication([])
from gogoham.rig import RigState
from gogoham import diag
from gogoham.gui.main_window import MainWindow
MainWindow._welcome = lambda self: None
MainWindow._ask_scp = lambda self, *a, **k: None
def fake_exec(self):
    for b in self.buttons():
        if b.text() == "Starten":
            b.click()
QMessageBox.exec = fake_exec
w = MainWindow()
import threading
sent = []
class Rig:
    lock = threading.Lock()
    state = RigState(connected=True, mode="USB", freq=432200000)
    def submit(self, *a): sent.append(list(a))
    def snapshot(self): return RigState(**self.state.__dict__)
    def stop(self): pass
w.rig = Rig(); w._rig_connected = lambda: True
got = []
w.bug_report = lambda diag_lines=None: got.append(diag_lines)
out = {}
w.toggle_diag()
out["running"] = diag.REC.on and not w.btn_sb_diag.isHidden()
out["button"] = w.btn_sb_diag.text()
out["menu"] = w.act_diag.text()
out["flag"] = diag.flag_path().exists()
w.cb_mode.setCurrentText("FM")
diag.civ_log_path(4532).write_text("12:00:00.000  CI-V Funkgerät → rigctld: FE FE FD\n")
w.btn_sb_diag.click()
out["stopped"] = not diag.REC.on and w.btn_sb_diag.isHidden()
out["flag_after"] = diag.flag_path().exists()
end = time.time() + 5
while not got and time.time() < end:
    app.processEvents(); time.sleep(0.05)
out["lines"] = got[0] if got else None
out["sent"] = sent
out["menu_after"] = w.act_diag.text()
print(json.dumps(out))
'''


def test_gui_diag_flow(tmp_path):
    pytest.importorskip("PySide6")
    data = tmp_path / "data" / "gogoham"
    data.mkdir(parents=True)
    shutil.copy(HERE / "cty_sample.dat", data / "cty.dat")
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    env = {"QT_QPA_PLATFORM": "offscreen", "HOME": str(tmp_path),
           "XDG_CONFIG_HOME": str(tmp_path / "cfg"), "XDG_DATA_HOME": str(tmp_path / "data"),
           "XDG_RUNTIME_DIR": str(run), "PATH": "/usr/bin:/bin", "GOGOHAM_LANG": "de"}
    (tmp_path / "cfg" / "gogoham").mkdir(parents=True)
    (tmp_path / "cfg" / "gogoham" / "config.json").write_text(json.dumps(
        {"rig_enabled": False, "wsjtx_enabled": False, "language": "de"}))
    r = subprocess.run([sys.executable, "-c", SCRIPT, str(ROOT), str(tmp_path)],
                       capture_output=True, text=True, env=env, timeout=90)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["running"] and out["flag"] and ("Diagnose läuft 5:00" in out["button"] or "Diagnose läuft 4:59" in out["button"])
    assert out["menu"] == "Diagnose beenden" and out["menu_after"] == "Diagnose aufzeichnen …"
    assert out["stopped"] and not out["flag_after"]
    text = "\n".join(out["lines"])
    assert "Aufzeichnung gestartet" in text and "432200000 Hz USB" in text
    assert "Betriebsart in GoGoHam gewählt: FM" in text and "Aufzeichnung beendet" in text
    assert "CI-V über das Netzwerk (rigctld-Port 4532)" in text and "FE FE FD" in text
    assert ["set_mode", "FM", 0] in out["sent"]
