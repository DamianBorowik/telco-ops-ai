from typing import Literal
from pydantic import BaseModel
from ai_engine import generuj_raport_dzienny
from database import aktualizuj_status_raportu
from bts_tools import (
    importuj_bts_csv,
    importuj_bts_kmz_lub_kml,
    init_bts_db,
    pobierz_stacje_bts,
    statystyki_bts,
    wyczysc_bts,
    zaladuj_bts_demo,
    zbuduj_bts_geojson,
    znajdz_bts_w_promieniu,
)
from bts_tools import (
    importuj_bts_csv,
    importuj_bts_kmz_lub_kml,
    init_bts_db,
    pobierz_regiony_btsearch,
    pobierz_stacje_bts,
    statystyki_bts,
    synchronizuj_btsearch_bbox,
    synchronizuj_btsearch_region,
    wyczysc_bts,
    zaladuj_bts_demo,
    zbuduj_bts_geojson,
    znajdz_bts_w_promieniu,
)
import csv
import hashlib
import io
import time
from pathlib import Path
from fastapi.responses import FileResponse, Response
from fastapi import FastAPI, File, HTTPException, UploadFile
from pydantic import BaseModel
from ai_engine import (
    odpowiedz_rag,
    parsuj_dokument,
    pobierz_embedding,
    podziel_na_fragmenty,
    wyciagnij_tekst_z_pdf,
    wyszukaj_w_bazie,
    zapytaj_agenta,
)
from database import (
    czy_plik_zaindeksowany,
    init_db,
    pobierz_raporty,
    pobierz_statystyki_sql,
    pobierz_status_bazy_wiedzy,
    pobierz_wszystkie_fragmenty,
    usun_raport,
    wyczysc_baze_wiedzy,
    zapisz_fragment_wiedzy,
    zapisz_raport,
)
from gis_tools import geokoduj_adres, zbuduj_geojson

app = FastAPI(title="TelcoOps AI REST API", version="2.0.0")
init_db()


class TekstWejsciowy(BaseModel):
    tresc: str


def _przetworz_i_zapisz_tekst(tekst: str) -> dict:
    dane = parsuj_dokument(tekst)
    lat, lon, geo_ok = geokoduj_adres(dane["lokalizacja"])
    dane["lat"] = lat
    dane["lon"] = lon
    dane["geokodowanie_ok"] = geo_ok
    rekord_id = zapisz_raport(dane, tekst)
    return {"id": rekord_id, "dane": dane}


@app.get("/health")
def healthcheck():
    return {"status": "ok", "version": "2.0.0"}


@app.post("/api/analizuj")
def api_analizuj(dane: TekstWejsciowy):
    if not dane.tresc.strip():
        raise HTTPException(status_code=400, detail="Pusta treść notatki.")
    try:
        return _przetworz_i_zapisz_tekst(dane.tresc)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Błąd analizy: {e}")


@app.post("/api/analizuj-pdf")
async def api_analizuj_pdf(file: UploadFile = File(...)):
    bajty = await file.read()
    tekst = wyciagnij_tekst_z_pdf(bajty)
    if not tekst:
        raise HTTPException(status_code=400, detail="Nie udało się odczytać tekstu z PDF.")
    return _przetworz_i_zapisz_tekst(tekst)


@app.post("/api/analizuj-csv")
async def api_analizuj_csv(file: UploadFile = File(...)):
    """Przetwarzanie wsadowe (batch): wczytuje plik CSV z kolumną 'notatka'."""
    tresc = (await file.read()).decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(tresc))
    if not reader.fieldnames or "notatka" not in reader.fieldnames:
        raise HTTPException(status_code=400, detail="Plik CSV musi mieć kolumnę 'notatka'.")

    zapisane = []
    for wiersz in reader:
        tekst = (wiersz.get("notatka") or "").strip()
        if tekst:
            zapisane.append(_przetworz_i_zapisz_tekst(tekst))
            time.sleep(1.0)
    return {"przetworzono": len(zapisane), "rekordy": zapisane}


@app.get("/api/raporty")
def api_raporty(status: str | None = None):
    return pobierz_raporty(status=status)


@app.delete("/api/raporty/{raport_id}")
def api_usun_raport(raport_id: int):
    if not usun_raport(raport_id):
        raise HTTPException(status_code=404, detail="Nie znaleziono raportu.")
    return {"usunieto_id": raport_id}


@app.get("/api/statystyki")
def api_statystyki():
    return pobierz_statystyki_sql()


@app.get("/api/mapa.geojson")
def api_geojson():
    return zbuduj_geojson(pobierz_raporty())


@app.post("/api/rag/indeksuj")
async def api_rag_indeksuj(file: UploadFile = File(...)):
    bajty = await file.read()
    file_hash = hashlib.sha256(bajty).hexdigest()
    nazwa = file.filename or "dokument.txt"

    if czy_plik_zaindeksowany(file_hash):
        return {"status": "duplikat", "komunikat": f"Plik {nazwa} jest już w bazie wiedzy."}

    if nazwa.lower().endswith(".pdf"):
        surowy = wyciagnij_tekst_z_pdf(bajty)
    else:
        surowy = bajty.decode("utf-8-sig")

    fragmenty = podziel_na_fragmenty(surowy)
    for idx, frag in enumerate(fragmenty, start=1):
        wektor = pobierz_embedding(frag)
        zapisz_fragment_wiedzy(nazwa, file_hash, idx, frag, wektor)

    return {"status": "zaindeksowano", "plik": nazwa, "fragmenty": len(fragmenty)}


