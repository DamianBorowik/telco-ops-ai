# TelcoOps AI 2.0 – System Wsparcia Projektowego FTTH (LLM + RAG + GIS)
![CI Pytest](https://github.com/DamianBorowik/telco-ops-ai/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-REST%20API-009688?logo=fastapi&logoColor=white)
![Gemini](https://img.shields.io/badge/Google%20Gemini-3.5%20Flash%20Lite-4285F4?logo=google&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Ready-2496ED?logo=docker&logoColor=white)

Aplikacja full-stack automatyzująca obieg dokumentacji terenowej, wyszukiwanie norm technicznych oraz raportowanie postępu prac w projektach budowy sieci światłowodowych (FTTH).

## Kluczowe funkcje
* **Integracja na żywo z BTSearch API v2 & UKE:** Interaktywna mapa stacji bazowych (Orange, T-Mobile, Play, Plus) z klastrowaniem `Leaflet.markercluster`, pobieraniem stacji dla widocznego obszaru (`bbox`), synchronizacją całych województw (KMZ) oraz wyszukiwaniem stacji w promieniu przez Agenta AI.
* **Pełny CRUD i raportowanie dzienne:** Zmiana statusów prac w czasie rzeczywistym (`PATCH /api/raporty/{id}`), automatyczny generator raportu dziennego dla kierownika projektu oraz pipeline CI w **GitHub Actions**.
* **Ekstrakcja danych z dokumentów (Structured Outputs):** Przetwarzanie luźnych notatek terenowych, plików PDF oraz paczek CSV (batch) do ustrukturyzowanego schematu Pydantic/JSON z użyciem Google Gemini API (`gemini-3.5-flash-lite`).
* **Geokodowanie i eksport GIS:** Automatyczna zamiana adresów na współrzędne WGS84 przez OpenStreetMap (Nominatim), wizualizacja na interaktywnej mapie **Leaflet.js** oraz eksport warstwy `.geojson` (gotowej dla **QGIS**) i raportów `.csv`.
* **Baza wiedzy RAG z deduplikacją SHA-256:** Indeksowanie procedur i norm (PDF/TXT), generowanie 768-wymiarowych embeddingów (`gemini-embedding-001`), wyszukiwanie semantyczne (Cosine Similarity z progiem odcięcia 0.45) i cytowanie źródeł.
* **Agent AI (Function Calling):** Łączy zapytania do relacyjnej bazy SQLite z wyszukiwaniem wektorowym RAG w jednym złożonym poleceniu użytkownika.
* **Gotowość produkcyjna:** Dokumentacja OpenAPI/Swagger (`/docs`), testy jednostkowe i integracyjne (`pytest`), schemat migracji do **PostgreSQL + PostGIS (EPSG:2180) + pgvector** (`postgis_schema.sql`) oraz konfiguracja **Docker**.

## Architektura

```text
[Przeglądarka: HTML5 / Vanilla JS + Leaflet.js + Chart.js]
                        │ REST API (JSON / GeoJSON / CSV)
                        ▼
              [FastAPI Backend (api.py)]
          ┌─────────────┼─────────────┐
          ▼             ▼             ▼
    [ai_engine.py] [database.py] [gis_tools.py]
     Gemini LLM +     SQLite      OpenStreetMap
     Embeddings     (SQL + RAG)   Nominatim / GeoJSON
```

## Podgląd działania

### Analityka operacyjna i mapa GIS
![Dashboard GIS](docs/dashboard_gis.png)

### Agent AI (SQL + RAG)
![Agent AI](docs/agent_ai.png)

## Stack technologiczny
* **Backend:** Python, FastAPI, Uvicorn, Pydantic, HTTPX, PyPDF
* **AI / RAG:** Google GenAI SDK (`gemini-3.5-flash-lite`, `gemini-embedding-001`), NumPy (Cosine Similarity), Function Calling
* **Dane i GIS:** SQLite (SQL `GROUP BY`), OpenStreetMap Nominatim, GeoJSON, schemat migracji PostGIS (`postgis_schema.sql`)
* **Frontend:** HTML5, CSS3, Vanilla JavaScript, Leaflet.js, Chart.js
* **Jakość i DevOps:** Pytest, Docker, Docker Compose

## Uruchomienie lokalne

```bash
git clone [https://github.com/DamianBorowik/telco-ops-ai.git](https://github.com/DamianBorowik/telco-ops-ai.git)
cd telco-ops-ai

python -m venv venv
# Windows (PowerShell):
.\venv\Scripts\Activate.ps1
# Linux / macOS:
# source venv/bin/activate

python -m pip install -r requirements.txt
```

Skopiuj plik `.env.example` do `.env` i uzupełnij własny klucz API:
```env
GEMINI_API_KEY=twoj_klucz_z_google_ai_studio
GEMINI_MODEL=gemini-3.5-flash-lite
```

Uruchom serwer aplikacji:
```bash
python -m uvicorn api:app --reload --port 8888
```
* **Aplikacja webowa:** `http://127.0.0.1:8888`
* **Dokumentacja Swagger UI:** `http://127.0.0.1:8888/docs`

### Uruchomienie przez Docker
```bash
docker compose up --build
```

### Testy automatyczne
```bash
python -m pytest -v
```