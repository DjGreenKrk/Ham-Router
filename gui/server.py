from __future__ import annotations

"""FastAPI-based local operator panel for status, recent events and basic test TX."""

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable

from cot.symbol_mapper import (
    delete_symbol_mapping,
    load_symbol_mapping_document,
    update_default_mapping,
    upsert_symbol_mapping,
)
from core.model import MessageEvent, PositionEvent, Source
from core.state import StateStore


try:
    from fastapi import FastAPI, HTTPException, Query
    from fastapi.requests import Request
    from fastapi.responses import HTMLResponse
    import uvicorn
except ModuleNotFoundError:
    FastAPI = None
    HTTPException = Exception
    Request = object
    HTMLResponse = str
    Query = None
    uvicorn = None


EventSender = Callable[[PositionEvent | MessageEvent], Awaitable[None]]
ConfigGetter = Callable[[], dict[str, object]]
ConfigUpdater = Callable[[dict[str, object]], Awaitable[dict[str, object]]]
ReconnectHandler = Callable[[], Awaitable[None]]


@dataclass(slots=True)
class GuiConfig:
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 8080
    title: str = "Gateway Ops Panel"


@dataclass(slots=True)
class ConnectionControl:
    name: str
    get_config: ConfigGetter
    update_config: ConfigUpdater
    reconnect: ReconnectHandler
    editable_fields: tuple[str, ...]


