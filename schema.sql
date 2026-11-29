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
    options JSONB DEFAULT '{}'::jsonb,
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
    options JSONB DEFAULT '{}'::jsonb,
    finalized BOOLEAN DEFAULT FALSE,
    season INTEGER DEFAULT 1,
    stress_types JSONB DEFAULT '[]'::jsonb,
    wound_types JSONB DEFAULT '[]'::jsonb,
    advances JSONB DEFAULT '[]'::jsonb,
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
    map_image TEXT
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
    cohesion INTEGER DEFAULT 0,
    -- Hold currencies
    playbook_hold INTEGER DEFAULT 0,
    intel INTEGER DEFAULT 0,
    gear INTEGER DEFAULT 0,
    credit INTEGER DEFAULT 0,
    momentum INTEGER DEFAULT 0,
    xp INTEGER DEFAULT 0,
    -- Damage & status boxes
    stress INTEGER DEFAULT 0, -- 0 to 6
    wounds INTEGER DEFAULT 0, -- 0 to 4
    critical BOOLEAN DEFAULT FALSE,
    kod BOOLEAN DEFAULT FALSE,
    -- Tabletop coordinates
    x INTEGER DEFAULT NULL,
    y INTEGER DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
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
