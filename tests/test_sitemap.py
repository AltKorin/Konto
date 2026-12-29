"""sitemap.xml: publiczne wejścia do Konta (panel jest za logowaniem)."""


def test_sitemap_ma_publiczne_wejscia(client):
    r = client.get("/sitemap.xml")
    assert r.status_code == 200
    assert r["Content-Type"].startswith("application/xml")
    tresc = r.content.decode()
    assert "https://konto.sudomie.pl/logowanie/</loc>" in tresc
    assert "https://konto.sudomie.pl/rejestracja/</loc>" in tresc


def test_robots_wskazuje_sitemape(client):
    r = client.get("/robots.txt")
    assert r.status_code == 200
    assert r["Content-Type"].startswith("text/plain")
    assert "Sitemap: https://konto.sudomie.pl/sitemap.xml" in r.content.decode()
