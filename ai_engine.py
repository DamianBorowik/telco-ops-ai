from gis_tools import dystans_haversine_m, geokoduj_adres
from bts_tools import synchronizuj_btsearch_bbox, znajdz_bts_w_promieniu
import os
import io
import json
from typing import Literal
import numpy as np
from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel, Field
from pypdf import PdfReader
from database import (
    pobierz_raporty,
    pobierz_statystyki_sql,
    pobierz_wszystkie_fragmenty,
)

load_dotenv()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
_client: genai.Client | None = None


def get_client() -> genai.Client:
    """Leniwa inicjalizacja – pozwala uruchamiać testy jednostkowe bez klucza API."""
    global _client
    if _client is None:
        _client = genai.Client()
    return _client


class UrzadzenieTerenowe(BaseModel):
    typ: str = Field(
        description="Typ urządzenia, np. RRU, BBU, SFP (wkładka), PROSTOWNIK, AKUMULATOR, ANTENA, RADIOLINIA, ROUTER, SWITCH, ZASILACZ, KABEL."
    )
    model: str = Field(
        default="NIE_OKRESLONO",
        description="Model/producent/parametry, np. Huawei RRU5509, Eltek Flatpack2, SFP+ 10G 1310nm. Jeśli brak: NIE_OKRESLONO."
    )
    ilosc: int = Field(default=1, description="Liczba sztuk. Jeśli nie podano: 1.")
    numer_seryjny: str = Field(
        default="BRAK",
        description="Numer seryjny (SN/S/N) jeśli podano w notatce, inaczej: BRAK."
    )
    akcja: Literal["MONTAZ", "WYMIANA", "DEMONTAZ", "AWARIA", "KONFIGURACJA", "PRZEGLAD", "INNE"] = Field(
        default="INNE",
        description="Wykonana czynność lub stan urządzenia."
    )


class RaportTerenowy(BaseModel):
    kod_projektu: str = Field(
        description="Oznaczenie stacji BTS lub projektu, np. WAW-104, WAW-FTTH-01. Jeśli brak: BRAK."
    )
    kategoria_prac: Literal["SPRZET_BTS", "ZASILANIE", "ANTENY", "TRANSMISJA", "FTTH_KABEL", "INNE"] = Field(
        default="INNE",
        description="Główna kategoria zgłoszenia na podstawie opisu."
    )
    lokalizacja: str = Field(
        description="Dokładna ulica i miasto/dzielnica do geokodowania, np. 'ul. Radzymińska 116, Warszawa'."
    )
    dlugosc_kabla_m: float = Field(
        default=0.0,
        description="Długość kabla w metrach (tylko jeśli dotyczy prac kablowych). Jeśli nie podano: 0."
    )
    typ_kabla: str = Field(
        default="NIE_DOTYCZY",
        description="Np. 24J, 48J, światłowód, kabel zasilający. Jeśli raport dotyczy wyłącznie sprzętu: NIE_DOTYCZY."
    )
    urzadzenia: list[UrzadzenieTerenowe] = Field(
        default_factory=list,
        description="Lista wszystkich urządzeń wykrytych w notatce (RRU, BBU, wkładki SFP, prostowniki, anteny, akumulatory, radiolinie itp.)."
    )
    status: Literal["W_TOKU", "ZAKONCZONY", "WSTRZYMANY"]
    wymaga_interwencji: bool = Field(
        description="True przy awarii, kolizji, braku dostępu, brakujących częściach lub potrzebie eskalacji."
    )
    podsumowanie: str = Field(
        description="Jedno zwięzłe zdanie techniczne podsumowujące wpis."
    )


def wyciagnij_tekst_z_pdf(zawartosc_bajty: bytes) -> str:
    reader = PdfReader(io.BytesIO(zawartosc_bajty))
    strony = [page.extract_text() or "" for page in reader.pages]
    return "\n".join(strony).strip()


def parsuj_dokument(tekst: str) -> dict:
    prompt = (
        "Jesteś inżynierem utrzymania ruchu (utrzymanie stacji bazowych BTS i sieci światłowodowych FTTH). "
        "Wyciągnij wszystkie dane strukturalne z poniższej notatki terenowej. Nie zmyślaj faktów. "
        "Rozpoznawaj każdy sprzęt telekomunikacyjny ze stacji bazowej: RRU, BBU, wkładki optyczne (SFP/SFP+/QSFP), "
        "prostowniki, siłownie, akumulatory, anteny sektorowe/radioliniowe, ODU/IDU, switche, routery, zasilacze oraz kable. "
        "Każde urządzenie z notatki wpisz jako osobny element na liście 'urzadzenia'. "
        "W polu lokalizacja podaj czystą nazwę ulicy i miejscowości (gotową do wyszukania na mapie).\n\n"
        f"Treść:\n{tekst}"
    )
    response = get_client().models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=RaportTerenowy,
        ),
    )
    if response.parsed is not None:
        return response.parsed.model_dump()
    return RaportTerenowy.model_validate_json(response.text).model_dump()


