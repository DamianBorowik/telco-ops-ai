-- Produkcyjny schemat migracji z SQLite do PostgreSQL + PostGIS + pgvector
-- Gotowy pod integrację z QGIS oraz zapytania przestrzenne w układzie PUWG 1992 (EPSG:2180)

CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS raporty_terenowe (
    id SERIAL PRIMARY KEY,
    kod_projektu VARCHAR(64) NOT NULL,
    lokalizacja TEXT NOT NULL,
    -- Geometria w WGS84 (GPS / GeoJSON / Leaflet)
    geom_wgs84 GEOMETRY(Point, 4326) NOT NULL,
    -- Automatyczna transformacja do polskiego układu geodezyjnego PUWG 1992 (QGIS / PODGiK)
    geom_puwg92 GEOMETRY(Point, 2180) GENERATED ALWAYS AS (
        ST_Transform(geom_wgs84, 2180)
    ) STORED,
    geokodowanie_ok BOOLEAN NOT NULL DEFAULT TRUE,
    dlugosc_kabla_m NUMERIC(10, 2) NOT NULL CHECK (dlugosc_kabla_m >= 0),
    typ_kabla VARCHAR(64) NOT NULL,
    status VARCHAR(20) NOT NULL CHECK (status IN ('W_TOKU', 'ZAKONCZONY', 'WSTRZYMANY')),
    wymaga_interwencji BOOLEAN NOT NULL DEFAULT FALSE,
    podsumowanie TEXT NOT NULL,
    surowy_tekst TEXT NOT NULL,
    utworzono TIMESTAMPTZ DEFAULT NOW()
);

-- Indeks przestrzenny GiST przyspieszający zapytania buforowe i kolizyjne (ST_DWithin, ST_Intersects)
CREATE INDEX IF NOT EXISTS idx_raporty_geom_puwg92
    ON raporty_terenowe USING GIST (geom_puwg92);

-- Tabela bazy wiedzy RAG z natywnym typem wektorowym (768 wymiarów z gemini-embedding-001)
CREATE TABLE IF NOT EXISTS baza_wiedzy_rag (
    id SERIAL PRIMARY KEY,
    nazwa_pliku VARCHAR(255) NOT NULL,
    file_hash CHAR(64) NOT NULL,
    numer_fragmentu INT NOT NULL,
    tresc TEXT NOT NULL,
    embedding VECTOR(768) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_rag_embedding_hnsw
    ON baza_wiedzy_rag USING hnsw (embedding vector_cosine_ops);

-- Przykładowe zapytanie GIS: znajdź wszystkie wstrzymane zadania w promieniu 5 km od punktu bazowego
-- SELECT kod_projektu, lokalizacja,
--        ROUND(ST_Distance(geom_puwg92, ST_Transform(ST_SetSRID(ST_MakePoint(21.0122, 52.2297), 4326), 2180))) AS dystans_m
-- FROM raporty_terenowe
-- WHERE status = 'WSTRZYMANY'
--   AND ST_DWithin(geom_puwg92, ST_Transform(ST_SetSRID(ST_MakePoint(21.0122, 52.2297), 4326), 2180), 5000);