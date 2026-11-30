import math
import httpx


def geokoduj_adres(lokalizacja: str) -> tuple[float, float, bool]:
    """Zamienia ulicę/miasto na współrzędne WGS84 przez OpenStreetMap (Nominatim)."""
    if not lokalizacja or lokalizacja.strip().upper() == "BRAK":
        return 52.2297, 21.0122, False

    url = "https://nominatim.openstreetmap.org/search"
    params = {"q": f"{lokalizacja}, Polska", "format": "json", "limit": 1}
    headers = {"User-Agent": "TelcoOpsAI-Portfolio/2.0 (student-project)"}

    try:
        resp = httpx.get(url, params=params, headers=headers, timeout=5.0)
        resp.raise_for_status()
        dane = resp.json()
        if dane:
            return float(dane[0]["lat"]), float(dane[0]["lon"]), True
    except Exception:
        pass

    return 52.2297, 21.0122, False


def dystans_haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Oblicza odległość w metrach między dwoma punktami GPS."""
    r = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    return round(2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 1)


def zbuduj_geojson(raporty: list[dict]) -> dict:
    """Generuje GeoJSON (kolejność [lon, lat]) gotowy do otwarcia w QGIS."""
    features = []
    for r in raporty:
        features.append({
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [r["lon"], r["lat"]],
            },
            "properties": {
                "id": r["id"],
                "kod_projektu": r["kod_projektu"],
                "lokalizacja": r["lokalizacja"],
                "geokodowanie_ok": bool(r["geokodowanie_ok"]),
                "dlugosc_kabla_m": r["dlugosc_kabla_m"],
                "typ_kabla": r["typ_kabla"],
                "status": r["status"],
                "wymaga_interwencji": bool(r["wymaga_interwencji"]),
                "podsumowanie": r["podsumowanie"],
            },
        })
    return {"type": "FeatureCollection", "features": features}