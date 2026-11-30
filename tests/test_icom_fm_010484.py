"""0.10.48.4: Die Kontrolle nach FM darf nicht aus dem Zwischenspeicher von Hamlib lesen.

IC-9700 (Bericht 2026-11-30): direkt nach „M FM 0“ meldete rigctld „m → FM“ aus dem Speicher,
obwohl das Gerät den Befehl abgelehnt hatte – der Ersatzbefehl wurde nie geschickt."""

from gogoham import rig
from gogoham.rig import RigWorker


class CachingClient:
    """rigctld mit Zwischenspeicher: set_mode merkt sich die Betriebsart, das Gerät bleibt."""

    def __init__(self, cache_supported=True):
        self.radio = "USB"          # was das Funkgerät wirklich eingestellt hat
        self.cached = None          # was Hamlib nach set_mode im Speicher hat
        self.cache_ms = 10
        self.cache_supported = cache_supported
        self.cache_calls = []
        self.raw = []

    def set_mode(self, mode, passband=0):
        self.cached = mode          # Hamlib meldet RPRT 0, das Gerät lehnt ab

    def set_cache(self, ms):
        if not self.cache_supported:
            raise RuntimeError("RPRT -11")
        self.cache_calls.append(ms)
        self.cache_ms = ms

    def get_mode(self):
        if self.cached is not None and self.cache_ms > 0:
            return self.cached      # aus dem Speicher – so wie beim IC-9700 beobachtet
        self.cached = None
        return self.radio

    def icom_civaddr(self):
        return 0xA2

    def icom_set_mode_x26(self, addr, code):
        self.raw.append((addr, code))
        self.radio = {0x05: "FM", 0x06: "WFM"}[code]


def make(client):
    w = RigWorker("127.0.0.1", 1)
    w.client = client
    w.state.model = 3081
    return w


def test_check_bypasses_hamlib_cache(monkeypatch):
    monkeypatch.setattr(rig.time, "sleep", lambda s: None)
    c = CachingClient()
    w = make(c)
    c.set_mode("FM")
    w._icom_fm_check("FM")
    assert c.raw == [(0xA2, 0x05)]               # Ersatzbefehl wurde geschickt
    assert c.radio == "FM" and w.state.notice == ""
    assert c.cache_ms == RigWorker.CACHE_MS      # Speicher wieder eingestellt
    assert 0 in c.cache_calls


def test_old_hamlib_without_set_cache_waits(monkeypatch):
    waits = []
    monkeypatch.setattr(rig.time, "sleep", waits.append)
    c = CachingClient(cache_supported=False)
    c.cache_ms = 1000
    w = make(c)
    c.set_mode("FM")
    # Ablauf des Speichers nachbilden: nach dem Warten fragt Hamlib das Gerät
    real_get = c.get_mode
    c.get_mode = lambda: (setattr(c, "cache_ms", 0) if waits else None) or real_get()
    w._icom_fm_check("FM")
    assert waits and waits[0] > 1.0
    assert c.raw == [(0xA2, 0x05)]
