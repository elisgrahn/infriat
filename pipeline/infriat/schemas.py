"""Datatyper som modellerna ska returnera. Används både för validering och som JSON-schema i anropen."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Category = Literal[
    "valfard", "halsa", "utbildning", "arbetsmarknad", "migration", "rattssakerhet",
    "forsvar", "klimat-miljo", "bostad", "demokrati", "ekonomi", "ovrigt",
]
Status = Literal["infriat", "delvis-infriat", "pagaende", "ej-infriat", "brutet"]
Confidence = Literal["lag", "medel", "hog"]


class ExtractedPromise(BaseModel):
    text: str = Field(description="Löftet i en kort mening som börjar med ett verb i infinitiv, t.ex. 'Sänka skatten på ...'.")
    quote: str = Field(description="Ordagrant och sammanhängande citat ur manifestet som löftet bygger på (5–60 ord). Ändra inget.")
    page: int = Field(description="Sidnumret enligt [[SIDA n]]-markeringen där citatet står.")
    category: Category
    specificity: int = Field(ge=1, le=5, description="Hur mätbart löftet är, enligt skalan i instruktionen.")
    is_status_quo: bool = Field(description="True om löftet går ut på att behålla något som redan gäller.")
    is_red_line: bool = Field(description="True om partiet uttryckligen gör frågan till ett ovillkorligt krav eller en röd linje.")


class ExtractionResult(BaseModel):
    promises: list[ExtractedPromise]


class SourceRef(BaseModel):
    url: str
    title: str | None = None


class Assessment(BaseModel):
    status: Status
    confidence: Confidence
    explanation: str = Field(description="3–5 neutrala meningar som motiverar statusen med konkreta beslut, med datum och beteckningar.")
    tldr: str = Field(description="En kort mening som sammanfattar läget.")
    sources: list[SourceRef] = Field(default_factory=list)


def json_schema(model: type[BaseModel]) -> dict:
    """Plattat JSON-schema utan $ref, som alla leverantörer klarar."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def resolve(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(defs[node["$ref"].split("/")[-1]])
            return {k: resolve(v) for k, v in node.items() if k not in ("title", "default")}
        if isinstance(node, list):
            return [resolve(x) for x in node]
        return node

    return resolve(schema)
