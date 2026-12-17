"""Przeredagowanie komentarzy dla studentow w pracach jeszcze niewyslanych, np.
python manage.py przeredaguj_komentarze --przydzial 9 --przydzial 7

Komentarze do zadan i uwagi do linii dostaja forme z ocena.STYL_DLA_STUDENTA (bezokolicznik,
poprawna polszczyzna). Punkty i uzasadnienia dla prowadzacego zostaja bez zmian.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from kurs import oceniacze, ocena
from kurs.models import Ewaluacja, Przydzial


class Command(BaseCommand):
    help = "Przeredagowuje komentarze dla studentow w ocenionych, jeszcze niewyslanych pracach."

    def add_arguments(self, parser):
        parser.add_argument("--przydzial", type=int, action="append", required=True,
                            help="Numer zestawu w grupie (z adresu /panel/przydzialy/N/); mozna podac kilka razy.")
        parser.add_argument("--rownolegle", type=int, default=4)

    def handle(self, *args, **opcje):
        prace = []
        for pk in opcje["przydzial"]:
            try:
                przydzial = Przydzial.objects.get(pk=pk)
            except Przydzial.DoesNotExist as blad:
                raise CommandError(f"Nie ma zestawu w grupie o numerze {pk}.") from blad
            modele = [m for m in oceniacze.dla_zestawu(przydzial.zestaw) if m.dostawca != "demo"]
            if not modele:
                raise CommandError("Brak skonfigurowanego modelu z kluczem API.")
            model = replace(modele[0], poziom="low" if modele[0].dostawca in ("anthropic", "openai") else "", tryb="")
            for zgl in przydzial.zgloszenia.filter(pr_zamkniety=False).select_related("student"):
                ewaluacja = zgl.ewaluacje.order_by("-utworzono").first()
                if ewaluacja and ewaluacja.status == Ewaluacja.Status.GOTOWA:
                    prace.append((ewaluacja.pk, str(zgl.student), model))

        def jedna(praca):
            pk, student, model = praca
            try:
                return student, ocena.przeredaguj_komentarze(Ewaluacja.objects.get(pk=pk), model), ""
            except (ocena.BladOceny, oceniacze.BladModelu) as blad:
                return student, 0, str(blad)

        def w_watku(praca):
            close_old_connections()
            try:
                return jedna(praca)
            finally:
                close_old_connections()

        if opcje["rownolegle"] > 1:
            with ThreadPoolExecutor(max_workers=opcje["rownolegle"]) as pula:
                wyniki = list(pula.map(w_watku, prace))
        else:
            wyniki = [jedna(praca) for praca in prace]
        for student, liczba, blad in wyniki:
            self.stdout.write(f"{student}: " + (f"BLAD {blad}" if blad else f"zmienionych tekstow {liczba}"))
