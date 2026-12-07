# GIBSON Agent & Developer Guide

> **Quick Context for Agents**: GIBSON (*Generative Interface for Biological / Synthetic Operative Networks*) is a dual-system tabletop RPG web application built with **FastAPI**, **PostgreSQL (asyncpg)**, **Vanilla JS/HTML5**, and an on-device **Apple Silicon MLX speech recognition** pipeline. It powers live campaigns for two games: **The Sprawl** (Cyberpunk PbtA) and **Dungeon World** (Fantasy PbtA).

---

## Table of Contents
1. [High-Level Architecture](#high-level-architecture)
2. [Codebase Map](#codebase-map)
3. [Environment & Prerequisites](#environment--prerequisites)
4. [Database & Data Modeling](#database--data-modeling)
5. [Data Seeding & Ingestion Pipeline](#data-seeding--ingestion-pipeline)
6. [API Route Reference](#api-route-reference)
7. [Real-Time WebSocket Systems](#real-time-websocket-systems)
8. [Live Transcription (separate process)](#8-live-transcription-separate-process)
9. [Frontend Structure & UI Design](#frontend-structure--ui-design)
10. [Known Gotchas, Quirks & Pitfalls](#known-gotchas-quirks--pitfalls)
11. [Agent Playbook: Common Tasks](#agent-playbook-common-tasks)

---

## 1. High-Level Architecture

```
                        +---------------------------------------+
                        |           Browser Clients             |
                        |   - Static Character Sheets (Sprawl/DW)|
                        |   - Virtual Tabletops (Draggable Maps)|
                        |   - GM Control Panels                 |
                        +-------------------+-------------------+
                                            |
                         HTTP / REST        |  WebSockets (/ws/...)
                                            v
+-------------------------------------------------------------------------------+
|                             FastAPI App (main.py)                             |
|  - Server: Hypercorn (ASGI)                                                   |
|  - Lifespan: DB connection pool                                               |
+-------------------+---------------------------------------+-------------------+
                    |                                       |
                    v                                       v
     +------------------------------+       +-------------------------------+
     |  PostgreSQL Database (asyncpg) |       |  gibson/listen.py (separate   |
     |  - schema.sql                |       |  process): live diarized ASR, |
     |  - Dual schemas:             |       |  MLX on Apple Silicon         |
     |    * Sprawl tables           |       |                               |
     |    * DW tables (`dw_*`)      |       |                               |
     +------------------------------+       +-------------------------------+
```

The application runs a unified server handling two distinct Powered by the Apocalypse (PbtA) rulesets:
1. **The Sprawl**: Cyberpunk operative mechanics, hierarchical advance/talent tree, cyberware with neural stress limits, gear, contacts, links, and tabletop clocks.
2. **Dungeon World**: Classic fantasy mechanics, 6 standard D&D stats, level-based advance slots, alignment/race options, freeform inventory, and fantasy tabletop clocks.

Both games feature:
- Dynamic character sheets with live updating.
- GM Management panels for characters, moves, clocks, and maps.
- A 2D virtual tabletop map with real-time draggable token synchronization across players and GM via WebSockets.

---

## 2. Codebase Map

| File / Directory | Purpose |
| :--- | :--- |
| `main.py` | Core application entry point (1300+ lines). Contains all REST endpoints, WebSocket handlers, and lifespan startup/shutdown hooks. |
| `models.py` | Pydantic data schemas for requests and responses (Sprawl models, DW models, Clocks, GameState). |
| `db.py` | Database connection utilities (`get_db_pool`, `init_db`) using `asyncpg`. Reads connection configs from environment variables. |
| `schema.sql` | Master DDL script defining all tables for both Sprawl and Dungeon World. |
| `populate_db.py` | Data ingestion script for Sprawl. Parses `rules/advances.md` (ability tree) and `rules/equipment.md` (gear/cyberware) into Postgres. |
| `seed_dw_moves.py` | Data ingestion script for Dungeon World. Parses `rules/DungeonWorld_Rules.md` to populate `dw_reference_moves` and `dw_character_options`. |
| `rules/` | Source markdown rulebooks and CSV database backups: |
| ├── `advances.md` | Sprawl playbooks, basic moves, and hierarchical advances. |
| ├── `equipment.md` | Sprawl weapons, armor, gear, and cyberware (stress-free and stress-causing). |
| ├── `rules.md` | Core combat mechanics, Matrix decking rules, and cyberware overload (NC-SOS). |
| ├── `DungeonWorld_Rules.md`| Canonical Dungeon World rules (classes, moves, vitals, spells). |
| ├── `Dungeon World Lite.md` | Condensed quick-reference rules. |
| └── `*_backup.csv` | CSV state backups of database tables. |
| `static/` | Frontend single-page applications and assets (served directly via FastAPI StaticFiles): |
| ├── `index.html` | Central dashboard landing page linking to Sprawl & DW characters, tabletops, and GM panels. |
| ├── `sprawl/` | Sprawl frontend views (`sheet.html`, `tabletop.html`, `gm.html`, `advances.html`, `equipment.html`, `clocks.html`, `select-map.html`, `gm-character-manager.html`). |
| ├── `dw/` | Dungeon World frontend views (`dw_sheet.html`, `dw_tabletop.html`, `gm_panel.html`, `dw_moves_editor.html`, `dw_clocks.html`, `dw_select_map.html`, `gm_character_manager.html`). |
| └── `maps/` | Background map imagery for tabletop boards (cyberpunk alleys, docks, caverns, libraries). |
| `gibson/offline.py` | After a session: high-quality offline transcription of `recordings/<session>/audio.flac` (30B BF16, offline diarizer preset, alternate passes for disagreement flags) into `recordings/<session>/offline/`. No server needed. |
| `gibson/review.py`, `static/review/review.html` | Local review page (`python -m gibson.review <session>`) for correcting the offline transcript; saves `offline/review.json`, exports `corrected.txt`; `--score` rates each pass against the reviewed lines. |
| `gibson/voice_bench.py`, `gibson/voice_bench_cases.json` | Benchmark voice-command extraction against an LLM server (`python -m gibson.voice_bench [--url] [--model] [--format json|canonical|both]`): 99 hand-labelled commands (typed, cut-off fragments, real 2026-12-03 table commands), plus 42 table-chatter lines from the gitignored `recordings/voice_bench_local_cases.json` when present, scored on resulting values via `voice.plan_change`. |
| `old/` | Deprecated migration and prototype scripts (`rebuild_tree.py`, `import_equipment.py`, etc.). Kept for historical reference. |

---

## 3. Environment & Prerequisites

### Dependencies
From `requirements.txt`:
- `fastapi`
- `hypercorn`
- `asyncpg`
- `pydantic`
- `jinja2`
- `websockets`
- `soundfile`, `sounddevice`, `soxr`, `mlx-audio` (live transcription in `gibson/listen.py` only; the web server does not import them)

### Database Environment Variables
Configured in `db.py`:
- `DB_USER` (default: `"postgres"`)
- `DB_PASSWORD` (default: `"postgres"`)
- `DB_HOST` (default: `"localhost"`)
- `DB_PORT` (default: `"5432"`)
- `DB_NAME` (default: `"gibson"`)

---

## 4. Database & Data Modeling

The schema in `schema.sql` divides clean state between the two game systems:

### Sprawl Tables
- `characters`: Operatives. Stats: `tough`, `cool`, `sharp`, `style`, `chrome` (defaults to `-1`). Vitals: `health` (max 25), `experience`, `points_used`. Positions: `x`, `y` for tabletop.
- `ability_nodes`: Hierarchical advance tree. Has `key`, `name`, `description`, `cost`, and self-referential `parent_id` with `ON DELETE CASCADE`.
- `items`: Catalog of gear and cyberware. Fields: `name`, `description`, `tags` (text array), `type` (`'gear'` or `'cyberware'`), `stress` (boolean).
- `character_advances`: Join table between `characters` and `ability_nodes`.
- `character_items`: Custom item instances assigned to an operative, allowing custom tags/descriptions.
- `character_links`: Relationship links towards other characters (target name + numeric value).
- `contacts`: Character contacts (name, description, timestamp).
- `countdown_clocks`: Clocks with `name`, `filled` (segments marked), and `x`, `y` tabletop coordinates.
- `game_state`: Current tabletop background map filename (`map_image`).

### Dungeon World Tables
- `dw_characters`: Adventurers. Stats: `str`, `dex`, `con`, `"int"`, `wis`, `cha` (10 default). Vitals: `current_hp`, `max_hp`, `armor`, `damage_die` (`d6`, `d8`, etc.), `level` (default 1), `xp`, `coin`. Lore: `hero_class`, `alignment`, `look`, `race`.
- `dw_reference_moves`: Reference rulebook moves. Fields: `name`, `description`, `class` (NULL for basic moves), `min_level`, `requires`, `replaces`, `type` (`'basic'`, `'starting'`, `'advanced'`).
- `dw_character_moves`: Join table between `dw_characters` and `dw_reference_moves`.
- `dw_character_options`: Presets for alignment and race descriptions, damage dice, and starting HP per class.
- `dw_items`: Freeform inventory items (`character_id`, `name`, `description`, `tags`, `weight`, `qty`).
- `dw_countdown_clocks`: DW tabletop clocks (`name`, `filled`, `x`, `y`).
- `dw_game_state`: DW tabletop background map (`map_image`).

> **SQL Warning**: In PostgreSQL, `int` is a reserved data type keyword. In `dw_characters`, the intelligence column is defined as `"int"`. When writing raw SQL queries, you **must** wrap it in double quotes: `SELECT "int" as int_stat FROM dw_characters`.

---

## 5. Data Seeding & Ingestion Pipeline

To initialize a clean database from scratch:

```bash
# 1. Create the PostgreSQL database
createdb gibson

# 2. Run Sprawl schema and populate ability tree + equipment
python populate_db.py

# 3. Seed Dungeon World moves, classes, and options
python seed_dw_moves.py
```

### Seeding Notes & Deprecations:
- **`seed_dw_items.py` is removed**: In commit `480c80b`, Dungeon World was refactored to use free-text items directly attached to characters via `dw_items`. Any references in old docs to `seed_dw_items.py` should be disregarded.
- **Tree Parsing (`populate_db.py`)**: Parses markdown indentation in `rules/advances.md` to compute parent-child relationships for `ability_nodes`.
- **Move Parsing (`seed_dw_moves.py`)**: Parses class sections (`# THE BARD`), move headers (`###`), and bulleted advances (`* **[ ] Move:**`) from `rules/DungeonWorld_Rules.md`.

---

## 6. API Route Reference

### Sprawl Operatives
| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` | `/characters` | Create operative. Initializes stats at `-1` and auto-grants basic moves & 0-cost playbook moves. |
| `GET` | `/characters` | List all operatives. |
| `GET` | `/characters/{id}` | Full character payload with advances, items, links, contacts. |
| `PUT` | `/characters/{id}` | Update stats, health, coordinates. Broadcasts `character_update` to tabletop. |
| `DELETE` | `/characters/{id}` | Delete character (cascades advances, items, links, contacts). |
| `POST` | `/characters/{id}/advances` | Unlock an advance node (validates parent unlock requirement). |
| `POST` | `/characters/{id}/items` | Add catalog item to character. |
| `PUT` | `/characters/{id}/items/{item_id}` | Edit custom tags or description for character item. |
| `DELETE`| `/characters/{id}/items/{item_id}` | Remove item from character. |
| `POST` | `/characters/{id}/links` | Add a character link. |
| `PUT` | `/characters/{id}/links/{link_id}` | Update link value. |
| `POST` | `/characters/{id}/contacts` | Add a contact. |

### Sprawl Content & Tabletop
| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/tree` | Returns hierarchical JSON tree of `ability_nodes`. |
| `GET` | `/api/items` | List catalog items. |
| `GET` | `/api/maps` | List map filenames in `static/maps/`. |
| `GET` | `/api/clocks` | List all Sprawl countdown clocks. |
| `POST` | `/api/clocks` | Create countdown clock. Broadcasts to tabletop. |
| `PUT` | `/api/clocks/{id}` | Update clock (progress segments, position). Broadcasts. |
| `DELETE`| `/api/clocks/{id}` | Delete clock. Broadcasts. |
| `GET` | `/api/gamestate` | Get current tabletop map image. |
| `PUT` | `/api/gamestate` | Set tabletop map image. Broadcasts `gamestate_update`. |

### Dungeon World Adventurers
| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` | `/dw/characters` | Create adventurer. Auto-grants basic and class starting moves. |
| `GET` | `/dw/characters` | List all DW characters. |
| `GET` | `/dw/characters/{id}` | Fetch DW character with items and moves. |
| `PUT` | `/dw/characters/{id}` | Update stats, vitals, options, coordinates. Broadcasts. |
| `DELETE`| `/dw/characters/{id}` | Delete DW character. |
| `GET` | `/dw/characters/{id}/available-moves` | Returns advanced moves eligible for character level & class. |
| `POST` | `/dw/characters/{id}/moves` | Add advanced move (validates slot limits based on level). |
| `POST` | `/dw/characters/{id}/items` | Add freeform item (name, description, tags, weight, qty). |
| `PUT` | `/dw/characters/{id}/items/{item_id}` | Update freeform item. |
| `DELETE`| `/dw/characters/{id}/items/{item_id}` | Delete item from character. |

### Dungeon World Content & Tabletop
| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/dw/reference-moves` | List reference moves (filterable by `hero_class`, `type`). |
| `POST` | `/dw/reference-moves` | Create new reference move. |
| `PUT` | `/dw/reference-moves/{id}` | Update reference move. |
| `DELETE`| `/dw/reference-moves/{id}` | Delete reference move. |
| `GET` | `/dw/options` | Query alignment and race options by `hero_class`. |
| `GET` | `/api/dw/clocks` | List DW countdown clocks. |
| `POST` | `/api/dw/clocks` | Create DW countdown clock. Broadcasts to DW tabletop. |
| `PUT` | `/api/dw/clocks/{id}` | Update DW clock. Broadcasts. |
| `DELETE`| `/dw/clocks/{id}` | Delete DW clock. Broadcasts. |
| `GET` | `/api/dw/gamestate` | Get DW tabletop map image. |
| `PUT` | `/api/dw/gamestate` | Set DW tabletop map image. Broadcasts. |

---

## 7. Real-Time WebSocket Systems

### 1. Virtual Tabletop Broadcasts
- `/ws/tabletop` (Sprawl) & `/ws/dw/tabletop` (Dungeon World)
- Clients connect upon loading `tabletop.html` or `dw_tabletop.html`.
- Connection pools are kept in `app.state.tabletop_connections` and `app.state.dw_tabletop_connections`.
- Broadcast payload structure:
  ```json
  {
    "type": "character_update" | "clock_update" | "clock_delete" | "gamestate_update",
    "payload": { ... }
  }
  ```
- Any movement of character tokens or clocks on the map triggers an HTTP PUT, which broadcasts the updated state to all connected tabletop boards.

### 2. Character Sheet Direct Socket
- `/ws/{char_id}`
- Enables live client-server communication from `sheet.html`.
- Supported actions:
  - `{"type": "action", "action": "toggle_advance", "id": <node_id>}`: Toggles advance purchase.
  - `{"type": "command", "text": "take 3 damage"}`: Direct text command processing.

---

## 8. Live Transcription (separate process)

The web server has no speech recognition. Live, speaker-attributed transcription runs as its own process,
`python -m gibson.listen` (`gibson/listen.py`, audio/video capture in `gibson/capture.py`). It records the
table to `recordings/<session>/` (audio, optional video, `words.jsonl`, `transcript.jsonl`/`.txt`) and calls
`on_word` / `on_utterance` callbacks for committed words. See the module docstring for the pipeline, models
and options. The old in-server ASR (`gibson/asr.py`, `/api/transcribe`, `/api/asr/config`, the `/ws/audio/{char_id}`
wake-word assistant and `static/audio_assistant.js`) has been removed.

`python main.py --listen` starts the listener as a child process (in its own session, so a terminal Ctrl-C reaches
only the server, which then sends it one SIGINT and waits for it to finish the transcript); pass listener options
with `--listen-args "--session 2026-12-03-ufotw --video --require-done"`, or set `GIBSON_LISTEN=1` /
`GIBSON_LISTEN_ARGS` when running `hypercorn main:app` directly.

**Voice commands (UFotW).** `gibson/wake.py` watches the committed words for the wake word "Gibson", ends the
command when the speaker says "done" or at a pause (1.6 s, 3 s if under 3 words; silence is only trusted once
the streaming model, which reports words up to ~1.9 s late, has had time to hear it; `--require-done` makes
only "done" or ~6 s of silence end a command), drops re-committed duplicates, and posts the rest to
`POST /ufotw/voice {text, speaker, dry_run}` on the app (`--app`, default `http://localhost:8000`; `--no-commands`,
`--dry-run-commands`). At startup `listen.py` adds the app's active character names and hold pools to the context terms.
On far-field table audio the committed words can be 7–11 s behind (consecutive 30B passes disagree, so words wait to
be force-committed), so a second spotter, `FastSpotter`, watches the streaming model's rough words (~2 s behind) for
"Gibson … done", has the 30B transcribe just that clip (~0.25 s), and sends it: ~1–2 s after "done", ~3.6 s after a
pause. Nothing is sent unless the 30B also hears "Gibson". The committed-word spotter stays as a fallback (the
streaming model sometimes misses "Gibson"); `Claims` drops a command whose wake word was already handled, so each
command is sent once. `--no-fast-commands` turns the fast route off.

Context terms for the speech model: `rules/ufotw/terms.txt` (moves and mechanics only) plus, from the app (`wake.app_terms`), the wake word, the active characters' names, playbooks and hold pools, Power/Plan/Intel/Gear/Doom/XP, and the GM's session terms (`ufotw_game_state.session_terms`, `GET/PUT /ufotw/voice/terms`, edited on the GM panel under Voice Commands). The listener re-reads them every 20 s (`LiveTranscriber.set_terms`), so an NPC added mid-session is used from then on; `meta.json` `terms` keeps every term used, for the offline pass.

The listener high-passes the audio the models hear at 100 Hz (`--highpass`, 0 = off; the recording is unfiltered):
a projector's 50–60 Hz hum made the 30B invent text in quiet stretches. Experimental, off by default: `--max-age N`
(force words after N s: faster on table audio but a little less accurate), `--context N` (shorter passes),
`--words-model parakeet|qwen3-asr` (smaller word models, untested). Each session writes `passes.jsonl` (time per pass).
The server (`gibson/voice.py`) asks the local LLM (MTPLX, OpenAI-compatible, `GIBSON_LLM_URL`, default
`http://127.0.0.1:8888/v1/chat/completions`; model = whatever the server serves unless `GIBSON_LLM_MODEL` is set (with LM Studio, the model it has loaded);
Qwen3.6-35B-A3B recommended) to extract `{character, field, gain|spend|set, amount}` changes under a
JSON schema whose enums are the active characters and their pools (playbook hold, Power, Plan, other named pools,
Intel, Gear, XP), the game's Doom, the countdown clocks (field "Segments", 0–6) and "Other" (anything else, which is
reported as not changeable instead of being forced onto the nearest listed value). A clock only changes if the
command says "clock" or names the clock itself, so "Vivian's …" can't move Vivian's Dark Fate by accident. The LLM never does arithmetic: code checks each change (no overspending,
playbook hold max 6) and applies it, then broadcasts `character_update` / `gamestate_update` and a `voice_command`
message `{text, speaker, changes, applied, rejected, error, llm_s}`. `GIBSON_LLM_FORMAT=canonical` (default `json`) asks instead for one short line per change, `"Vivian: spend 1 Destiny"`, constrained by a regex `pattern` built from the same names and parsed by `voice.parse_changes`: ~15 output tokens instead of ~60, and amounts aren't capped at 20. Each logged command records the `format`. The GM panel shows a log and a box for typing
commands; the tabletop shows a toast.

---

## 9. Frontend Structure & UI Design

- **Theming**:
  - The Sprawl uses a dark cyberpunk aesthetic (CSS variables: `--bg-color: #050505`, `--main-color: #00f3ff` cyan, `--accent-color: #ff0055` magenta, font: `Share Tech Mono`).
  - Dungeon World uses a medieval fantasy parchment aesthetic (Cinzel & Merriweather typography, gold `#d4af37`, crimson `#855` borders).
- **Stat Distribution Rule (Sprawl)**:
  - Enforced in `static/sprawl/edit-sheet.js`: stats cannot exceed the standard array `[2, 1, 1, 0, -1]` with a ceiling of 2.
- **Leveling & Advance Slots (Dungeon World)**:
  - Enforced in `main.py` (`add_dw_character_move`): maximum advanced moves allowed is `level - 1`.

---

## 10. Known Gotchas, Quirks & Pitfalls

1. **Missing `seed_dw_items.py`**:
   The root `README.md` still instructs users to run `python seed_dw_items.py`. That file was deleted in commit `480c80b`. Do not attempt to run it or recreate it unless specifically instructed; DW items are managed dynamically via the sheet.
2. **Relocated Static CSS/Assets**:
   When static files were moved to `static/dw/` and `static/sprawl/`, a few templates still contain references to legacy paths:
   - `static/dw/dw_moves_editor.html` and `static/dw/gm_character_manager.html` link to `<link rel="stylesheet" href="/static/dw_sheet.css">` instead of `/static/dw/dw_sheet.css`.
   - `gm_panel.html` references `/static/dw_bg.jpg` (file does not exist in repo).
3. **Class Name Formatting in Dungeon World**:
   The database stores classes with the `"The "` prefix (e.g. `"The Barbarian"`, `"The Bard"`). Endpoints match either by suffix or case-insensitively, but always ensure client requests send `"The <Class>"` for character creation.
4. **PostgreSQL Reserved Keyword `"int"`**:
   Always quote `"int"` in raw SQL queries on `dw_characters`.

---

## 11. Agent Playbook: Common Tasks

### Starting the Server
```bash
# Standard run
python main.py

# Dev mode with auto-reload
hypercorn main:app --reload
```

### Adding a New Sprawl Playbook
1. Add the playbook definition and moves under `## Playbooks` in `rules/advances.md`.
2. Re-run `python populate_db.py` to rebuild `ability_nodes`.
3. Add the playbook name to the `<select>` options in `static/index.html`.

### Adding a New Dungeon World Move
- Via GM UI: Navigate to `http://localhost:8000/static/dw/dw_moves_editor.html`.
- Via Code: Insert into `dw_reference_moves` or append to `rules/DungeonWorld_Rules.md` and run `python seed_dw_moves.py`.

### Adding New Tabletop Maps
1. Place image files (`.png`, `.jpg`) into `static/maps/`.
2. The `/api/maps` endpoint dynamically reads `static/maps/` and makes them available in `/select-map` and `/dw/select-map`.
