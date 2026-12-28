# Wdrożenie Konta sudomie (Docker)

Konto to wspólne logowanie dla aplikacji rodziny: dostawca OIDC, firmy, role i zaproszenia. Potrzebujesz:
Docker Engine 24+ z Compose v2, 1 GB RAM, domeny i skrzynki nadawczej (SMTP) — bez poczty nie wyślesz zaproszeń
ani resetu hasła.

## 1. Przygotowanie

```sh
cp .env.example .env
python3 -c "import secrets;print(secrets.token_urlsafe(50))"   # DJANGO_SECRET_KEY
deploy/oidc-klucz.sh                                            # klucz podpisujący tokeny (RAZ, nie gub go!)
```

Uzupełnij `.env`: `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS` (z https) i dane SMTP (`EMAIL_*`).
Klucz z `deploy/oidc/klucz.pem` jest jedynym sekretem, którego utrata wylogowuje wszystkich — trzymaj go w kopii.

## 2. Start

```sh
docker compose up -d --build
curl -fsS http://127.0.0.1:8097/zdrowie/     # "ok"
```

Bez HTTPS (pierwsze uruchomienie na laptopie) ustaw w `.env` `DJANGO_SSL_REDIRECT=0` i
`DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1`.

Kontener sam zrobi migracje, tabelę cache i wczyta rejestr produktów z `produkty.json`. Baza leży na wolumenie
`konto_data` (`/data`).

Pierwsze konto (właściciel instalacji):

```sh
docker compose exec app python manage.py createsuperuser
```

Formularz „Załóż konto firmy” (`/rejestracja/`) jest domyślnie wyłączony. Włącz, gdy chcesz, żeby firmy zakładały się
same: `REJESTRACJA_WLACZONA=1` w `.env` i restart. W przeciwnym razie firmy zakładasz w `/serwis/`.

## 3. Podłączenie aplikacji

Każdy produkt to jeden klient OIDC. Rejestrujesz go komendą (sekret wypisuje się raz):

```sh
docker compose exec app python manage.py klient_oidc kalendarz https://kalendarz.example.com/oidc/callback/ > klient.env
```

Wynik (`OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`) wklejasz do `.env` produktu razem z
`OIDC_ISSUER=https://twoja-domena/o`. Produkt sam zakłada lokalne konta przy pierwszym logowaniu i synchronizuje role.

Integracja serwer–serwer (bez użytkownika) to osobny klient API:

```sh
docker compose exec app python manage.py klient_api <nazwa-klienta>
```

### Zakładanie firmy przez produkt

Produkt z własnym formularzem zapisu może założyć firmę za klienta. Konto wysyła klientowi link do ustawienia hasła.

1. Utwórz klienta API (komenda wyżej) i wpisz go do `.env` Konta: `API_FIRMY_KLIENCI=<client_id>=<kod_produktu>`
   (kilka rozdziel przecinkami; puste = funkcja wyłączona). Uruchom kontener ponownie.
2. Produkt pobiera token (`POST /o/token/`, `grant_type=client_credentials&scope=api`) i woła publiczny adres Konta,
   bo z niego powstaje link w mailu:

```
POST /api/firmy/
Authorization: Bearer <token>
{"klucz": "<stały dla jednego zapisu, np. uuid>", "nazwa": "Gospoda", "imie": "Ala Lipska", "email": "ala@example.com"}
→ 200 {"id": "<uuid firmy>"}
```

- `"powrot": "https://klocki.sudomie.pl/strona/…/"` (nieobowiązkowe): tu klient trafia po ustawieniu hasła i po ponownym
  otwarciu linku z maila. Adres musi być pod `adres` tej aplikacji z `produkty.json`, inaczej 400.
- Ten sam `klucz` zawsze daje to samo `id` i nie wysyła drugiego maila. Po wygaśnięciu linku wysyła nowy.
- `"ponow": true` wysyła nowy link przed potwierdzeniem („nie dostałem maila”); poprzedni przestaje działać.
- Odpowiedź jest taka sama, gdy adres ma już konto. Ta osoba dołącza po zalogowaniu.
- Właściciel dostaje pierwszą rolę produktu z `produkty.json`.
- Firma nie ma członków, dopóki klient nie kliknie linku. Dostęp daje dopiero claim `firmy` po zalogowaniu.

| Kod | Znaczenie |
|---|---|
| 400 | złe dane, opis w `blad` |
| 401 / 403 | zły token / brak zakresu `api` albo aplikacja spoza `API_FIRMY_KLIENCI` |
| 409 | ten klucz był użyty z innym e-mailem |
| 429 | limit: `API_FIRMY_NA_GODZINE`, `API_FIRMY_NA_ADRES` albo `REJESTRACJA_MAX_OCZEKUJACYCH` |
| 503 | mail nie wyszedł; powtórz z tym samym kluczem |

## 4. HTTPS

Kontener słucha na `127.0.0.1:8097` (`HTTP_PORT`). Postaw przed nim reverse proxy (Caddy, nginx, Traefik)
przekazujące `Host`, `X-Forwarded-Proto: https` i `X-Forwarded-For` albo Cloudflare Tunnel
(`docker compose --profile tunnel up -d` z konfiguracją w `deploy/cloudflared/`). Bez nagłówka
`X-Forwarded-Proto` dostaniesz pętlę przekierowań — `DJANGO_SSL_REDIRECT=0` tylko na czas diagnozy.

HSTS ustawiasz `DJANGO_HSTS_SEKUNDY` (domyślnie 300 s). Podnoś do roku dopiero, gdy HTTPS działa bez problemów —
HSTS jest trudny do cofnięcia.

## 5. Poczta

Zaproszenia, potwierdzenia rejestracji i reset hasła idą przez SMTP z `.env`. Sprawdź wysyłkę na własny adres po
pierwszym zaproszeniu. `DEFAULT_FROM_EMAIL` powinien być adresem technicznym (np. `no-reply@`), a odpowiedzi kieruj
do skrzynki obsługi — Konto nie odbiera poczty.

## 6. Kopie zapasowe

```sh
deploy/backup.sh                                  # baza do deploy/backups/
crontab -e                                        # 25 3 * * * /sciezka/deploy/backup.sh
```

Do kopii dołóż `deploy/oidc/klucz.pem` i `.env` — bez klucza wszystkie tokeny i sesje produktów padają.

## 7. Aktualizacja

```sh
git pull && docker compose up -d --build
```

Migracje robią się przy starcie. Przed aktualizacją: kopia z sekcji 6.

## 8. Typowe problemy

| Objaw | Przyczyna |
|---|---|
| `ImproperlyConfigured: Produkcja wymaga OIDC_KLUCZ_PLIK` | brak klucza: uruchom `deploy/oidc-klucz.sh` i zrestartuj |
| produkty odsyłają „nieprawidłowy redirect_uri” | adres w kliencie OIDC musi być identyczny z tym w produkcie (z ukośnikiem na końcu) |
| zaproszenia nie dochodzą | złe dane SMTP albo nadawca odrzucany przez serwer pocztowy — sprawdź log kontenera |
| pętla przekierowań | proxy bez `X-Forwarded-Proto: https` |
| po zmianie klucza wszyscy wylogowani | oczekiwane: tokeny podpisane starym kluczem przestają być ważne |