def podziel_na_fragmenty(tekst: str, rozmiar: int = 600, zakladka: int = 100) -> list[str]:
    if not tekst or not tekst.strip():
        return []
    fragmenty = []
    start = 0
    krok = max(1, rozmiar - zakladka)
    while start < len(tekst):
        fragment = tekst[start : start + rozmiar].strip()
        if fragment:
            fragmenty.append(fragment)
        start += krok
    return fragmenty


def pobierz_embedding(tekst: str) -> list[float]:
    res = get_client().models.embed_content(
        model="gemini-embedding-001",
        contents=tekst,
        config=types.EmbedContentConfig(output_dimensionality=768),
    )
    return res.embeddings[0].values


def podobienstwo_kosinusowe(v1: list[float], v2: list[float]) -> float:
    a = np.array(v1, dtype=float)
    b = np.array(v2, dtype=float)
    norma = np.linalg.norm(a) * np.linalg.norm(b)
    return float(np.dot(a, b) / norma) if norma > 0 else 0.0


def wyszukaj_w_bazie(
    pytanie: str, fragmenty: list[dict], top_k: int = 3, min_score: float = 0.45
) -> list[dict]:
    if not fragmenty:
        return []
    wektor_pytania = pobierz_embedding(pytanie)
    ocenione = []
    for f in fragmenty:
        score = podobienstwo_kosinusowe(wektor_pytania, f["wektor"])
        if score >= min_score:
            ocenione.append({**f, "score": round(score, 4)})
    ocenione.sort(key=lambda x: x["score"], reverse=True)
    return ocenione[:top_k]


def odpowiedz_rag(pytanie: str, trafienia: list[dict]) -> str:
    if not trafienia:
        return "Brak wiarygodnych informacji w załadowanej dokumentacji (poniżej progu dopasowania)."

    kontekst = "\n\n---\n\n".join(
        [
            f"[Źródło: {t['nazwa_pliku']}, fragment #{t['numer_fragmentu']}]\n{t['tresc']}"
            for t in trafienia
        ]
    )
    prompt = (
        "Jesteś asystentem technicznym działu projektowego telekomunikacji. "
        "Odpowiedz WYŁĄCZNIE na podstawie poniższego kontekstu. "
        "Jeśli w kontekście brakuje odpowiedzi, napisz: 'Brak informacji w dokumentacji.' "
        "Zawsze podaj w nawiasie nazwę pliku źródłowego.\n\n"
        f"KONTEKST:\n{kontekst}\n\n"
        f"PYTANIE: {pytanie}"
    )
    response = get_client().models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        
    )
    return response.text


