"""Utbytbart lager mot språkmodeller.

En leverantör anges som "leverantör:modell", t.ex. "gemini:gemini-3.1-flash-lite",
"deepseek:deepseek-flash" eller "anthropic:claude-haiku-5-5". Alla returnerar samma
LLMResult, så extraktion, bedömning och utvärdering är oberoende av leverantör.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field

import httpx

# Ungefärliga listpriser i USD per miljon tokens (in, ut) och per 1000 sökningar.
# Gratisnivåer räknas inte av; det här är vad det skulle kosta på betalnivå.
PRICES: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.6-flash": (0.75, 3.75),
    "claude-haiku-5-5": (0.10, 0.50),   # upp till 100k tokens i prompten
    "claude-sonnet-5-5": (2.00, 10.00),
}
SEARCH_PRICE_PER_1000 = {"gemini-2": 35.0, "gemini-3": 14.0, "anthropic": 10.0, "deepseek": 0.0}

PREFERRED_DOMAINS = ["riksdagen.se", "regeringen.se", "data.riksdagen.se"]


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    search_requests: int = 0

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.search_requests += other.search_requests


@dataclass
class LLMResult:
    data: dict
    citations: list[dict] = field(default_factory=list)  # [{url, title}]
    usage: Usage = field(default_factory=Usage)
    raw_text: str = ""


class LLMError(RuntimeError):
    pass


def estimate_cost(provider: str, model: str, usage: Usage) -> float | None:
    price = PRICES.get(model)
    tokens = None
    if price:
        tokens = usage.input_tokens / 1e6 * price[0] + usage.output_tokens / 1e6 * price[1]
    key = "deepseek" if provider == "deepseek" else "anthropic" if provider == "anthropic" else (
        "gemini-3" if model.startswith("gemini-3") else "gemini-2")
    search = usage.search_requests / 1000 * SEARCH_PRICE_PER_1000.get(key, 0)
    if tokens is None:
        return None if search == 0 else search
    return round(tokens + search, 4)


def parse_json(text: str) -> dict:
    """Plocka ut JSON ur ett svar, även om modellen lagt det i ett kodblock, skrivit text runt
    det, gett flera objekt eller först upprepat schemat. Det sista objektet som inte är ett
    schema vinner."""
    text = text.strip()
    blocks = re.findall(r"```(?:json)?\s*(.*?)```", text, re.S)
    candidates = []
    dec = json.JSONDecoder()
    for chunk in (blocks or []) + [text]:
        i = 0
        while (i := _next_brace(chunk, i)) >= 0:
            try:
                obj, end = dec.raw_decode(chunk, i)
            except json.JSONDecodeError:
                i += 1
                continue
            candidates.append(obj)
            i = end
    good = [c for c in candidates if not _is_schema(c)]
    good = [c for c in good if isinstance(c, dict)] or good  # "[1]" i löptext är inget svar
    if not good:
        raise ValueError("inget giltigt JSON-svar i texten")
    return good[-1]


def _next_brace(text: str, i: int) -> int:
    hits = [j for j in (text.find("{", i), text.find("[", i)) if j >= 0]
    return min(hits) if hits else -1


def _is_schema(obj) -> bool:
    return isinstance(obj, dict) and "properties" in obj and obj.get("type") == "object"


def find_key(obj, key: str):
    """Första värdet för `key` var som helst i ett JSON-svar (fält flyttas mellan API-versioner)."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        obj = list(obj.values())
    if isinstance(obj, list):
        for v in obj:
            found = find_key(v, key)
            if found is not None:
                return found
    return None


def shape(obj, depth: int = 0):
    """Svarets struktur utan innehåll, för felsökning: nycklar och typer, aldrig text."""
    if depth > 6:
        return "…"
    if isinstance(obj, dict):
        return {k: shape(v, depth + 1) for k, v in obj.items()}
    if isinstance(obj, list):
        return [shape(obj[0], depth + 1), f"×{len(obj)}"] if obj else []
    return type(obj).__name__


def resolve_redirect(url: str) -> str:
    """Geminis sökträffar pekar på en tillfällig omdirigering via Google; spara den riktiga adressen."""
    if "grounding-api-redirect" not in url:
        return url
    try:
        r = httpx.head(url, follow_redirects=False, timeout=15)
        return r.headers.get("location") or url
    except httpx.HTTPError:
        return url