@app.get("/api/rag/status")
def api_rag_status():
    return pobierz_status_bazy_wiedzy()


@app.delete("/api/rag")
def api_rag_wyczysc():
    wyczysc_baze_wiedzy()
    return {"status": "wyczyszczono"}


@app.post("/api/rag/zapytaj")
def api_rag_zapytaj(dane: TekstWejsciowy):
    fragmenty = pobierz_wszystkie_fragmenty()
    trafienia = wyszukaj_w_bazie(dane.tresc, fragmenty)
    odpowiedz = odpowiedz_rag(dane.tresc, trafienia)
    return {
        "odpowiedz": odpowiedz,
        "zrodla": [
            {
                "plik": t["nazwa_pliku"],
                "fragment": t["numer_fragmentu"],
                "podobienstwo": t["score"],
                "tresc": t["tresc"],
            }
            for t in trafienia
        ],
    }


@app.post("/api/agent/zapytaj")
def api_agent_zapytaj(dane: TekstWejsciowy):
    if not dane.tresc.strip():
        raise HTTPException(status_code=400, detail="Pytanie nie może być puste.")
    try:
        return zapytaj_agenta(dane.tresc)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Błąd agenta: {e}")
@app.get("/", include_in_schema=False)
def strona_glowna():
    return FileResponse(Path(__file__).parent / "index.html")


@app.get("/api/raporty.csv")
def api_raporty_csv():
    raporty = pobierz_raporty()
    buf = io.StringIO()
    pola = [
        "id", "kod_projektu", "lokalizacja", "lat", "lon", "geokodowanie_ok",
        "dlugosc_kabla_m", "typ_kabla", "status", "wymaga_interwencji", "podsumowanie",
    ]
    writer = csv.DictWriter(buf, fieldnames=pola, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(raporty)
    return Response(
        content=buf.getvalue().encode("utf-8-sig"),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=telco_raporty.csv"},
    )
init_bts_db()


class ZmianaStatusu(BaseModel):
    status: Literal["W_TOKU", "ZAKONCZONY", "WSTRZYMANY"]
    wymaga_interwencji: bool | None = None


@app.patch("/api/raporty/{raport_id}")
def api_aktualizuj_status(raport_id: int, dane: ZmianaStatusu):
    ok = aktualizuj_status_raportu(raport_id, dane.status, dane.wymaga_interwencji)
    if not ok:
        raise HTTPException(status_code=404, detail="Nie znaleziono raportu o podanym ID.")
    return {"id": raport_id, "status": dane.status, "zaktualizowano": True}


@app.post("/api/raport-dzienny")
def api_raport_dzienny():
    raporty = pobierz_raporty()
    statystyki = pobierz_statystyki_sql()
    tekst = generuj_raport_dzienny(raporty, statystyki)
    return {"raport": tekst, "liczba_zadan": len(raporty)}


@app.get("/api/bts.geojson")
def api_bts_geojson(operator: str | None = None, technologia: str | None = None, limit: int = 5000):
    stacje = pobierz_stacje_bts(operator=operator, technologia=technologia, limit=limit)
    return zbuduj_bts_geojson(stacje)


@app.get("/api/bts/statystyki")
def api_bts_statystyki():
    return statystyki_bts()


@app.post("/api/bts/demo")
def api_bts_demo():
    dodano = zaladuj_bts_demo()
    return {"status": "ok", "dodano": dodano}


@app.post("/api/bts/import")
async def api_bts_import(file: UploadFile = File(...)):
    zawartosc = await file.read()
    nazwa = (file.filename or "").lower()
    try:
        if nazwa.endswith((".kmz", ".kml")):
            dodano = importuj_bts_kmz_lub_kml(zawartosc, nazwa)
        elif nazwa.endswith(".csv"):
            dodano = importuj_bts_csv(zawartosc)
        else:
            raise HTTPException(status_code=400, detail="Obsługiwane formaty BTS: .kmz, .kml (BTSearch) oraz .csv (UKE).")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Błąd parsowania pliku BTS: {e}")
    return {"status": "ok", "plik": file.filename, "zaimportowano": dodano}


@app.delete("/api/bts")
def api_bts_wyczysc():
    wyczysc_bts()
    return {"status": "ok"}


@app.get("/api/bts/w-promieniu")
def api_bts_w_promieniu(lat: float, lon: float, promien_m: float = 3000.0, operator: str | None = None):
    return znajdz_bts_w_promieniu(lat, lon, promien_m=promien_m, operator=operator)
class BboxSync(BaseModel):
    min_lat: float
    min_lon: float
    max_lat: float
    max_lon: float
    limit: int = 500


@app.get("/api/bts/btsearch/regiony")
def api_btsearch_regiony():
    try:
        return {"regiony": pobierz_regiony_btsearch()}
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Błąd połączenia z BTSearch: {e}")


@app.post("/api/bts/btsearch/sync-bbox")
def api_btsearch_sync_bbox(dane: BboxSync):
    try:
        return synchronizuj_btsearch_bbox(
            dane.min_lat, dane.min_lon, dane.max_lat, dane.max_lon, limit=dane.limit
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Błąd synchronizacji z BTSearch API: {e}")


@app.post("/api/bts/btsearch/sync-region")
def api_btsearch_sync_region(region: str = "MAZ"):
    try:
        return synchronizuj_btsearch_region(region)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Błąd synchronizacji województwa z BTSearch: {e}")