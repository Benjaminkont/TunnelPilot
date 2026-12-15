import asyncio
import secrets
import socket
import time

import uvicorn
from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from .metrics import read_history
from .runtime import Action, Apply, Failure, Preview, Route, call, save


def make_app(root, address, token):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def allowed(headers):
        origin = headers.get("origin")
        return (
            headers.get("host") == address
            and (origin is None or origin == "http://" + address)
            and secrets.compare_digest(
                headers.get("authorization", "").encode(), ("Bearer " + token).encode()
            )
        )

    @app.middleware("http")
    async def authorize(request: Request, call_next):
        if not allowed(request.headers):
            return JSONResponse({"error": "forbidden"}, 403)
        return await call_next(request)

    @app.exception_handler(Failure)
    async def error(request, exc):
        return JSONResponse({"error": exc.code}, exc.status)

    @app.get("/api/v1/metrics")
    def metrics(
        seconds: int = Query(900, ge=60, le=2592000),
        end: int | None = Query(None, ge=0, le=4102444800),
    ):
        return read_history(root, seconds, end or int(time.time()))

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
        if not allowed(ws.headers):
            await ws.close(code=1008)
            return
        await ws.accept()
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