def zapytaj_agenta(pytanie: str) -> dict:
    """Agent AI (Function Calling) łączący zapytania SQL z bazą wiedzy RAG."""
    uzyte_narzedzia: list[str] = []

    def narzedzie_statystyki_sql() -> str:
        """Zwraca zagregowane statystyki prac z bazy SQL (statusy, sumy metrów kabla, blokady)."""
        uzyte_narzedzia.append("SQL: statystyki_prac")
        return json.dumps(pobierz_statystyki_sql(), ensure_ascii=False)

    def narzedzie_szukaj_raportow(fraza: str) -> str:
        """Wyszukuje raporty terenowe zawierające podaną frazę w lokalizacji, kodzie projektu, statusie lub opisie."""
        uzyte_narzedzia.append(f"SQL: szukaj_raportow('{fraza}')")
        wszystkie = pobierz_raporty()
        q = fraza.lower().strip()
        dopasowane = [
            {
                "kod": r["kod_projektu"],
                "lokalizacja": r["lokalizacja"],
                "metry": r["dlugosc_kabla_m"],
                "status": r["status"],
                "interwencja": bool(r["wymaga_interwencji"]),
                "opis": r["podsumowanie"],
            }
            for r in wszystkie
            if q in r["lokalizacja"].lower()
            or q in r["kod_projektu"].lower()
            or q in r["status"].lower()
            or q in r["podsumowanie"].lower()
        ]
        return json.dumps(dopasowane[:15], ensure_ascii=False)
    def narzedzie_analiza_przestrzenna_gis(
        lokalizacja: str, promien_m: float = 3000.0, operator_bts: str = ""
    ) -> str:
        """Geokoduje adres i wyszukuje w podanym promieniu (w metrach) zarówno projekty FTTH z bazy SQL, jak i stacje bazowe BTS (Orange, T-Mobile, Play, Plus) z BTSearch."""
        uzyte_narzedzia.append(f"GIS: promień {int(promien_m)}m od '{lokalizacja}'")
        lat, lon, geo_ok = geokoduj_adres(lokalizacja)
        if not geo_ok:
            return json.dumps({"blad": f"Nie udało się zgeokodować adresu: {lokalizacja}"}, ensure_ascii=False)

        # Projekty FTTH w promieniu
        projekty = []
        for r in pobierz_raporty():
            if r.get("lat") is not None and r.get("lon") is not None:
                d = dystans_haversine_m(lat, lon, r["lat"], r["lon"])
                if d <= promien_m:
                    projekty.append({
                        "kod": r["kod_projektu"],
                        "lokalizacja": r["lokalizacja"],
                        "status": r["status"],
                        "dystans_m": round(d, 1),
                    })
        projekty.sort(key=lambda x: x["dystans_m"])

        # Stacje BTS w promieniu (z automatycznym doczytaniem na żywo z BTSearch, jeśli brak lokalnie)
        op_filtr = operator_bts.strip() or None
        bts = znajdz_bts_w_promieniu(lat, lon, promien_m=promien_m, operator=op_filtr, limit=10)
        if not bts:
            delta = max(0.03, (promien_m / 111000.0) * 1.2)
            try:
                synchronizuj_btsearch_bbox(lat - delta, lon - delta, lat + delta, lon + delta, limit=200)
                bts = znajdz_bts_w_promieniu(lat, lon, promien_m=promien_m, operator=op_filtr, limit=10)
            except Exception:
                pass

        return json.dumps(
            {
                "punkt_odniesienia": {"lokalizacja": lokalizacja, "lat": lat, "lon": lon},
                "promien_m": promien_m,
                "projekty_ftth_w_promieniu": projekty[:10],
                "stacje_bts_w_promieniu": [
                    {
                        "bts_id": s["bts_id"],
                        "operator": s["operator"],
                        "technologia": s["technologia"],
                        "lokalizacja": s["lokalizacja"],
                        "dystans_m": s["dystans_m"],
                    }
                    for s in bts
                ],
            },
            ensure_ascii=False,
        )

    def narzedzie_normy_techniczne(pytanie_techniczne: str) -> str:
        """Przeszukuje wektorową bazę wiedzy (RAG) w poszukiwaniu norm technicznych i procedur budowy sieci FTTH."""
        uzyte_narzedzia.append(f"RAG: baza_wiedzy('{pytanie_techniczne}')")
        fragmenty = pobierz_wszystkie_fragmenty()
        trafienia = wyszukaj_w_bazie(pytanie_techniczne, fragmenty, top_k=3)
        return odpowiedz_rag(pytanie_techniczne, trafienia)

    instrukcja = (
    "Jesteś operacyjnym agentem AI w firmie projektującej sieci światłowodowe i telekomunikacyjne. "
    "Korzystaj z dostępnych narzędzi, aby pobierać dane z bazy SQL, normy z bazy wiedzy RAG "
    "oraz wykonywać analizy przestrzenne GIS (projekty FTTH i stacje bazowe BTS z BTSearch w zadanym promieniu). "
    "Odpowiadaj konkretnie, po polsku, podając liczby, odległości i źródła."
)

    response = get_client().models.generate_content(
        model=GEMINI_MODEL,
        contents=pytanie,
        config=types.GenerateContentConfig(
            system_instruction=instrukcja,
            tools=[
                narzedzie_statystyki_sql,
                narzedzie_szukaj_raportow,
                narzedzie_normy_techniczne,
            ],
            
        ),
    )
    return {
        "odpowiedz": response.text or "Nie udało się wygenerować odpowiedzi.",
        "uzyte_narzedzia": uzyte_narzedzia,
    }
def generuj_raport_dzienny(raporty: list[dict], statystyki: list[dict]) -> str:
    if not raporty:
        return "Brak raportów terenowych w bazie — załaduj dane, aby wygenerować raport dzienny."

    linie = [
        f"- [{r['status']}] {r['kod_projektu']} | {r['lokalizacja']} | {r['dlugosc_kabla_m']}m {r['typ_kabla']} | Interwencja: {bool(r['wymaga_interwencji'])} | {r['podsumowanie']}"
        for r in raporty
    ]
    prompt = (
        "Jesteś koordynatorem inwestycji FTTH. Na podstawie poniższych danych z bazy SQL przygotuj "
        "zwięzły, konkretny dzienny raport operacyjny dla kierownika projektu po polsku.\n"
        "Struktura:\n"
        "1. Podsumowanie liczbowe (łączny metraż, liczba zadań wg statusu).\n"
        "2. Blokady wymagające pilnej eskalacji (kody projektów, adresy i przyczyny).\n"
        "3. Rekomendowane priorytety na kolejny dzień roboczy.\n\n"
        f"Statystyki SQL: {statystyki}\n\n"
        "Lista raportów:\n" + "\n".join(linie)
    )
    res = get_client().models.generate_content(model=GEMINI_MODEL, contents=prompt)
    return res.text or "Nie udało się wygenerować raportu."