class GuiServer:
    """Expose operator-friendly HTTP endpoints and the single-page local GUI."""

    def __init__(
        self,
        config: GuiConfig,
        *,
        state_store: StateStore,
        send_event: EventSender,
        connection_controls: dict[str, ConnectionControl] | None = None,
    ) -> None:
        self.config = config
        self.state_store = state_store
        self.send_event = send_event
        self.connection_controls = connection_controls or {}
        self.log = logging.getLogger("gui")
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        await self._launch()

    async def _launch(self) -> None:
        if not self.config.enabled:
            self.log.info("GUI disabled")
            self.state_store.update_status("gui", "disabled", "gui disabled")
            return

        if FastAPI is None or uvicorn is None:
            self.log.warning("GUI disabled because FastAPI/uvicorn are not installed")
            self.state_store.update_status("gui", "disabled", "missing fastapi/uvicorn")
            return

        app = self._build_app()
        self._server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=self.config.host,
                port=self.config.port,
                log_level="warning",
                access_log=False,
            )
        )
        self._task = asyncio.create_task(self._server.serve())
        self.state_store.update_status("gui", "online", f"http://{self.config.host}:{self.config.port}")
        self.log.info("GUI available on http://%s:%s", self.config.host, self.config.port)

    async def _shutdown(self) -> None:
        if self._server:
            self._server.should_exit = True
        if self._task:
            await self._task
        self._server = None
        self._task = None
        self.state_store.update_status("gui", "offline", "gui stopped")

    def get_runtime_config(self) -> dict[str, object]:
        return {
            "enabled": self.config.enabled,
            "host": self.config.host,
            "port": self.config.port,
            "title": self.config.title,
        }

    async def apply_runtime_config(self, updates: dict[str, object]) -> dict[str, object]:
        relaunch_required = False

        if "enabled" in updates:
            new_enabled = bool(updates["enabled"])
            if new_enabled != self.config.enabled:
                self.config.enabled = new_enabled
                relaunch_required = True
        if "host" in updates and updates["host"] is not None:
            new_host = str(updates["host"])
            if new_host != self.config.host:
                self.config.host = new_host
                relaunch_required = True
        if "port" in updates and updates["port"] is not None:
            new_port = int(updates["port"])
            if new_port != self.config.port:
                self.config.port = new_port
                relaunch_required = True
        if "title" in updates and updates["title"] is not None:
            self.config.title = str(updates["title"])

        if relaunch_required:
            if self._task:
                await self._shutdown()
            if self.config.enabled:
                await self._launch()
        elif self.state_store:
            state = "online" if self.config.enabled else "disabled"
            detail = f"http://{self.config.host}:{self.config.port}" if self.config.enabled else "gui disabled"
            self.state_store.update_status("gui", state, detail)

        return self.get_runtime_config()

    async def reconnect_now(self) -> None:
        self.log.info("GUI reconnect requested")
        if self._task:
            await self._shutdown()
        if self.config.enabled:
            await self._launch()

    def _build_app(self) -> FastAPI:
        app = FastAPI(title=self.config.title)

        @app.middleware("http")
        async def gui_request_logging(request: Request, call_next):
            self.log.debug("GUI request started %s %s", request.method, request.url.path)
            try:
                response = await call_next(request)
            except Exception:
                self.log.exception("GUI request failed %s %s", request.method, request.url.path)
                raise
            self.log.debug(
                "GUI request completed %s %s status=%s",
                request.method,
                request.url.path,
                response.status_code,
            )
            return response

        @app.get("/", response_class=HTMLResponse)
        async def index() -> str:
            self.log.debug("GUI rendering index page")
            return _build_index_html(self.config.title)

        @app.get("/api/status")
        async def get_status() -> dict[str, object]:
            try:
                snapshot = self.state_store.get_status_snapshot()
                snapshot["controls"] = {
                    name: {
                        "config": control.get_config(),
                        "editable_fields": list(control.editable_fields),
                    }
                    for name, control in self.connection_controls.items()
                }
                self.log.debug("GUI status snapshot prepared: %s components", len(snapshot["statuses"]))
                return snapshot
            except Exception:
                self.log.exception("GUI status endpoint failed")
                raise

        @app.get("/api/events/recent")
        async def get_recent_events(limit: int = Query(50, ge=1, le=200)) -> dict[str, object]:
            try:
                items = self.state_store.get_recent_events(limit)
                self.log.debug("GUI recent events endpoint returned %s items", len(items))
                return {"items": items}
            except Exception:
                self.log.exception("GUI recent events endpoint failed")
                raise

        @app.get("/api/events/{event_id}")
        async def get_event(event_id: int) -> dict[str, object]:
            try:
                item = self.state_store.get_event(event_id)
                if item is None:
                    self.log.debug("GUI event detail missing for event_id=%s", event_id)
                    raise HTTPException(status_code=404, detail="event not found")
                self.log.debug("GUI event detail returned for event_id=%s", event_id)
                return item
            except HTTPException:
                raise
            except Exception:
                self.log.exception("GUI event detail endpoint failed for event_id=%s", event_id)
                raise

        @app.get("/api/logs")
        async def get_logs(
            limit: int = Query(100, ge=1, le=500),
            level: str | None = None,
            logger_name: str | None = None,
            exclude_logger: str | None = None,
        ) -> dict[str, object]:
            try:
                excludes = [item.strip() for item in (exclude_logger or "").split(",") if item.strip()]
                items = self.state_store.get_recent_logs(
                    limit,
                    level=level,
                    logger_name=logger_name,
                    exclude_logger_names=excludes,
                )
                self.log.debug(
                    "GUI logs endpoint returned %s items level=%r logger=%r exclude=%r",
                    len(items),
                    level,
                    logger_name,
                    excludes,
                )
                return {"items": items}
            except Exception:
                self.log.exception("GUI logs endpoint failed")
                raise

        @app.get("/api/errors")
        async def get_errors(limit: int = Query(50, ge=1, le=200)) -> dict[str, object]:
            try:
                items = self.state_store.get_recent_errors(limit)
                self.log.debug("GUI errors endpoint returned %s items", len(items))
                return {"items": items}
            except Exception:
                self.log.exception("GUI errors endpoint failed")
                raise

        @app.get("/api/adapters")
        async def get_adapters() -> dict[str, object]:
            try:
                items = {
                    name: {
                        "config": control.get_config(),
                        "editable_fields": list(control.editable_fields),
                    }
                    for name, control in self.connection_controls.items()
                }
                self.log.debug("GUI adapters endpoint returned %s controls", len(items))
                return {"items": items}
            except Exception:
                self.log.exception("GUI adapters endpoint failed")
                raise

        @app.get("/api/symbol-map")
        async def get_symbol_map() -> dict[str, object]:
            try:
                document = load_symbol_mapping_document()
                self.log.debug(
                    "GUI symbol map returned %s exact mappings",
                    len(document.get("symbols", {})),
                )
                return document
            except Exception:
                self.log.exception("GUI symbol map endpoint failed")
                raise

        @app.post("/api/symbol-map/defaults/{category}")
        async def update_symbol_default(category: str, payload: dict[str, object]) -> dict[str, object]:
            try:
                cot_type = str(payload.get("cot_type") or "").strip()
                if not cot_type:
                    raise HTTPException(status_code=400, detail="cot_type is required")
                self.log.info("GUI default symbol mapping update category=%s cot_type=%s", category, cot_type)
                document = update_default_mapping(category, cot_type)
                return {"ok": True, "document": document}
            except HTTPException:
                raise
            except Exception:
                self.log.exception("GUI default symbol mapping update failed for category=%s", category)
                raise

        @app.post("/api/symbol-map/symbols/{symbol_key}")
        async def update_symbol_mapping(symbol_key: str, payload: dict[str, object]) -> dict[str, object]:
            try:
                aprs = str(payload.get("aprs") or "").strip()
                cot_type = str(payload.get("cot_type") or "").strip()
                category = str(payload.get("category") or "").strip()
                if len(symbol_key) != 2:
                    raise HTTPException(status_code=400, detail="symbol key must be 2 characters")
                if not aprs or not cot_type or not category:
                    raise HTTPException(status_code=400, detail="aprs, cot_type and category are required")
                self.log.info(
                    "GUI exact symbol mapping update key=%s category=%s cot_type=%s",
                    symbol_key,
                    category,
                    cot_type,
                )
                document = upsert_symbol_mapping(
                    symbol_key,
                    aprs=aprs,
                    cot_type=cot_type,
                    category=category,
                )
                return {"ok": True, "document": document}
            except HTTPException:
                raise
            except Exception:
                self.log.exception("GUI exact symbol mapping update failed for key=%s", symbol_key)
                raise

        @app.delete("/api/symbol-map/symbols/{symbol_key}")
        async def remove_symbol_mapping(symbol_key: str) -> dict[str, object]:
            try:
                if len(symbol_key) != 2:
                    raise HTTPException(status_code=400, detail="symbol key must be 2 characters")
                self.log.info("GUI exact symbol mapping delete key=%s", symbol_key)
                document = delete_symbol_mapping(symbol_key)
                return {"ok": True, "document": document}
            except HTTPException:
                raise
            except Exception:
                self.log.exception("GUI exact symbol mapping delete failed for key=%s", symbol_key)
                raise

        @app.post("/api/adapters/{name}/config")
        async def update_adapter_config(name: str, payload: dict[str, object]) -> dict[str, object]:
            try:
                control = self.connection_controls.get(name)
                if control is None:
                    self.log.debug("GUI adapter config update missing adapter=%s", name)
                    raise HTTPException(status_code=404, detail="adapter not found")
                self.log.info("GUI adapter config update requested adapter=%s payload=%s", name, payload)
                updated = await control.update_config(payload)
                return {"ok": True, "config": updated}
            except HTTPException:
                raise
            except Exception:
                self.log.exception("GUI adapter config update failed for adapter=%s", name)
                raise

        @app.post("/api/adapters/{name}/reconnect")
        async def reconnect_adapter(name: str) -> dict[str, object]:
            try:
                control = self.connection_controls.get(name)
                if control is None:
                    self.log.debug("GUI reconnect missing adapter=%s", name)
                    raise HTTPException(status_code=404, detail="adapter not found")
                self.log.info("GUI reconnect requested adapter=%s", name)
                await control.reconnect()
                return {"ok": True}
            except HTTPException:
                raise
            except Exception:
                self.log.exception("GUI reconnect failed for adapter=%s", name)
                raise

        @app.post("/api/test/send-position")
        async def send_position(payload: dict[str, object]) -> dict[str, object]:
            try:
                event = PositionEvent(
                    id=str(payload.get("id") or "GUI-DEMO"),
                    lat=float(payload.get("lat") or 50.06143),
                    lon=float(payload.get("lon") or 19.93658),
                    message=str(payload.get("message") or "gui test position"),
                    source=Source.INTERNAL,
                )
                self.log.info("GUI test position send requested id=%s lat=%s lon=%s", event.id, event.lat, event.lon)
                await self.send_event(event)
                return {"ok": True, "event": event.id}
            except Exception:
                self.log.exception("GUI test position send failed")
                raise

        @app.post("/api/test/send-message")
        async def send_message(payload: dict[str, object]) -> dict[str, object]:
            try:
                event = MessageEvent(
                    id=str(payload.get("id") or "GUI-DEMO"),
                    target=str(payload.get("target") or "N0CALL-10"),
                    message=str(payload.get("message") or "gui test message"),
                    source=Source.INTERNAL,
                )
                self.log.info("GUI test message send requested id=%s target=%s", event.id, event.target)
                await self.send_event(event)
                return {"ok": True, "event": event.id}
            except Exception:
                self.log.exception("GUI test message send failed")
                raise

        return app


