"""Asks Groq whether it accepts an API key, without spending any tokens."""

from __future__ import annotations

import httpx
from pydantic import SecretStr

from incidentpilot.adapters.groq.client import GROQ_BASE_URL


class GroqKeyCheck:
    def __init__(self, http: httpx.AsyncClient, base_url: str = GROQ_BASE_URL) -> None:
        self._http = http
        self._url = base_url.rstrip("/") + "/models"

    async def __call__(self, key: SecretStr) -> bool:
        """False when Groq refuses the key. Raises httpx.HTTPError when Groq cannot say."""
        headers = {"Authorization": f"Bearer {key.get_secret_value()}"}
        response = await self._http.get(self._url, headers=headers)
        if response.status_code in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
            return False
        response.raise_for_status()
        return True