def _post(url: str, *, headers: dict, body: dict, retries: int = 4, timeout: float = 300) -> dict:
    delay = 5.0
    for attempt in range(retries + 1):
        r = httpx.post(url, headers=headers, json=body, timeout=timeout)
        if r.status_code in (429, 500, 502, 503, 529) and attempt < retries:
            time.sleep(float(r.headers.get("retry-after", delay)))
            delay *= 2
            continue
        if r.status_code >= 400:
            raise LLMError(f"{r.status_code}: {r.text[:800]}")
        return r.json()
    raise LLMError("för många försök")


class Provider:
    name = "base"

    def __init__(self, model: str):
        self.model = model
        self.last_raw: dict | None = None

    def generate(self, *, system: str, user: str, schema: dict, search: bool = False) -> LLMResult:
        raise NotImplementedError

    @property
    def spec(self) -> str:
        return f"{self.name}:{self.model}"


class GeminiProvider(Provider):
    """Google Gemini via REST. Vid sökning två anrop: research med sökning, sedan JSON-svar."""
    name = "gemini"

    def __init__(self, model: str):
        super().__init__(model)
        self.key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_AI_API_KEY")
        if not self.key:
            raise LLMError("GEMINI_API_KEY saknas")

    RESEARCH = ("Sök på webben innan du svarar. Gör research: sök efter beslut, propositioner, betänkanden, budgetbeslut och "
                "regeringsuppdrag som rör löftet. Svara med en saklig sammanställning i punktform med datum, "
                "beteckningar och källans URL för varje uppgift. Ingen JSON ännu och ingen slutlig bedömning.")

    def generate(self, *, system, user, schema, search=False):
        if not search:
            return self._call(system, user, schema)
        # Med sök och JSON-svar i samma anrop valde Gemini att inte söka alls (probe 2026-12-10).
        # Därför två steg: research med sökning i fritext, sedan strukturering utan sökning.
        # Utan systemprompt och med uppmaningen först: annars bedömde modellen att den redan visste nog.
        research = self._call(None, self.RESEARCH + "\n\n" + user, None, search=True)
        final = self._call(system, user + "\n\nRESEARCH (från webbsökning):\n" + research.raw_text +
                           "\n\nGör nu bedömningen utifrån researchen och svara enligt schemat.", schema)
        final.citations = [{**c, "url": resolve_redirect(c["url"])} for c in research.citations] + final.citations
        final.usage.add(research.usage)
        return final

    def _call(self, system: str | None, user: str, schema: dict | None, search: bool = False) -> LLMResult:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        body: dict = {
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": 0.2},
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if search:
            body["tools"] = [{"google_search": {}}]
        headers = {"x-goog-api-key": self.key, "Content-Type": "application/json"}
        if schema is not None:
            # Två varianter av fältnamn finns i API:et; prova den nya först.
            variants = [
                {"responseFormat": {"text": {"mimeType": "application/json", "schema": schema}}},
                {"responseMimeType": "application/json", "responseJsonSchema": schema},
            ]
            last = None
            for v in variants:
                try:
                    data = _post(url, headers=headers, body={**body, "generationConfig": {**body["generationConfig"], **v}})
                    break
                except LLMError as e:
                    last = e
                    if not str(e).startswith("400"):
                        raise
            else:
                raise last  # type: ignore[misc]
        else:
            data = _post(url, headers=headers, body=body)

        self.last_raw = data
        cand = (data.get("candidates") or [{}])[0]
        text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []) if not p.get("thought"))
        meta = cand.get("groundingMetadata") or find_key(data, "groundingMetadata") or {}
        chunks = meta.get("groundingChunks") or []
        cits = [{"url": c["web"]["uri"], "title": c["web"].get("title")} for c in chunks if c.get("web")]
        um = data.get("usageMetadata", {})
        queries = meta.get("webSearchQueries") or []
        # Räkna minst en sökning om svaret är förankrat i sökträffar men inte listar frågorna.
        n_search = len(queries) or (1 if chunks or meta.get("searchEntryPoint") else 0)
        # Sökträffarna som modellen läser räknas som indata (toolUsePromptTokenCount).
        usage = Usage(um.get("promptTokenCount", 0) + um.get("toolUsePromptTokenCount", 0),
                      um.get("candidatesTokenCount", 0) + um.get("thoughtsTokenCount", 0), n_search)
        return LLMResult(parse_json(text) if schema is not None else {}, cits, usage, text)


