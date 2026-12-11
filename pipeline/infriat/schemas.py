"""Datatyper som modellerna ska returnera. Används både för validering och som JSON-schema i anropen."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Category = Literal[
    "valfard", "halsa", "utbildning", "arbetsmarknad", "migration", "rattssakerhet",
    "forsvar", "klimat-miljo", "bostad", "demokrati", "ekonomi", "utrikes-eu", "infrastruktur-landsbygd",
    "kultur-fritid", "ovrigt",
]
Kind = Literal["atgard", "utfall", "riktning", "status_quo"]
Status = Literal["infriat", "delvis-infriat", "pagaende", "ej-infriat", "brutet", "ej-verifierbar"]
Confidence = Literal["lag", "medel", "hog"]


class ExtractedPromise(BaseModel):
    ref: str = Field(description="Eget id för ett NYTT löfte i denna del: n1, n2, ...")
    same_as: str | None = Field(None, description="Id (P…) för ett redan hittat löfte om detta är samma åtagande igen. Annars null.")
    text: str = Field(description="Ett enda åtagande, kort, börjar med verb i infinitiv.")
    quote: str = Field(description="Ordagrant sammanhängande citat ur manifestet (5–60 ord).")
    page: int = Field(description="Sidan enligt närmaste föregående [[SIDA n]].")
    category: Category
    kind: Kind
    specificity: int = Field(ge=1, le=5)
    is_red_line: bool
    conditions: str | None = Field(None, description="Villkor, förbehåll eller tidsgränser som citatet uttryckligen anger. Null om inga.")
    part_of: str | None = Field(None, description="Id för ett bredare löfte som detta är en konkret del av. Null om inget.")
    covers: list[str] = Field(default_factory=list, description="Om detta är ett brett löfte: id för redan hittade konkreta löften som det sammanfattar.")
    related_to: list[str] = Field(default_factory=list, description="Id (P… eller n…) för övriga nära sammanhängande löften.")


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


class JudgedAssessment(Assessment):
    judge_note: str = Field(default="", description="Intern anteckning, visas inte publikt: varför du valde den här statusen "
                                        "framför de tidigare bedömningarnas, och vad som avgjorde.")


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
