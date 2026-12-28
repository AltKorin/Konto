"""POST /api/firmy/ — produkt (serwer) zakłada firmę za klienta. Prawa w docstringu konto/uslugi.py."""
import io
import json
import re
from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test import Client
from django.utils import timezone
from hypothesis import HealthCheck, given, settings as hset, strategies as st

from konto import uslugi
from konto.models import Czlonkostwo, Firma, Zaproszenie
from tests.test_klient_api import env, token

User = get_user_model()
HASLO = "dlugie-haslo-do-testow-1"
DANE = {"klucz": "zapis-1", "nazwa": "Gospoda pod Lipą", "imie": "Ala Lipska", "email": "Ala@Gospoda.pl"}


def nowy_klient(client, kod):
    out = io.StringIO()
    call_command("klient_api", kod, stdout=out)
    e = env(out)
    t = token(client, e["KONTO_API_CLIENT_ID"], e["KONTO_API_CLIENT_SECRET"]).json()["access_token"]
    return e["KONTO_API_CLIENT_ID"], t


@pytest.fixture
def klocki(db, client, settings):
    cache.clear()
    uslugi.wczytaj_produkty()
    cid, t = nowy_klient(client, "klocki")
    settings.API_FIRMY_KLIENCI = {cid: "klocki"}
    return t


def zaloz(client, t, **zmiany):
    dane = {k: w for k, w in {**DANE, **zmiany}.items() if w is not ...}
    naglowki = {"HTTP_AUTHORIZATION": f"Bearer {t}"} if t else {}
    return client.post("/api/firmy/", json.dumps(dane), content_type="application/json", **naglowki)


def link(nr=-1):
    return re.search(r"https?://\S+(/zaproszenie/\S+/)", mail.outbox[nr].body).group(1)


def ustaw_haslo(client, sciezka):
    return client.post(sciezka, json.dumps({"haslo": HASLO, "powtorz": HASLO}), content_type="application/json")


# ---------- zakładanie i powtórzenie ----------

def test_zaklada_firme_a_wlasciciel_powstaje_po_ustawieniu_hasla(client, klocki):
    r = zaloz(client, klocki)
    assert r.status_code == 200
    assert mail.outbox[-1].to == ["ala@gospoda.pl"] and "Klocki" in mail.outbox[-1].body
    assert not User.objects.exists()  # sam zapis nikomu nic nie daje
    assert ustaw_haslo(client, link()).status_code == 302
    ala = User.objects.get(username="ala@gospoda.pl")
    assert ala.first_name == "Ala Lipska"
    assert uslugi.firmy_do_claimu(ala) == [{"id": r.json()["id"], "nazwa": "Gospoda pod Lipą", "wlasciciel": True,
                                            "produkty": {"klocki": "wlasciciel"}}]


POWROT = "https://klocki.sudomie.pl/strona/1f0c/"


def test_po_ustawieniu_hasla_klient_wraca_do_produktu(client, klocki):
    assert zaloz(client, klocki, powrot=POWROT).status_code == 200
    r = ustaw_haslo(client, link())
    assert r.status_code == 409 and r["X-Inertia-Location"] == POWROT
    # ten sam link z maila otwarty później, na innym urządzeniu, też prowadzi do strony
    r = Client().get(link())
    assert r.status_code == 302 and r.url == POWROT


def test_powrot_dziala_takze_dla_osoby_zalogowanej_i_po_ponownym_wyslaniu(client, klocki):
    ala = User.objects.create_user("ala@gospoda.pl", "ala@gospoda.pl", HASLO)
    zaloz(client, klocki, powrot=POWROT)
    zaloz(client, klocki, powrot=POWROT, ponow=True)
    client.force_login(ala)
    assert client.post(link())["X-Inertia-Location"] == POWROT
    stary = Client().get(link(0), HTTP_X_INERTIA="true", HTTP_X_INERTIA_VERSION="1.0")
    assert "nieważne" in stary.json()["props"]["blad"]  # link zastąpiony nowym nigdzie nie prowadzi


