"""Biblioteki z requirements.txt zestawu doinstalowywane dla testow studentow."""
import threading
import time
from pathlib import Path

import pytest

from kurs import biblioteki, uruchamianie

TEST_Z_BIBLIOTEKA = (
    "import modul_spoza_obrazu\n\n\n"
    "def test_biblioteka():\n    assert modul_spoza_obrazu.WARTOSC == 42\n"
)


def zapisz(katalog: Path, pliki: dict) -> Path:
    for sciezka, tresc in pliki.items():
        cel = katalog / sciezka
        cel.parent.mkdir(parents=True, exist_ok=True)
        cel.write_text(tresc, encoding="utf-8")
    return katalog


def falszywa_instalacja(wywolania):
    def instaluj(brak, cel):
        wywolania.append(list(brak))
        zapisz(cel, {"modul_spoza_obrazu.py": "WARTOSC = 42\n"})
    return instaluj


def test_wymagania_bez_komentarzy_i_opcji(tmp_path):
    zapisz(tmp_path, {"requirements.txt": (
        "# biblioteki zestawu\npytest>=8\n\nrequests  # zapytania HTTP\n-r inne.txt\n--index-url https://x\n"
        "numpy>=2.0\nmatplotlib\n"
    )})
    assert biblioteki.wymagania(tmp_path) == ["pytest>=8", "requests", "numpy>=2.0", "matplotlib"]
    assert biblioteki.wymagania(tmp_path / "brak") == []


def test_brakujace_tylko_pakiety_spoza_srodowiska():
    assert biblioteki.nazwa_pakietu("numpy>=2.0; python_version>'3.10'") == "numpy"
    assert biblioteki.brakujace(["pytest>=8", "pakiet-ktorego-nie-ma-sprawdzarka==1.0"]) == \
        ["pakiet-ktorego-nie-ma-sprawdzarka==1.0"]


def test_instalacja_raz_dla_tej_samej_listy(tmp_path, monkeypatch):
    wywolania = []
    monkeypatch.setattr(biblioteki, "_instaluj", falszywa_instalacja(wywolania))
    baza = zapisz(tmp_path / "baza", {"requirements.txt": "pytest\nmodul-spoza-obrazu-xyz\n"})
    korzen = tmp_path / "kolejka"
    nazwa = biblioteki.przygotuj(baza, korzen)
    assert nazwa and biblioteki.NAZWA.fullmatch(nazwa)
    assert biblioteki.przygotuj(baza, korzen) == nazwa
    assert wywolania == [["modul-spoza-obrazu-xyz"]]
    assert (korzen / nazwa / "modul_spoza_obrazu.py").is_file()
    assert [p.name for p in (korzen / biblioteki.KATALOG).iterdir()] == [Path(nazwa).name]
    # zestaw bez brakujacych bibliotek niczego nie instaluje
    assert biblioteki.przygotuj(zapisz(tmp_path / "b2", {"requirements.txt": "pytest\n"}), korzen) is None


def test_blad_instalacji_bez_pozostalosci(tmp_path, monkeypatch):
    def nieudana(brak, cel):
        cel.mkdir(parents=True)
        raise biblioteki.BladBibliotek("No matching distribution found")

    monkeypatch.setattr(biblioteki, "_instaluj", nieudana)
    baza = zapisz(tmp_path / "baza", {"requirements.txt": "pakiet-ktorego-nie-ma-sprawdzarka\n"})
    with pytest.raises(biblioteki.BladBibliotek, match="pakiet-ktorego-nie-ma-sprawdzarka"):
        biblioteki.przygotuj(baza, tmp_path / "kolejka")
    assert list((tmp_path / "kolejka" / biblioteki.KATALOG).iterdir()) == []


def test_sciezka_w_kolejce_tylko_poprawna_nazwa(tmp_path):
    nazwa = f"{biblioteki.KATALOG}/{'a' * 20}"
    zapisz(tmp_path, {f"{nazwa}/{biblioteki.ZNACZNIK}": ""})
    assert biblioteki.sciezka_w_kolejce(tmp_path, nazwa) == tmp_path / nazwa
    assert biblioteki.sciezka_w_kolejce(tmp_path, "../" + nazwa) is None
    assert biblioteki.sciezka_w_kolejce(tmp_path, f"{biblioteki.KATALOG}/{'b' * 20}") is None
    assert biblioteki.sciezka_w_kolejce(tmp_path, None) is None


def test_pytest_z_bibliotekami_zestawu(tmp_path):
    drzewo = zapisz(tmp_path / "drzewo", {"ZADANIE1/tests/test_b.py": TEST_Z_BIBLIOTEKA})
    lib = zapisz(tmp_path / "lib", {"modul_spoza_obrazu.py": "WARTOSC = 42\n"})
    bez = uruchamianie.uruchom_pytest(drzewo, limit_czasu=60)
    assert not any(p["wynik"] == "zdany" for p in bez["przypadki"])
    z = uruchamianie.uruchom_pytest(drzewo, limit_czasu=60, biblioteki=[lib])
    assert [p["wynik"] for p in z["przypadki"]] == ["zdany"]


def test_kolejka_z_bibliotekami_zestawu(tmp_path, monkeypatch):
    monkeypatch.setattr(biblioteki, "_instaluj", falszywa_instalacja([]))
    kolejka = tmp_path / "kolejka"
    baza = zapisz(tmp_path / "baza", {"requirements.txt": "modul-spoza-obrazu-xyz\n"})
    nazwa = biblioteki.przygotuj(baza, kolejka)
    drzewo = zapisz(tmp_path / "drzewo", {"ZADANIE1/tests/test_b.py": TEST_Z_BIBLIOTEKA})
    stop = threading.Event()

    def tester():
        while not stop.is_set():
            if not uruchamianie.obsluz_kolejke(kolejka):
                time.sleep(0.2)

    watek = threading.Thread(target=tester, daemon=True)
    watek.start()
    try:
        wynik = uruchamianie.zlec_w_kolejce(kolejka, drzewo, limit_czasu=60, biblioteki=nazwa)
        obca = uruchamianie.zlec_w_kolejce(kolejka, drzewo, limit_czasu=60, biblioteki="../" + nazwa)
    finally:
        stop.set()
    assert [p["wynik"] for p in wynik["przypadki"]] == ["zdany"]
    assert not any(p["wynik"] == "zdany" for p in obca["przypadki"])
    assert [p.name for p in kolejka.iterdir()] == [biblioteki.KATALOG]
