# Ham Router

`Ham Router` is an offline field gateway for bridging SAR and radio-centric tools in a controlled local environment:

- `SARTrack`
- `APRS / Dire Wolf / AGWPE`
- `Meshtastic`
- `CoT / ATAK` as a future-facing output path

The current practical direction is:

`SARTrack -> Ham Router -> Meshtastic -> ATAK Meshtastic Plugin`

At the same time, APRS remains a first-class transport inside the project, especially for `SARTrack <-> Dire Wolf <-> gateway` interoperability and diagnostics.

## Current Status

What is already implemented in the repository today:

- asyncio-based gateway runtime
- central routing for `PositionEvent` and `MessageEvent`
- defensive AGWPE RX with frame-size validation
- AGWPE monitor RX and APRS TX
- local APRS-IS style server for SARTrack clients
- APRS parser with working support for:
  - station positions
  - APRS objects
  - private messages
  - `ack`
  - encrypted SARTrack APRS messages like `[N1,...`
  - group messages like `TEAM1`
  - bulletins like `BLN1`
  - `PING`
  - queries like `?APRSS`
  - SARTrack-style status responses like `!SARTrack v1.40C ...`
- tactical name extraction from comments such as `[:testpin`
- APRS object timestamp extraction from `DDHHMMz`
- object symbol preservation via `symbol_table` and `symbol_code`
- deduplication and basic loop protection
- local web operator panel with status, events, logs and test TX
- runtime config persistence back into `config.py`
- Meshtastic TCP adapter with reconnect/backoff logic and outbound shaping
- CoT adapter stub with a cleaner distinction between stations and objects

## Architecture

Main project areas:

- `core/`
  - shared models
  - router
  - deduplication cache
  - in-memory state store used by GUI and logs
- `aprs/`
  - AGWPE client adapter
  - AGWPE server adapter
  - APRS-IS style local server
  - APRS parser
  - APRS packet generators
- `sartrack/`
  - SARTrack TCP server
  - SARTrack APRS client
- `mesh/`
  - Meshtastic TCP adapter
  - Meshtastic packet normalization/parser
- `cot/`
  - CoT stub adapter
  - XML generation helpers
- `gui/`
  - FastAPI-based operator panel
- `utils/`
  - logging setup

Preferred public module layout:

- `aprs/`
  - `adapter.py` for transport-facing APRS adapters
  - `encoder.py` for APRS packet builders
  - `parser.py` for `raw -> canonical -> internal event`
- `sartrack/`
  - `adapter.py` for SARTrack transport adapters
  - `parser.py` for `raw -> canonical -> internal event`
- `mesh/`
  - `adapter.py` for Meshtastic transport integration
  - `decoder.py` for `raw -> internal event`
  - `encoder.py` for `internal event -> mesh payload`
  - `filter.py` for outbound throttling/dedup shaping
  - `parser.py` for lower-level packet normalization into canonical form
- `cot/`
  - `adapter.py` for CoT-facing adapter entrypoints
  - `encoder.py` for `internal event -> CoT XML/canonical`
  - `parser.py` for `CoT XML -> canonical -> internal event`

Historical implementation modules still exist under names like `generator.py`, `cot_encoder.py`, `mesh_encoder.py` or `mesh_decoder.py`.
They are intentionally kept as implementation backends for now, while the newer `adapter/parser/encoder/decoder/filter` modules are the preferred human-facing entrypoints when extending the repo.

Main runtime entrypoint:

- [main.py](main.py)

Main operator configuration:

- [config.py](config.py)

## Event Pipeline

The preferred mental model for the gateway is:

`RX protocol -> parser/decoder -> canonical data -> internal event -> router -> encoder -> TX protocol`

In plain language:

1. An ingress adapter receives raw network or radio-facing data.
2. A protocol parser or decoder translates that payload into a canonical/internal shape.
3. The router deduplicates and dispatches the resulting event.
4. Egress adapters encode that internal event into their own transport format.

Text diagram:

