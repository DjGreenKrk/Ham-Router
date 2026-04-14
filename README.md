# Ham Router

`Ham Router` is an offline field gateway for bridging SAR and radio-centric tools:

- `SARTrack`
- `APRS / Dire Wolf / AGWPE`
- `Meshtastic`
- `CoT / ATAK` as a future-facing output path

The current project focus is practical field interoperability, with the primary working direction:

`SARTrack -> Gateway -> Meshtastic -> ATAK Meshtastic Plugin`

APRS remains an important transport and interoperability layer, especially around Dire Wolf and SARTrack integration.

## What It Does Today

Current implemented or partially implemented features:

- asyncio-based gateway runtime
- central event routing for `PositionEvent` and `MessageEvent`
- APRS RX over `AGWPE`
- APRS parsing for:
  - position packets starting with `!` and `=`
  - text messages starting with `::`
- safe AGWPE frame handling with payload bounds checking
- deduplication and basic loop protection for APRS-origin events
- SARTrack TCP input server
- Meshtastic adapter with TCP connection handling, reconnect logic, and outbound stubs
- CoT adapter stub using a canonical internal representation
- local web operator panel for:
  - connection status
  - recent events
  - canonical event inspector
  - log viewer
  - test TX actions
  - runtime adapter reconfiguration
- persistent operator configuration stored in `config.py`

## Architecture

At a high level, the gateway is organized like this:

- `core/`
  - shared models
  - router
  - deduplication
  - in-memory state store for GUI/status/logging
- `aprs/`
  - AGWPE adapter
  - APRS parser
  - APRS packet generation helpers
- `sartrack/`
  - TCP server
  - tolerant line parser
- `mesh/`
  - Meshtastic adapter
  - packet normalization/parser
- `cot/`
  - CoT stub adapter
  - XML generation helpers
- `gui/`
  - FastAPI-based local operator panel
- `utils/`
  - logging setup

Main runtime entrypoint:

- [main.py](main.py)

Main operator configuration:

- [config.py](config.py)

## Current Data Flows

Working or partially working flows in the current repository:

1. `SARTrack -> KISS -> Dire Wolf -> AGWPE -> Ham Router`
2. `SARTrack TCP -> Ham Router -> Router -> Meshtastic adapter`
3. `APRS position/message -> internal canonical event -> Router`
4. `Router -> Meshtastic stub / waypoint-style transport logic`
5. `Router -> CoT stub`

Target long-term flow:

`SARTrack -> Ham Router -> Meshtastic -> ATAK Meshtastic Plugin`

## Configuration

All user-facing connection settings are centralized in:

- [config.py](config.py)

That file is intended to be the single place to edit:

- IP addresses
- ports
- callsigns
- enabled/disabled adapters
- demo injection settings
- GUI bind host/port
- Meshtastic adapter list

Important sections inside `config.py`:

- `AGWPE`
- `KISS`
- `SARTRACK_TCP`
- `COT`
- `GUI`
- `DEMO`
- `MESH_ADAPTERS`
- `MESH_CALLSIGN_ALIASES`

The GUI can change selected adapter settings at runtime and persist them back into `config.py`, so a machine restart should come back with the same operator-configured values.

## Requirements

Python dependencies are listed in [requirements.txt](requirements.txt):

- `meshtastic`
- `fastapi`
- `uvicorn`
- `paho-mqtt`

Python 3.11+ is recommended.

## Quick Start

### Windows PowerShell

```powershell
git clone <your-repo-url> ham-router
cd .\ham-router
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python .\main.py
```

### Linux / macOS

```bash
git clone <your-repo-url> ham-router
cd ham-router
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

## Local Services and Defaults

Default values are defined in `config.py`. At the time of writing, the default development layout is:

- AGWPE: `127.0.0.1:8000`
- KISS: `127.0.0.1:8001`
- SARTrack TCP: `0.0.0.0:8005`
- GUI: `127.0.0.1:8080`
- Meshtastic adapters:
  - `mesh4405` enabled by default
  - `mesh4404` disabled by default
  - `mesh4406` disabled by default

## Operator Panel

The local GUI is a lightweight operator panel intended for diagnostics and field testing, not a full end-user application.

Features currently exposed:

- component status cards
- collapsible connection controls
- recent event list
- canonical event inspector
- test position/message injection
- log filtering by level and logger
- manual reconnect actions

By default it binds to:

- `http://127.0.0.1:8080`

## APRS Support

Current APRS support includes:

- AGWPE connection and reconnect loop
- monitor frame RX
- APRS position parsing
- APRS text message parsing
- tactical name extraction from APRS payload/comment where available
- APRS TX helper usage for demo/test events

The gateway is intentionally defensive:

- malformed AGWPE payloads should not crash the process
- unsupported APRS payloads are logged and ignored
- duplicate monitor frames are filtered

## Meshtastic Support

Current Meshtastic support is still evolving.

Implemented today:

- TCP adapter wrapper
- reconnect/backoff logic
- connection-state logging
- outbound position/message shaping
- callsign alias table scaffolding

Still in progress:

- stable compatibility across different TCP-exposed radios/nodes
- richer inbound packet handling
- persistent APRS-to-node identity mapping
- more complete message bridging behavior

## CoT / ATAK Support

CoT remains in the repository as a future-facing integration path.

Current state:

- internal canonical event translation exists
- CoT XML generation stub exists
- no full TAK Server integration is implemented here yet
- no custom ATAK plugin is being built in this stage

## Logging

The gateway produces operational logs and also mirrors them into the GUI state store.

Useful areas to inspect while debugging:

- `logs/gateway.log`
- GUI log panel
- adapter-specific logger names such as:
  - `agwpe`
  - `sartrack.tcp`
  - `meshtastic.mesh4405`
  - `cot`
  - `gui`
  - `router`

## Project Status

This repository is an active MVP / integration lab, not a finished product.

That means:

- some adapters are real enough for field debugging
- some paths are still stubs by design
- transport behavior is being hardened incrementally
- the operator GUI is meant to support testing and troubleshooting first

## Known Limitations

- Meshtastic TCP interoperability is still environment-dependent
- KISS is not yet implemented as a full production adapter here
- CoT is currently a stub output, not a full TAK stack
- configuration persistence currently focuses on selected adapters and operator-facing settings
- GUI layout is intentionally simple and still evolving

## Development Notes

If you want to contribute or extend the gateway, the most important places to start are:

- [config.py](config.py)
- [main.py](main.py)
- [core/router.py](core/router.py)
- [aprs/parser.py](aprs/parser.py)
- [aprs/agwpe.py](aprs/agwpe.py)
- [mesh/adapter.py](mesh/adapter.py)
- [sartrack/tcp_server.py](sartrack/tcp_server.py)
- [gui/server.py](gui/server.py)

## License

No license file has been added yet.
If you plan to publish this repository publicly, adding a license should be one of the next steps.