def _build_index_html(title: str) -> str:
    initial = json.dumps({"title": title})
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title}</title>
  <style>
    :root {{
      --bg: #f5f1e8;
      --panel: #fffaf2;
      --ink: #16212d;
      --muted: #5d6b78;
      --line: #d9cdb7;
      --accent: #b55d31;
      --ok: #2d7a53;
      --warn: #a56a10;
      --bad: #a33c35;
      --shadow: 0 18px 38px rgba(22, 33, 45, 0.08);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: "Segoe UI", "Trebuchet MS", sans-serif;
      color: var(--ink);
      background:
        radial-gradient(circle at top left, rgba(181, 93, 49, 0.16), transparent 35%),
        linear-gradient(180deg, #f8f3ea, var(--bg));
    }}
    header {{ padding: 28px 32px 16px; }}
    h1 {{ margin: 0; font-size: 32px; letter-spacing: 0.02em; }}
    p {{ color: var(--muted); max-width: 70ch; }}
    main {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
      gap: 18px;
      padding: 0 24px 24px;
    }}
    section {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 18px;
      box-shadow: var(--shadow);
      padding: 18px;
      min-height: 200px;
    }}
    h2 {{ margin-top: 0; font-size: 18px; }}
    .cards {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
      gap: 12px;
    }}
    .card {{
      border: 1px solid var(--line);
      border-radius: 14px;
      padding: 12px;
      background: rgba(255,255,255,0.7);
    }}
    details.card {{
      padding: 0;
      overflow: hidden;
    }}
    summary {{
      list-style: none;
      cursor: pointer;
      padding: 12px;
    }}
    summary::-webkit-details-marker {{ display: none; }}
    .summary-row {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      flex-wrap: wrap;
    }}
    .summary-title {{
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }}
    .summary-detail {{
      padding: 0 12px 12px;
    }}
    .state {{
      display: inline-block;
      padding: 3px 9px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: .05em;
    }}
    .online {{ background: rgba(45,122,83,.14); color: var(--ok); }}
    .reconnecting, .connecting {{ background: rgba(165,106,16,.14); color: var(--warn); }}
    .offline, .error {{ background: rgba(163,60,53,.14); color: var(--bad); }}
    .disabled, .unknown {{ background: rgba(93,107,120,.14); color: var(--muted); }}
    .list {{
      max-height: 420px;
      overflow: auto;
    }}
    .item {{
      border-top: 1px solid var(--line);
      padding: 10px 0;
      cursor: pointer;
    }}
    .item:first-child {{ border-top: 0; }}
    .meta {{ color: var(--muted); font-size: 12px; }}
    pre {{
      white-space: pre-wrap;
      word-break: break-word;
      background: #f2eadf;
      border-radius: 12px;
      padding: 12px;
      border: 1px solid var(--line);
      max-height: 420px;
      overflow: auto;
    }}
    form {{ display: grid; gap: 10px; }}
    label {{
      display: grid;
      gap: 6px;
      font-size: 14px;
      color: var(--muted);
    }}
    input, button, select {{
      border-radius: 10px;
      border: 1px solid var(--line);
      padding: 10px 12px;
      font: inherit;
    }}
    button {{
      background: var(--accent);
      color: white;
      border: 0;
      font-weight: 700;
      cursor: pointer;
    }}
    .toolbar {{
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      margin-bottom: 12px;
    }}
    .toolbar input, .toolbar select {{ min-width: 140px; }}
    .row {{ display: flex; gap: 8px; flex-wrap: wrap; }}
    .adapter-form {{ margin-top: 10px; }}
    .summary-note {{
      color: var(--muted);
      font-size: 12px;
      margin-top: 6px;
    }}
    .preset-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 8px;
      margin-bottom: 12px;
    }}
    .preset-btn {{
      text-align: left;
      min-height: 64px;
      line-height: 1.35;
    }}
  </style>