```text
APRS / SARTrack / Mesh / CoT RX
            |
            v
   parser / decoder layer
            |
            v
      canonical structure
            |
            v
 PositionEvent / MessageEvent
            |
            v
           router
            |
     +------+------+------+
     |             |      |
     v             v      v
   APRS TX      Mesh TX  CoT TX
    encoder     encoder  encoder
```

This is the main rule to keep in mind while extending the codebase:

- decoding belongs in `parser.py` or `decoder.py`
- event mapping belongs close to the parser/decoder layer
- routing belongs in `core/router.py`
- transport-specific output shaping belongs in `encoder.py`
- socket/session handling belongs in `adapter.py`

## Internal Event Model

The gateway no longer treats every APRS position as the same kind of thing.

`PositionEvent` now distinguishes between:

- `station`
- `object`

This matters because a SARTrack station and a SARTrack object are not the same semantic entity.

Examples:

- station position:
  - callsign-driven
  - typically an operator, radio, node or client
- APRS object:
  - generated object id like `M21590410`
  - human-entered tactical name like `testpin`
  - owner/source callsign like `N0CALL-10`
  - APRS icon preserved as `symbol_table + symbol_code`

This distinction is already used in:

- APRS TX
- GUI recent events
- CoT shaping
- Meshtastic outbound payload shaping

## Working Data Flows

Working or partially working flows in the current repository:

1. `SARTrack -> KISS -> Dire Wolf -> AGWPE -> Ham Router`
2. `SARTrack -> local APRS-IS server -> Ham Router`
3. `APRS position/object/message -> internal event -> router`
4. `Router -> Meshtastic adapter`
5. `Router -> CoT stub`

Useful current APRS path for SARTrack clients:

`SARTrack -> APRS-IS server (port 10152) -> Ham Router`

This path is especially useful for:

- multi-client SARTrack testing on LAN
- APRS object transport
- message-type diagnostics
- GUI visibility into what the clients are actually sending

## APRS Support

Current APRS support includes:

- AGWPE client with reconnect loop
- AGWPE server adapter
- APRS-IS style local server for SARTrack
- defensive RX that ignores malformed or unsupported payloads instead of crashing
- APRS TX helpers for position, object and message packets

Implemented APRS parsing:

- station positions beginning with `!` and `=`
- APRS objects beginning with `;`
- APRS messages beginning with `:`

Recognized APRS message subtypes:

- `private_message`
- `ack`
- `encrypted_message`
- `group_message`
- `bulletin`
- `ping`
- `query`
- `status_response`

Implemented object parsing details:

- `object_name`
- `owner_callsign`
- `object_timestamp_raw`
- normalized `object_timestamp_utc`
- `symbol_table`
- `symbol_code`
- comment text
- tactical name from `[:...`

The parser is intentionally tolerant:

- malformed frames are ignored with warnings
- unsupported payloads do not crash the gateway
- duplicate monitor frames from AGWPE kinds like `T` and `U` are filtered

## Meshtastic Support

Current Meshtastic support is still evolving, but the adapter is no longer just a placeholder.

Implemented today:

- TCP connection wrapper with quiet-start connect behavior
- reconnect backoff
- connection-state logging
- outbound message shaping
- outbound position shaping
- waypoint-oriented transport mode
- distinction between APRS `station` and APRS `object`
- callsign alias table scaffolding

Current default configuration uses a single adapter:

- `mesh4405`

Still in progress:

- stable compatibility across all Meshtastic TCP-exposed radios/nodes
- richer inbound packet handling
- persistent APRS-to-node mapping beyond the current scaffolding
- special handling for APRS message subtypes on mesh transport

## CoT / ATAK Support

CoT remains in the repo as a future-facing integration path rather than the main current transport.

Implemented today:

- canonical event shaping for CoT
- XML generation stub
- different treatment for:
  - `station`
  - `object`

Current state:

- not a full TAK Server integration
- not a custom ATAK plugin effort
- intended mainly as a future extension point

## Operator Panel

The local GUI is a lightweight operator panel for diagnostics, operator testing and runtime control.

