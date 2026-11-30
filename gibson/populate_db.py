
import asyncio
import asyncpg
import re
import os
import sys
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
try:
    from gibson.db import DATABASE_URL
except ImportError:
    from db import DATABASE_URL

ADVANCES_FILE_PATH = os.path.join(BASE_DIR, "rules/advances.md")
EQUIPMENT_FILE_PATH = os.path.join(BASE_DIR, "rules/equipment.md")

# Helper for slug generation
def to_slug(text):
    return re.sub(r'[^a-z0-9_]', '_', text.lower()).strip('_')

async def populate_db(conn, table_nodes="ability_nodes", table_advances="character_advances", 
                      table_items="items", table_char_items="character_items"):
    """
    Parses rules files and populates the database.
    Assumes tables exist.
    """
    print(f"Populating {table_nodes} and {table_items}...")

    # --- Pre-parse Move Details ---
    move_details = {}
    if os.path.exists(ADVANCES_FILE_PATH):
        with open(ADVANCES_FILE_PATH, 'r') as f:
            lines = f.readlines()
        
        in_details = False
        current_move = None
        buffer = []

        def commit_move_detail():
            nonlocal current_move, buffer
            if current_move and buffer:
                text = "\n".join(buffer).strip()
                for name in current_move:
                    move_details[name] = text
                    # Handle "Op" suffix vs "Operation"
                    if name.endswith(" Op"):
                        move_details[name + "eration"] = text
            buffer = []

        for line in lines:
            line_s = line.strip()
            if "### Move Details" in line:
                in_details = True
                commit_move_detail()
                current_move = None
                continue
            
            if line.startswith("#") and "Details" not in line:
                in_details = False
                commit_move_detail()
                current_move = None
                continue
            
            if in_details:
                # Check for **Name:** or **Name**
                # Capture text inside **, ignore optional trailing colon outside or inside
                m = re.match(r'\*\*(.*?)(?::)?\*\*(?::)?', line_s)
                if m:
                    commit_move_detail()
                    raw_names = m.group(1).strip().rstrip(':')
                    
                    # specific manual overrides if needed, or normalization
                    # Handle "Backstab/Sniper" -> ["Backstab", "Sniper"]
                    names = [n.strip() for n in raw_names.split('/')]
                    names = [n for n in names if n] # Filter empty

                    current_move = names 
                    
                    rest = line_s[len(m.group(0)):]
                    if rest.strip():
                        buffer.append(rest.strip())
                    
                    # Use the first one as the "primary" for the buffer, 
                    # but we map all of them to the same text eventually.
                    # Actually, we can just set current_move to loop over.
                    # But we need to buffer first.
                    current_move = names 
                    
                    rest = line_s[len(m.group(0)):]
                    if rest.strip():
                        buffer.append(rest.strip())
                elif current_move is not None:
                    if line_s:
                        buffer.append(line_s)
        
        commit_move_detail()
    
    print(f"Parsed {len(move_details)} move details.")
    
    # --- Part 1: Ability Tree (from rebuild_tree.py) ---
    print(f"Clearing {table_nodes}...")
    # Truncate nodes (cascades to advances)
    await conn.execute(f"TRUNCATE {table_nodes} CASCADE") 

    # We need to handle IDs. To match rebuild_tree logic which uses SERIAL, 
    # we just insert and let DB handle IDs.
    
    # State tracking
    node_keys = {} # id -> slug

    async def insert_node(key, name, description, cost, parent_id):
        base_key = to_slug(key)
        # Unique key generation
        for i in range(100):
             suffix = f"_{i}" if i > 0 else ""
             candidate_key = f"{base_key}{suffix}"
             try:
                 # Use dynamic table name
                 query = f"""
                    INSERT INTO {table_nodes} (key, name, description, cost, parent_id)
                    VALUES ($1, $2, $3, $4, $5)
                    RETURNING id
                 """
                 return await conn.fetchval(query, candidate_key, name, description, cost, parent_id)
             except asyncpg.UniqueViolationError:
                 continue
        raise Exception(f"Could not generate unique key for {base_key}")

    async def update_desc(nid, lines):
        if not nid or not lines: return
        txt = "\n".join(lines).strip()
        await conn.execute(f"UPDATE {table_nodes} SET description = $1 WHERE id = $2", txt, nid)

    # 1.1 Create Roots
    playbooks_slug = "playbooks"
    playbooks_root = await insert_node(playbooks_slug, "Playbooks", "Character Classes", 0, None)
    node_keys[playbooks_root] = playbooks_slug

    basic_slug = "basic_moves"
    basic_moves_root = await insert_node(basic_slug, "Basic Moves", "Moves available to everyone", 0, None)
    node_keys[basic_moves_root] = basic_slug

    # 1.2 Parse Advances File
    if not os.path.exists(ADVANCES_FILE_PATH):
        print(f"Warning: {ADVANCES_FILE_PATH} not found. Skipping tree population.")
    else:
        print(f"Parsing {ADVANCES_FILE_PATH}...")
        with open(ADVANCES_FILE_PATH, 'r') as f:
            lines = f.readlines()

        current_section = None
        current_playbook_id = None
        active_node_id = None
        current_parent_stack = [] # [(indent, id)]
        desc_buffer = []

        for line in lines:
            line_s = line.strip()
            line_indented = line.rstrip()
            
            # Section Headers
            if line_s == "# Basic Moves":
                current_section = "Basic Moves"
                await update_desc(active_node_id, desc_buffer)
                active_node_id = None
                desc_buffer = []
                continue
            
            if line_s == "# Playbooks":
                current_section = "Playbooks"
                await update_desc(active_node_id, desc_buffer)
                active_node_id = None
                desc_buffer = []
                continue
                
            # Basic Move Header: ## Move: Name
            if line_s.startswith("## Move:"):
                await update_desc(active_node_id, desc_buffer)
                desc_buffer = []
                raw_name = line_s.replace("## Move:", "").strip()
                curr_slug = f"{basic_slug}_{raw_name}"
                
                active_node_id = await insert_node(curr_slug, raw_name, "", 0, basic_moves_root)
                node_keys[active_node_id] = curr_slug
                current_parent_stack = [(-1, active_node_id)]
                continue

            # Playbook Move Header: ### Move: Name
            if line_s.startswith("### Move:") and current_section == "Playbooks":
                await update_desc(active_node_id, desc_buffer)
                desc_buffer = []
                raw_name = line_s.replace("### Move:", "").strip()
                if current_playbook_id:
                    parent_slug = node_keys[current_playbook_id]
                    curr_slug = f"{parent_slug}_{raw_name}"
                    active_node_id = await insert_node(curr_slug, raw_name, "", 0, current_playbook_id)
                    node_keys[active_node_id] = curr_slug
                    current_parent_stack = [(-1, active_node_id)]
                continue

            # Playbook Header: ## Name
            if line_s.startswith("## ") and current_section == "Playbooks" and "Move:" not in line_s and "Advances:" not in line_s:
                await update_desc(active_node_id, desc_buffer)
                desc_buffer = []
                pb_name = line_s.replace("## ", "").strip()
                curr_slug = f"{playbooks_slug}_{pb_name}"
                current_playbook_id = await insert_node(curr_slug, pb_name, "", 0, playbooks_root)
                node_keys[current_playbook_id] = curr_slug
                active_node_id = current_playbook_id
                current_parent_stack = [(-1, active_node_id)]
                continue

            # Advances Header: ### Advances
            if "### Advances" in line:
                await update_desc(active_node_id, desc_buffer)
                desc_buffer = []
                active_node_id = None
                continue

            # Move Details Header: ### Move Details
            if "### Move Details" in line:
                await update_desc(active_node_id, desc_buffer)
                desc_buffer = []
                active_node_id = None
                continue

            # List Item: * [Cost] Key/Name: Desc
            if line.lstrip().startswith("* ["):
                await update_desc(active_node_id, desc_buffer)
                desc_buffer = []
                indent = len(line) - len(line.lstrip())
                
                # Regex for * [cost] key: desc OR * [cost] key
                m = re.match(r'\s*\*\s*\[(\d+)\]\s+(.*)', line)
                if not m: continue
                
                cost = int(m.group(1))
                rest = m.group(2).strip()
                
                name = "Unknown"
                desc_text = ""
                
                # Check for explicit name:desc split
                if ':' in rest:
                    parts = rest.split(':', 1)
                    name = parts[0].strip()
                    desc_text = parts[1].strip()
                else:
                    name = rest # Use whole text as name if no colon
                
                # Manage hierarchy
                while current_parent_stack and current_parent_stack[-1][0] >= indent:
                    current_parent_stack.pop()
                
                if current_parent_stack:
                    parent_id = current_parent_stack[-1][1]
                else:
                    # Should not happen if headers were parsed right, but fallback
                    parent_id = current_playbook_id if current_section == "Playbooks" else basic_moves_root
                    
                # Generate key
                parent_key_slug = node_keys.get(parent_id, "unknown")
                curr_slug = f"{parent_key_slug}_{name}"

                # Check for "Gain the move:" pattern
                gain_move_match = re.search(r'Gain the move[:]?\s+(.*)', desc_text, re.IGNORECASE)
                if gain_move_match:
                    target_move = gain_move_match.group(1).strip().rstrip('.')
                    if target_move in move_details:
                        desc_text = move_details[target_move]
                
                # Pass empty string for description here, populate via desc_buffer/update_desc
                new_id = await insert_node(curr_slug, name, "", cost, parent_id)
                node_keys[new_id] = to_slug(curr_slug)
                active_node_id = new_id
                
                desc_buffer = [desc_text] if desc_text else []
                
                current_parent_stack.append((indent, new_id))
                continue

            # Description Accumulator
            if active_node_id:
                if not line_s.startswith("#"):
                    # Use line_indented to keep format
                    desc_buffer.append(line_indented)

        await update_desc(active_node_id, desc_buffer)
        print("Ability Tree populated.")


    # --- Part 2: Equipment (from import_equipment.py) ---
    print(f"Clearing {table_items}...")
    await conn.execute(f"TRUNCATE {table_items} CASCADE")

    if not os.path.exists(EQUIPMENT_FILE_PATH):
        print(f"Warning: {EQUIPMENT_FILE_PATH} not found. Skipping equipment.")
    else:
        print(f"Parsing {EQUIPMENT_FILE_PATH}...")
        with open(EQUIPMENT_FILE_PATH, 'r') as f:
            lines = f.readlines()
            
        current_type = 'gear'
        current_stress = False
        current_item = None
        items_to_insert = []

        def commit_item():
            nonlocal current_item
            if current_item:
                current_item['description'] = current_item['description'].strip()
                items_to_insert.append(current_item)
                current_item = None

        for line in lines:
            line_s = line.strip()
            line_indented = line.rstrip()
            
            if not line_s and current_item is None:
                 continue
            
            # Headers
            if line_s.startswith('## '):
                header = line_s[3:].strip().lower()
                if 'cyberware' in header:
                    current_type = 'cyberware'
                elif 'gear' in header:
                    current_type = 'gear'
                    commit_item()
                continue
                
            if line_s.startswith('### '):
                commit_item()
                header = line_s[4:].strip().lower()
                if 'stress-causing' in header:
                    current_stress = True
                    current_type = 'cyberware'
                elif 'stress-free' in header:
                    current_stress = False
                    current_type = 'cyberware'
                else:
                    # Generic subsection
                    pass 
                continue
                
            if current_type == 'cyberware':
                if line_s.startswith('#### '):
                    commit_item()
                    name = line_s[5:].strip()
                    current_item = {
                        'name': name,
                        'description': '',
                        'tags': [],
                        'type': 'cyberware',
                        'stress': current_stress
                    }
                elif current_item:
                    if line_s.startswith('* +'):
                        tag = line_s[3:].strip()
                        current_item['tags'].append(tag)
                    elif line_s.startswith('*'):
                       # If it's a list item not starting with +, treat as part of desc? 
                       # Or if it's purely a list item, maybe append to decription
                       current_item['description'] += line_indented + "\n"
                    else:
                       current_item['description'] += line_indented + "\n"
            
            elif current_type == 'gear':
                if line_s.startswith('* '):
                    commit_item()
                    content = line_s[2:].strip()
                    if content.startswith('+'): continue # subtag
                    
                    if ':' in content:
                        name, desc = content.split(':', 1)
                        name = name.strip()
                        desc = desc.strip()
                    else:
                        name = content
                        desc = ""
                    
                    current_item = {
                        'name': name,
                        'description': desc,
                        'tags': [],
                        'type': 'gear',
                        'stress': False
                    }
                    commit_item() 
                elif current_item:
                    current_item['description'] += "\n" + line_indented 

        commit_item() # Flush last
        
        print(f"Inserting {len(items_to_insert)} items...")
        for item in items_to_insert:
            await conn.execute(f"""
                INSERT INTO {table_items} (name, description, tags, type, stress)
                VALUES ($1, $2, $3, $4, $5)
            """, item['name'], item['description'], item['tags'], item['type'], item['stress'])
            
    # --- Part 3: UFotW Playbooks & Moves ---
    await populate_ufotw(conn)

    print("Database population complete.")