class DeepSeekProvider(Provider):
    """DeepSeek Chat Completions. Webbsökningen debiteras inte separat, men kan inte kombineras
    med response_format, så JSON begärs i prompten när sökning används."""
    name = "deepseek"

    def __init__(self, model: str):
        super().__init__(model)
        self.key = os.environ.get("DEEPSEEK_API_KEY")
        if not self.key:
            raise LLMError("DEEPSEEK_API_KEY saknas")

    def generate(self, *, system, user, schema, search=False):
        body: dict = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system + "\n\nSvara ENDAST med giltig JSON enligt detta schema:\n"
                 + json.dumps(schema, ensure_ascii=False)},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
            "thinking": {"type": "disabled"},
        }
        if search:
            body["tools"] = [{"type": "deepseek_web_search"}]
        else:
            body["response_format"] = {"type": "json_object"}
        data = _post("https://api.deepseek.com/chat/completions",
                     headers={"Authorization": f"Bearer {self.key}"}, body=body)
        msg = data["choices"][0]["message"]
        cits = [{"url": a["url_citation"]["url"], "title": a["url_citation"].get("title")}
                for a in msg.get("annotations") or [] if a.get("type") == "url_citation"]
        u = data.get("usage", {})
        stu = u.get("server_tool_use") or {}
        usage = Usage(u.get("prompt_tokens", 0), u.get("completion_tokens", 0),
                      stu.get("web_search_requests", stu.get("tool_search", 0)))
        return LLMResult(parse_json(msg.get("content") or ""), cits, usage, msg.get("content") or "")


class AnthropicProvider(Provider):
    """Claude via Messages API. Sökningen kan låsas till föredragna domäner."""
    name = "anthropic"

    def __init__(self, model: str, allowed_domains: list[str] | None = None):
        super().__init__(model)
        self.key = os.environ.get("ANTHROPIC_API_KEY")
        if not self.key:
            raise LLMError("ANTHROPIC_API_KEY saknas")
        self.allowed_domains = allowed_domains

    def generate(self, *, system, user, schema, search=False):
        body: dict = {
            "model": self.model,
            "max_tokens": 16000,
            "system": system + "\n\nAvsluta med ENDAST ett giltigt JSON-objekt med dina värden, i det format som detta schema beskriver (skriv inte ut schemat självt):\n" + json.dumps(schema, ensure_ascii=False),
            "messages": [{"role": "user", "content": user}],
        }
        if search:
            tool = {"type": "web_search_20250305", "name": "web_search", "max_uses": 5}
            if self.allowed_domains:
                tool["allowed_domains"] = self.allowed_domains
            body["tools"] = [tool]
        data = _post("https://api.anthropic.com/v1/messages",
                     headers={"x-api-key": self.key, "anthropic-version": "2023-06-01"}, body=body)
        texts, cits = [], []
        for block in data.get("content", []):
            if block.get("type") == "text":
                texts.append(block["text"])
                for c in block.get("citations") or []:
                    if c.get("url"):
                        cits.append({"url": c["url"], "title": c.get("title")})
        u = data.get("usage", {})
        usage = Usage(u.get("input_tokens", 0), u.get("output_tokens", 0),
                      (u.get("server_tool_use") or {}).get("web_search_requests", 0))
        # Med webbsökning delas svaret upp i flera textblock (ett per citatställe); slå ihop dem.
        text = "".join(texts)
        return LLMResult(parse_json(text), cits, usage, text)


class FakeProvider(Provider):
    """Deterministisk leverantör för tester. Svarar med det som ligger i `responses`."""
    name = "fake"

    def __init__(self, model: str = "fake", responses: list[dict] | None = None):
        super().__init__(model)
        self.responses = list(responses or [])
        self.calls: list[dict] = []

    def generate(self, *, system, user, schema, search=False):
        self.calls.append({"system": system, "user": user, "search": search})
        if "queries" in (schema or {}).get("properties", {}):  # sökfrågor till riksdagen
            return LLMResult({"queries": ["testfraga"]}, [], Usage(10, 10, 0))
        data = self.responses.pop(0) if self.responses else {"promises": []}
        return LLMResult(data, [], Usage(len(user) // 4, 100, int(search)))


def get_provider(spec: str) -> Provider:
    name, _, model = spec.partition(":")
    if name == "gemini":
        return GeminiProvider(model or "gemini-3.1-flash-lite")
    if name == "deepseek":
        return DeepSeekProvider(model or "deepseek-flash")
    if name == "anthropic":
        return AnthropicProvider(model or "claude-haiku-5-5", allowed_domains=None)
    if name == "anthropic-strict":
        p = AnthropicProvider(model or "claude-haiku-5-5", allowed_domains=PREFERRED_DOMAINS)
        p.name = "anthropic-strict"
        return p
    if name == "fake":
        return FakeProvider(model or "fake")
    raise LLMError(f"okänd leverantör: {spec}")