Current GUI features:

- component status cards
- collapsible connection controls
- runtime adapter enable/disable and reconfiguration
- manual reconnect actions
- recent event list
- canonical event inspector
- test TX actions
- log filtering by level/logger
- active client visibility for the APRS-IS server

Recent Events are now more operator-friendly and no longer just show raw `position/message`.

Examples of labels the panel can show:

- `station`
- `object`
- `private message`
- `ack`
- `encrypted message`
- `group message`
- `bulletin`
- `ping`
- `query`
- `status response`

Display behavior:

- stations are shown by callsign
- objects are shown by `tactical_name` first
- technical object id stays visible in metadata
- messages are shown as `source -> target`

Default GUI bind:

- `http://127.0.0.1:8080`

## Configuration

All operator-facing connection settings are centralized in:

- [config.py](config.py)

That file is the main place to edit:

- IP addresses
- ports
- callsigns
- enabled/disabled adapters
- demo settings
- GUI bind host/port
- logging toggles
- Meshtastic connection settings

Important config sections:

- `AGWPE`
- `AGWPE_SERVER`
- `APRS_IS_SERVER`
- `KISS`
- `SARTRACK_TCP`
- `SARTRACK_APRS`
- `COT`
- `GUI`
- `LOGGING`
- `DEMO`
- `MESH_ADAPTERS`
- `MESH_CALLSIGN_ALIASES`

The GUI can modify selected runtime settings and persist them back into `config.py`, so an operator-configured setup should survive a process restart or machine reboot.

## Local Services and Defaults

At the time of writing, the default development layout is:

- AGWPE client: `127.0.0.1:8000`
- KISS: `127.0.0.1:8001`
- APRS-IS server: `0.0.0.0:10152`
- SARTrack TCP: `0.0.0.0:8005`
- GUI: `127.0.0.1:8080`
- Meshtastic adapter: `mesh4405`

Current default config in `config.py` has:

- `APRS_IS_SERVER` enabled
- GUI enabled
- single Meshtastic adapter entry present
- AGWPE disabled by default
- CoT disabled by default

## Recommended Startup Modes

The project can be run in a few different ways, but two modes are currently the most practical.

### Mode 1: SARTrack + Dire Wolf + AGWPE

Use this when:

- you want SARTrack to speak through Dire Wolf
- you want APRS traffic visible in Dire Wolf logs and audio
- you want to compare Ham Router behavior with classic APRS transport diagnostics

Typical path:

`SARTrack -> KISS -> Dire Wolf -> AGWPE -> Ham Router`

### Mode 2: SARTrack Clients + Local APRS-IS Server

Use this when:

- you want multiple SARTrack clients to connect over LAN
- you want easier inspection of raw APRS frames
- you want to test APRS objects and message subtypes without AGWPE monitor quirks

Typical path:

`SARTrack -> local APRS-IS server -> Ham Router`

This mode is currently especially useful for:

- object transport
- tactical name validation
- message subtype testing
- multi-client diagnostics

## Practical Scenarios

### Scenario 1: SARTrack + Dire Wolf + AGWPE

This is the classic radio-style setup.

Suggested components:

- SARTrack in HAM/APRS mode
- Dire Wolf with:
  - KISS enabled for SARTrack
  - AGWPE enabled for Ham Router
- Ham Router with `AGWPE.enabled=True`

Typical wiring:

1. SARTrack sends APRS through KISS to Dire Wolf.
2. Dire Wolf exposes decoded APRS frames through AGWPE.
3. Ham Router receives APRS via AGWPE.
4. Ham Router parses, normalizes, deduplicates and routes events further.

Why use it:

- good APRS transport realism
- easy to compare Ham Router logs with Dire Wolf logs
- useful when you want Dire Wolf as the APRS diagnostic layer

### Scenario 2: SARTrack Clients + Local APRS-IS Server

This is the cleaner LAN/integration setup.

Suggested components:

- one or more SARTrack clients
- Ham Router with `APRS_IS_SERVER.enabled=True`
- optional GUI enabled for live inspection

