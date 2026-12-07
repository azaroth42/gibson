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
- **Apple Silicon** (for live transcription): the listener uses MLX models via `mlx-audio`.

### Live Transcription

Speech recognition is not part of the web server. The live, speaker-attributed transcriber runs as its own
process (`gibson/listen.py`), recording the table and writing the transcript to `recordings/<session>/`:

```bash
python -m gibson.listen --session 2026-12-03-ufotw --terms-file rules/ufotw/terms.txt --video
python -m gibson.listen --list-devices
```

See the docstring at the top of `gibson/listen.py` for the pipeline and options.

### After the Session: Offline Transcript and Review

The live transcript is tuned for speed. Afterwards, a slower offline pass over the saved audio gives a better
transcript, and a review page lets you fix what's left:

```bash
python -m gibson.offline recordings/2026-12-03-ufotw-real      # ~10 min per hour of audio; writes offline/
python -m gibson.review recordings/2026-12-03-ufotw-real       # opens the review page; press ? for the keys
python -m gibson.review recordings/2026-12-03-ufotw-real --score   # WER of each pass on the lines you've reviewed
```

The offline pass runs Transcribe-30B BF16 in ~2 min chunks, with the diarizer's offline preset, and compares it
with alternate passes (45 s and 10 min chunks, and the live transcript). The review page highlights the words they
disagree on. Corrections are saved to `offline/review.json` and exported as `offline/corrected.txt`. See the
docstrings in `gibson/offline.py` and `gibson/review.py`.

A local LLM (Qwen in LM Studio) can then turn the transcript into a readable log, an in-game transcript, and a
summary with a cast list:

```bash
python -m gibson.session_log recordings/2026-12-03-ufotw-real --terms "Provost, Neve=Niamh=the fairy queen"
python -m gibson.offline recordings/2026-12-03-ufotw-real --log      # or straight after transcribing
```

It fixes misheard names and game terms (only to a known name or term that sounds alike; code checks each fix),
groups each speaker's lines into turns, and tags each turn in-character, mechanics or table chatter
(`offline/session_log.html`; click a time to listen). The IC and mechanics turns go to `offline/in_game.txt`, and
from those it writes `offline/session_summary.md`. The fixes work best when the session's NPC and place names are
in the GM panel's session terms (or `--terms`). `Neve=Niamh=the fairy queen` says these are one character: one-word
variants are replaced in the text, and the summary lists the character once. It doesn't correct other misheard words: the review page does that.
See `gibson/session_log.py`.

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
