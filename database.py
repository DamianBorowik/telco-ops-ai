import json
import os
import sqlite3


def _db_path() -> str:
    return os.getenv("DB_NAME", "telco_ops.db")


def init_db():
    with sqlite3.connect(_db_path()) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS raporty (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kod_projektu TEXT NOT NULL,
                kategoria_prac TEXT NOT NULL DEFAULT 'FTTH_KABEL',
                lokalizacja TEXT NOT NULL,
                lat REAL NOT NULL,
                lon REAL NOT NULL,
                geokodowanie_ok INTEGER NOT NULL DEFAULT 1,
                dlugosc_kabla_m REAL NOT NULL DEFAULT 0,
                typ_kabla TEXT NOT NULL DEFAULT 'NIE_DOTYCZY',
                urzadzenia_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL,
                wymaga_interwencji INTEGER NOT NULL,
                podsumowanie TEXT NOT NULL,
                surowy_tekst TEXT NOT NULL,
                utworzono TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Bezpieczna migracja dla istniejących baz telco_ops.db
        cols = {row[1] for row in conn.execute("PRAGMA table_info(raporty)").fetchall()}
        if "kategoria_prac" not in cols:
            conn.execute("ALTER TABLE raporty ADD COLUMN kategoria_prac TEXT NOT NULL DEFAULT 'FTTH_KABEL'")
        if "urzadzenia_json" not in cols:
            conn.execute("ALTER TABLE raporty ADD COLUMN urzadzenia_json TEXT NOT NULL DEFAULT '[]'")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS baza_wiedzy (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nazwa_pliku TEXT NOT NULL,
                file_hash TEXT NOT NULL,
                numer_fragmentu INTEGER NOT NULL,
                tresc TEXT NOT NULL,
                embedding_json TEXT NOT NULL
            )
        """)


def zapisz_raport(dane: dict, surowy_tekst: str) -> int:
    urzadzenia = dane.get("urzadzenia") or []
    urzadzenia_json = json.dumps(urzadzenia, ensure_ascii=False)
    with sqlite3.connect(_db_path()) as conn:
        cursor = conn.execute(
            """
            INSERT INTO raporty (
                kod_projektu, kategoria_prac, lokalizacja, lat, lon, geokodowanie_ok,
                dlugosc_kabla_m, typ_kabla, urzadzenia_json, status, wymaga_interwencji,
                podsumowanie, surowy_tekst
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                dane["kod_projektu"],
                dane.get("kategoria_prac", "FTTH_KABEL"),
                dane["lokalizacja"],
                dane["lat"],
                dane["lon"],
                int(dane["geokodowanie_ok"]),
                float(dane.get("dlugosc_kabla_m", 0) or 0),
                dane.get("typ_kabla", "NIE_DOTYCZY"),
                urzadzenia_json,
                dane["status"],
                int(dane["wymaga_interwencji"]),
                dane["podsumowanie"],
                surowy_tekst,
            ),
        )
        return cursor.lastrowid


def pobierz_raporty(status: str | None = None) -> list[dict]:
    with sqlite3.connect(_db_path()) as conn:
        conn.row_factory = sqlite3.Row
        if status:
            rows = conn.execute(
                "SELECT * FROM raporty WHERE status = ? ORDER BY id DESC", (status,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM raporty ORDER BY id DESC").fetchall()
        wynik = []
        for row in rows:
            d = dict(row)
            try:
                d["urzadzenia"] = json.loads(d.get("urzadzenia_json") or "[]")
            except Exception:
                d["urzadzenia"] = []
            wynik.append(d)
        return wynik


def usun_raport(raport_id: int) -> bool:
    with sqlite3.connect(_db_path()) as conn:
        cursor = conn.execute("DELETE FROM raporty WHERE id = ?", (raport_id,))
        return cursor.rowcount > 0


def pobierz_statystyki_sql() -> list[dict]:
    with sqlite3.connect(_db_path()) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("""
            SELECT 
                status,
                COUNT(*) AS liczba_zadan,
                ROUND(SUM(dlugosc_kabla_m), 1) AS suma_metrow,
                SUM(CASE WHEN wymaga_interwencji = 1 THEN 1 ELSE 0 END) AS blokady
            FROM raporty
            GROUP BY status
            ORDER BY suma_metrow DESC
        """).fetchall()
        return [dict(row) for row in rows]


def czy_plik_zaindeksowany(file_hash: str) -> bool:
    with sqlite3.connect(_db_path()) as conn:
        row = conn.execute(
            "SELECT 1 FROM baza_wiedzy WHERE file_hash = ? LIMIT 1", (file_hash,)
        ).fetchone()
        return row is not None


def zapisz_fragment_wiedzy(
    nazwa_pliku: str, file_hash: str, nr: int, tresc: str, wektor: list[float]
):
    with sqlite3.connect(_db_path()) as conn:
        conn.execute(
            """
            INSERT INTO baza_wiedzy (nazwa_pliku, file_hash, numer_fragmentu, tresc, embedding_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (nazwa_pliku, file_hash, nr, tresc, json.dumps(wektor)),
        )


def pobierz_wszystkie_fragmenty() -> list[dict]:
    with sqlite3.connect(_db_path()) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM baza_wiedzy").fetchall()
        wynik = []
        for row in rows:
            item = dict(row)
            item["wektor"] = json.loads(item["embedding_json"])
            wynik.append(item)
        return wynik


def pobierz_status_bazy_wiedzy() -> dict:
    with sqlite3.connect(_db_path()) as conn:
        liczba = conn.execute("SELECT COUNT(*) FROM baza_wiedzy").fetchone()[0]
        pliki = [
            row[0]
            for row in conn.execute("SELECT DISTINCT nazwa_pliku FROM baza_wiedzy").fetchall()
        ]
        return {"liczba_fragmentow": liczba, "pliki": pliki}


def wyczysc_baze_wiedzy():
    with sqlite3.connect(_db_path()) as conn:
        conn.execute("DELETE FROM baza_wiedzy")

def aktualizuj_status_raportu(
    raport_id: int,
    status: str,
    wymaga_interwencji: bool | None = None,
) -> bool:
    import sqlite3

    with sqlite3.connect(_db_path()) as conn:
        if wymaga_interwencji is None:
            cur = conn.execute(
                "UPDATE raporty SET status = ? WHERE id = ?",
                (status, raport_id),
            )
        else:
            cur = conn.execute(
                "UPDATE raporty SET status = ?, wymaga_interwencji = ? WHERE id = ?",
                (status, int(wymaga_interwencji), raport_id),
            )
        return cur.rowcount > 0
