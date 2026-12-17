"""Biblioteki potrzebne kodowi studentow: plik requirements.txt w repozytorium zestawu.

Pakiety wymienione w requirements.txt stanu startowego (wersja prowadzacego, nie studenta),
ktorych nie ma w obrazie, instalowane sa raz (pip install --target) do katalogu wspolnego
z procesem testujacym. Instaluje proces oceniajacy (ma dostep do sieci); proces testujacy
(bez sieci) dolacza ten katalog na koncu sciezki importu, wiec pakiety z obrazu maja
pierwszenstwo. Nazwa katalogu zalezy od listy brakujacych pakietow, dlatego zestawy
z tymi samymi bibliotekami korzystaja z jednej instalacji.

Modul nie korzysta z Django (uzywa go takze proces testujacy).
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Optional

PLIK_WYMAGAN = "requirements.txt"
KATALOG = "_biblioteki"
ZNACZNIK = ".gotowe"
LIMIT_INSTALACJI = 900
NAZWA = re.compile(rf"{KATALOG}/[0-9a-f]{{20}}")


class BladBibliotek(Exception):
    pass


def wymagania(baza: Path) -> list[str]:
    """Wiersze z wymaganiami z requirements.txt stanu startowego (bez komentarzy i opcji pip)."""
    plik = Path(baza) / PLIK_WYMAGAN
    if not plik.is_file():
        return []
    wynik = []
    for linia in plik.read_text(encoding="utf-8", errors="replace").splitlines():
        linia = linia.split(" #", 1)[0].strip()
        # opcje pip (-r, -e, --index-url...) pomijamy: instalujemy wylacznie pakiety z PyPI
        if linia and not linia.startswith(("#", "-")):
            wynik.append(linia)
    return wynik


def nazwa_pakietu(wymaganie: str) -> str:
    return re.split(r"[\s<>=!~;\[@(]", wymaganie.strip(), maxsplit=1)[0]


def brakujace(lista: list[str]) -> list[str]:
    """Wymagania, ktorych pakietu nie ma w srodowisku (wersji zainstalowanych nie zmieniamy)."""
    wynik = []
    for wymaganie in lista:
        nazwa = nazwa_pakietu(wymaganie)
        if not nazwa:
            continue
        try:
            importlib.metadata.version(nazwa)
        except importlib.metadata.PackageNotFoundError:
            wynik.append(wymaganie)
    return wynik


def _katalog(korzen: Path, brak: list[str]) -> Path:
    skrot = hashlib.sha256("\n".join(sorted(brak)).encode("utf-8")).hexdigest()[:20]
    return Path(korzen) / KATALOG / skrot


def _uprawnienia(katalog: Path) -> None:
    """Odczyt dla wszystkich: kod studentow dziala na osobnym, nieuprzywilejowanym koncie."""
    for sciezka in [katalog, *katalog.rglob("*")]:
        try:
            if not sciezka.is_symlink():
                os.chmod(sciezka, 0o755 if sciezka.is_dir() else 0o644)
        except OSError:
            pass


def _instaluj(brak: list[str], cel: Path) -> None:
    polecenie = [sys.executable, "-m", "pip", "install", "--no-cache-dir", "--disable-pip-version-check",
                 "--no-input", "--quiet", "--root-user-action=ignore", "--target", str(cel), *brak]
    try:
        wynik = subprocess.run(polecenie, capture_output=True, text=True, timeout=LIMIT_INSTALACJI)
    except subprocess.TimeoutExpired:
        raise BladBibliotek(f"instalacja trwała dłużej niż {LIMIT_INSTALACJI} s") from None
    if wynik.returncode != 0:
        komunikat = (wynik.stderr or wynik.stdout or "").strip().splitlines()
        raise BladBibliotek(" ".join(komunikat[-3:])[:500] or f"pip zakończył się kodem {wynik.returncode}")


def przygotuj(baza: Path, korzen: Path) -> Optional[str]:
    """Doinstalowuje brakujace biblioteki z requirements.txt stanu startowego.

    Zwraca nazwe katalogu z bibliotekami wzgledem korzenia (np. "_biblioteki/3fa1...")
    albo None, gdy niczego nie brakuje. Instalacja odbywa sie tylko raz dla danej listy pakietow.
    """
    brak = brakujace(wymagania(baza))
    if not brak:
        return None
    cel = _katalog(korzen, brak)
    nazwa = f"{KATALOG}/{cel.name}"
    if (cel / ZNACZNIK).is_file():
        return nazwa
    cel.parent.mkdir(parents=True, exist_ok=True)
    tymczasowy = cel.parent / f".{cel.name}.{uuid.uuid4().hex}"
    try:
        _instaluj(brak, tymczasowy)
        (tymczasowy / ZNACZNIK).write_text("\n".join(brak) + "\n", encoding="utf-8")
        _uprawnienia(tymczasowy)
        _uprawnienia(cel.parent)
        if cel.exists() and not (cel / ZNACZNIK).is_file():
            shutil.rmtree(cel, ignore_errors=True)  # pozostalosc po przerwanej instalacji
        try:
            os.replace(tymczasowy, cel)
        except OSError:
            if not (cel / ZNACZNIK).is_file():  # rownolegla instalacja zakonczona wczesniej jest w porzadku
                raise
    except (BladBibliotek, OSError) as blad:
        raise BladBibliotek(f"Nie udało się zainstalować bibliotek z requirements.txt ({', '.join(brak)}): {blad}") from None
    finally:
        shutil.rmtree(tymczasowy, ignore_errors=True)
    return nazwa


def sciezka_w_kolejce(kolejka: Path, nazwa: Optional[str]) -> Optional[Path]:
    """Katalog bibliotek wskazany w zleceniu, tylko gdy ma poprawna nazwe i zakonczona instalacje."""
    if not nazwa or not NAZWA.fullmatch(str(nazwa)):
        return None
    katalog = Path(kolejka) / nazwa
    return katalog if (katalog / ZNACZNIK).is_file() else None
