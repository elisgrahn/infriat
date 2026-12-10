"""Läser manifest-PDF:er sida för sida och delar upp dem i bitar som modellen kan hantera."""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST_DIR = REPO_ROOT / "data" / "manifests"


@dataclass
class Chunk:
    first_page: int
    last_page: int
    text: str  # med [[SIDA n]]-markeringar


def manifest_path(year: int, party: str) -> Path:
    return MANIFEST_DIR / str(year) / f"{party.lower()}.pdf"


def read_pages(pdf: Path) -> list[str]:
    """En sträng per sida (index 0 = sida 1). Kräver pdftotext (poppler-utils).

    -raw följer PDF:ens egen textordning. Utan det läser pdftotext tvärs över spalterna i
    manifest med två spalter (t.ex. M 2026) och blandar ihop meningar.

    Inskannade PDF:er utan textlager har en OCR-fil bredvid sig (<namn>.ocr.txt, sidor
    separerade med form feed), framtagen med tesseract -l swe. Den används i så fall."""
    ocr = pdf.with_suffix(".ocr.txt")
    if ocr.exists():
        raw = ocr.read_text(encoding="utf-8").split("\f")
    else:
        out = subprocess.run(["pdftotext", "-raw", "-enc", "UTF-8", str(pdf), "-"], check=True, capture_output=True).stdout
        raw = out.decode("utf-8", errors="replace").split("\f")
        if raw and not raw[-1].strip():
            raw = raw[:-1]
    return [clean(p) for p in strip_running_lines(raw)]


PAGE_NO = re.compile(r"^\s*\d{1,3}\s*$|^\s*\d{1,3}\s+\|\s+.{0,90}$|^.{0,90}\s+\|\s+\d{1,3}\s*$|^\s*\d{1,3}\s*\(\d{1,3}\)\s*$")


def strip_running_lines(pages: list[str]) -> list[str]:
    """Ta bort sidnummer, sidfötter som "42 | Kapitelnamn" och sidhuvuden som upprepas på många sidor.
    Annars hamnar de mitt i meningar som går över en sidbrytning och citatkontrollen missar dem.
    Återkommande rader tas bara bort när de står bland de tre första eller sista raderna på sidan,
    så att återkommande listinledningar ("Sverige vinner på att", "Moderaterna vill:") blir kvar."""
    from collections import Counter

    def norm(line: str) -> str:
        return re.sub(r"\d+", "#", line.strip().lower())

    def edges(page: str) -> list[int]:
        idx = [i for i, l in enumerate(page.splitlines()) if l.strip()]
        return idx[:3] + idx[-3:]

    counts: Counter = Counter()
    for p in pages:
        lines = p.splitlines()
        counts.update({norm(lines[i]) for i in edges(p)})
    frequent = {n for n, c in counts.items() if len(pages) >= 6 and c >= max(3, 0.2 * len(pages))
                and 10 <= len(n) < 90 and re.search(r"[a-zåäö]{3}", n) and not n.endswith(":")}
    out = []
    for p in pages:
        lines = p.splitlines()
        edge = set(edges(p))
        out.append("\n".join(l for i, l in enumerate(lines)
                              if not PAGE_NO.match(l) and not (i in edge and norm(l) in frequent)))
    return out


def clean(text: str) -> str:
    text = text.replace("­", "")                      # mjuka bindestreck
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)           # avstavning över radbrytning
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def chunk_pages(pages: list[str], max_words: int = 3500) -> list[Chunk]:
    """Slå ihop hela sidor tills ungefär max_words ord. En sida delas aldrig."""
    chunks: list[Chunk] = []
    buf: list[str] = []
    words = 0
    start = 1
    for i, page in enumerate(pages, start=1):
        n = len(page.split())
        if buf and words + n > max_words:
            chunks.append(Chunk(start, i - 1, "\n\n".join(buf)))
            buf, words, start = [], 0, i
        if page.strip():
            buf.append(f"[[SIDA {i}]]\n{page}")
            words += n
    if buf:
        chunks.append(Chunk(start, len(pages), "\n\n".join(buf)))
    return chunks
