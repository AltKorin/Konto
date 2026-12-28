"""API serwer–serwer dla produktów rodziny. Wejście: token client credentials ze scope `api` (manage.py klient_api).

POST /api/firmy/  — produkt zakłada firmę za klienta; Konto wysyła mu link do ustawienia hasła.
  {"klucz", "nazwa", "imie", "email", "powrot"?, "ponow"?: true}  →  200 {"id": "<uuid firmy>"}
Produkt wynika z tokenu (API_FIRMY_KLIENCI), nigdy z treści. Błędy: {"blad": "<po polsku>"} i kod 400 / 401 / 403 / 409 / 429 / 503.
`powrot`: adres w produkcie, pod który klient trafia po ustawieniu hasła (tylko https i adres z produkty.json).
Telefonu Konto nie przyjmuje: nie używa go, więc zostaje w produkcie (minimalizacja danych).
"""
import json
import logging
import time
from smtplib import SMTPException

from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from oauth2_provider.oauth2_backends import get_oauthlib_core
from oauth2_provider.www_authenticate import challenge_status

from . import poczta, uslugi
from .models import Produkt

log = logging.getLogger(__name__)


def _blad(tekst, kod):
    r = JsonResponse({"blad": tekst}, status=kod)
    if kod == 401:
        r["WWW-Authenticate"] = "Bearer"
    if kod == 429:
        r["Retry-After"] = "3600"
    return r


def _za_duzo(klucz, limit):
    """Licznik na godzinę zegarową: przy ciągłym ruchu produktu też się zeruje (views._limit przedłuża się każdą próbą)."""
    k = f"api:{klucz}:{int(time.time() // 3600)}"
    n = cache.get(k, 0) + 1
    cache.set(k, n, 3600)  # nie incr: w cache bazodanowym skraca ważność do domyślnych 5 minut
    return n > limit


def _dane(request):
    """Pola tekstowe z treści albo BladKonta."""
    try:
        d = json.loads(request.body)
        json.dumps(d, ensure_ascii=False).encode()  # samotne surogaty (\ud800) wywróciłyby zapis w bazie
    except (ValueError, RecursionError):
        d = None
    if not isinstance(d, dict):
        raise uslugi.BladKonta("Treść musi być obiektem JSON.")
    pola = {}
    for pole in ("klucz", "nazwa", "imie", "email"):
        if not isinstance(d.get(pole), str) or not d[pole].strip():
            raise uslugi.BladKonta(f"Brakuje pola „{pole}”.")
        pola[pole] = d[pole].strip()
    if len(pola["klucz"]) > 200:
        raise uslugi.BladKonta("Klucz może mieć najwyżej 200 znaków.")
    if "powrot" in d:
        pola["powrot"] = d["powrot"]
    return {**pola, "email": uslugi.normalizuj_email(pola["email"]), "ponow": d.get("ponow") is True}


@csrf_exempt  # bez ciasteczek: wpuszcza wyłącznie token w nagłówku
@require_POST
def firmy(request):
    wazny, r = get_oauthlib_core().verify_request(request, scopes=["api"])
    if not wazny:
        return _blad("Zły albo brakujący token.", challenge_status(getattr(r, "oauth2_error", None)))
    produkt = Produkt.objects.filter(kod=settings.API_FIRMY_KLIENCI.get(r.client.client_id)).first()
    if not produkt:
        return _blad("Ta aplikacja nie może zakładać firm.", 403)
    if _za_duzo(f"klient:{r.client.client_id}", settings.API_FIRMY_NA_GODZINE):
        return _blad("Za dużo wywołań. Spróbuj za godzinę.", 429)
    try:
        d = _dane(request)
        if _za_duzo(f"adres:{d['email']}", settings.API_FIRMY_NA_ADRES):
            return _blad("Za dużo prób dla tego adresu. Spróbuj za godzinę.", 429)
        if "powrot" in d:
            uslugi.sprawdz_powrot(produkt, d["powrot"])
        firma, zaproszenie, token = uslugi.zaloz_firme_za_klienta(produkt, **d)
    except uslugi.BladKonta as e:
        return _blad(str(e), e.kod)
    if token:
        try:
            poczta.wyslij_rejestracje(zaproszenie, request.build_absolute_uri(f"/zaproszenie/{token}/"), produkt.nazwa)
        except (SMTPException, OSError):
            log.exception("API firmy: mail z linkiem nie wyszedł (firma %s)", firma.pk)
            if not d["ponow"]:
                firma.delete()  # bez linku nikt by do niej nie wszedł; powtórzenie z tym samym kluczem zacznie od nowa
            return _blad("Nie udało się wysłać maila. Spróbuj ponownie.", 503)
    return JsonResponse({"id": str(firma.pk)})