async def populate_ufotw(conn):
    """
    Parses rules/ufotw/playbooks/ufotw_playbooks.md and rules/ufotw/moves/
    and populates ufotw_playbooks, ufotw_playbook_advances, and ufotw_reference_moves.
    """
    print("Populating UFotW playbooks, advances, and moves...")
    
    # 1. Populate basic moves from rules/ufotw/moves/
    moves_dir = os.path.join(BASE_DIR, 'rules/ufotw/moves')
    STAT_MAP = {
        'act-as-one': 'Cohesion',
        'act-under-pressure': 'Cool',
        'assess': 'Sharp',
        'assist': 'Cohesion',
        'connections': None,
        'declare-a-contact': None,
        'defy-fate': 'Gravity',
        'everything-sucks': 'Gravity',
        'fast-talk': 'Style',
        'fight-another-day': 'Tough',
        'first-aid': 'Cool',
        'hit-the-streets': 'Style',
        'i-know-this': None,
        'ive-got-that': None,
        'mix-it-up': 'Tough',
        'research': 'Sharp',
    }
    if os.path.exists(moves_dir):
        for fname in sorted(os.listdir(moves_dir)):
            if fname == 'index.md' or not fname.endswith('.md'):
                continue
            key = fname[:-3]
            fpath = os.path.join(moves_dir, fname)
            with open(fpath, 'r', encoding='utf-8') as f:
                content = f.read().strip()
            lines = content.splitlines()
            name = lines[0].replace('###', '').replace('#', '').strip()
            desc = '\n'.join(lines[1:]).strip()
            stat = STAT_MAP.get(key)

            await conn.execute("""
                INSERT INTO ufotw_reference_moves (key, name, description, stat, type, playbook, season)
                VALUES ($1, $2, $3, $4, 'basic', NULL, NULL)
                ON CONFLICT (key) DO UPDATE
                SET name = EXCLUDED.name, description = EXCLUDED.description, stat = EXCLUDED.stat, type = EXCLUDED.type
            """, key, name, desc, stat)

    # 2. Parse playbooks
    pb_file_path = os.path.join(BASE_DIR, 'rules/ufotw/playbooks/ufotw_playbooks.md')
    if not os.path.exists(pb_file_path):
        print(f"Warning: {pb_file_path} not found. Skipping UFotW playbooks.")
        return

    pb_descriptions = {}
    if os.path.exists(os.path.join(BASE_DIR, 'rules/ufotw/playbooks.md')):
        with open(os.path.join(BASE_DIR, 'rules/ufotw/playbooks.md'), 'r', encoding='utf-8') as f_desc:
            for line in f_desc:
                m = re.match(r'^(?:The\s+)?([A-Za-z\s]+):\s*(.*)$', line.strip())
                if m:
                    p_name = ("The " + m.group(1).strip()) if not m.group(1).startswith("The") else m.group(1).strip()
                    pb_descriptions[p_name] = m.group(2).strip()

    with open(pb_file_path, 'r', encoding='utf-8') as f:
        pb_text = f.read()

    blocks = re.split(r'\n(?=###\s+[0-9\.]*\s*The\s+)', pb_text)
    seen_playbooks, seen_keys = [], []

    for block in blocks:
        if not block.strip(): continue
        lines = block.strip().splitlines()
        header_match = re.match(r'###\s+[0-9\.]*\s*(The\s+[A-Za-z]+)', lines[0])
        if not header_match: continue
        pb_name = header_match.group(1).strip()
        seen_playbooks.append(pb_name)

        # Framing / Wound track
        framing_match = re.search(r'#### Character Framing\n(.*?)(?=\n#### )', block, re.DOTALL)
        wound_track = None
        if framing_match:
            wt_match = re.search(r'\* \*\*Wound Track Layout\*\*:\s*(.*)', framing_match.group(1))
            if wt_match:
                wound_track = wt_match.group(1).strip()

        desc = pb_descriptions.get(pb_name, "")

        # Upsert into ufotw_playbooks
        pb_row = await conn.fetchrow("""
            INSERT INTO ufotw_playbooks (name, description, wound_track)
            VALUES ($1, $2, $3)
            ON CONFLICT (name) DO UPDATE
            SET description = EXCLUDED.description, wound_track = EXCLUDED.wound_track
            RETURNING id
        """, pb_name, desc, wound_track)
        pb_id = pb_row['id']

        # Starting moves
        sm_match = re.search(r'#### Starting (?:Features & )?Moves\n(.*?)(?=\n#### Season 1 Advances)', block, re.DOTALL)
        if sm_match:
            raw_sm = sm_match.group(1).strip()
            items = re.findall(r'^\*\s+\*\*(.*?)\*\*(?::)?\s*(.*?)(?=\n\*\s+\*\*|\Z)', raw_sm, re.DOTALL | re.MULTILINE)
            for m_name, m_desc in items:
                m_name = m_name.strip()
                m_desc = m_desc.strip()
                stat = None
                stat_match = re.search(r'\+(Tough|Cool|Sharp|Style|Gravity|Cohesion)', m_desc)
                if stat_match:
                    stat = stat_match.group(1)
                move_key = to_slug(f"{pb_name}_{m_name}")
                seen_keys.append(move_key)
                await conn.execute("""
                    INSERT INTO ufotw_reference_moves (key, name, description, stat, type, playbook, season)
                    VALUES ($1, $2, $3, $4, 'starting', $5, NULL)
                    ON CONFLICT (key) DO UPDATE
                    SET name = EXCLUDED.name, description = EXCLUDED.description, stat = EXCLUDED.stat,
                        type = EXCLUDED.type, playbook = EXCLUDED.playbook
                """, move_key, m_name, m_desc, stat, pb_name)

        # Season advances
        await conn.execute("DELETE FROM ufotw_playbook_advances WHERE playbook_id = $1", pb_id)
        for s_num in [1, 2, 3]:
            pat = rf'#### Season {s_num} Advances\n(.*?)(?=\n#### Season {s_num+1} Advances|\n###|\Z)'
            adv_match = re.search(pat, block, re.DOTALL)
            if not adv_match: continue
            raw_adv = adv_match.group(1).strip()
            items = re.findall(r'^\*\s+(.*?)(?=\n\*\s+|\Z)', raw_adv, re.DOTALL | re.MULTILINE)
            for it in items:
                it = it.strip()
                m_bold = re.match(r'^\*\*(.*?)\*\*(?::)?\s*(.*)', it, re.DOTALL)
                if m_bold:
                    adv_name = m_bold.group(1).strip()
                    adv_desc = m_bold.group(2).strip()
                    is_stat = False
                else:
                    adv_name = it.split('\n')[0].strip()
                    adv_desc = it
                    is_stat = True
                
                await conn.execute("""
                    INSERT INTO ufotw_playbook_advances (playbook_id, season, name, description, is_stat_or_box)
                    VALUES ($1, $2, $3, $4, $5)
                """, pb_id, s_num, adv_name, adv_desc, is_stat)

                # If named advance, also add to ufotw_reference_moves as advance move
                if not is_stat:
                    adv_key = to_slug(f"{pb_name}_s{s_num}_{adv_name}")
                    seen_keys.append(adv_key)
                    stat = None
                    stat_match = re.search(r'\+(Tough|Cool|Sharp|Style|Gravity|Cohesion)', adv_desc)
                    if stat_match:
                        stat = stat_match.group(1)
                    await conn.execute("""
                        INSERT INTO ufotw_reference_moves (key, name, description, stat, type, playbook, season)
                        VALUES ($1, $2, $3, $4, 'advance', $5, $6)
                        ON CONFLICT (key) DO UPDATE
                        SET name = EXCLUDED.name, description = EXCLUDED.description, stat = EXCLUDED.stat,
                            type = EXCLUDED.type, playbook = EXCLUDED.playbook, season = EXCLUDED.season
                    """, adv_key, adv_name, adv_desc, stat, pb_name, s_num)

    # Remove playbooks and playbook moves that are no longer in the rules (e.g. The Thief, renamed
    # The Infiltrator). Characters lose any of those moves they had taken (ON DELETE CASCADE).
    if seen_playbooks:
        gone = await conn.fetch(
            "DELETE FROM ufotw_reference_moves WHERE type IN ('starting', 'advance') "
            "AND (playbook <> ALL($1::text[]) OR key <> ALL($2::text[])) RETURNING playbook, name",
            seen_playbooks, seen_keys)
        gone_pb = await conn.fetch("DELETE FROM ufotw_playbooks WHERE name <> ALL($1::text[]) RETURNING name",
                                   seen_playbooks)
        if gone or gone_pb:
            print(f"Removed {len(gone_pb)} playbook(s) {[r['name'] for r in gone_pb]} and "
                  f"{len(gone)} move(s) no longer in the rules")

    # Complications and Convictions (rules/ufotw/advancement.md): `* **Name**: trigger` under
    # `## Complications` / `## Convictions`
    adv_path = os.path.join(BASE_DIR, 'rules/ufotw/advancement.md')
    if os.path.exists(adv_path):
        with open(adv_path, 'r', encoding='utf-8') as f:
            adv_text = f.read()
        drives = []
        for kind, heading in (('complication', 'Complications'), ('conviction', 'Convictions')):
            sec = re.search(rf'^## {heading}\s*\n(.*?)(?=^## |\Z)', adv_text, re.DOTALL | re.MULTILINE)
            if not sec:
                print(f"Warning: no '## {heading}' section in {adv_path}")
                continue
            for name, trigger in re.findall(r'^\*\s+\*\*(.+?)\*\*:\s*(.+)$', sec.group(1), re.MULTILINE):
                drives.append((kind, name.strip(), trigger.strip()))
        if drives:
            await conn.executemany("""
                INSERT INTO ufotw_drives (kind, name, trigger) VALUES ($1, $2, $3)
                ON CONFLICT (kind, name) DO UPDATE SET trigger = EXCLUDED.trigger
            """, drives)
            await conn.execute("DELETE FROM ufotw_drives WHERE kind || ':' || name <> ALL($1::text[])",
                               [f"{k}:{n}" for k, n, _ in drives])
            print(f"Loaded {sum(k == 'complication' for k, _, _ in drives)} Complications and "
                  f"{sum(k == 'conviction' for k, _, _ in drives)} Convictions")
    else:
        print(f"Warning: {adv_path} not found. Skipping Complications/Convictions.")

    print("UFotW playbooks population complete.")


async def ensure_schema(conn):
    # Check if necessary tables exist
    # query information_schema or try a select
    try:
        # Check for 'ability_nodes' and 'items'
        # We can just check one of them or check pg_tables
        exists = await conn.fetchval("""
            SELECT EXISTS (
                SELECT FROM information_schema.tables 
                WHERE  table_schema = 'public'
                AND    table_name   = 'ability_nodes'
            );
        """)
        
        if not exists:
            print("Tables not found. Creating schema from schema.sql...")
            schema_file = os.path.join(BASE_DIR, 'schema.sql')
            if not os.path.exists(schema_file):
                print("Error: schema.sql not found.")
                return False
                
            with open(schema_file, 'r') as f:
                schema_sql = f.read()
                
            await conn.execute(schema_sql)
            print("Schema created.")
        else:
            print("Schema check passed: Tables exist.")
            
    except Exception as e:
        print(f"Error checking/creating schema: {e}")
        return False
        
    return True

async def main():
    conn = await asyncpg.connect(DATABASE_URL)
    
    # Ensure tables exist
    if await ensure_schema(conn):
        await populate_db(conn)
    else:
        print("Skipping population due to schema error.")
        
    await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
