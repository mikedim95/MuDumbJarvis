import os
from pathlib import Path

import httpx
from fastapi import HTTPException


class HermesLabClient:

    def __init__(self):
        self.base = os.getenv(
            "JARVIS_LAB_API_URL",
            "http://hermes-lab:8643",
        )

        self.key_file = Path(os.getenv(
            "JARVIS_LAB_API_KEY_FILE",
            "/run/secrets/lab-api.env",
        ))

    def headers(self):
        try:
            key = self.key_file.read_text().strip().split("=", 1)[1]
        except (OSError, IndexError):
            raise HTTPException(503, "Lab API credentials unavailable")

        return {"Authorization": f"Bearer {key}"}

    async def request(self, method, path, body=None, headers=None):

        try:
            async with httpx.AsyncClient(
                base_url=self.base,
                headers={**self.headers(), **(headers or {})},
                timeout=30,
                trust_env=False,
            ) as client:

                response = await client.request(
                    method,
                    path,
                    json=body,
                )

        except httpx.RequestError:
            raise HTTPException(503, "Lab gateway unavailable")

        if not response.is_success:
            raise HTTPException(
                response.status_code
                if response.status_code < 500 else 502,
                "Lab gateway request failed",
            )

        return response.json() if response.content else {}


LAB_HERMES = HermesLabClient()
