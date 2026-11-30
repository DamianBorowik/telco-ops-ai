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