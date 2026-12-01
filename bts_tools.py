import csv
import io
import os
import re
import sqlite3
import zipfile
import xml.etree.ElementTree as ET
import httpx
from gis_tools import dystans_haversine_m

BTSEARCH_API_V2 = "https://btsearch.pl/api/v2"
BTSEARCH_API_V1 = "https://btsearch.pl/api/v1"
HTTP_HEADERS = {
    "User-Agent": "TelcoOps-AI/2.1 (+https://github.com/DamianBorowik/telco-ops-ai)",
    "Accept": "application/json",
}

_OPERATOR_CACHE: dict[int, str] = {}


def _db_path() -> str:
    return os.getenv("DB_NAME", "telco_ops.db")


def init_bts_db() -> None:
    with sqlite3.connect(_db_path()) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS stacje_bts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bts_id TEXT,
                operator TEXT NOT NULL,
                technologia TEXT NOT NULL,
                pasma TEXT,
                lokalizacja TEXT,
                miasto TEXT,
                lat REAL NOT NULL,
                lon REAL NOT NULL,
                zrodlo TEXT DEFAULT 'BTSEARCH'
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_bts_operator ON stacje_bts(operator)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_bts_coords ON stacje_bts(lat, lon)")
        try:
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_bts_unique
                ON stacje_bts(bts_id, operator, lat, lon)
                """
            )
        except sqlite3.IntegrityError:
            pass


def normalizuj_operatora(tekst: str) -> str:
    t = (tekst or "").lower()
    if any(k in t for k in ("orange", "ptk", "centertel", "opl")):
        return "Orange"
    if any(k in t for k in ("t-mobile", "tmobile", "t mobile", "tmpl", "ptc")):
        return "T-Mobile"
    if any(k in t for k in ("play", "p4")):
        return "Play"
    if any(k in t for k in ("plus", "polkomtel", "aero2", "mobyland")):
        return "Plus"
    if "networks" in t or "n!" in t:
        return "NetWorkS!"
    return "Inny"


def wykryj_technologie(tekst: str) -> str:
    t = (tekst or "").upper()
    techs = []
    if re.search(r"\b(5G|NR|NR_NSA|NR_SA|3500|3600|3700)\b", t):
        techs.append("5G")
    if re.search(r"\b(LTE|4G|2600|800)\b", t):
        techs.append("LTE")
    if re.search(r"\b(UMTS|3G|WCDMA)\b", t):
        techs.append("UMTS")
    if re.search(r"\b(GSM|2G|EGSM)\b", t):
        techs.append("GSM")
    return ", ".join(techs) if techs else "LTE"


def wykryj_pasma(tekst: str) -> str:
    pasma = sorted(
        set(re.findall(r"\b(700|800|900|1800|2100|2600|3500|3600)\b", tekst or "")),
        key=int,
        reverse=True,
    )
    return ", ".join(f"{p} MHz" for p in pasma) if pasma else "bd."


def parsuj_wspolrzedna(val: str) -> float | None:
    if val is None:
        return None
    s = str(val).strip().upper().replace(",", ".")
    if not s:
        return None

    m = re.match(r"^(\d{1,3})([NSEW])(\d{2})(\d{2}(?:\.\d+)?)$", s)
    if m:
        deg, hemi, mins, secs = int(m.group(1)), m.group(2), int(m.group(3)), float(m.group(4))
        dec = deg + mins / 60.0 + secs / 3600.0
        return -dec if hemi in ("S", "W") else dec

    m2 = re.match(r"^(\d{1,3})[°\s]+(\d{1,2})['\s]+(\d{1,2}(?:\.\d+)?)[\"\s]*([NSEW])$", s)
    if m2:
        deg, mins, secs, hemi = int(m2.group(1)), int(m2.group(2)), float(m2.group(3)), m2.group(4)
        dec = deg + mins / 60.0 + secs / 3600.0
        return -dec if hemi in ("S", "W") else dec

    try:
        return float(s)
    except ValueError:
        return None
    s = str(val).strip().upper().replace(",", ".")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        pass

    m = re.match(r"^(\d{1,3})([NSEW])(\d{2})(\d{2}(?:\.\d+)?)$", s)
    if m:
        deg, hemi, mins, secs = int(m.group(1)), m.group(2), int(m.group(3)), float(m.group(4))
        dec = deg + mins / 60.0 + secs / 3600.0
        return -dec if hemi in ("S", "W") else dec

    m2 = re.match(r"^(\d{1,3})[°\s]+(\d{1,2})['\s]+(\d{1,2}(?:\.\d+)?)[\"\s]*([NSEW])$", s)
    if m2:
        deg, mins, secs, hemi = int(m2.group(1)), int(m2.group(2)), float(m2.group(3)), m2.group(4)
        dec = deg + mins / 60.0 + secs / 3600.0
        return -dec if hemi in ("S", "W") else dec

    return None


def _zapisz_stacje_batch(rekordy: list[tuple]) -> int:
    init_bts_db()
    if not rekordy:
        return 0
    with sqlite3.connect(_db_path()) as conn:
        przed = conn.execute("SELECT COUNT(*) FROM stacje_bts").fetchone()[0]
        conn.executemany(
            """
            INSERT INTO stacje_bts
            (bts_id, operator, technologia, pasma, lokalizacja, miasto, lat, lon, zrodlo)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(bts_id, operator, lat, lon) DO UPDATE SET
                technologia = CASE
                    WHEN excluded.pasma != 'bd.' OR stacje_bts.pasma = 'bd.' THEN excluded.technologia
                    ELSE stacje_bts.technologia
                END,
                pasma = CASE
                    WHEN excluded.pasma != 'bd.' THEN excluded.pasma
                    ELSE stacje_bts.pasma
                END,
                lokalizacja = excluded.lokalizacja,
                miasto = excluded.miasto,
                zrodlo = excluded.zrodlo
            """,
            rekordy,
        )
        po = conn.execute("SELECT COUNT(*) FROM stacje_bts").fetchone()[0]
    return po - przed


def pobierz_operatorow_btsearch(client: httpx.Client | None = None) -> dict[int, str]:
    if _OPERATOR_CACHE:
        return _OPERATOR_CACHE
    fallback = {1: "Plus", 2: "Orange", 3: "Orange", 4: "Play", 5: "T-Mobile", 6: "Play", 8: "NetWorkS!"}
    close_client = client is None
    c = client or httpx.Client(timeout=15.0, headers=HTTP_HEADERS, follow_redirects=True)
    try:
        r = c.get(f"{BTSEARCH_API_V2}/operators", params={"countryCodes": "PL"})
        if r.status_code == 200:
            for op in r.json().get("data", []):
                op_id = op.get("id")
                nazwa = op.get("name") or op.get("shortCode") or ""
                if op_id is not None:
                    _OPERATOR_CACHE[int(op_id)] = normalizuj_operatora(nazwa)
    except Exception:
        pass
    finally:
        if close_client:
            c.close()
    return _OPERATOR_CACHE or fallback


def pobierz_regiony_btsearch() -> list[dict]:
    with httpx.Client(timeout=20.0, headers=HTTP_HEADERS, follow_redirects=True) as c:
        r = c.get(f"{BTSEARCH_API_V1}/kmz")
        r.raise_for_status()
        dane = r.json().get("data", [])

    regiony: dict[str, dict] = {}
    for item in dane:
        reg = item.get("region") or {}
        code = reg.get("code")
        if not code:
            continue
        is_all = item.get("source") == "all"
        prev = regiony.get(code)
        if prev is None or (is_all and prev.get("source") != "all"):
            regiony[code] = {
                "code": code,
                "region_id": reg.get("id"),
                "name": reg.get("name", code),
                "date": item.get("date"),
                "source": item.get("source"),
                "filename": item.get("filename"),
                "size": item.get("size"),
            }
    return sorted(regiony.values(), key=lambda x: x["name"])


def _pobierz_komorki_dla_stacji(
    client: httpx.Client,
    station_ids: list[int],
) -> dict[int, list[dict]]:
    unikalne = sorted({int(sid) for sid in station_ids if sid is not None})
    komorki_mapa: dict[int, list[dict]] = {}
    if not unikalne:
        return komorki_mapa

    for i in range(0, len(unikalne), 40):
        chunk = unikalne[i : i + 40]
        r = client.get(
            f"{BTSEARCH_API_V2}/cells",
            params={"stationIds": ",".join(str(x) for x in chunk), "include": "band", "limit": 1000},
        )
        if r.status_code != 200:
            params_list = [("stationIds", str(x)) for x in chunk] + [("include", "band"), ("limit", "1000")]
            r = client.get(f"{BTSEARCH_API_V2}/cells", params=params_list)
        if r.status_code != 200:
            continue
        for cell in r.json().get("data", []):
            sid = cell.get("stationId")
            if sid is not None:
                komorki_mapa.setdefault(int(sid), []).append(cell)
    return komorki_mapa


def _wyciagnij_rekordy_z_api_v2(
    stacje: list[dict],
    lokalizacje_mapa: dict[int, dict],
    op_map: dict[int, str],
    zrodlo: str = "BTSEARCH_API",
    komorki_mapa: dict[int, list[dict]] | None = None,
) -> list[tuple]:
    rat_map = {"nr": "5G", "5g": "5G", "lte": "LTE", "umts": "UMTS", "gsm": "GSM"}
    komorki_mapa = komorki_mapa or {}
    rekordy: list[tuple] = []

    for st in stacje:
        loc = st.get("location") or lokalizacje_mapa.get(st.get("locationId"))
        if not loc:
            continue
        lat = loc.get("latitude")
        lon = loc.get("longitude")
        if lat is None or lon is None:
            continue

        op_obj = st.get("operator")
        if isinstance(op_obj, dict):
            operator = normalizuj_operatora(op_obj.get("name") or op_obj.get("shortCode") or "")
        else:
            operator = op_map.get(st.get("operatorId"), "Inny")

        st_id = st.get("id")
        host_id = st.get("hostStationId")
        cells = list(st.get("cells") or [])
        if st_id in komorki_mapa:
            cells.extend(komorki_mapa[st_id])
        if not cells and host_id in komorki_mapa:
            cells.extend(komorki_mapa[host_id])

        tech_set: set[str] = set()
        pasma_mhz: set[int] = set()
        meta_parts = [str(st.get("status") or ""), str(st.get("notes") or "")]

        for cell in cells:
            if not isinstance(cell, dict):
                continue
            r_val = str(cell.get("rat") or "").lower().strip()
            if r_val in rat_map:
                tech_set.add(rat_map[r_val])
            band = cell.get("band")
            if isinstance(band, dict):
                b_rat = str(band.get("rat") or "").lower().strip()
                if b_rat in rat_map:
                    tech_set.add(rat_map[b_rat])
                mhz = band.get("labelMhz")
                if isinstance(mhz, (int, float)) and mhz > 0:
                    pasma_mhz.add(int(mhz))
                else:
                    meta_parts.append(str(band.get("name") or band.get("value") or ""))

        meta_txt = " ".join(meta_parts)
        tech_ordered = [t for t in ("5G", "LTE", "UMTS", "GSM") if t in tech_set]
        technologia = ", ".join(tech_ordered) if tech_ordered else wykryj_technologie(meta_txt)
        pasma = (
            ", ".join(f"{m} MHz" for m in sorted(pasma_mhz, reverse=True))
            if pasma_mhz
            else wykryj_pasma(meta_txt)
        )

        bts_id = str(st.get("siteId") or st.get("id") or "BTS")[:40]
        miasto = str(loc.get("city") or "")[:80]
        adres = str(loc.get("address") or "")
        lokalizacja = f"{miasto}, {adres}".strip(", ") if (miasto or adres) else f"Stacja {bts_id}"

        rekordy.append((
            bts_id,
            operator,
            technologia,
            pasma,
            lokalizacja[:180],
            miasto,
            round(float(lat), 6),
            round(float(lon), 6),
            zrodlo,
        ))
    return rekordy


def synchronizuj_btsearch_bbox(
    min_lat: float,
    min_lon: float,
    max_lat: float,
    max_lon: float,
    limit: int = 500,
) -> dict:
    """Pobiera na zywo stacje oraz ich komorki/pasma (5G/LTE/UMTS/GSM) z BTSearch API v2."""
    with httpx.Client(timeout=30.0, headers=HTTP_HEADERS, follow_redirects=True) as c:
        op_map = pobierz_operatorow_btsearch(c)
        bbox_warianty = [
            f"{min_lon:.5f},{min_lat:.5f},{max_lon:.5f},{max_lat:.5f}",
            f"{min_lat:.5f},{min_lon:.5f},{max_lat:.5f},{max_lon:.5f}",
        ]
        stacje: list[dict] = []
        lokalizacje_mapa: dict[int, dict] = {}
        uzyty_bbox = ""

        for bbox_str in bbox_warianty:
            r_loc = c.get(
                f"{BTSEARCH_API_V2}/locations",
                params={"bbox": bbox_str, "hasStations": "true", "limit": limit},
            )
            if r_loc.status_code in (403, 429):
                raise RuntimeError(f"BTSearch chwilowo ograniczył zapytania (HTTP {r_loc.status_code} - Cloudflare). Odczekaj kilka sekund i spróbuj ponownie.")
            if r_loc.status_code != 200:
                continue
            locs = r_loc.json().get("data", [])
            if not locs:
                continue

            uzyty_bbox = bbox_str
            lokalizacje_mapa = {l["id"]: l for l in locs if "id" in l}

            r_st = c.get(
                f"{BTSEARCH_API_V2}/stations",
                params={"bbox": bbox_str, "limit": limit},
            )
            if r_st.status_code == 200:
                stacje = r_st.json().get("data", [])
            break

        station_ids = []
        for st in stacje:
            if st.get("id") is not None:
                station_ids.append(st["id"])
            if st.get("hostStationId") is not None:
                station_ids.append(st["hostStationId"])
        komorki_mapa = _pobierz_komorki_dla_stacji(c, station_ids)

    rekordy = _wyciagnij_rekordy_z_api_v2(
        stacje, lokalizacje_mapa, op_map, zrodlo="BTSEARCH_API", komorki_mapa=komorki_mapa
    )
    dodano = _zapisz_stacje_batch(rekordy)
    return {
        "zrodlo": "btsearch.pl/api/v2",
        "bbox": uzyty_bbox,
        "pobrano_z_api": len(rekordy),
        "dodano_nowych": dodano,
    }


def synchronizuj_btsearch_region(kod_regionu: str = "MAZ", limit_api: int = 800) -> dict:
    """Pobiera aktualna paczke KMZ z BTSearch dla wojewodztwa (z fallbackiem do API v2 + pasma)."""
    kod = kod_regionu.strip().upper()
    regiony = pobierz_regiony_btsearch()
    wybrany = next((r for r in regiony if r["code"].upper() == kod), None)
    if not wybrany:
        raise ValueError(f"Nieznany kod wojewodztwa w BTSearch: {kod}")

    filename = wybrany["filename"]
    kmz_urls = [
        f"{BTSEARCH_API_V1}/kmz/{filename}",
        f"https://btsearch.pl/kmz/{filename}",
        f"{BTSEARCH_API_V1}/kmz/download/{filename}",
    ]

    with httpx.Client(timeout=45.0, headers=HTTP_HEADERS, follow_redirects=True) as c:
        for url in kmz_urls:
            try:
                r = c.get(url)
                if r.status_code == 200 and len(r.content) > 1000 and zipfile.is_zipfile(io.BytesIO(r.content)):
                    dodano = importuj_bts_kmz_lub_kml(r.content, filename)
                    return {
                        "zrodlo": f"BTSEARCH_KMZ ({filename})",
                        "region": wybrany["name"],
                        "dodano_nowych": dodano,
                    }
            except Exception:
                continue

        op_map = pobierz_operatorow_btsearch(c)
        reg_id = wybrany["region_id"]
        r_loc = c.get(
            f"{BTSEARCH_API_V2}/locations",
            params={"regionIds": reg_id, "hasStations": "true", "limit": limit_api},
        )
        r_st = c.get(
            f"{BTSEARCH_API_V2}/stations",
            params={"regionIds": reg_id, "limit": limit_api},
        )
        locs = r_loc.json().get("data", []) if r_loc.status_code == 200 else []
        stacje = r_st.json().get("data", []) if r_st.status_code == 200 else []
        lok_map = {l["id"]: l for l in locs if "id" in l}
        station_ids = [st["id"] for st in stacje if st.get("id") is not None] + [
            st["hostStationId"] for st in stacje if st.get("hostStationId") is not None
        ]
        komorki_mapa = _pobierz_komorki_dla_stacji(c, station_ids)
        rekordy = _wyciagnij_rekordy_z_api_v2(
            stacje, lok_map, op_map, zrodlo="BTSEARCH_API", komorki_mapa=komorki_mapa
        )
        dodano = _zapisz_stacje_batch(rekordy)
        return {
            "zrodlo": f"BTSEARCH_API_V2 (regionId={reg_id})",
            "region": wybrany["name"],
            "pobrano_z_api": len(rekordy),
            "dodano_nowych": dodano,
        }


def importuj_bts_kmz_lub_kml(zawartosc: bytes, nazwa_pliku: str) -> int:
    buf = io.BytesIO(zawartosc)
    if nazwa_pliku.lower().endswith(".kmz") or zipfile.is_zipfile(buf):
        buf.seek(0)
        with zipfile.ZipFile(buf, "r") as zf:
            kml_names = [n for n in zf.namelist() if n.lower().endswith(".kml")]
            if not kml_names:
                raise ValueError("Archiwum KMZ nie zawiera pliku KML.")
            kml_bytes = zf.read(kml_names[0])
    else:
        kml_bytes = zawartosc

    root = ET.fromstring(kml_bytes)
    rekordy: list[tuple] = []

    def _tag(el: ET.Element) -> str:
        return el.tag.split("}")[-1]

    def _walk(el: ET.Element, ctx: str) -> None:
        tag = _tag(el)
        if tag.lower() in ("kml", "folder", "document"):
            name_el = next((c for c in el if _tag(c) == "name"), None)
            new_ctx = f"{ctx} {name_el.text}" if (name_el is not None and name_el.text) else ctx
            for child in el:
                _walk(child, new_ctx)
            return

        if tag == "Placemark":
            name_el = next((c for c in el if _tag(c) == "name"), None)
            desc_el = next((c for c in el if _tag(c) == "description"), None)
            coords_el = next((c for c in el.iter() if _tag(c) == "coordinates"), None)
            if coords_el is None or not coords_el.text:
                return

            first_pair = coords_el.text.strip().split()[0].split(",")
            if len(first_pair) < 2:
                return
            try:
                lon = round(float(first_pair[0]), 6)
                lat = round(float(first_pair[1]), 6)
            except ValueError:
                return

            name = (name_el.text or "").strip() if name_el is not None else ""
            raw_desc = (desc_el.text or "") if desc_el is not None else ""
            clean_desc = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw_desc)).strip()
            full_text = f"{ctx} {name} {clean_desc}"

            rekordy.append((
                name[:40] or "BTS",
                normalizuj_operatora(full_text),
                wykryj_technologie(full_text),
                wykryj_pasma(full_text),
                (clean_desc[:180] or name or "Stacja bazowa"),
                "",
                lat,
                lon,
                "BTSEARCH_KMZ",
            ))

    _walk(root, "")
    return _zapisz_stacje_batch(rekordy)


def importuj_bts_csv(zawartosc: bytes) -> int:
    try:
        tekst = zawartosc.decode("utf-8-sig")
    except UnicodeDecodeError:
        tekst = zawartosc.decode("cp1250", errors="ignore")

    pierwsza_linia = tekst.splitlines()[0] if tekst.splitlines() else ""
    sep = ";" if pierwsza_linia.count(";") >= pierwsza_linia.count(",") else ","
    reader = csv.DictReader(io.StringIO(tekst), delimiter=sep)

    rekordy: list[tuple] = []
    for row in reader:
        low = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}

        def _pick(*keys: str) -> str:
            for k in keys:
                for col_name, col_val in low.items():
                    if k in col_name and col_val:
                        return col_val
            return ""

        lat = parsuj_wspolrzedna(_pick("lat", "szer"))
        lon = parsuj_wspolrzedna(_pick("lon", "dł", "dl"))
        if lat is None or lon is None:
            continue

        raw_op = _pick("operator", "sieć", "siec", "nazwa")
        raw_tech = _pick("technolog", "standard", "system")
        raw_pasma = _pick("pasm", "częst", "czest", "freq")
        lok = _pick("lokaliz", "adres", "ulic") or "Stacja UKE"
        miasto = _pick("miast", "miejscow")
        bts_id = _pick("bts_id", "id_stacji", "decyzj", "nr") or "UKE"

        rekordy.append((
            bts_id[:40],
            normalizuj_operatora(raw_op),
            wykryj_technologie(f"{raw_tech} {raw_pasma}"),
            raw_pasma or wykryj_pasma(f"{raw_tech} {raw_pasma}"),
            lok[:180],
            miasto[:80],
            round(lat, 6),
            round(lon, 6),
            "UKE_CSV",
        ))

    return _zapisz_stacje_batch(rekordy)


def zaladuj_bts_demo() -> int:
    init_bts_db()
    demo = [
        ("WAW-OR-101", "Orange", "5G, LTE, UMTS", "3500, 2600, 2100, 1800 MHz", "ul. Kondratowicza 25 (maszt)", "Warszawa", 52.2918, 21.0462, "DEMO"),
        ("WAW-TM-102", "T-Mobile", "5G, LTE, GSM", "3500, 2100, 1800, 900 MHz", "ul. Trocka 10 (NetWorkS!)", "Warszawa", 52.2756, 21.0558, "DEMO"),
        ("WAW-PL-103", "Play", "5G, LTE", "3500, 2600, 2100, 1800 MHz", "ul. Radzymińska 116 (wieża)", "Warszawa", 52.2704, 21.0695, "DEMO"),
        ("WAW-PS-104", "Plus", "5G, LTE, GSM", "2600, 2100, 1800, 900 MHz", "ul. Łodygowa 28", "Warszawa", 52.2835, 21.0912, "DEMO"),
        ("WAW-OR-105", "Orange", "5G, LTE", "3500, 2100, 1800, 800 MHz", "ul. Patriotów 110 (Wawer)", "Warszawa", 52.1785, 21.1964, "DEMO"),
        ("OTW-PL-202", "Play", "5G, LTE", "2600, 2100, 1800 MHz", "ul. Andriollego 18", "Otwock", 52.1062, 21.2648, "DEMO"),
    ]
    return _zapisz_stacje_batch(demo)


def pobierz_stacje_bts(
    operator: str | None = None,
    technologia: str | None = None,
    limit: int = 5000,
) -> list[dict]:
    init_bts_db()
    warunki, params = [], []
    if operator and operator.upper() != "WSZYSCY":
        warunki.append("operator = ?")
        params.append(operator)
    if technologia and technologia.upper() != "WSZYSTKIE":
        warunki.append("technologia LIKE ?")
        params.append(f"%{technologia}%")

    where = f"WHERE {' AND '.join(warunki)}" if warunki else ""
    params.append(limit)
    with sqlite3.connect(_db_path()) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(f"SELECT * FROM stacje_bts {where} LIMIT ?", params).fetchall()
    return [dict(r) for r in rows]


def statystyki_bts() -> dict:
    init_bts_db()
    with sqlite3.connect(_db_path()) as conn:
        conn.row_factory = sqlite3.Row
        total = conn.execute("SELECT COUNT(*) AS c FROM stacje_bts").fetchone()["c"]
        by_op = conn.execute(
            "SELECT operator, COUNT(*) AS liczba FROM stacje_bts GROUP BY operator ORDER BY liczba DESC"
        ).fetchall()
    return {"razem": total, "wg_operatora": [dict(r) for r in by_op]}


def wyczysc_bts() -> None:
    init_bts_db()
    with sqlite3.connect(_db_path()) as conn:
        conn.execute("DELETE FROM stacje_bts")


def zbuduj_bts_geojson(stacje: list[dict]) -> dict:
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [s["lon"], s["lat"]]},
                "properties": {
                    "id": s["id"],
                    "bts_id": s["bts_id"],
                    "operator": s["operator"],
                    "technologia": s["technologia"],
                    "pasma": s["pasma"],
                    "lokalizacja": s["lokalizacja"],
                    "miasto": s["miasto"],
                    "zrodlo": s["zrodlo"],
                },
            }
            for s in stacje
        ],
    }


def znajdz_bts_w_promieniu(
    lat: float,
    lon: float,
    promien_m: float = 3000.0,
    operator: str | None = None,
    limit: int = 10,
) -> list[dict]:
    stacje = pobierz_stacje_bts(operator=operator, limit=25000)
    wyniki = []
    for s in stacje:
        dist = dystans_haversine_m(lat, lon, s["lat"], s["lon"])
        if dist <= promien_m:
            wyniki.append({**s, "dystans_m": round(dist, 1)})
    wyniki.sort(key=lambda x: x["dystans_m"])
    return wyniki[:limit]