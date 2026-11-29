# GIBSON: Generative Interface for Biological / Synthetic Operative Networks

> 📖 **Developer & AI Agent Guide**: For complete system architecture, API references, database schemas, WebSocket specs, and voice assistant internals, see [AGENT_GUIDE.md](AGENT_GUIDE.md).


### Supported Games

1. **The Sprawl**: Cyberpunk narrative tabletop RPG (missions, directives, cyberware, gear, clocks).
2. **Dungeon World**: Narrative fantasy tabletop RPG (classes, starting & advanced moves, inventory, coins).
3. **UFotW (Urban Fiction of the Week)**: Urban fantasy/supernatural procedural RPG:
   - Core Stats: Tough, Cool, Sharp, Style, Gravity, Cohesion.
   - Currencies: Playbook Hold (max 6), [Intel], [Gear], XP.
   - Vitals & Damage: 6 Stress boxes, 4 Wound boxes, Critical box, KO'd box.
   - 16 Core Basic Moves seeded from `rules/ufotw/moves`.
   - Tabletop with token drag & drop, 6-segment countdown clocks, and background map selection.

## Project Setup

This guide explains how to set up the Postgres database and run the Gibson application.

### Prerequisites

- **PostgreSQL**: Ensure PostgreSQL is installed and running on your machine.
- **Python 3.8+**: Ensure you have a compatible Python version installed.
- **Speech Recognition (ASR)**: Supports:
  - **Qwen3 ASR 1.7B** (`Qwen/Qwen3-ASR-1.7B-hf`) — Multilingual foundation model supporting 52 languages and dialects.
  - **Microsoft VibeVoice** (`microsoft/VibeVoice-ASR-HF`) — Unified speech-to-text with diarization and timestamps.
  - **Parakeet TDT 0.6B** (`mlx-community/parakeet-tdt-0.6b-v2`) — Fast local MLX speech recognition for Apple Silicon.

### Speech Recognition Configuration

Configure the active ASR model using the `ASR_MODEL` environment variable or dynamically via the API:

```bash
# Set default ASR model on startup (options: qwen3, vibevoice, parakeet)
export ASR_MODEL="Qwen/Qwen3-ASR-1.7B-hf"
```

**Runtime API Configuration**:
- `GET /api/asr/config` — View active model and all available options.
- `POST /api/asr/config` — Switch active model at runtime: `{"model": "Qwen/Qwen3-ASR-1.7B-hf"}`.
- `POST /api/transcribe?model=...` — Override model per transcription request.

### Installation

1. **Install Dependencies**
    It is recommended to use a virtual environment.

    ```bash
    pip install -r requirements.txt
    ```

### Database Setup

The application uses a PostgreSQL database named `gibson`.

#### 1. Create the Database

You need to create the database manually before running the initialization scripts.

```bash
createdb gibson
```

*Note: By default, the application connects to `localhost:5432` with user `postgres` and password `postgres` (or as configured in `db.py`). Set `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`, and `DB_NAME` in your environment if different.*

#### 2. Initialize and Populate

Run the following scripts in order to generate the tables and populate them with the initial rules and content.

1. **Initialize Schema and Populate The Sprawl Data**
    Creates tables (from `schema.sql`) and populates the ability advance tree and equipment catalog from `rules/advances.md` and `rules/equipment.md`.

    ```bash
    python -m gibson.populate_db
    ```

2. **Seed Dungeon World Moves & Options**
    Populates reference moves, character classes, alignments, and races from `rules/DungeonWorld_Rules.md`. *(Note: Dungeon World items are managed dynamically as free-text items on character sheets).*

    ```bash
    python -m gibson.seed_dw_moves
    ```

3. **Seed UFotW Moves & Playbooks**
    Populates Urban Shadows / Under a Fading Sun (UFotW) playbooks, advances, and moves.

    ```bash
    python -m gibson.seed_ufotw_moves
    ```

### Running the Application

Start the server using:

```bash
python main.py
```

Or with auto-reload enabled (for development):

```bash
hypercorn main:app --reload
```

The application will be available at `http://localhost:8000`.

DW Notes:

- Thaddeus needs to spend +3 Stat points
- Bodhi needs to spend 1 stat point, and level up