@pytest.mark.parametrize("zly", ["https://zlo.pl/", "https://klocki.sudomie.pl.zlo.pl/", "https://klocki.sudomie.pl@zlo.pl/", "http://klocki.sudomie.pl/",
                                 "//zlo.pl", "/strona/1/", "javascript:alert(1)", "https://klocki.sudomie.pl\\@zlo.pl/", "https://klocki.sudomie.pl:8443/",
                                 "https://klocki.sudomie.pl/a b", "https://klocki.sudomie.pl/\n", "https://[", 7, None, "", "https://klocki.sudomie.pl/" + "a" * 500])
def test_powrot_tylko_pod_adres_produktu(client, klocki, zly):
    assert zaloz(client, klocki, powrot=zly).status_code == 400
    assert not Firma.objects.exists() and not mail.outbox


def test_powtorzenie_z_tym_samym_kluczem_to_ta_sama_firma_i_jeden_mail(client, klocki):
    a, b = zaloz(client, klocki), zaloz(client, klocki)
    assert (a.status_code, a.json()) == (b.status_code, b.json())
    assert Firma.objects.count() == 1 and len(mail.outbox) == 1
    assert ustaw_haslo(client, link()).status_code == 302  # powtórzenie nie zepsuło wysłanego linku
    assert zaloz(client, klocki).json() == a.json() and len(mail.outbox) == 1  # także po przyjęciu


def test_inny_klucz_to_druga_firma_a_pierwsza_zostaje(client, klocki):
    a, b = zaloz(client, klocki), zaloz(client, klocki, klucz="zapis-2", nazwa="Pokoje pod Lipą")
    assert a.json() != b.json() and Firma.objects.count() == 2


def test_ten_sam_klucz_z_innym_adresem_jest_odrzucany(client, klocki):
    zaloz(client, klocki)
    assert zaloz(client, klocki, email="obcy@x.pl").status_code == 409
    assert Firma.objects.count() == 1 and len(mail.outbox) == 1


def test_po_wygasnieciu_linku_ten_sam_klucz_daje_ten_sam_identyfikator_i_nowy_link(client, klocki):
    a = zaloz(client, klocki)
    Zaproszenie.objects.update(wazne_do=timezone.now() - timedelta(minutes=1))
    assert zaloz(client, klocki).json() == a.json()
    assert len(mail.outbox) == 2 and ustaw_haslo(client, link()).status_code == 302


def test_ponow_wysyla_nowy_link_a_stary_przestaje_dzialac(client, klocki):
    a = zaloz(client, klocki)
    assert zaloz(client, klocki, ponow=True).json() == a.json() and len(mail.outbox) == 2
    stary, nowy = link(0), link(1)
    ustaw_haslo(client, stary)
    assert not User.objects.exists()
    ustaw_haslo(client, nowy)
    assert User.objects.count() == 1
    assert zaloz(client, klocki, ponow=True).json() == a.json() and len(mail.outbox) == 2  # potwierdzona: nic nie wysyłamy


def test_blad_poczty_nie_zostawia_firmy_bez_linku(client, klocki, monkeypatch):
    from konto import poczta
    dziala = poczta.wyslij_rejestracje

    def pada(*a):
        raise OSError("serwer poczty nie odpowiada")
    monkeypatch.setattr(poczta, "wyslij_rejestracje", pada)
    assert zaloz(client, klocki).status_code == 503 and not Firma.objects.exists()
    monkeypatch.setattr(poczta, "wyslij_rejestracje", dziala)
    assert zaloz(client, klocki).status_code == 200 and len(mail.outbox) == 1


def test_rownolegle_zapisy_czekaja_zamiast_bledu():
    """8 naraz z tym samym kluczem dawało 500 „database is locked” (sprawdzone na żywym serwerze, 4 procesy)."""
    assert connection.settings_dict["OPTIONS"]["transaction_mode"] == "IMMEDIATE"


# ---------- istniejące konto ----------

def test_istniejace_konto_dolacza_dopiero_po_zalogowaniu_i_zachowuje_haslo(client, klocki):
    ala = User.objects.create_user("ala@gospoda.pl", "ala@gospoda.pl", "stare-haslo-ali-123")
    zaloz(client, klocki)
    ustaw_haslo(client, link())  # ktoś z linkiem, ale bez hasła do konta
    ala.refresh_from_db()
    assert ala.check_password("stare-haslo-ali-123") and not Czlonkostwo.objects.exists()
    client.force_login(ala)
    client.post(link())
    assert Czlonkostwo.objects.get(user=ala).wlasciciel