Typical wiring:

1. SARTrack clients connect to Ham Router on APRS-IS style TCP port `10152`.
2. Clients send APRS position, object and message frames directly.
3. Ham Router parses the frames and classifies them into stations, objects and message subtypes.
4. Events become visible in the GUI and can be routed onward.

Why use it:

- simpler than placing Dire Wolf in the middle
- very useful for APRS object testing
- better for multi-client SARTrack debugging on LAN
- easier to inspect exact raw APRS frames directly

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

## Requirements

Python dependencies are listed in [requirements.txt](requirements.txt).

Important runtime dependencies include:

- `meshtastic`
- `fastapi`
- `uvicorn`
- `paho-mqtt`

Python `3.11+` is recommended.

For GitHub automatic dependency submission with Python, the repository is prepared with:

- root-level `requirements.txt`
- root-level `.python-version`
- `.github/dependabot.yml` for regular dependency update checks

Important GitHub behavior:

- Python autosubmission only runs when `requirements.txt` exists in the repository root
- GitHub's Python autosubmission also requires `.python-version`
- automatic dependency submission itself is enabled in repository settings, not by a repo file alone

## Logging

The gateway writes operational logs and also mirrors them into the GUI state store.

Useful places to inspect during debugging:

- `logs/gateway.log`
- GUI log panel

Useful logger names include:

- `main`
- `router`
- `agwpe`
- `agwpe.server`
- `aprs.is`
- `aprs.parser`
- `sartrack.tcp`
- `sartrack.aprs`
- `meshtastic.mesh4405`
- `cot`
- `gui`

Log formatting is intended to make flow direction visible quickly, for example:

- `RX | ...`
- `TX | ...`
- `STATE | ...`
- `ROUTE | ...`
- `DROP | ...`

## Testing

There is now a small regression test set around APRS parsing, especially for APRS objects and SARTrack APRS message patterns.

Current tested areas include:

- APRS objects with different icon encodings
- tactical name extraction
- object timestamps
- private messages
- `ack`
- encrypted SARTrack APRS messages
- group messages
- bulletins
- `PING`
- `?APRSS`
- SARTrack status responses

Run tests with:

```bash
python -m unittest tests.test_aprs_parser
```

## GitHub Dependency Submission

This repository is prepared for GitHub's Python automatic dependency submission so GitHub can detect transitive dependencies and raise Dependabot alerts for supported vulnerabilities.

Prepared in-repo:

- [requirements.txt](requirements.txt)
- [.python-version](.python-version)
- [.github/dependabot.yml](.github/dependabot.yml)

Still required in GitHub repository settings:

1. Enable `Dependency graph`
2. Enable `GitHub Actions`
3. Enable `Automatic dependency submission`

GitHub will then watch pushes, run the ecosystem-specific dependency graph build, and submit detected dependencies automatically.

## Known Limitations

- Meshtastic TCP interoperability is still environment-dependent
- KISS is not yet implemented as a full production adapter in this repo
- CoT is still a stub output, not a full TAK stack
- message subtype routing to mesh is not yet fully specialized
- SARTrack and APRS client behavior can still vary depending on external application state
- the GUI is intentionally pragmatic and still evolving

## Development Notes

Good starting points when extending the gateway:

- [config.py](config.py)
- [main.py](main.py)
- [core/model.py](core/model.py)
- [core/router.py](core/router.py)
- [aprs/adapter.py](aprs/adapter.py)
- [aprs/parser.py](aprs/parser.py)
- [sartrack/adapter.py](sartrack/adapter.py)
- [sartrack/parser.py](sartrack/parser.py)
- [mesh/adapter.py](mesh/adapter.py)
- [mesh/decoder.py](mesh/decoder.py)
- [mesh/encoder.py](mesh/encoder.py)
- [cot/adapter.py](cot/adapter.py)
- [cot/parser.py](cot/parser.py)
- [gui/server.py](gui/server.py)

## License

No license file has been added yet.
If you plan to publish the repository publicly, adding a license should be one of the next steps.
