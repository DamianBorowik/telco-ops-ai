import pytest
from fastapi.testclient import TestClient
from ai_engine import podziel_na_fragmenty, podobienstwo_kosinusowe
from api import app
from database import (
    czy_plik_zaindeksowany,
    init_db,
    pobierz_raporty,
    pobierz_statystyki_sql,
    usun_raport,
    zapisz_fragment_wiedzy,
    zapisz_raport,
)
from gis_tools import dystans_haversine_m, zbuduj_geojson


@pytest.fixture
def test_db(tmp_path, monkeypatch):
    db_file = tmp_path / "test_telco.db"
    monkeypatch.setenv("DB_NAME", str(db_file))
    init_db()
    return db_file


def test_haversine_distance():
    assert dystans_haversine_m(52.2297, 21.0122, 52.2297, 21.0122) == 0.0
    # Odległość Warszawa Centrum -> Targówek (~6-7 km)
    dist = dystans_haversine_m(52.2297, 21.0122, 52.2869, 21.0531)
    assert 6000 < dist < 7500


def test_geojson_coordinates_order():
    raporty = [{
        "id": 1,
        "kod_projektu": "WAW-01",
        "lokalizacja": "ul. Kondratowicza, Warszawa",
        "lat": 52.2901,
        "lon": 21.0455,
        "geokodowanie_ok": 1,
        "dlugosc_kabla_m": 300.0,
        "typ_kabla": "48J",
        "status": "W_TOKU",
        "wymaga_interwencji": 0,
        "podsumowanie": "Test",
    }]
    geo = zbuduj_geojson(raporty)
    assert geo["type"] == "FeatureCollection"
    assert len(geo["features"]) == 1
    # Standard GeoJSON wymaga kolejności [longitude, latitude]
    assert geo["features"][0]["geometry"]["coordinates"] == [21.0455, 52.2901]


def test_chunking_and_cosine_similarity():
    assert podziel_na_fragmenty("   ") == []
    chunks = podziel_na_fragmenty("A" * 1100, rozmiar=600, zakladka=100)
    assert len(chunks) == 3

    assert round(podobienstwo_kosinusowe([1, 0], [1, 0]), 4) == 1.0
    assert round(podobienstwo_kosinusowe([1, 0], [0, 1]), 4) == 0.0
    assert podobienstwo_kosinusowe([0, 0], [1, 1]) == 0.0


def test_database_crud_and_sql_stats(test_db):
    rekord = {
        "kod_projektu": "TAR-01",
        "lokalizacja": "Warszawa",
        "lat": 52.29,
        "lon": 21.05,
        "geokodowanie_ok": True,
        "dlugosc_kabla_m": 250.0,
        "typ_kabla": "24J",
        "status": "WSTRZYMANY",
        "wymaga_interwencji": True,
        "podsumowanie": "Brak zgody właściciela",
    }
    new_id = zapisz_raport(rekord, "Surowa notatka")
    assert new_id == 1
    assert len(pobierz_raporty(status="WSTRZYMANY")) == 1

    stats = pobierz_statystyki_sql()
    assert stats[0]["suma_metrow"] == 250.0
    assert stats[0]["blokady"] == 1

    assert usun_raport(new_id) is True
    assert usun_raport(999) is False


def test_rag_hash_deduplication(test_db):
    assert czy_plik_zaindeksowany("abc123hash") is False
    zapisz_fragment_wiedzy("norma.txt", "abc123hash", 1, "Treść normy", [0.1, 0.2])
    assert czy_plik_zaindeksowany("abc123hash") is True


def test_api_endpoints(test_db):
    client = TestClient(app)

    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_empty = client.post("/api/analizuj", json={"tresc": "   "})
    assert r_empty.status_code == 400

    r_geo = client.get("/api/mapa.geojson")
    assert r_geo.status_code == 200
    assert r_geo.json()["type"] == "FeatureCollection"

    r_csv = client.get("/api/raporty.csv")
    assert r_csv.status_code == 200
    assert "kod_projektu" in r_csv.text

    r_del = client.delete("/api/raporty/9999")
    assert r_del.status_code == 404


def test_bts_parsers_and_radius(tmp_path, monkeypatch):
    import bts_tools

    monkeypatch.setenv("DB_NAME", str(tmp_path / "test_bts.db"))
    bts_tools.init_bts_db()

    lat = bts_tools.parsuj_wspolrzedna("52N1347")
    lon = bts_tools.parsuj_wspolrzedna("21E0044")
    assert lat is not None and 52.22 < lat < 52.24
    assert lon is not None and 21.01 < lon < 21.02

    csv_data = (
        "Operator;Technologia;Pasma;Lokalizacja;Miasto;Szerokość;Długość\n"
        "P4 (Play);5G LTE;3500 2600;ul. Kondratowicza 25;Warszawa;52N1730;21E0246\n"
    ).encode("utf-8")
    assert bts_tools.importuj_bts_csv(csv_data) == 1

    kml_data = b"""<?xml version="1.0" encoding="UTF-8"?>
    <kml xmlns="http://www.opengis.net/kml/2.2">
      <Document><Folder><name>Orange 5G 3500</name>
        <Placemark>
          <name>WAW-OR-999</name>
          <description>Warszawa, ul. Trocka 10 LTE 2100</description>
          <Point><coordinates>21.0558,52.2756,0</coordinates></Point>
        </Placemark>
      </Folder></Document>
    </kml>"""
    assert bts_tools.importuj_bts_kmz_lub_kml(kml_data, "test.kml") == 1

    stacje = bts_tools.znajdz_bts_w_promieniu(52.2917, 21.0461, promien_m=3000)
    assert len(stacje) == 2
    assert stacje[0]["operator"] == "Play"


def test_patch_raport_status_and_bts_geojson(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import api
    import bts_tools
    import database

    db_file = str(tmp_path / "test_api_v2.db")
    monkeypatch.setenv("DB_NAME", db_file)
    for attr in ("DB_NAME", "DB_PATH", "DB_FILE", "DATABASE_PATH"):
        if hasattr(database, attr):
            monkeypatch.setattr(database, attr, db_file)
    database.init_db()
    bts_tools.init_bts_db()

    client = TestClient(api.app)

    assert client.post("/api/bts/demo").status_code == 200
    geo = client.get("/api/bts.geojson?operator=Orange").json()
    assert geo["type"] == "FeatureCollection"
    assert len(geo["features"]) >= 1
    assert all(f["properties"]["operator"] == "Orange" for f in geo["features"])

    res_404 = client.patch("/api/raporty/999999", json={"status": "ZAKONCZONY"})
    assert res_404.status_code == 404