def test_odpowiedz_i_mail_nie_zdradzaja_czy_konto_istnieje(client, klocki):
    User.objects.create_user("stara@x.pl", "stara@x.pl", HASLO)
    odp = [zaloz(client, klocki, klucz=e, email=e) for e in ("stara@x.pl", "nowa@x.pl")]
    assert [r.status_code for r in odp] == [200, 200] and [list(r.json()) for r in odp] == [["id"], ["id"]]
    tresci = [re.sub(r"/zaproszenie/\S+", "", m.body) for m in mail.outbox]
    assert tresci[0] == tresci[1]


# ---------- współżycie z publiczną rejestracją ----------

def test_publiczny_formularz_nie_kasuje_firmy_z_api(client, klocki, settings):
    settings.REJESTRACJA_WLACZONA = True
    a = zaloz(client, klocki)
    client.post("/rejestracja/", json.dumps({"nazwa": "Podszywacz", "imie": "X", "email": "ala@gospoda.pl", "produkt": "klocki"}),
                content_type="application/json")
    assert Firma.objects.filter(pk=a.json()["id"]).exists()


def test_limity_oczekujacych_sa_osobne(client, klocki, settings):
    settings.REJESTRACJA_WLACZONA, settings.REJESTRACJA_MAX_OCZEKUJACYCH = True, 1
    assert zaloz(client, klocki).status_code == 200
    assert zaloz(client, klocki, klucz="zapis-2", email="b@x.pl").status_code == 429
    assert zaloz(client, klocki).status_code == 200  # powtórzenie działa mimo pełnej kolejki
    client.post("/rejestracja/", json.dumps({"nazwa": "Hotel", "imie": "X", "email": "c@x.pl", "produkt": "kalendarz"}),
                content_type="application/json")
    assert Firma.objects.filter(nazwa="Hotel").exists()


# ---------- token i limity ----------

@pytest.mark.parametrize("t", [None, "", "zmyslony"])
def test_brak_lub_zly_token(client, klocki, t):
    assert zaloz(client, t).status_code == 401 and not Firma.objects.exists() and not mail.outbox


def test_wygasly_token(client, klocki):
    from oauth2_provider.models import get_access_token_model
    get_access_token_model().objects.update(expires=timezone.now() - timedelta(minutes=1))
    assert zaloz(client, klocki).status_code == 401 and not Firma.objects.exists()


def test_token_bez_zakresu_api(client, klocki):
    from oauth2_provider.models import get_access_token_model
    get_access_token_model().objects.update(scope="openid")
    assert zaloz(client, klocki).status_code == 403 and not Firma.objects.exists()


def test_klient_spoza_listy(client, klocki):
    _, grafik = nowy_klient(client, "grafik")
    assert zaloz(client, grafik).status_code == 403 and not Firma.objects.exists()


def test_pusta_lista_wylacza_funkcje(client, klocki, settings):
    settings.API_FIRMY_KLIENCI = {}
    assert zaloz(client, klocki).status_code == 403 and not Firma.objects.exists()


def test_produkt_wynika_z_tokenu_a_nie_z_tresci(client, klocki):
    zaloz(client, klocki, produkt="kalendarz", rola="kierownik")
    assert Zaproszenie.objects.get().dostepy == {"klocki": "wlasciciel"}


def test_limit_na_adres(client, klocki, settings):
    settings.API_FIRMY_NA_ADRES = 2
    kody = [zaloz(client, klocki, klucz=f"k{i}").status_code for i in range(3)]
    assert kody == [200, 200, 429] and len(mail.outbox) == 2
    assert zaloz(client, klocki, klucz="inny", email="b@x.pl").status_code == 200


def test_limit_na_klienta(client, klocki, settings):
    settings.API_FIRMY_NA_GODZINE = 2
    kody = [zaloz(client, klocki, klucz=f"k{i}", email=f"a{i}@x.pl").status_code for i in range(3)]
    assert kody == [200, 200, 429] and Firma.objects.count() == 2