</head>
<body>
  <header>
    <h1>{title}</h1>
    <p>Local operator panel for gateway status, recent events, canonical payloads, logs and basic TX tests.</p>
  </header>
  <main>
    <section>
      <h2>Status</h2>
      <div id="status-cards" class="cards"></div>
    </section>
    <section>
      <h2>Recent Events</h2>
      <div id="events" class="list"></div>
    </section>
    <section>
      <h2>Canonical Inspector</h2>
      <pre id="event-detail">Select an event from the list.</pre>
    </section>
    <section>
      <h2>Test TX</h2>
      <div class="preset-grid">
        <button class="preset-btn" type="button" data-preset="position-demo">Send APRS Position
N2CALL-10 position with tactical name</button>
        <button class="preset-btn" type="button" data-preset="message-private">Send Private Message
N2CALL-10 -> N0CALL-10</button>
        <button class="preset-btn" type="button" data-preset="message-group">Send Group Message
N0CALL-10 -> GRUPA</button>
        <button class="preset-btn" type="button" data-preset="message-ping">Send Ping
N0CALL-10 -> GRUPA PING</button>
        <button class="preset-btn" type="button" data-preset="message-query">Send APRS Query
N0CALL-10 -> SP9PET-10 ?APRSS</button>
      </div>
      <form id="position-form">
        <label>Source ID / Callsign
          <input name="id" placeholder="Callsign / ID" value="GUI-DEMO">
        </label>
        <label>Latitude
          <input name="lat" placeholder="Latitude" value="50.06143">
        </label>
        <label>Longitude
          <input name="lon" placeholder="Longitude" value="19.93658">
        </label>
        <label>Position Comment
          <input name="message" placeholder="Message" value="gui test position">
        </label>
        <button type="submit">Send Position</button>
      </form>
      <hr>
      <form id="message-form">
        <label>Source ID / Callsign
          <input name="id" placeholder="Callsign / ID" value="GUI-DEMO">
        </label>
        <label>Target / Addressee
          <input name="target" placeholder="Target" value="N0CALL-10">
        </label>
        <label>Message Text
          <input name="message" placeholder="Message" value="gui test message">
        </label>
        <button type="submit">Send Message</button>
      </form>
      <pre id="tx-result">Waiting for action.</pre>
    </section>
    <section style="grid-column: 1 / -1;">
      <h2>APRS <-> CoT Symbol Map</h2>
      <div class="toolbar">
        <button id="symbol-map-refresh" type="button">Refresh Symbol Map</button>
      </div>
      <div class="cards">
        <div class="card">
          <div><strong>Default Categories</strong></div>
          <div id="symbol-defaults"></div>
        </div>
        <div class="card">
          <div><strong>Add / Update Exact Symbol</strong></div>
          <form id="symbol-form">
            <label>Symbol Table
              <input name="symbol_table" maxlength="1" placeholder="/" value="/">
            </label>
            <label>Symbol Code
              <input name="symbol_code" maxlength="1" placeholder=">" value=">">
            </label>
            <label>APRS Name
              <input name="aprs" placeholder="car">
            </label>
            <label>Category
              <input name="category" placeholder="vehicle">
            </label>
            <label>CoT Type
              <input name="cot_type" placeholder="a-f-G-E-V-C">
            </label>
            <button type="submit">Save Exact Mapping</button>
          </form>
        </div>
      </div>
      <div id="symbol-list" class="list" style="margin-top: 12px;"></div>
    </section>
    <section style="grid-column: 1 / -1;">
      <h2>Logs</h2>
      <div class="toolbar">
        <select id="log-level">
          <option value="">All Levels</option>
          <option value="DEBUG">DEBUG</option>
          <option value="INFO">INFO</option>
          <option value="WARNING">WARNING</option>
          <option value="ERROR">ERROR</option>
        </select>
        <input id="log-logger" placeholder="Filter by logger, e.g. status, agwpe, meshtastic">
        <label><input id="hide-gui-logs" type="checkbox" checked> Hide GUI logs</label>
        <label><input id="hide-adapter-logs" type="checkbox"> Hide adapter logs</label>
        <input id="log-exclude" placeholder="Exclude logger(s), comma separated">
        <button id="log-filter-btn" type="button">Apply Filter</button>
      </div>
      <div id="logs" class="list"></div>
    </section>
  </main>
  <script>
    const state = {{
      ...{initial},
      expandedAdapters: {{}},
      refreshPauseUntil: 0,
      symbolMap: null,
    }};

    function pauseRefresh(ms = 5000) {{
      state.refreshPauseUntil = Math.max(state.refreshPauseUntil, Date.now() + ms);
    }}

    function isRefreshPaused() {{
      return Date.now() < state.refreshPauseUntil;
    }}

    async function fetchJson(url, options) {{
      const response = await fetch(url, options);
      if (!response.ok) {{
        throw new Error(`${{response.status}} ${{response.statusText}}`);
      }}
      return response.json();
    }}

    function renderStatus(data) {{
      const root = document.getElementById('status-cards');
      root.querySelectorAll('details[data-adapter]').forEach((item) => {{
        state.expandedAdapters[item.dataset.adapter] = item.open;
      }});
      root.innerHTML = '';
      const statuses = data.statuses || {{}};
      const controls = data.controls || {{}};
      const counters = data.counters || {{}};
      for (const [name, info] of Object.entries(statuses)) {{
        const card = document.createElement('details');
        card.className = 'card';
        card.dataset.adapter = name;
        if (state.expandedAdapters[name]) {{
          card.open = true;
        }}
        const control = controls[name];
        let formHtml = '';
        if (control) {{
          const config = control.config || {{}};
          const editable = new Set(control.editable_fields || []);
          const activeClients = Array.isArray(config.active_clients) ? config.active_clients : [];
          const clientInfoHtml = activeClients.length ? `
            <div class="meta">Active clients (${{config.client_count ?? activeClients.length}}): ${{activeClients.join(', ')}}</div>
          ` : '';
          const renderField = (key, label, type = 'text') => editable.has(key) ? `
            <label>${{label}}
              <input data-key="${{key}}" type="${{type}}" value="${{config[key] ?? ''}}">
            </label>` : '';
          const checked = config.enabled ? 'checked' : '';
          formHtml = `
            <form data-adapter="${{name}}" class="adapter-form">
              ${{editable.has('enabled') ? `<label>Enabled <input data-key="enabled" type="checkbox" ${{checked}}></label>` : ''}}
              ${{editable.has('rx_monitor_enabled') ? `<label>AGWPE RX Monitor <input data-key="rx_monitor_enabled" type="checkbox" ${{config.rx_monitor_enabled ? 'checked' : ''}}></label>` : ''}}
              ${{renderField('host', 'Host')}}
              ${{renderField('port', 'Port', 'number')}}
              ${{renderField('reconnect_delay', 'Reconnect Delay (s)', 'number')}}
              ${{renderField('channel', 'Channel', 'number')}}
              ${{renderField('tx_callsign', 'TX Callsign')}}
              ${{renderField('tx_destination', 'TX Destination')}}
              ${{renderField('tx_path', 'TX Path')}}
              ${{editable.has('rx_enabled') ? `<label>RX Enabled <input data-key="rx_enabled" type="checkbox" ${{config.rx_enabled ? 'checked' : ''}}></label>` : ''}}
              ${{renderField('listen_url', 'Listen URL')}}
              ${{renderField('chat_listen_url', 'Chat Listen URL')}}
              ${{editable.has('pytak_no_hello') ? `<label>PyTAK No Hello <input data-key="pytak_no_hello" type="checkbox" ${{config.pytak_no_hello ? 'checked' : ''}}></label>` : ''}}
              ${{renderField('cot_url', 'CoT URL')}}
              ${{renderField('tak_proto', 'TAK Proto', 'number')}}
              ${{renderField('stale_seconds', 'Stale Seconds', 'number')}}
              ${{renderField('destination_id', 'Destination ID')}}
              ${{renderField('aprs_channel_index', 'Mesh Channel Index', 'number')}}
              ${{renderField('transport_mode', 'Mesh Transport Mode')}}
              ${{renderField('position_transport_mode', 'Position Mode')}}
              ${{editable.has('tak_rx_enabled') ? `<label>Mesh TAK RX <input data-key="tak_rx_enabled" type="checkbox" ${{config.tak_rx_enabled ? 'checked' : ''}}></label>` : ''}}
              ${{editable.has('tak_tx_enabled') ? `<label>Mesh TAK TX <input data-key="tak_tx_enabled" type="checkbox" ${{config.tak_tx_enabled ? 'checked' : ''}}></label>` : ''}}
              ${{editable.has('tak_detail_enabled') ? `<label>Mesh TAK Detail <input data-key="tak_detail_enabled" type="checkbox" ${{config.tak_detail_enabled ? 'checked' : ''}}></label>` : ''}}
              ${{editable.has('tak_detail_compress') ? `<label>Mesh TAK Compress <input data-key="tak_detail_compress" type="checkbox" ${{config.tak_detail_compress ? 'checked' : ''}}></label>` : ''}}
              ${{renderField('tak_detail_compress_threshold', 'Mesh TAK Compress Threshold', 'number')}}
              ${{renderField('server_name', 'Server Name')}}
              ${{renderField('title', 'Title')}}
              ${{clientInfoHtml}}
              <div class="row">
                <button type="submit">Save</button>
                <button type="button" data-reconnect="${{name}}">Reconnect</button>
              </div>
            </form>`;
        }}
        const detail = info.detail || 'no details';
        card.innerHTML = `
          <summary>
            <div class="summary-row">
              <div class="summary-title">
                <strong>${{name}}</strong>
                <div class="state ${{info.state}}">${{info.state}}</div>
              </div>
              <div class="meta">${{detail}}</div>
            </div>
            <div class="summary-note">Click to expand connection settings</div>
          </summary>
          <div class="summary-detail">
            <div class="meta">${{detail}}</div>
            ${{formHtml || '<div class="meta">No runtime controls available for this component.</div>'}}
          </div>
        `;
        card.addEventListener('toggle', () => {{
          state.expandedAdapters[name] = card.open;
        }});
        root.appendChild(card);
      }}
      const countersCard = document.createElement('div');
      countersCard.className = 'card';
      countersCard.innerHTML = `
        <div><strong>Counters</strong></div>
        <div class="meta">events=${{counters.events_total || 0}}, positions=${{counters.positions_total || 0}}, messages=${{counters.messages_total || 0}}, duplicates=${{counters.duplicates_total || 0}}</div>
      `;
      root.appendChild(countersCard);
    }}

    function renderEvents(items) {{
      const root = document.getElementById('events');
      root.innerHTML = '';
      for (const item of items) {{
        const isObject = item.display_type === 'object' || item.entity_kind === 'object' || item.position_type === 'object';
        const label = item.display_type || classifyEventLabel(item);
        const displayId = item.display_label || buildDisplayId(item, isObject);
        const objectMeta = isObject
          ? ` | object=${{item.object_name || item.id}} | owner=${{item.owner_id || '-'}} | symbol=${{item.symbol_table || ''}}${{item.symbol_code || ''}} | ts=${{item.object_timestamp_raw || '-'}}`
          : '';
        const messageLine = isObject
          ? `${{item.message || ''}}${{item.tactical_name ? ` | tactical=${{item.tactical_name}}` : ''}}`
          : (item.message || '');
        const row = document.createElement('div');
        row.className = 'item';
        row.innerHTML = `
          <div><strong>${{label}}</strong> ${{displayId}}</div>
          <div class="meta">${{new Date(item.time * 1000).toLocaleTimeString()}} | ${{item.source}} | ${{item.stage}} | adapter=${{item.adapter || '-'}} | ${{item.outcome || ''}} | ${{item.target || ''}}${{objectMeta}}</div>
          <div>${{messageLine}}</div>
        `;
        row.onclick = async () => {{
          const detail = await fetchJson(`/api/events/${{item.event_id}}`);
          document.getElementById('event-detail').textContent = JSON.stringify(detail, null, 2);
        }};
        root.appendChild(row);
      }}
    }}

    function classifyEventLabel(item) {{
      const subtype = String(item.display_type || item.event_subtype || item.position_type || '').toLowerCase();
      const target = String(item.target || '').trim().toUpperCase();
      const message = String(item.message || '').trim().toUpperCase();

      if (subtype === 'task') return 'task';
      if (subtype === 'status') return 'status';
      if (subtype === 'private_message') return 'private message';
      if (subtype === 'encrypted_message') return 'encrypted message';
      if (subtype === 'group_message') return 'group message';
      if (subtype === 'bulletin') return 'bulletin';
      if (subtype === 'ack') return 'ack';
      if (subtype === 'ping') return 'ping';
      if (subtype === 'query') return 'query';
      if (subtype === 'status_response') return 'status response';
      if (item.entity_kind === 'object' || item.position_type === 'object') return 'object';
      if (item.kind === 'position') return 'station';

      if (item.kind === 'message') {{
        if (target.startsWith('BLN')) return 'bulletin';
        if (target === 'GRUPA' || target === 'GROUP' || target === 'ALL') return 'group message';
        if (message.startsWith('?')) return 'query';
        if (message.startsWith('PING')) return 'ping';
        if (target) return 'private message';
        return 'message';
      }}

      return subtype || item.kind || 'event';
    }}

    function buildDisplayId(item, isObject) {{
      if (isObject) {{
        return item.tactical_name || item.object_name || item.id;
      }}

      if (item.kind === 'message') {{
        const source = item.id || '-';
        const target = item.target || '';
        return target ? `${{source}} -> ${{target}}` : source;
      }}

      return item.id;
    }}

    function renderLogs(items) {{
      const root = document.getElementById('logs');
      root.innerHTML = '';
      for (const item of items) {{
        const row = document.createElement('div');
        row.className = 'item';
        row.innerHTML = `
          <div><strong>${{item.level}}</strong> ${{item.logger}}</div>
          <div class="meta">${{new Date(item.time * 1000).toLocaleTimeString()}}</div>
          <div>${{item.message}}</div>
        `;
        root.appendChild(row);
      }}
    }}

    function renderSymbolMap(mappingDocument) {{
      state.symbolMap = mappingDocument;

      const defaultsRoot = window.document.getElementById('symbol-defaults');
      defaultsRoot.innerHTML = '';
      const defaults = mappingDocument.default || {{}};
      for (const [category, cotType] of Object.entries(defaults)) {{
        const form = document.createElement('form');
        form.className = 'adapter-form';
        form.dataset.symbolDefault = category;
        form.innerHTML = `
          <label>${{category}}
            <input name="cot_type" value="${{cotType || ''}}">
          </label>
          <div class="row">
            <button type="submit">Save</button>
          </div>
        `;
        defaultsRoot.appendChild(form);
      }}

      const listRoot = window.document.getElementById('symbol-list');
      listRoot.innerHTML = '';
      const symbols = Object.entries(mappingDocument.symbols || {{}}).sort(([left], [right]) => left.localeCompare(right));
      for (const [key, value] of symbols) {{
        const row = document.createElement('div');
        row.className = 'item';
        row.innerHTML = `
          <div><strong>${{key}}</strong> ${{value.aprs || '-'}}</div>
          <div class="meta">category=${{value.category || '-'}} | cotType=${{value.cotType || '-'}}</div>
          <div class="row" style="margin-top: 8px;">
            <button type="button" data-symbol-edit="${{key}}">Load To Form</button>
            <button type="button" data-symbol-delete="${{key}}">Delete</button>
          </div>
        `;
        listRoot.appendChild(row);
      }}
    }}

    async function updateAdapterConfig(name, payload) {{
      const result = await fetchJson(`/api/adapters/${{name}}/config`, {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify(payload),
      }});
      document.getElementById('tx-result').textContent = JSON.stringify(result, null, 2);
    }}

    async function reconnectAdapter(name) {{
      const result = await fetchJson(`/api/adapters/${{name}}/reconnect`, {{
        method: 'POST',
      }});
      document.getElementById('tx-result').textContent = JSON.stringify(result, null, 2);
    }}

    async function refreshSymbolMap() {{
      const mappingDocument = await fetchJson('/api/symbol-map');
      renderSymbolMap(mappingDocument);
      bindSymbolMapForms();
    }}

    async function saveSymbolDefault(category, cotType) {{
      const result = await fetchJson(`/api/symbol-map/defaults/${{encodeURIComponent(category)}}`, {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({{ cot_type: cotType }}),
      }});
      document.getElementById('tx-result').textContent = JSON.stringify(result, null, 2);
      renderSymbolMap(result.document);
      bindSymbolMapForms();
    }}

    async function saveExactSymbolMapping(payload) {{
      const symbolKey = `${{payload.symbol_table || ''}}${{payload.symbol_code || ''}}`;
      const result = await fetchJson(`/api/symbol-map/symbols/${{encodeURIComponent(symbolKey)}}`, {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify(payload),
      }});
      document.getElementById('tx-result').textContent = JSON.stringify(result, null, 2);
      renderSymbolMap(result.document);
      bindSymbolMapForms();
    }}

    async function deleteExactSymbolMapping(symbolKey) {{
      const result = await fetchJson(`/api/symbol-map/symbols/${{encodeURIComponent(symbolKey)}}`, {{
        method: 'DELETE',
      }});
      document.getElementById('tx-result').textContent = JSON.stringify(result, null, 2);
      renderSymbolMap(result.document);
      bindSymbolMapForms();
    }}

    async function sendPositionPayload(payload) {{
      const result = await fetchJson('/api/test/send-position', {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify(payload),
      }});
      document.getElementById('tx-result').textContent = JSON.stringify(result, null, 2);
      await refresh();
    }}

    async function sendMessagePayload(payload) {{
      const result = await fetchJson('/api/test/send-message', {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify(payload),
      }});
      document.getElementById('tx-result').textContent = JSON.stringify(result, null, 2);
      await refresh();
    }}

    function bindPresetButtons() {{
      const presets = {{
        'position-demo': async () => sendPositionPayload({{
          id: 'N2CALL-10',
          lat: 50.08617,
          lon: 19.92450,
          message: 'n0test',
        }}),
        'message-private': async () => sendMessagePayload({{
          id: 'N2CALL-10',
          target: 'N0CALL-10',
          message: 'test',
        }}),
        'message-group': async () => sendMessagePayload({{
          id: 'N2CALL-10',
          target: 'GRUPA',
          message: 'wiadomosc grupowa',
        }}),
        'message-ping': async () => sendMessagePayload({{
          id: 'N2CALL-10',
          target: 'GRUPA',
          message: 'PING',
        }}),
        'message-query': async () => sendMessagePayload({{
          id: 'N2CALL-10',
          target: 'N0CALL-10',
          message: '?APRSS',
        }}),
      }};

      document.querySelectorAll('[data-preset]').forEach((button) => {{
        if (button.dataset.bound === '1') return;
        button.dataset.bound = '1';
        button.addEventListener('click', async () => {{
          pauseRefresh(10000);
          const handler = presets[button.dataset.preset];
          if (handler) {{
            await handler();
          }}
        }});
      }});
    }}

    function bindAdapterForms() {{
      document.querySelectorAll('.adapter-form').forEach((form) => {{
        if (form.dataset.bound === '1') return;
        form.dataset.bound = '1';
        form.addEventListener('focusin', () => pauseRefresh(15000));
        form.addEventListener('change', () => pauseRefresh(15000));
        form.addEventListener('submit', async (event) => {{
          event.preventDefault();
          pauseRefresh(15000);
          const name = form.dataset.adapter;
          const payload = {{}};
          form.querySelectorAll('[data-key]').forEach((input) => {{
            const key = input.dataset.key;
            if (input.type === 'checkbox') {{
              payload[key] = input.checked;
            }} else if (input.type === 'number') {{
              payload[key] = input.value === '' ? null : Number(input.value);
            }} else {{
              payload[key] = input.value;
            }}
          }});
          await updateAdapterConfig(name, payload);
          await refresh();
        }});
      }});
      document.querySelectorAll('[data-reconnect]').forEach((button) => {{
        if (button.dataset.bound === '1') return;
        button.dataset.bound = '1';
        button.addEventListener('click', async () => {{
          pauseRefresh(10000);
          await reconnectAdapter(button.dataset.reconnect);
          await refresh();
        }});
      }});
    }}

    function bindSymbolMapForms() {{
      document.querySelectorAll('[data-symbol-default]').forEach((form) => {{
        if (form.dataset.bound === '1') return;
        form.dataset.bound = '1';
        form.addEventListener('submit', async (event) => {{
          event.preventDefault();
          pauseRefresh(8000);
          const category = form.dataset.symbolDefault;
          const cotType = form.querySelector('[name="cot_type"]').value;
          await saveSymbolDefault(category, cotType);
        }});
      }});

      const symbolForm = document.getElementById('symbol-form');
      if (symbolForm.dataset.bound !== '1') {{
        symbolForm.dataset.bound = '1';
        symbolForm.addEventListener('submit', async (event) => {{
          event.preventDefault();
          pauseRefresh(8000);
          const form = new FormData(symbolForm);
          const payload = Object.fromEntries(form.entries());
          await saveExactSymbolMapping(payload);
        }});
      }}

      document.querySelectorAll('[data-symbol-edit]').forEach((button) => {{
        if (button.dataset.bound === '1') return;
        button.dataset.bound = '1';
        button.addEventListener('click', () => {{
          const key = button.dataset.symbolEdit;
          const symbol = (state.symbolMap && state.symbolMap.symbols && state.symbolMap.symbols[key]) || {{}};
          const form = document.getElementById('symbol-form');
          form.querySelector('[name="symbol_table"]').value = key.slice(0, 1);
          form.querySelector('[name="symbol_code"]').value = key.slice(1, 2);
          form.querySelector('[name="aprs"]').value = symbol.aprs || '';
          form.querySelector('[name="category"]').value = symbol.category || '';
          form.querySelector('[name="cot_type"]').value = symbol.cotType || '';
          pauseRefresh(5000);
        }});
      }});

      document.querySelectorAll('[data-symbol-delete]').forEach((button) => {{
        if (button.dataset.bound === '1') return;
        button.dataset.bound = '1';
        button.addEventListener('click', async () => {{
          pauseRefresh(8000);
          await deleteExactSymbolMapping(button.dataset.symbolDelete);
        }});
      }});
    }}

    async function refresh() {{
      if (isRefreshPaused()) {{
        return;
      }}
      try {{
        const level = document.getElementById('log-level').value;
        const logger = document.getElementById('log-logger').value;
        const excludeLogger = document.getElementById('log-exclude').value;
        const hideGuiLogs = document.getElementById('hide-gui-logs').checked;
        const hideAdapterLogs = document.getElementById('hide-adapter-logs').checked;
        const excludeParts = [];
        if (hideGuiLogs) {{
          excludeParts.push('gui');
        }}
        if (hideAdapterLogs) {{
          excludeParts.push(
            'agwpe',
            'agwpe.server',
            'sartrack.tcp',
            'meshtastic',
            'cot',
            'kiss'
          );
        }}
        if (excludeLogger) {{
          excludeParts.push(...excludeLogger.split(',').map((item) => item.trim()).filter(Boolean));
        }}
        const logQuery = new URLSearchParams({{limit: '80'}});
        if (level) logQuery.set('level', level);
        if (logger) logQuery.set('logger_name', logger);
        if (excludeParts.length) logQuery.set('exclude_logger', excludeParts.join(','));
        const [status, events, logs] = await Promise.all([
          fetchJson('/api/status'),
          fetchJson('/api/events/recent?limit=30'),
          fetchJson(`/api/logs?${{logQuery.toString()}}`),
        ]);
        renderStatus(status);
        renderEvents(events.items || []);
        renderLogs(logs.items || []);
        bindAdapterForms();
        bindPresetButtons();
        if (!state.symbolMap) {{
          await refreshSymbolMap();
        }}
      }} catch (error) {{
        document.getElementById('tx-result').textContent = `Refresh failed: ${{error.message}}`;
      }}
    }}

    document.getElementById('position-form').addEventListener('submit', async (event) => {{
      event.preventDefault();
      pauseRefresh(10000);
      const form = new FormData(event.target);
      const payload = Object.fromEntries(form.entries());
      await sendPositionPayload(payload);
    }});

    document.getElementById('message-form').addEventListener('submit', async (event) => {{
      event.preventDefault();
      pauseRefresh(10000);
      const form = new FormData(event.target);
      const payload = Object.fromEntries(form.entries());
      await sendMessagePayload(payload);
    }});

    document.getElementById('log-filter-btn').addEventListener('click', async () => {{
      pauseRefresh(3000);
      await refresh();
    }});

    document.getElementById('symbol-map-refresh').addEventListener('click', async () => {{
      pauseRefresh(3000);
      await refreshSymbolMap();
    }});

    refresh();
    setInterval(refresh, 3000);
  </script>
</body>
</html>"""
