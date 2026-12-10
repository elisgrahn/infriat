"""Tunn klient mot Supabase (PostgREST) med service role-nyckeln.

Kräver SUPABASE_URL och SUPABASE_SERVICE_ROLE_KEY. Utan dem kan pipelinen ändå köras
med --out för att skriva resultat till JSON-filer i stället.
"""
from __future__ import annotations

import os

import httpx


class DB:
    def __init__(self, url: str | None = None, key: str | None = None):
        self.url = (url or os.environ.get("SUPABASE_URL", "https://beuinjdihzssffxggzio.supabase.co")).rstrip("/")
        self.key = key or os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or os.environ.get("SUPABASE_SECRET_KEY")
        if not self.key:
            raise RuntimeError("SUPABASE_SERVICE_ROLE_KEY saknas")
        # Nya nycklar (sb_secret_…) skickas bara som apikey; äldre JWT-nycklar även som Bearer.
        self.h = {"apikey": self.key, "Content-Type": "application/json"}
        if not self.key.startswith("sb_"):
            self.h["Authorization"] = f"Bearer {self.key}"

    def select(self, table: str, query: str = "select=*") -> list[dict]:
        rows, offset = [], 0
        while True:
            r = httpx.get(f"{self.url}/rest/v1/{table}?{query}", headers={**self.h, "Range": f"{offset}-{offset + 999}"}, timeout=60)
            r.raise_for_status()
            batch = r.json()
            rows += batch
            if len(batch) < 1000:
                return rows
            offset += 1000

    def insert(self, table: str, rows: list[dict] | dict, returning: bool = True) -> list[dict]:
        if not rows:
            return []
        r = httpx.post(f"{self.url}/rest/v1/{table}", headers={**self.h, "Prefer": "return=representation" if returning else "return=minimal"},
                       json=rows, timeout=120)
        if r.status_code >= 400:
            raise RuntimeError(f"{table}: {r.status_code} {r.text[:500]}")
        return r.json() if returning else []

    def upsert(self, table: str, rows: list[dict]) -> None:
        """Infoga eller skriv över på primärnyckeln (t.ex. rättat facit)."""
        if not rows:
            return
        r = httpx.post(f"{self.url}/rest/v1/{table}", json=rows, timeout=120,
                       headers={**self.h, "Prefer": "resolution=merge-duplicates,return=minimal"})
        if r.status_code >= 400:
            raise RuntimeError(f"{table}: {r.status_code} {r.text[:500]}")

    def update(self, table: str, query: str, values: dict) -> None:
        r = httpx.patch(f"{self.url}/rest/v1/{table}?{query}", headers=self.h, json=values, timeout=60)
        if r.status_code >= 400:
            raise RuntimeError(f"{table}: {r.status_code} {r.text[:500]}")
