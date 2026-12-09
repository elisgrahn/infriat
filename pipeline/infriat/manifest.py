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

    Inskannade PDF:er utan textlager har en OCR-fil bredvid sig (<namn>.ocr.txt, sidor
    separerade med form feed), framtagen med tesseract -l swe. Den används i så fall."""
    ocr = pdf.with_suffix(".ocr.txt")
    if ocr.exists():
        return [clean(p) for p in ocr.read_text(encoding="utf-8").split("\f")]
    out = subprocess.run(["pdftotext", "-enc", "UTF-8", str(pdf), "-"], check=True, capture_output=True).stdout
    pages = out.decode("utf-8", errors="replace").split("\f")
    if pages and not pages[-1].strip():
        pages = pages[:-1]
    return [clean(p) for p in pages]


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
