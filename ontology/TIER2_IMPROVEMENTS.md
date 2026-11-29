# Tier 2: Core Improvements & Architectural Enhancements

This document details the planned Tier 2 improvements for **GIBSON**, focusing on concurrency, reliability, database performance, portability, and network efficiency.

---

## Table of Contents
1. [Offload Synchronous ASR Inference from Asyncio Event Loop (Implemented)](#1-offload-synchronous-asr-inference-from-asyncio-event-loop)
2. [Conditional Fallback / Mock for `parakeet-mlx` on Non-macOS Platforms](#2-conditional-fallback--mock-for-parakeet-mlx-on-non-macos-platforms)
3. [Eliminate N+1 Queries in `list_characters` (Implemented)](#3-eliminate-n1-queries-in-list_characters)
4. [Wrap Multi-Step Database Mutations in Transactions](#4-wrap-multi-step-database-mutations-in-transactions)
5. [Add Foreign Key Indexes and Data Constraints in `schema.sql`](#5-add-foreign-key-indexes-and-data-constraints-in-schemasql)
6. [Compress Massive Static Map Images and Backgrounds](#6-compress-massive-static-map-images-and-backgrounds)
7. [Add Dungeon World Voice Assistant Support](#7-add-dungeon-world-voice-assistant-support)

---

## 1. Offload Synchronous ASR Inference from Asyncio Event Loop *(Implemented)*

### Context & Problem
In `main.py`, speech-to-text inference is invoked synchronously inside async WebSocket and HTTP handlers:
- `result = model.transcribe(temp_path)` in `/ws/audio/{char_id}` (approx line 131)
- `result = model.transcribe(temp_path)` in `/api/transcribe` (approx line 1358)

Because `model.transcribe()` performs heavy CPU/GPU/NPU neural network inference, calling it synchronously in an `async def` function blocks FastAPI's entire asyncio event loop. While an audio chunk is being transcribed, all other connected players experience paused WebSocket broadcasts, lagging tabletop token synchronization, and delayed HTTP responses.

### Proposed Solution
Offload inference to a worker thread using `asyncio.to_thread`:
```python
result = await asyncio.to_thread(model.transcribe, temp_path)
```
Optionally, create a dedicated `concurrent.futures.ThreadPoolExecutor(max_workers=1)` so simultaneous speech streams queue predictably rather than overloading the MLX framework.

### Status
- **Implemented**: Dedicated `concurrent.futures.ThreadPoolExecutor(max_workers=1)` configured in `lifespan` (`app.state.asr_executor`) and managed via `run_asr_transcribe()`. Both `/ws/audio/{char_id}` and `/api/transcribe` offload MLX inference calls to the worker thread, preventing event loop blocking.

---

## 2. Conditional Fallback / Mock for `parakeet-mlx` on Non-macOS Platforms

### Context & Problem
`parakeet-mlx` is built on Apple's MLX machine learning framework and only compiles or installs on macOS ARM64 (Apple Silicon). Currently, `main.py` has an unconditional top-level import:
```python
from parakeet_mlx import from_pretrained
```
This causes immediate runtime crashes (`ModuleNotFoundError` or load error) when trying to run tests in CI/CD (e.g., standard GitHub Actions Linux runners), inside Docker containers, or on developer machines with Linux or Windows.

### Proposed Solution
1. Wrap the import in a `try...except` block:
   ```python
   try:
       from parakeet_mlx import from_pretrained
   except (ImportError, RuntimeError, Exception) as e:
       from_pretrained = None
   ```
2. In `lifespan`:
   ```python
   if from_pretrained:
       app.state.asr_model = from_pretrained('mlx-community/parakeet-tdt-0.6b-v2')
   else:
       app.state.asr_model = None
       print("Warning: parakeet-mlx not available; voice assistant will operate in stub/disabled mode.")
   ```
3. Gracefully return an error or stub response if audio endpoints are called when `app.state.asr_model is None`.

---

## 3. Eliminate N+1 Queries in `list_characters` *(Implemented)*

### Context & Problem
In `main.py`, the `list_characters` endpoint fetches character IDs:
```python
rows = await conn.fetch("SELECT id FROM characters ORDER BY id DESC")
chars = []
for row in rows:
    chars.append(await get_character_internal(conn, row['id']))
```
`get_character_internal` executes 5 separate SQL queries (characters table, advances, items, links, contacts). For $N$ characters, listing characters triggers $1 + 5N$ database round-trips. With 10 characters, that is 51 database queries for a single HTTP request.

### Proposed Solution
Batch load all child collections using PostgreSQL's `WHERE character_id = ANY($1)` or `json_agg` subqueries:
```sql
SELECT 
    c.*,
    COALESCE((
        SELECT json_agg(json_build_object(
            'id', an.id, 'key', an.key, 'name', an.name, 
            'description', an.description, 'cost', an.cost, 
            'timestamp', EXTRACT(EPOCH FROM ca.added_at)::int
        ))
        FROM character_advances ca
        JOIN ability_nodes an ON ca.advance_id = an.id
        WHERE ca.character_id = c.id
    ), '[]'::json) AS advances,
    -- (similar subqueries for items, links, contacts)
FROM characters c
ORDER BY c.id DESC;
```
This reduces the entire endpoint from $5N + 1$ queries down to a single efficient query.

### Status
- **Implemented**: Refactored `list_characters` and `get_character_internal` in `main.py` using `CHARACTER_SELECT_QUERY` with PostgreSQL `jsonb_agg` and `jsonb_build_object` subqueries. For any number of characters $N$, `list_characters` now completes in **1 single query** (reduced from $5N + 1$). `get_character_internal` was also optimized from 5 round-trips down to a single query.

---

## 4. Wrap Multi-Step Database Mutations in Transactions

### Context & Problem
Several endpoints perform multiple related database writes sequentially without an enclosing transaction:
- `create_character`: Inserts character, then inserts advances for starting moves.
- `add_character_advance`: Inserts into `character_advances`, then increments `points_used` on `characters`.
- `delete_character`: Deletes from `characters`, then deletes from `character_links`.
- `/ws/{char_id}`: Advance toggling and point adjustments.

If an error or connection timeout occurs between statements, the database is left in a corrupted or desynchronized state (e.g., points deducted without advance granted, or advance granted without points counted).

### Proposed Solution
Wrap all multi-statement operations in `async with conn.transaction():`:
```python
async with pool.acquire() as conn:
    async with conn.transaction():
        # Step 1: Insert advance
        await conn.execute(...)
        # Step 2: Update character points
        await conn.execute(...)
```

---

## 5. Add Foreign Key Indexes and Data Constraints in `schema.sql`

### Context & Problem
PostgreSQL does not index foreign keys automatically. Tables like `character_advances`, `character_items`, `character_links`, `contacts`, `dw_items`, and `dw_character_moves` have foreign key references to `characters(id)` or `dw_characters(id)`, but no indexes. Joins and cascaded deletes perform full table sequential scans.

Additionally:
- `character_advances` does not enforce `UNIQUE(character_id, advance_id)`, allowing duplicate advances.
- `game_state` and `dw_game_state` are expected to be singletons, but have no constraint or primary key enforcement to prevent multi-row drift.

### Proposed Solution
Update `schema.sql` (and add migration steps) with:
```sql
CREATE INDEX IF NOT EXISTS idx_character_advances_char ON character_advances(character_id);
CREATE INDEX IF NOT EXISTS idx_character_items_char ON character_items(character_id);
CREATE INDEX IF NOT EXISTS idx_character_links_char ON character_links(character_id);
CREATE INDEX IF NOT EXISTS idx_contacts_char ON contacts(character_id);

CREATE INDEX IF NOT EXISTS idx_dw_items_char ON dw_items(character_id);
CREATE INDEX IF NOT EXISTS idx_dw_character_moves_char ON dw_character_moves(character_id);
CREATE INDEX IF NOT EXISTS idx_ability_nodes_parent ON ability_nodes(parent_id);

ALTER TABLE character_advances ADD CONSTRAINT uq_char_advance UNIQUE(character_id, advance_id);
```

---

## 6. Compress Massive Static Map Images and Backgrounds

### Context & Problem
Several images in `static/maps/` and `static/sprawl/` are massive uncompressed PNGs:
- `static/sprawl/cyberpunk-bg.png`: 9.4 MB
- `static/maps/alleyway-cp.png`: 9.6 MB
- `static/maps/desert.png`: 9.5 MB
- `static/maps/docks.png`: 8.6 MB

Whenever a client opens a tabletop or the Sprawl character sheet, they must download ~10-40 MB of raw imagery. This leads to high latency, slower page transitions, and excessive local memory consumption.

### Proposed Solution
1. Convert large PNGs to WebP format (target quality 80-85%) or optimized JPEG.
2. WebP will achieve 80-90% file size reduction with zero perceptible quality degradation on tabletops (~9.6 MB $\rightarrow$ ~600 KB - 1 MB).
3. Update `static/sprawl/sheet.css` and map references in database seeds.

---

## 7. Add Dungeon World Voice Assistant Support

### Context & Problem
The real-time speech assistant in `main.py` (`/ws/audio/{char_id}`) currently hardcodes queries against the Sprawl `characters` table:
```python
curr = await conn.fetchval("SELECT health FROM characters WHERE id = $1", char_id)
max_hp = await conn.fetchval("SELECT max_health FROM characters WHERE id = $1", char_id) or 25
```
Dungeon World characters (`dw_characters`) have `current_hp` and `max_hp`, but the voice assistant cannot control them.

### Proposed Solution
Parameterize the voice route or auto-detect whether `char_id` belongs to `characters` or `dw_characters`, or support `/ws/audio/{system}/{char_id}` (e.g. `system="sprawl"` or `system="dw"`).
When `system == "dw"`:
- Adjust `current_hp` instead of `health`.
- Broadcast `character_update` via `broadcast_dw_tabletop` instead of `broadcast_tabletop`.
- Hook up `audio_assistant.js` to `dw_sheet.html` to give Dungeon World players hands-free voice control.
