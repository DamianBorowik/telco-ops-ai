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


class RaportTerenowy(BaseModel):
    kod_projektu: str = Field(
        description="Oznaczenie projektu/trasy, np. WAW-FTTH-01. Jeśli brak: BRAK."
    )
    lokalizacja: str = Field(
        description="Dokładna ulica i miasto/dzielnica do geokodowania, np. 'ul. Zbójnogórska, Warszawa'."
    )
    dlugosc_kabla_m: float = Field(
        description="Długość kabla w metrach. Jeśli nie podano: 0."
    )
    typ_kabla: str = Field(
        description="Np. 24J, 48J, 96J, mikrokanalizacja. Jeśli brak: NIE_OKRESLONO."
    )
    status: Literal["W_TOKU", "ZAKONCZONY", "WSTRZYMANY"]
    wymaga_interwencji: bool = Field(
        description="True przy kolizji, braku zgody właściciela lub awarii."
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
        "Jesteś inżynierem wsparcia projektowego sieci światłowodowych. "
        "Wyciągnij dane strukturalne z poniższego raportu. Nie zmyślaj faktów. "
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

    def narzedzie_normy_techniczne(pytanie_techniczne: str) -> str:
        """Przeszukuje wektorową bazę wiedzy (RAG) w poszukiwaniu norm technicznych i procedur budowy sieci FTTH."""
        uzyte_narzedzia.append(f"RAG: baza_wiedzy('{pytanie_techniczne}')")
        fragmenty = pobierz_wszystkie_fragmenty()
        trafienia = wyszukaj_w_bazie(pytanie_techniczne, fragmenty, top_k=3)
        return odpowiedz_rag(pytanie_techniczne, trafienia)

    instrukcja = (
        "Jesteś operacyjnym agentem AI w firmie projektującej sieci światłowodowe. "
        "Korzystaj z dostępnych narzędzi, aby pobierać aktualne dane z bazy SQL oraz normy z bazy wiedzy RAG. "
        "Odpowiadaj konkretnie, po polsku, podając liczby i źródła. Nigdy nie zgaduj danych, jeśli narzędzie ich nie zwróciło."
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