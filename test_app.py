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