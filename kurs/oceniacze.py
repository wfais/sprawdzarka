"""Dostep do modeli jezykowych oceniajacych prace: Anthropic, OpenAI, xAI, Google (Gemini), OpenRouter
oraz model demonstracyjny.

Model identyfikowany jest napisem dostawca:nazwa, np. anthropic:claude-sonnet-5-5, google:gemini-3.5-flash
albo openrouter:anthropic/claude-sonnet-5-5. Opcjonalny poziom rozumowania po znaku @, np.
anthropic:claude-opus-5-5@xhigh albo openai:gpt-6.2-sol@xhigh (Anthropic: output_config.effort, OpenAI:
reasoning.effort w Responses API, xAI: reasoning_effort, OpenRouter: reasoning.effort). Modele OpenAI moga miec
tez tryb pro: openai:gpt-6.2-sol@xhigh+pro (reasoning.mode). Lista modeli: OCENIAJACE_MODELE w pliku .env.

Czesc wspolna polecenia (identyczna dla wszystkich prac zestawu) idzie na poczatku i jest oznaczana do pamieci
podrecznej dostawcy: Anthropic cache_control, OpenAI jawny punkt prompt_cache_breakpoint, xAI naglowek
x-grok-conv-id (pamiec po stronie xAI dziala samoczynnie dla wspolnego poczatku). Kolejne prace placa za te
czesc ulamek ceny wejscia.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

import requests
from django.conf import settings

DOSTAWCY = ("anthropic", "openai", "xai", "google", "openrouter", "demo")
# Poziomy rozumowania; to, ktore przyjmuje dany model, sprawdza API dostawcy
POZIOMY = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
# Wysokie poziomy rozumowania zuzywaja duzo tokenow (licza sie do limitu odpowiedzi) i trwaja dluzej
WYSOKIE_POZIOMY = ("high", "xhigh", "max")
# Tryby rozumowania OpenAI (reasoning.mode w Responses API): pro wykonuje wiecej pracy przed odpowiedzia
TRYBY = ("pro",)
LIMIT_CZASU = 600


class BladModelu(Exception):
    pass


@dataclass(frozen=True)
class Model:
    dostawca: str
    nazwa: str
    poziom: str = ""   # poziom rozumowania (effort), pusty: domyslny modelu
    tryb: str = ""     # tryb rozumowania OpenAI (pro), pusty: standardowy

    @property
    def identyfikator(self) -> str:
        dopisek = self.poziom + (f"+{self.tryb}" if self.tryb else "")
        return f"{self.dostawca}:{self.nazwa}" + (f"@{dopisek}" if dopisek else "")

    @classmethod
    def z_napisu(cls, napis: str) -> "Model":
        dostawca, _, reszta = napis.strip().partition(":")
        dostawca = dostawca.strip().lower()
        nazwa, _, dopisek = reszta.partition("@")
        poziom, _, tryb = dopisek.strip().lower().partition("+")
        nazwa, poziom, tryb = nazwa.strip(), poziom.strip(), tryb.strip()
        if dostawca not in DOSTAWCY or not nazwa:
            raise BladModelu(f"Niepoprawny model: {napis!r} (oczekiwano dostawca:nazwa, dostawcy: {', '.join(DOSTAWCY)})")
        if poziom and poziom not in POZIOMY:
            raise BladModelu(f"Niepoprawny poziom rozumowania w {napis!r} (dozwolone: {', '.join(POZIOMY)})")
        if (poziom or tryb) and dostawca in ("google", "demo"):
            raise BladModelu(f"Poziom rozumowania nie jest obsługiwany dla dostawcy {dostawca}: {napis!r}")
        if tryb and (tryb not in TRYBY or dostawca != "openai"):
            raise BladModelu(f"Tryb rozumowania {tryb!r} jest dostępny tylko dla OpenAI (dozwolone: {', '.join(TRYBY)}): "
                             f"{napis!r}")
        return cls(dostawca, nazwa, poziom, tryb)

    @property
    def klucz(self) -> str:
        return {
            "anthropic": settings.ANTHROPIC_API_KEY,
            "openai": settings.OPENAI_API_KEY,
            "xai": settings.XAI_API_KEY,
            "google": settings.GEMINI_API_KEY,
            "openrouter": settings.OPENROUTER_API_KEY,
            "demo": "demo",
        }[self.dostawca]

    @property
    def skonfigurowany(self) -> bool:
        return bool(self.klucz)


@dataclass
class Odpowiedz:
    tekst: str
    tokeny_we: int = 0         # wszystkie tokeny wejscia (razem z odczytanymi z pamieci podrecznej)
    tokeny_wy: int = 0
    czas_s: float = 0.0
    tokeny_we_pamiec: int = 0  # czesc wejscia odczytana z pamieci podrecznej dostawcy


def klucz_pamieci(system: str, wspolne: str) -> str:
    """Staly klucz dla zapytan o tym samym poczatku: dostawca kieruje je do tej samej pamieci podrecznej."""
    return "sprawdzarka-" + hashlib.sha256((system + "\n" + wspolne).encode()).hexdigest()[:24]


def _polacz(wspolne: str, tresc: str) -> str:
    return f"{wspolne}\n\n{tresc}" if wspolne else tresc


def skonfigurowane() -> list[Model]:
    modele = []
    for napis in settings.SPRAWDZARKA_MODELE:
        try:
            modele.append(Model.z_napisu(napis))
        except BladModelu:
            continue
    return modele


def dla_zestawu(zestaw) -> list[Model]:
    """Modele wybrane dla zestawu (puste pole = wszystkie skonfigurowane z kluczem)."""
    dostepne = [m for m in skonfigurowane() if m.skonfigurowany]
    if not (zestaw.modele or "").strip():
        return dostepne
    wybrane = {n.strip() for n in zestaw.modele.split(",") if n.strip()}
    return [m for m in dostepne if m.identyfikator in wybrane]


def _wyslij(url: str, naglowki: dict, tresc: dict, proby: int = 3) -> dict:
    ostatni_blad = ""
    for proba in range(proby):
        try:
            odp = requests.post(url, headers=naglowki, json=tresc, timeout=LIMIT_CZASU)
        except requests.RequestException as blad:
            ostatni_blad = f"Brak połączenia: {blad}"
            time.sleep(2 + 3 * proba)
            continue
        if odp.status_code in (429, 500, 502, 503, 504, 529) and proba < proby - 1:
            ostatni_blad = f"HTTP {odp.status_code}"
            opoznienie = odp.headers.get("retry-after", "")
            time.sleep(min(int(opoznienie), 60) if opoznienie.isdigit() else 5 + 10 * proba)
            continue
        if odp.status_code >= 400:
            raise BladModelu(f"HTTP {odp.status_code}: {odp.text[:500]}")
        try:
            return odp.json()
        except ValueError as blad:
            raise BladModelu(f"Niepoprawna odpowiedź: {odp.text[:300]}") from blad
    raise BladModelu(ostatni_blad or "Nie udało się połączyć z modelem.")


def zapytaj(model: Model, system: str, tresc: str, max_tokeny: Optional[int] = None, wspolne: str = "") -> Odpowiedz:
    """Wysyla polecenie do modelu i zwraca tekst odpowiedzi.

    wspolne: poczatek polecenia identyczny dla wielu zapytan (trafia do pamieci podrecznej dostawcy), tresc: reszta.
    """
    if not model.skonfigurowany:
        raise BladModelu(f"Brak klucza API dla dostawcy {model.dostawca}.")
    max_tokeny = max_tokeny or settings.SPRAWDZARKA_LIMIT_ODPOWIEDZI
    if model.poziom in WYSOKIE_POZIOMY or model.tryb:
        # Rozumowanie liczy sie do limitu odpowiedzi: przy wysokich poziomach potrzeba duzo miejsca
        max_tokeny = max(max_tokeny, settings.SPRAWDZARKA_LIMIT_ODPOWIEDZI_ROZUMOWANIE)
    start = time.monotonic()
    if model.dostawca == "demo":
        raise BladModelu("Model demonstracyjny nie odpowiada na dowolne polecenia.")
    if model.dostawca == "anthropic":
        return _zapytaj_anthropic(model, system, tresc, max_tokeny, start, wspolne)
    if model.dostawca == "google":
        return _zapytaj_gemini(model, system, _polacz(wspolne, tresc), max_tokeny, start)
    if model.dostawca == "openai":
        return _zapytaj_openai(model, system, tresc, max_tokeny, start, wspolne)

    url = {"xai": settings.XAI_API_URL, "openrouter": settings.OPENROUTER_API_URL}[model.dostawca]
    naglowki = {"Authorization": f"Bearer {model.klucz}", "Content-Type": "application/json"}
    zapytanie = {
        "model": model.nazwa,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": _polacz(wspolne, tresc)}],
    }
    zapytanie["max_tokens"] = max_tokeny
    zapytanie["temperature"] = 0
    if model.poziom:
        if model.dostawca == "openrouter":
            zapytanie["reasoning"] = {"effort": model.poziom}
        else:
            zapytanie["reasoning_effort"] = model.poziom
    if model.dostawca == "openrouter":
        naglowki["X-Title"] = "Sprawdzarka"
        naglowki["HTTP-Referer"] = settings.PUBLICZNY_ADRES
    elif wspolne:
        # xAI: zapytania o tym samym poczatku trafiaja na ten sam serwer, gdzie czeka pamiec podreczna
        naglowki["x-grok-conv-id"] = klucz_pamieci(system, wspolne)
    dane = _wyslij(url, naglowki, zapytanie)
    wybory = dane.get("choices") or []
    if not wybory:
        raise BladModelu(f"Pusta odpowiedź modelu: {json.dumps(dane)[:300]}")
    tekst = wybory[0].get("message", {}).get("content") or ""
    if isinstance(tekst, list):
        tekst = "".join(c.get("text", "") for c in tekst if isinstance(c, dict))
    uzycie = dane.get("usage", {}) or {}
    return Odpowiedz(tekst, uzycie.get("prompt_tokens", 0), uzycie.get("completion_tokens", 0),
                     time.monotonic() - start,
                     (uzycie.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)


def _zapytaj_openai(model: Model, system: str, tresc: str, max_tokeny: int, start: float,
                    wspolne: str = "") -> Odpowiedz:
    """OpenAI Responses API (zalecane dla modeli rozumujacych; tryb pro dziala tylko tu). Nowsze modele nie
    przyjmuja temperature; limit max_output_tokens obejmuje tez tokeny rozumowania. Polecenie systemowe idzie jako
    wiadomosc developer w input: format json_object wymaga slowa JSON w wiadomosciach wejscia. Czesc wspolna
    dostaje jawny punkt pamieci podrecznej; to, co po nim, jest liczone zwyczajnie i nie zapisywane w pamieci."""
    if wspolne:
        uzytkownik = [{"type": "input_text", "text": wspolne, "prompt_cache_breakpoint": {"mode": "explicit"}},
                      {"type": "input_text", "text": tresc}]
    else:
        uzytkownik = tresc
    zapytanie = {"model": model.nazwa, "max_output_tokens": max_tokeny, "store": False,
                 "input": [{"role": "developer", "content": system}, {"role": "user", "content": uzytkownik}],
                 "text": {"format": {"type": "json_object"}}}
    if wspolne:
        zapytanie["prompt_cache_key"] = klucz_pamieci(system, wspolne)
        zapytanie["prompt_cache_options"] = {"mode": "explicit"}
    rozumowanie = {}
    if model.poziom:
        rozumowanie["effort"] = model.poziom
    if model.tryb:
        rozumowanie["mode"] = model.tryb
    if rozumowanie:
        zapytanie["reasoning"] = rozumowanie
    dane = _wyslij(settings.OPENAI_API_URL,
                   {"Authorization": f"Bearer {model.klucz}", "Content-Type": "application/json"}, zapytanie)
    tekst = "".join(c.get("text", "") for o in dane.get("output") or [] if o.get("type") == "message"
                    for c in o.get("content") or [] if c.get("type") == "output_text")
    if not tekst.strip():
        powod = (dane.get("incomplete_details") or {}).get("reason") or ""
        if powod == "max_output_tokens":
            raise BladModelu("Model wyczerpał limit odpowiedzi na rozumowanie (zwiększ SPRAWDZARKA_LIMIT_ODPOWIEDZI "
                             "albo SPRAWDZARKA_LIMIT_ODPOWIEDZI_ROZUMOWANIE w pliku .env).")
        raise BladModelu(f"Pusta odpowiedź modelu: {json.dumps(dane)[:300]}")
    uzycie = dane.get("usage") or {}
    return Odpowiedz(tekst, uzycie.get("input_tokens", 0), uzycie.get("output_tokens", 0), time.monotonic() - start,
                     (uzycie.get("input_tokens_details") or {}).get("cached_tokens") or 0)


def _zapytaj_anthropic(model: Model, system: str, tresc: str, max_tokeny: int, start: float,
                       wspolne: str = "") -> Odpowiedz:
    """Anthropic Messages API. Poziom rozumowania: output_config.effort. Nowsze modele (np. Opus 5.5) zawsze
    rozumuja i nie przyjmuja temperature: przy poziomie nie wysylamy jej wcale, a bez poziomu wysylamy 0
    i ponawiamy bez niej, gdy API ja odrzuci. Czesc wspolna (z poleceniem systemowym przed nia) trafia do pamieci
    podrecznej na 5 minut, odnawianych przy kazdym uzyciu."""
    naglowki = {"x-api-key": model.klucz, "anthropic-version": "2023-06-01", "content-type": "application/json"}
    if wspolne:
        uzytkownik = [{"type": "text", "text": wspolne, "cache_control": {"type": "ephemeral"}},
                      {"type": "text", "text": tresc}]
    else:
        uzytkownik = tresc
    zapytanie = {"model": model.nazwa, "max_tokens": max_tokeny, "system": system,
                 "messages": [{"role": "user", "content": uzytkownik}]}
    if model.poziom:
        zapytanie["output_config"] = {"effort": model.poziom}
    else:
        zapytanie["temperature"] = 0
    try:
        dane = _wyslij(settings.ANTHROPIC_API_URL, naglowki, zapytanie)
    except BladModelu as blad:
        if "temperature" not in zapytanie or "temperature" not in str(blad):
            raise
        zapytanie.pop("temperature")
        dane = _wyslij(settings.ANTHROPIC_API_URL, naglowki, zapytanie)
    tekst = "".join(b.get("text", "") for b in dane.get("content", []) if b.get("type") == "text")
    if not tekst.strip() and dane.get("stop_reason") == "max_tokens":
        raise BladModelu("Model wyczerpał limit odpowiedzi na rozumowanie (zwiększ SPRAWDZARKA_LIMIT_ODPOWIEDZI "
                         "albo SPRAWDZARKA_LIMIT_ODPOWIEDZI_ROZUMOWANIE w pliku .env).")
    uzycie = dane.get("usage", {}) or {}
    # input_tokens nie obejmuje tokenow zapisanych do pamieci i z niej odczytanych: sumujemy wszystkie
    z_pamieci = uzycie.get("cache_read_input_tokens") or 0
    wejscie = (uzycie.get("input_tokens") or 0) + (uzycie.get("cache_creation_input_tokens") or 0) + z_pamieci
    return Odpowiedz(tekst, wejscie, uzycie.get("output_tokens", 0), time.monotonic() - start, z_pamieci)


def _zapytaj_gemini(model: Model, system: str, tresc: str, max_tokeny: int, start: float) -> Odpowiedz:
    """Google Gemini (generateContent). Limit odpowiedzi obejmuje tez tokeny rozumowania modelu."""
    dane = _wyslij(
        settings.GEMINI_API_URL.format(model=model.nazwa),
        {"x-goog-api-key": model.klucz, "Content-Type": "application/json"},
        {"systemInstruction": {"parts": [{"text": system}]},
         "contents": [{"role": "user", "parts": [{"text": tresc}]}],
         "generationConfig": {"temperature": 0, "maxOutputTokens": max_tokeny, "responseMimeType": "application/json"}},
    )
    kandydaci = dane.get("candidates") or []
    if not kandydaci:
        powod = (dane.get("promptFeedback") or {}).get("blockReason") or json.dumps(dane)[:300]
        raise BladModelu(f"Pusta odpowiedź modelu: {powod}")
    czesci = (kandydaci[0].get("content") or {}).get("parts") or []
    tekst = "".join(c.get("text", "") for c in czesci if isinstance(c, dict) and not c.get("thought"))
    if not tekst.strip() and kandydaci[0].get("finishReason") == "MAX_TOKENS":
        raise BladModelu("Model wyczerpał limit odpowiedzi (zwiększ SPRAWDZARKA_LIMIT_ODPOWIEDZI w pliku .env).")
    uzycie = dane.get("usageMetadata") or {}
    return Odpowiedz(tekst, uzycie.get("promptTokenCount", 0),
                     uzycie.get("candidatesTokenCount", 0) + uzycie.get("thoughtsTokenCount", 0),
                     time.monotonic() - start, uzycie.get("cachedContentTokenCount", 0))


def wyciagnij_json(tekst: str) -> dict:
    """Odczytuje obiekt JSON z odpowiedzi modelu (rowniez otoczony blokiem ```json lub komentarzem)."""
    tekst = (tekst or "").strip()
    blok = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", tekst, re.DOTALL)
    kandydaci = [blok.group(1)] if blok else []
    poczatek, koniec = tekst.find("{"), tekst.rfind("}")
    if poczatek != -1 and koniec > poczatek:
        kandydaci.append(tekst[poczatek:koniec + 1])
    for kandydat in kandydaci:
        try:
            wynik = json.loads(kandydat)
        except ValueError:
            continue
        if isinstance(wynik, dict):
            return wynik
    raise BladModelu("Odpowiedź modelu nie zawiera poprawnego obiektu JSON.")


def opinia_demo(model: Model, zadania: list[dict]) -> dict:
    """Deterministyczna ocena bez modelu jezykowego, do wyprobowania systemu bez kluczy API.

    Punkty wynikaja z testow; zadania bez testow dostaja polowe punktow z losowym (stalym) odchyleniem
    zaleznym od nazwy modelu, dzieki czemu da sie zobaczyc przypadki sporne.
    """
    wynik = []
    for zadanie in zadania:
        maks = Decimal(str(zadanie["punkty_max"]))
        if zadanie.get("testy_wszystkie"):
            punkty = maks * Decimal(zadanie["testy_zdane"]) / Decimal(zadanie["testy_wszystkie"])
            uzasadnienie = f"Zaliczone testy: {zadanie['testy_zdane']} z {zadanie['testy_wszystkie']}."
        elif zadanie.get("zmienione_pliki"):
            skrot = int(hashlib.sha256(f"{model.nazwa}{zadanie['kod']}".encode()).hexdigest(), 16)
            punkty = maks * Decimal(skrot % 5 + 3) / Decimal(10)
            uzasadnienie = "Ocena demonstracyjna: zadanie bez testów."
        else:
            punkty, uzasadnienie = Decimal(0), "Brak zmian w plikach zadania."
        wynik.append({
            "kod": zadanie["kod"], "punkty": float(punkty), "uzasadnienie": uzasadnienie,
            "komentarz": "ocena demonstracyjna", "uwagi": [],
        })
    return {"zadania": wynik, "podejrzane": ""}