def test_limit_mija_mimo_ciaglego_ruchu(client, klocki, settings, monkeypatch):
    from konto import api
    settings.API_FIRMY_NA_GODZINE = 1
    teraz = [1_800_000_000]
    monkeypatch.setattr(api.time, "time", lambda: teraz[0])
    assert zaloz(client, klocki, klucz="a").status_code == 200
    assert zaloz(client, klocki, klucz="b").status_code == 429
    teraz[0] += 3600
    assert zaloz(client, klocki, klucz="b").status_code == 200


def test_licznik_w_bazie_zyje_cala_godzine(client, klocki, settings):
    """Produkcja trzyma liczniki w tabeli; cache.incr skracałby tam ważność do domyślnych 5 minut."""
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "cache_test"}}
    call_command("createcachetable")
    zaloz(client, klocki)
    zaloz(client, klocki)
    with connection.cursor() as c:
        c.execute("SELECT MIN(expires) FROM cache_test")
        wygasa = datetime.fromisoformat(str(c.fetchone()[0])).replace(tzinfo=UTC)
    assert wygasa > timezone.now() + timedelta(minutes=55)


# ---------- złe dane ----------

@pytest.mark.parametrize("zle", [
    {"nazwa": "  "}, {"nazwa": ...}, {"email": "nie-mail"}, {"email": None}, {"klucz": ""}, {"klucz": "  "}, {"klucz": ...},
    {"klucz": "x" * 201}, {"klucz": 7}, {"nazwa": ["a"]}, {"imie": {"a": 1}}, {"imie": " "}])
def test_zle_dane(client, klocki, zle):
    r = zaloz(client, klocki, **zle)
    assert r.status_code == 400 and r.json()["blad"] and not Firma.objects.exists() and not mail.outbox


@pytest.mark.parametrize("tresc", ["", "nie-json", "[]", "null", b"\xff", '{"klucz": "\\ud800"}', "[" * 100_000])
def test_tresc_ktora_nie_jest_obiektem_json(client, klocki, tresc):
    r = client.post("/api/firmy/", tresc, content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {klocki}")
    assert r.status_code == 400


def test_tylko_post(client, klocki):
    assert client.get("/api/firmy/", HTTP_AUTHORIZATION=f"Bearer {klocki}").status_code == 405


def test_nazwa_z_nowa_linia_nie_psuje_tematu_maila(client, klocki):
    assert zaloz(client, klocki, nazwa="Gospoda\r\nBcc: x@x.pl").status_code == 200
    assert "\n" not in mail.outbox[0].subject


@hset(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(kroki=st.lists(st.tuples(st.sampled_from("abc"), st.booleans()), max_size=8))
def test_prawo_tyle_firm_ile_kluczy(client, klocki, settings, kroki):
    """Dowolna kolejność powtórzeń: jeden klucz = jedna firma i zawsze ten sam identyfikator."""
    settings.API_FIRMY_NA_ADRES = settings.API_FIRMY_NA_GODZINE = 10_000
    Firma.objects.all().delete()
    ids = {}
    for klucz, ponow in kroki:
        r = zaloz(client, klocki, klucz=klucz, ponow=ponow)
        assert r.status_code == 200 and ids.setdefault(klucz, r.json()["id"]) == r.json()["id"]
    assert {str(p) for p in Firma.objects.values_list("pk", flat=True)} == set(ids.values()) and len(set(ids.values())) == len(ids)
    assert Zaproszenie.objects.count() == len(ids)


# ---------- role ----------

def test_wlasciciel_zaprasza_redaktora(client, klocki):
    zaloz(client, klocki)
    ustaw_haslo(client, link())
    firma = Firma.objects.get()
    client.post(f"/firma/{firma.pk}/zapros/", json.dumps({"email": "ola@x.pl", "imie": "Ola", "dostepy": {"klocki": "redaktor"}}),
                content_type="application/json")
    client.logout()
    ustaw_haslo(client, link())
    (f,) = uslugi.firmy_do_claimu(User.objects.get(username="ola@x.pl"))
    assert f["produkty"] == {"klocki": "redaktor"} and not f["wlasciciel"]
