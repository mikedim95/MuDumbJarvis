import json
from pathlib import Path

import httpx
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import StreamingResponse

app = FastAPI(docs_url=None, redoc_url=None)
ROOT = Path("/run/ollama")


async def connect():
    model = (ROOT / "model").read_text().strip()

    for name in ("api.sock", "ssh.sock"):
        path = ROOT / name

        if not path.is_socket():
            continue

        client = httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(
                uds=str(path)
            ),
            base_url="http://ollama",
            timeout=httpx.Timeout(300, connect=5),
            trust_env=False
        )

        try:
            r = await client.get(
                "/api/tags",
                timeout=5
            )
            r.raise_for_status()

            if any(
                m["name"] == model
                for m in r.json()["models"]
            ):
                return client, model

        except (httpx.HTTPError, ValueError):
            pass

        await client.aclose()

    raise HTTPException(
        503, "Configured Ollama model unavailable"
    )


@app.get("/health")
async def health():
    client, model = await connect()
    await client.aclose()
    return {"status": "ready", "model": model}


@app.get("/v1/models")
async def models():
    client, model = await connect()
    await client.aclose()

    return {
        "object": "list",
        "data": [{
            "id": model,
            "object": "model",
            "owned_by": "local"
        }]
    }


@app.post("/v1/chat/completions")
async def completions(request: Request):
    payload = await request.json()

    client, model = await connect()

    if payload.get("model") != model:
        await client.aclose()
        raise HTTPException(
            400, "Unexpected model"
        )

    print(
        json.dumps({
            "event": "local_inference",
            "model": model,
            "tools": len(payload.get("tools") or []),
            "stream": payload.get("stream", False)
        }),
        flush=True
    )

    try:
        upstream = await client.send(
            client.build_request(
                "POST",
                "/v1/chat/completions",
                json=payload
            ),
            stream=True
        )
    except httpx.HTTPError:
        await client.aclose()
        raise HTTPException(
            503, "Ollama inference unavailable"
        )

    async def output():
        try:
            async for chunk in upstream.aiter_bytes():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(
        output(),
        status_code=upstream.status_code,
        media_type=upstream.headers.get(
            "content-type", "application/json"
        )
    )
