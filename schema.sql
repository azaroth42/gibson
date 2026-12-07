CREATE TABLE IF NOT EXISTS characters (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    playbook TEXT NOT NULL,
    tough INTEGER DEFAULT 0,
    cool INTEGER DEFAULT 0,
    sharp INTEGER DEFAULT 0,
    style INTEGER DEFAULT 0,
    chrome INTEGER DEFAULT 0,
    health INTEGER DEFAULT 0,
    max_health INTEGER DEFAULT 0,
    experience INTEGER DEFAULT 0,
    points_used INTEGER DEFAULT 0,
    x INTEGER DEFAULT NULL,
    y INTEGER DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ability_nodes (
    id SERIAL PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    description TEXT,
    cost INTEGER DEFAULT 0,
    parent_id INTEGER REFERENCES ability_nodes(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS items (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    tags TEXT[],
    type TEXT DEFAULT 'gear',
    stress BOOLEAN DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS character_advances (
    id SERIAL PRIMARY KEY,
    character_id INTEGER REFERENCES characters(id) ON DELETE CASCADE,
    advance_id INTEGER REFERENCES ability_nodes(id) ON DELETE CASCADE,
    added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS character_items (
    id SERIAL PRIMARY KEY,
    character_id INTEGER REFERENCES characters(id) ON DELETE CASCADE,
    item_id INTEGER REFERENCES items(id) ON DELETE CASCADE,
    name TEXT,
    description TEXT,
    tags TEXT[],
    added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS character_links (
    id SERIAL PRIMARY KEY,
    character_id INTEGER REFERENCES characters(id) ON DELETE CASCADE,
    target_name TEXT,
    value INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS contacts (
    id SERIAL PRIMARY KEY,
    character_id INTEGER REFERENCES characters(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT,
    added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS countdown_clocks (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    filled INTEGER DEFAULT 0,
    x INTEGER DEFAULT NULL,
    y INTEGER DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS game_state (
    id SERIAL PRIMARY KEY,
    map_image TEXT
);

CREATE TABLE IF NOT EXISTS dw_game_state (
    id SERIAL PRIMARY KEY,
    map_image TEXT
);

CREATE TABLE IF NOT EXISTS dw_countdown_clocks (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    filled INTEGER DEFAULT 0,
    x INTEGER DEFAULT NULL,
    y INTEGER DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS dw_characters (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    hero_class TEXT NOT NULL,
    level INTEGER DEFAULT 1,
    xp INTEGER DEFAULT 0,
    -- Stats
    str INTEGER DEFAULT 10,
    dex INTEGER DEFAULT 10,
    con INTEGER DEFAULT 10,
    "int" INTEGER DEFAULT 10,
    wis INTEGER DEFAULT 10,
    cha INTEGER DEFAULT 10,
    -- Vitals
    current_hp INTEGER DEFAULT 10,
    max_hp INTEGER DEFAULT 10,
    armor INTEGER DEFAULT 0,
    damage_die TEXT DEFAULT 'd6',
    -- RP
    alignment TEXT,
    look TEXT,
    race TEXT,
    coin INTEGER DEFAULT 0,
    x INTEGER DEFAULT NULL,
    y INTEGER DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS dw_items (
    id SERIAL PRIMARY KEY,
    character_id INTEGER REFERENCES dw_characters(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT,
    tags TEXT[],
    weight INTEGER DEFAULT 0,
    qty INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS dw_reference_moves (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    class TEXT, -- NULL for Basic Moves
    min_level INTEGER DEFAULT 1,
    requires TEXT, -- Name of move required
    replaces TEXT, -- Name of move replaced
    type TEXT DEFAULT 'basic' -- basic, starting, advanced
);

CREATE TABLE IF NOT EXISTS dw_character_moves (
    id SERIAL PRIMARY KEY,
    character_id INTEGER REFERENCES dw_characters(id) ON DELETE CASCADE,
    move_id INTEGER REFERENCES dw_reference_moves(id) ON DELETE CASCADE,
    added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(character_id, move_id)
);

CREATE TABLE IF NOT EXISTS dw_character_options (
    id SERIAL PRIMARY KEY,
    class TEXT NOT NULL,
    type TEXT NOT NULL, -- 'alignment' or 'race'
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    UNIQUE(class, type, name)
);

-- ==========================================
-- UFotW: Urban Fiction of the Week Tables
-- ==========================================

CREATE TABLE IF NOT EXISTS ufotw_game_state (
    id SERIAL PRIMARY KEY,
    map_image TEXT,
    doom INTEGER DEFAULT 0 CHECK (doom >= 0) -- GM's Doom pool; empties at the end of each episode
);

-- The Group: one shared record for the whole team (rules/ufotw/playbooks/group.md)
CREATE TABLE IF NOT EXISTS ufotw_group (
    id SERIAL PRIMARY KEY,
    name TEXT,
    cohesion INTEGER DEFAULT -1 CHECK (cohesion BETWEEN -1 AND 3), -- shared stat, rolled by every character
    xp INTEGER DEFAULT 0 CHECK (xp >= 0),             -- Group XP; 7 buys a Group advance
    momentum INTEGER DEFAULT 0 CHECK (momentum >= 0), -- cap Cohesion + 2, enforced by the API
    intel INTEGER DEFAULT 0 CHECK (intel >= 0),       -- Knowledge Pool (replaces personal [intel] once taken)
    gear INTEGER DEFAULT 0 CHECK (gear >= 0),         -- Gear Pool (replaces personal [gear] once taken)
    emotion_trigger TEXT,                             -- chosen Emotion XP trigger
    action_trigger TEXT,                              -- chosen Action XP trigger
    advances JSONB DEFAULT '[]'::jsonb,               -- Group advances taken, e.g. ["Getting Along", "HQ"]
    hq JSONB DEFAULT '{}'::jsonb,                     -- location, perks, rooms
    reputation JSONB DEFAULT '[]'::jsonb,             -- reputation tags
    hold_x INTEGER DEFAULT NULL,                      -- where the Group's paddock (shared pools) sits on the tabletop
    hold_y INTEGER DEFAULT NULL
);

-- Complications and Convictions a character can pick (rules/ufotw/advancement.md)
CREATE TABLE IF NOT EXISTS ufotw_drives (
    id SERIAL PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('complication', 'conviction')),
    name TEXT NOT NULL,
    trigger TEXT NOT NULL,
    UNIQUE (kind, name)
);

CREATE TABLE IF NOT EXISTS ufotw_countdown_clocks (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    filled INTEGER DEFAULT 0,
    x INTEGER DEFAULT NULL,
    y INTEGER DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS ufotw_reference_moves (
    id SERIAL PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    stat TEXT, -- Tough, Cool, Sharp, Style, Gravity, Cohesion, or None
    type TEXT DEFAULT 'basic', -- 'basic', 'starting', 'advance'
    playbook TEXT, -- e.g. 'The Chosen'
    season INTEGER -- NULL for starting/basic, 1/2/3 for season advances
);

CREATE TABLE IF NOT EXISTS ufotw_characters (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    playbook TEXT NOT NULL,
    look TEXT,
    -- Stats (-1 to +3)
    tough INTEGER DEFAULT 0,
    cool INTEGER DEFAULT 0,
    sharp INTEGER DEFAULT 0,
    style INTEGER DEFAULT 0,
    gravity INTEGER DEFAULT 0,
    -- (Cohesion and Momentum belong to The Group: see ufotw_group)
    -- Hold currencies
    playbook_hold INTEGER DEFAULT 0,
    intel INTEGER DEFAULT 0,
    gear INTEGER DEFAULT 0,
    credit INTEGER DEFAULT 0,
    xp INTEGER DEFAULT 0,
    -- XP drives: a Complication and a Conviction from ufotw_drives, each with the player's blank filled in
    complication TEXT,
    complication_detail TEXT,
    conviction TEXT,
    conviction_detail TEXT,
    -- Damage & status boxes
    stress INTEGER DEFAULT 0, -- number of stress boxes checked
    wounds INTEGER DEFAULT 0, -- number of wound boxes checked
    stress_marked JSONB DEFAULT '[]'::jsonb, -- which stress boxes are checked (0-based); boxes fill in any order
    wounds_marked JSONB DEFAULT '[]'::jsonb, -- which wound boxes are checked (0-based)
    critical BOOLEAN DEFAULT FALSE,
    kod BOOLEAN DEFAULT FALSE,
    -- Tabletop coordinates
    x INTEGER DEFAULT NULL,
    y INTEGER DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    -- Character creation & advancement
    options JSONB DEFAULT '{}'::jsonb,
    finalized BOOLEAN DEFAULT FALSE,
    season INTEGER DEFAULT 1,
    stress_types JSONB DEFAULT '[]'::jsonb,
    advances JSONB DEFAULT '[]'::jsonb,
    wound_types JSONB DEFAULT '[]'::jsonb,
    unlocked BOOLEAN DEFAULT FALSE, -- GM override: a finalized sheet's stats and advances can be edited
    active BOOLEAN DEFAULT TRUE, -- in play this season; inactive characters are greyed out and don't count as "in the team"
    -- Hold pools besides playbook_hold, intel and gear, e.g. {"Power": 3, "Plan": 2}; a pool at 0 is removed
    hold JSONB DEFAULT '{}'::jsonb,
    hold_x INTEGER DEFAULT NULL, -- where the character's hold paddock sits on the tabletop
    hold_y INTEGER DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS ufotw_character_moves (
    id SERIAL PRIMARY KEY,
    character_id INTEGER REFERENCES ufotw_characters(id) ON DELETE CASCADE,
    move_id INTEGER REFERENCES ufotw_reference_moves(id) ON DELETE CASCADE,
    added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(character_id, move_id)
);

CREATE TABLE IF NOT EXISTS ufotw_contacts (
    id SERIAL PRIMARY KEY,
    character_id INTEGER REFERENCES ufotw_characters(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT,
    added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ufotw_items (
    id SERIAL PRIMARY KEY,
    character_id INTEGER REFERENCES ufotw_characters(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT,
    tags TEXT[],
    qty INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS ufotw_playbooks (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT,
    wound_track TEXT
);

CREATE TABLE IF NOT EXISTS ufotw_playbook_advances (
    id SERIAL PRIMARY KEY,
    playbook_id INTEGER REFERENCES ufotw_playbooks(id) ON DELETE CASCADE,
    season INTEGER NOT NULL, -- 1, 2, or 3
    name TEXT NOT NULL,
    description TEXT,
    is_stat_or_box BOOLEAN DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS ufotw_notes (
    id SERIAL PRIMARY KEY,
    character_id INTEGER NOT NULL REFERENCES ufotw_characters(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    description TEXT,
    added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ==========================================
-- Migrations for existing databases (idempotent; this file runs at every server start)
-- ==========================================

-- UFotW: Cohesion and Momentum moved from each character to The Group; Doom pool; XP drives
ALTER TABLE ufotw_game_state ADD COLUMN IF NOT EXISTS doom INTEGER DEFAULT 0 CHECK (doom >= 0);
-- Tabletop position of the Doom paddock
ALTER TABLE ufotw_game_state ADD COLUMN IF NOT EXISTS doom_x INTEGER;
ALTER TABLE ufotw_game_state ADD COLUMN IF NOT EXISTS doom_y INTEGER;
-- Extra context terms for live transcription this session (NPCs, places), comma or newline separated; the GM panel edits it
ALTER TABLE ufotw_game_state ADD COLUMN IF NOT EXISTS session_terms TEXT DEFAULT '';
ALTER TABLE ufotw_characters DROP COLUMN IF EXISTS cohesion;
ALTER TABLE ufotw_characters DROP COLUMN IF EXISTS momentum;
ALTER TABLE ufotw_characters ADD COLUMN IF NOT EXISTS complication TEXT;
ALTER TABLE ufotw_characters ADD COLUMN IF NOT EXISTS complication_detail TEXT;
ALTER TABLE ufotw_characters ADD COLUMN IF NOT EXISTS conviction TEXT;
ALTER TABLE ufotw_characters ADD COLUMN IF NOT EXISTS conviction_detail TEXT;
ALTER TABLE ufotw_characters ADD COLUMN IF NOT EXISTS unlocked BOOLEAN DEFAULT FALSE;
ALTER TABLE ufotw_characters ADD COLUMN IF NOT EXISTS active BOOLEAN DEFAULT TRUE;
ALTER TABLE ufotw_characters ADD COLUMN IF NOT EXISTS stress_marked JSONB DEFAULT '[]'::jsonb;
ALTER TABLE ufotw_characters ADD COLUMN IF NOT EXISTS wounds_marked JSONB DEFAULT '[]'::jsonb;
ALTER TABLE ufotw_characters ADD COLUMN IF NOT EXISTS hold JSONB DEFAULT '{}'::jsonb;
ALTER TABLE ufotw_characters ADD COLUMN IF NOT EXISTS hold_x INTEGER DEFAULT NULL;
ALTER TABLE ufotw_characters ADD COLUMN IF NOT EXISTS hold_y INTEGER DEFAULT NULL;
ALTER TABLE ufotw_group ADD COLUMN IF NOT EXISTS hold_x INTEGER DEFAULT NULL;
ALTER TABLE ufotw_group ADD COLUMN IF NOT EXISTS hold_y INTEGER DEFAULT NULL;
INSERT INTO ufotw_group (cohesion) SELECT -1 WHERE NOT EXISTS (SELECT 1 FROM ufotw_group);
