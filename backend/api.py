import asyncio
import secrets
import socket
import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .metrics import read_history
from .runtime import Action, Apply, Failure, Preview, Route, call, save


def make_app(root, address, token):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    tickets = {}
    sessions = {}

    def trusted(headers):
        return headers.get("host") == address and headers.get("origin") in (
            None,
            "http://" + address,
        )

    def allowed(headers):
        supplied = headers.get("authorization", "")
        if secrets.compare_digest(supplied.encode(), ("Bearer " + token).encode()):
            return True
        return (
            supplied.startswith("Session ")
            and sessions.get(supplied[8:], 0) > time.monotonic()
        )

    @app.middleware("http")
    async def authorize(request: Request, call_next):
        path = request.url.path
        if not trusted(request.headers):
            return JSONResponse({"error": "forbidden"}, 403)
        if (
            path.startswith("/api/")
            and path != "/api/v1/session"
            and not allowed(request.headers)
        ):
            return JSONResponse({"error": "forbidden"}, 403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
        )
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.post("/api/v1/ticket")
    async def ticket():
        key = secrets.token_urlsafe(32)
        if len(tickets) >= 32:
            tickets.pop(next(iter(tickets)))
        tickets[key] = time.monotonic() + 45
        return {"ticket": key}

    @app.post("/api/v1/session")
    async def exchange(body: dict[str, str]):
        if tickets.pop(body.get("ticket", ""), 0) <= time.monotonic():
            raise Failure(403, "expired")
        key = secrets.token_urlsafe(32)
        if len(sessions) >= 32:
            sessions.pop(next(iter(sessions)))
        sessions[key] = time.monotonic() + 43200
        return {"session": key}

    @app.exception_handler(Failure)
    async def error(request, exc):
        return JSONResponse({"error": exc.code}, exc.status)

    @app.get("/api/v1/metrics")
    def metrics(
        seconds: int = Query(900, ge=60, le=2592000),
        instance: str | None = Query(None, max_length=64),
        end: int | None = Query(None, ge=0, le=4102444800),
    ):
        return read_history(root, seconds, end or int(time.time()), instance)

    @app.get("/api/v1/status")
    async def status():
        return await call(root, "status")

    @app.get("/api/v1/flows")
    async def flows():
        return await call(root, "flows")

    @app.get("/api/v1/history")
    async def history():
        return await call(root, "history")

    @app.post("/api/v1/instances/action")
    async def action(data: Action):
        return await call(root, "action", **data.model_dump())

    @app.post("/api/v1/routes/preview")
    async def route(data: Route):
        return await call(root, "route", **data.model_dump())

    @app.post("/api/v1/changes/preview")
    async def preview(data: Preview):
        return await call(root, "preview", **data.model_dump())

    @app.post("/api/v1/changes/apply")
    async def apply(data: Apply):
        return await call(root, "apply", **data.model_dump())

    @app.get("/api/v1/jobs/{job_id}")
    async def job(job_id: str):
        return await call(root, "job", id=job_id)

    @app.websocket("/api/v1/events")
    async def events(ws: WebSocket, epoch: str = "", after: int = 0):
        protocols = ws.headers.get("sec-websocket-protocol", "").split(", ")
        session = (
            protocols[1]
            if len(protocols) == 2 and protocols[0] == "tunnelpilot"
            else ""
        )
        if not trusted(ws.headers) or not (
            allowed(ws.headers) or sessions.get(session, 0) > time.monotonic()
        ):
            await ws.close(code=1008)
            return
        await ws.accept(subprotocol="tunnelpilot" if session else None)
        try:
            while True:
                batch = await call(root, "events", epoch=epoch, after=after)
                if batch["events"] or batch["reset"]:
                    await asyncio.wait_for(ws.send_json(batch), 2)
                epoch, after = batch["epoch"], batch["after"]
                try:
                    msg = await asyncio.wait_for(ws.receive(), 0.3)
                    if msg["type"] == "websocket.disconnect":
                        return
                except TimeoutError:
                    pass
        except (WebSocketDisconnect, OSError, TimeoutError):
            return
        except Failure:
            await ws.close(code=1013)

    assets = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    if (assets / "index.html").is_file():
        app.mount("/", StaticFiles(directory=assets, html=True))
    return app


async def run(root):
    path = root / "api.json"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        if port in {10808, 10809, 10819, 19447, 19448}:
            raise RuntimeError("reserved port")
        token = secrets.token_urlsafe(32)
        address = f"127.0.0.1:{port}"
        app = make_app(root, address, token)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                access_log=False,
                proxy_headers=False,
                log_level="warning",
                ws="websockets-sansio",
            )
        )
        save(path, {"url": "http://" + address, "token": token})
        try:
            await server.serve(sockets=[sock])
        finally:
            path.unlink(missing_ok=True)
