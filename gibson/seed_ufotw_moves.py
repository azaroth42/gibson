import asyncio
import os

import asyncpg

import sys
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
try:
    from gibson.db import DATABASE_URL, init_connection
except ImportError:
    from db import DATABASE_URL, init_connection

STAT_MAP = {
    "act-as-one": "Cohesion",
    "act-under-pressure": "Cool",
    "assess": "Sharp",
    "assist": "Cohesion",
    "connections": None,
    "declare-a-contact": None,
    "defy-fate": "Gravity",
    "everything-sucks": "Gravity",
    "fast-talk": "Style",
    "fight-another-day": "Tough",
    "first-aid": "Cool",
    "hit-the-streets": "Style",
    "i-know-this": None,
    "ive-got-that": None,
    "mix-it-up": "Tough",
    "research": "Sharp",
}


async def seed_ufotw_moves():
    print("Reading UFotW moves from rules/ufotw/moves...")
    moves_dir = os.path.join(BASE_DIR, "rules/ufotw/moves")
    if not os.path.exists(moves_dir):
        print(f"Directory {moves_dir} not found.")
        return

    conn = await asyncpg.connect(DATABASE_URL)
    await init_connection(conn)

    count = 0
    for fname in sorted(os.listdir(moves_dir)):
        if fname == "index.md" or not fname.endswith(".md"):
            continue
        key = fname[:-3]
        fpath = os.path.join(moves_dir, fname)
        with open(fpath, "r", encoding="utf-8") as f:
            content = f.read().strip()
        lines = content.splitlines()
        name = lines[0].replace("###", "").replace("#", "").strip()
        desc = "\n".join(lines[1:]).strip()
        stat = STAT_MAP.get(key)

        await conn.execute(
            """
            INSERT INTO ufotw_reference_moves (key, name, description, stat, type)
            VALUES ($1, $2, $3, $4, 'basic')
            ON CONFLICT (key) DO UPDATE
            SET name = EXCLUDED.name, description = EXCLUDED.description, stat = EXCLUDED.stat, type = EXCLUDED.type
        """,
            key,
            name,
            desc,
            stat,
        )
        count += 1

    print(f"Seeded {count} UFotW basic reference moves.")
    await conn.close()


if __name__ == "__main__":
    asyncio.run(seed_ufotw_moves())
