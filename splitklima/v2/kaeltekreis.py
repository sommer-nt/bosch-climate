"""Kältekreis je Teilsystem: zulässige Leitungslängen und Anschlussbelegung mit Adaptern (Lastenheft F-007a, Z-005).

Datengrundlage: ``daten/kaeltekreis.json`` (ARGE-Stammdaten Preisanpassung 01/2027, Anschlussbelegung laut
Gesamtkatalog 03/2026). Multi-Split-Außeneinheiten haben je Anschluss feste Durchmesser; weicht die Leitung des
Innengeräts ab, wird am Anschluss der Außeneinheit ein Adapter gesetzt. Die Belegung wird so gewählt, dass möglichst
wenige Adapter nötig sind: große Innengeräte zuerst an die großen Anschlüsse.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from ..modell import Projekt
from ..sprache import T
from .auswahl import Teilsystem

DATEI = Path(__file__).resolve().parent.parent / "daten" / "kaeltekreis.json"
GROESSE = {'1/4"': 1, '3/8"': 2, '1/2"': 3, '5/8"': 4}


@lru_cache(maxsize=1)
def daten() -> dict:
    return json.loads(DATEI.read_text(encoding="utf-8"))


def _norm(typ: str) -> str:
    return re.sub(r"\s+", "", typ.lower()).replace("cl5001il", "cl5001l")


def adapter_fuer(odu: str, idu: str) -> str | None:
    """Bestell-Nr. des Adapters vom Anschluss der Außeneinheit (ODU) auf die Leitung des Innengeräts (IDU)."""
    return next((a["bestellnr"] for a in daten()["adapter"] if a["odu"] == odu and a["idu"] == idu), None)


def set_daten(typ: str) -> dict | None:
    sets = daten()["sets"]
    n = _norm(typ)
    if n in sets:
        return sets[n]
    # Large-Split: alle Sets einer Größe teilen dieselbe Außeneinheit (CL5001L <Größe> E)
    m = re.match(r"(cl5001l-set\d+)", n)
    if m:
        return next((v for k, v in sets.items() if re.match(re.escape(m.group(1)) + r"(?!\d)", k)), None)
    return None


@dataclass
class Anschluss:
    nr: int
    raum: str
    innen: str
    ae_fluessig: str | None
    ae_gas: str | None
    ie_fluessig: str | None
    ie_gas: str | None
    adapter: list[tuple[str, str]] = field(default_factory=list)  # (Bestell-Nr., Beschreibung)
    problem: str = ""


@dataclass
class Kaeltekreis:
    bezeichnung: str
    geraet: str
    art: str  # "set" | "multi"
    kaeltemittel: str | None
    fuellung_kg: float | None
    zusatz_g_m: float | None
    max_leitung_m: float | None
    max_hoehe_m: float | None
    leitung_je_ie_m: float
    anschluesse: list[Anschluss] = field(default_factory=list)
    fehler: list[str] = field(default_factory=list)
    hinweise: list[str] = field(default_factory=list)
    phasen: int = 1  # Außenleiter am Netzanschluss der Außeneinheit (3 = Drehstrom 400 V)

    @property
    def leitung_gesamt_m(self) -> float:
        return self.leitung_je_ie_m * max(1, len(self.anschluesse))

    @property
    def adapter(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for a in self.anschluesse:
            for nr, _ in a.adapter:
                out[nr] = out.get(nr, 0) + 1
        return out


def _adapter_bedarf(ae: tuple[str, str], ie: tuple[str, str]) -> tuple[int, list[tuple[str, str]], str]:
    """Kosten (Anzahl Adapter, 99 = unmöglich), Adapterliste, Problem."""
    liste, problem = [], ""
    for leitung, odu, idu in ((T("Flüssigkeit"), ae[0], ie[0]), (T("Gas"), ae[1], ie[1])):
        if odu == idu:
            continue
        nr = adapter_fuer(odu, idu)
        if nr is None:
            return 99, [], T("{leitung}: kein Adapter von {odu} auf {idu}", leitung=leitung, odu=odu, idu=idu)
        liste.append((nr, T("{leitung} {odu} → {idu}", leitung=leitung, odu=odu, idu=idu)))
    return len(liste), liste, problem


def belegung(ports: dict, innen: list[tuple[str, str, dict | None]]) -> list[Anschluss]:
    """Innengeräte (Raum, Typ, Anschlussdaten) den Anschlüssen der Außeneinheit zuordnen."""
    frei = list(range(len(ports["gas"])))
    ergebnis: list[Anschluss] = []
    reihenfolge = sorted(innen, key=lambda i: -GROESSE.get((i[2] or {}).get("gas"), 0))
    for raum, typ, d in reihenfolge:
        if not d:
            nr = frei.pop(0) if frei else len(ergebnis)
            ergebnis.append(Anschluss(nr + 1, raum, typ, ports["fluessig"][nr] if nr < len(ports["fluessig"]) else None,
                                      ports["gas"][nr] if nr < len(ports["gas"]) else None, None, None,
                                      problem=T("Anschlussmaße des Innengeräts nicht bekannt")))
            continue
        ie = (d["fluessig"], d["gas"])
        beste = None
        for nr in frei:
            kosten, liste, problem = _adapter_bedarf((ports["fluessig"][nr], ports["gas"][nr]), ie)
            if beste is None or kosten < beste[0]:
                beste = (kosten, nr, liste, problem)
        if beste is None:
            ergebnis.append(Anschluss(len(ergebnis) + 1, raum, typ, None, None, *ie, problem=T("kein freier Anschluss")))
            continue
        kosten, nr, liste, problem = beste
        frei.remove(nr)
        if kosten == 99:
            _, _, problem = _adapter_bedarf((ports["fluessig"][nr], ports["gas"][nr]), ie)
            liste = []
        ergebnis.append(Anschluss(nr + 1, raum, typ, ports["fluessig"][nr], ports["gas"][nr], *ie, adapter=liste,
                                  problem=problem))
    return sorted(ergebnis, key=lambda a: a.nr)


def fuer_teilsystem(t: Teilsystem, projekt: Projekt) -> Kaeltekreis | None:
    laenge = projekt.leitungslaenge
    d = daten()
    if t.set is not None:
        s = set_daten(t.set.typ) or {}
        k = Kaeltekreis(t.bezeichnung, t.set.typ, "set", s.get("kaeltemittel") or t.set.kaeltemittel, s.get("fuellung_kg"),
                        s.get("zusatz_g_m"), s.get("max_leitung_m") or t.set.max_abstand, s.get("max_hoehe_m"), laenge,
                        phasen=t.set.phasen or 1)
        k.anschluesse = [Anschluss(1, ", ".join(r.name for r in t.raeume), t.set.typ, s.get("fluessig"), s.get("gas"),
                                   s.get("fluessig"), s.get("gas"))]
    elif t.aussen is not None:
        a = d["aussen"].get(t.aussen.typ, {})
        k = Kaeltekreis(t.bezeichnung, t.aussen.typ, "multi", a.get("kaeltemittel") or t.aussen.kaeltemittel,
                        a.get("fuellung_kg"), a.get("zusatz_g_m"), a.get("max_leitung_m"), a.get("max_hoehe_m"), laenge,
                        phasen=t.aussen.phasen or 1)
        ports = a.get("anschluesse")
        innen = [(r.name, u.typ, d["innen"].get(u.typ)) for r, u in t.innen]
        if ports:
            k.anschluesse = belegung(ports, innen)
        else:
            k.hinweise.append(T("Anschlussbelegung von {typ} nicht hinterlegt.", typ=t.aussen.typ))
        for r, u in t.innen:
            ie_max = (d["innen"].get(u.typ) or {}).get("max_leitung_m")
            if ie_max and laenge > ie_max:
                k.fehler.append(T("{raum}: {l} m Leitung – {typ} laut Hersteller bis {m} m.", raum=r.name, l=f"{laenge:g}",
                                  typ=u.typ, m=f"{ie_max:g}"))
    else:
        return None
    for an in k.anschluesse:
        if an.problem:
            k.fehler.append(T("Anschluss {nr} ({raum}): {problem}", nr=an.nr, raum=an.raum, problem=an.problem))
    if k.max_leitung_m is None:
        k.hinweise.append(T("Zulässige Leitungslänge für {typ} in den Stammdaten nicht angegeben – "
                            "Installationsanleitung beachten.", typ=k.geraet))
    elif laenge > k.max_leitung_m:
        k.fehler.append(T("{l} m Leitung je Innengerät überschreiten die zulässigen {m} m.", l=f"{laenge:g}",
                          m=f"{k.max_leitung_m:g}"))
    elif k.art == "multi" and k.leitung_gesamt_m > k.max_leitung_m:
        k.hinweise.append(T("Summe aller Leitungen {s} m liegt über {m} m – laut Installationsanleitung prüfen, ob der "
                            "Grenzwert je Innengerät oder für die Gesamtlänge gilt.", s=f"{k.leitung_gesamt_m:g}",
                            m=f"{k.max_leitung_m:g}"))
    return k


def stromanschluss(phasen: int) -> tuple[str, str]:
    """Kurzangabe und Außenleiter des Netzanschlusses der Außeneinheit."""
    if phasen == 3:
        return T("400 V, 3-phasig (Drehstrom)"), T("3 Außenleiter (L1, L2, L3)")
    return T("230 V, 1-phasig"), T("1 Außenleiter (L1)")


def fuer_konzept(konzept, projekt: Projekt) -> list[Kaeltekreis]:
    return [k for t in konzept.teilsysteme if (k := fuer_teilsystem(t, projekt))]
