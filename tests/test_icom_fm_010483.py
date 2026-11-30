"""0.10.48.3: Icom + FM – Hamlib schickt Filter 0, das Gerät lehnt ab; GoGoHam schickt selbst."""

from gogoham import diag, rig
from gogoham.rig import RigctldClient, RigWorker


class Client:
    """Stellt den Hamlib-Fehler nach: set_mode tut nichts, erst der Ersatzbefehl wirkt."""

    def __init__(self, raw_works=True, mode="CW"):
        self.mode, self.raw_works = mode, raw_works
        self.raw = []
        self.addr_calls = 0

    def get_mode(self):
        return self.mode

    def set_cache(self, ms):
        pass

    def icom_civaddr(self):
        self.addr_calls += 1
        return 0xA2

    def icom_set_mode_x26(self, addr, code):
        self.raw.append((addr, code))
        if self.raw_works:
            self.mode = {0x05: "FM", 0x06: "WFM"}[code]


def worker(client, model=3081):
    w = RigWorker("127.0.0.1", 1)
    w.client = client
    w.state.model = model
    return w


def no_sleep(monkeypatch):
    monkeypatch.setattr(rig.time, "sleep", lambda s: None)


def test_fallback_switches_to_fm(monkeypatch):
    no_sleep(monkeypatch)
    c = Client()
    w = worker(c)
    w._icom_fm_check("FM")
    assert c.raw == [(0xA2, 0x05)]
    assert w.state.notice == ""
    w._icom_fm_check("WFM")                     # Adresse nur einmal fragen
    assert c.addr_calls == 1 and c.raw[-1] == (0xA2, 0x06)


def test_no_fallback_when_hamlib_worked_or_not_icom_or_not_fm(monkeypatch):
    no_sleep(monkeypatch)
    c = Client(mode="FM")
    worker(c)._icom_fm_check("FM")
    c2 = Client()
    worker(c2, model=1036)._icom_fm_check("FM")  # kein Icom
    worker(c2)._icom_fm_check("USB")             # nicht FM
    worker(c2, model=0)._icom_fm_check("FM")     # unbekanntes Modell
    assert c.raw == [] and c2.raw == []


def test_notice_when_radio_still_refuses(monkeypatch):
    no_sleep(monkeypatch)
    w = worker(Client(raw_works=False))
    w._icom_fm_check("FM")
    assert "FM" in w.state.notice and w.state.notice_id == 1


def test_fallback_is_recorded_in_diagnosis(monkeypatch):
    no_sleep(monkeypatch)
    diag.REC.start(60)
    try:
        worker(Client())._icom_fm_check("FM")
    finally:
        lines = diag.REC.stop()
    text = "\n".join(lines)
    assert "GoGoHam schickt den Befehl selbst" in text and "Ersatzbefehl angenommen" in text


def test_client_frames():
    sent = []
    c = RigctldClient()
    c.command = lambda cmd, lines=1: sent.append(cmd) or ["civaddr=162"]
    assert c.icom_civaddr() == 162
    c.icom_set_mode_x26(0xA2, 0x05)
    assert sent[-1] == "\\send_raw icom 0xFE:0xFE:0xA2:0xE0:0x26:0x00:0x05:0x00:0x01:0xFD"
    assert rig.is_icom_model(3081) and not rig.is_icom_model(1036)
