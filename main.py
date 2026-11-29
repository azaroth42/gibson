import json
from fastapi import FastAPI, WebSocket, Request, HTTPException, WebSocketDisconnect, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from typing import List, Optional
import os
import re
from contextlib import asynccontextmanager
from hypercorn.asyncio import serve
from hypercorn.config import Config
import asyncio
import tempfile
import concurrent.futures
from gibson.asr import (
    load_asr_model,
    resolve_model_name,
    AVAILABLE_MODELS_METADATA,
    SUPPORTED_MODELS,
    VibeVoiceASR,
    VibeVoiceResult,
    Qwen3ASR,
    Qwen3Result,
    from_pretrained,
)

from gibson.db import init_db, get_db_pool
from gibson.models import *
from gibson.tunnel import connect_ngrok

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    await init_db()
    app.state.pool = await get_db_pool()
    app.state.tabletop_connections = []
    app.state.dw_tabletop_connections = []
    app.state.ufotw_tabletop_connections = []
    app.state.asr_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    
    # Load configured ASR model (configured via ASR_MODEL env var)
    asr_model_name = resolve_model_name(os.getenv("ASR_MODEL"))
    print(f"Loading ASR model ({asr_model_name})...")
    try:
        app.state.asr_model = load_asr_model(asr_model_name)
        app.state.asr_model_name = asr_model_name
        app.state.asr_models = {asr_model_name: app.state.asr_model}
        print(f"ASR model '{asr_model_name}' loaded successfully")
    except Exception as e:
        print(f"Warning: Could not initialize ASR model '{asr_model_name}': {e}")
        app.state.asr_model = None
        app.state.asr_model_name = None
        app.state.asr_models = {}
    
    yield
    # Shutdown
    if hasattr(app.state, "asr_executor") and app.state.asr_executor:
        app.state.asr_executor.shutdown(wait=False)
    await app.state.pool.close()

async def run_asr_transcribe(model, path: str):
    """
    Offload synchronous ASR transcription to a dedicated worker thread,
    preventing MLX neural network inference from blocking the asyncio event loop.
    """
    executor = getattr(app.state, "asr_executor", None)
    if executor is not None:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(executor, model.transcribe, path)
    return await asyncio.to_thread(model.transcribe, path)

def get_or_load_asr_model(app: FastAPI, model_name: Optional[str] = None):
    """
    Get or dynamically load an ASR model by name or identifier.
    Caches loaded models in app.state.asr_models.
    """
    if not hasattr(app.state, "asr_models"):
        app.state.asr_models = {}

    if not model_name:
        return getattr(app.state, "asr_model", None)

    canonical = resolve_model_name(model_name)
    if canonical == getattr(app.state, "asr_model_name", None) and getattr(app.state, "asr_model", None) is not None:
        return app.state.asr_model

    if canonical in app.state.asr_models:
        return app.state.asr_models[canonical]

    model = load_asr_model(canonical)
    app.state.asr_models[canonical] = model
    return model

async def broadcast_tabletop(app, message: dict):
    for connection in app.state.tabletop_connections:
        try:
            await connection.send_json(message)
        except Exception as e:
            print(f"Error broadcasting to tabletop: {e}")

async def broadcast_dw_tabletop(app, message: dict):
    for connection in app.state.dw_tabletop_connections:
        try:
            await connection.send_json(message)
        except Exception as e:
            print(f"Error broadcasting to DW tabletop: {e}")

async def broadcast_ufotw_tabletop(app, message: dict):
    for connection in getattr(app.state, "ufotw_tabletop_connections", []):
        try:
            await connection.send_json(message)
        except Exception as e:
            print(f"Error broadcasting to UFotW tabletop: {e}")

app = FastAPI(lifespan=lifespan)

# Add CORS middleware to allow WebSocket connections from any origin
# Note: allow_credentials cannot be True when allow_origins is ["*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

class CompatibleJinja2Templates(Jinja2Templates):
    """
    Jinja2Templates wrapper supporting both Starlette >=0.35 syntax
    (request, name, context) and legacy syntax (name, context={"request": request}).
    """
    def TemplateResponse(self, *args, **kwargs):
        if len(args) >= 1 and isinstance(args[0], str):
            name = args[0]
            context = args[1] if len(args) > 1 else kwargs.pop("context", {})
            request = kwargs.pop("request", None) or (context.get("request") if isinstance(context, dict) else None)
            return super().TemplateResponse(request=request, name=name, context=context, **kwargs)
        return super().TemplateResponse(*args, **kwargs)

# Mount static files
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = CompatibleJinja2Templates(directory="static")

@app.get("/", response_class=HTMLResponse)
async def read_root(request: Request):
    return templates.TemplateResponse(request=request, name="index.html")


### Websocket endpoints

# IMPORTANT: Define specific routes before generic ones
@app.websocket("/ws/tabletop")
async def websocket_tabletop(websocket: WebSocket):
    await websocket.accept()
    app.state.tabletop_connections.append(websocket)
    try:
        while True:
            # Just keep connection open, maybe handle pings
            await websocket.receive_text()
    except WebSocketDisconnect:
        if websocket in app.state.tabletop_connections:
            app.state.tabletop_connections.remove(websocket)
    except Exception as e:
        print(f"Tabletop WS Error: {e}")
        if websocket in app.state.tabletop_connections:
            app.state.tabletop_connections.remove(websocket)

@app.websocket("/ws/dw/tabletop")
async def websocket_dw_tabletop(websocket: WebSocket):
    await websocket.accept()
    app.state.dw_tabletop_connections.append(websocket)
    try:
        while True:
            # Just keep connection open
            await websocket.receive_text()
    except WebSocketDisconnect:
        if websocket in app.state.dw_tabletop_connections:
            app.state.dw_tabletop_connections.remove(websocket)
    except Exception as e:
        print(f"DW Tabletop WS Error: {e}")
        if websocket in app.state.dw_tabletop_connections:
            app.state.dw_tabletop_connections.remove(websocket)

@app.websocket("/ws/ufotw/tabletop")
async def websocket_ufotw_tabletop(websocket: WebSocket):
    await websocket.accept()
    if not hasattr(app.state, "ufotw_tabletop_connections"):
        app.state.ufotw_tabletop_connections = []
    app.state.ufotw_tabletop_connections.append(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        if websocket in app.state.ufotw_tabletop_connections:
            app.state.ufotw_tabletop_connections.remove(websocket)
    except Exception as e:
        print(f"UFotW Tabletop WS Error: {e}")
        if websocket in app.state.ufotw_tabletop_connections:
            app.state.ufotw_tabletop_connections.remove(websocket)

@app.websocket("/ws/audio/{char_id}")
async def websocket_audio_stream(websocket: WebSocket, char_id: int, model: Optional[str] = None):
    """
    WebSocket endpoint for continuous audio streaming with wake word detection.
    State machine: LISTENING -> WAKE_WORD_DETECTED -> COMMAND_MODE -> LISTENING
    Supports optional ?model= parameter to override ASR model.
    """
    await websocket.accept()
    pool = app.state.pool
    
    # State: "listening" or "command"
    state = "listening"
    
    try:
        await websocket.send_json({"type": "state", "state": "listening", "message": "Listening for 'Gibson'..."})
        
        while True:
            # Receive binary audio data
            data = await websocket.receive_bytes()
            
            # Save to temp file
            with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as temp_audio:
                temp_audio.write(data)
                temp_path = temp_audio.name
            
            try:
                # Transcribe audio chunk (offloaded to thread)
                selected_model = get_or_load_asr_model(app, model) if model else app.state.asr_model
                if selected_model is None:
                    raise RuntimeError("ASR model is not initialized or loaded.")
                result = await run_asr_transcribe(selected_model, temp_path)
                text = result.text.strip().lower()
                
                print(f"[Audio Stream {char_id}] State: {state}, Transcribed: '{text}'")
                
                if state == "listening":
                    # Check for wake word
                    if "gibson" in text:
                        state = "command"
                        await websocket.send_json({
                            "type": "state", 
                            "state": "wake_word_detected",
                            "message": "Wake word detected! Speak your command..."
                        })
                        print(f"[Audio Stream {char_id}] Wake word detected!")
                    
                elif state == "command":
                    # Process command
                    if text:  # Non-empty transcription

                        # Execute command using existing logic
                        response = ""
                        updated = False
                        
                        # Normalize the text
                        text = text.lower().strip()
                        
                        # Fix accent phonetic quirks with word boundaries
                        text = re.sub(r'\btin\b', 'ten', text)
                        text = re.sub(r'\bsit\b', 'set', text)

                        # Replace number words with digits using word boundaries
                        num_words = {
                            'zero': '0', 'one': '1', 'two': '2', 'three': '3',
                            'four': '4', 'five': '5', 'six': '6', 'seven': '7',
                            'eight': '8', 'nine': '9', 'ten': '10', 'twenty': '20'
                        }
                        for word, digit in num_words.items():
                            text = re.sub(rf'\b{word}\b', digit, text)

                        await websocket.send_json({
                            "type": "command_received",
                            "text": text
                        })

                        # Health command parsing (copied from existing WS logic)
                        damage_match = re.search(r'(take|suffer)\s+(\d+)', text)
                        heal_match = re.search(r'(heal|recover)\s+(\d+)', text)
                        set_match = re.search(r'set\s+health\s+(?:to\s+)?(\d+)', text)
                        
                        delta = 0
                        set_val = None
                        
                        if damage_match:
                            delta = -int(damage_match.group(2))
                            response = f"Taking {-delta} damage."
                        elif heal_match:
                            delta = int(heal_match.group(2))
                            response = f"Healing {delta} points."
                        elif set_match:
                            set_val = int(set_match.group(1))
                            response = f"Health set to {set_val}."
                        
                        if delta != 0 or set_val is not None:
                            async with pool.acquire() as conn:
                                curr = await conn.fetchval("SELECT health FROM characters WHERE id = $1", char_id)
                                max_hp = await conn.fetchval("SELECT max_health FROM characters WHERE id = $1", char_id) or 25
                                
                                if set_val is not None:
                                    new_val = set_val
                                else:
                                    new_val = curr + delta
                                
                                new_val = max(0, min(new_val, max_hp))
                                await conn.execute("UPDATE characters SET health = $1 WHERE id = $2", new_val, char_id)
                                updated = True
                        
                        if updated:
                            async with pool.acquire() as conn:
                                updated_character = await get_character_internal(conn, char_id)
                            await broadcast_tabletop(app, {"type": "character_update", "payload": updated_character.model_dump()})
                        
                        await websocket.send_json({
                            "type": "command_processed",
                            "response": response or "Command received",
                            "updated": updated
                        })
                        
                    # Return to listening state
                    state = "listening"
                    await websocket.send_json({
                        "type": "state",
                        "state": "listening",
                        "message": "Listening for 'Gibson'..."
                    })
                    
            except Exception as e:
                print(f"[Audio Stream {char_id}] Transcription error: {e}")
                await websocket.send_json({
                    "type": "error",
                    "message": f"Transcription failed: {str(e)}"
                })
            finally:
                # Clean up temp file
                if os.path.exists(temp_path):
                    os.unlink(temp_path)
                    
    except WebSocketDisconnect:
        print(f"[Audio Stream {char_id}] Client disconnected")
    except Exception as e:
        print(f"[Audio Stream {char_id}] Error: {e}")
        try:
            await websocket.send_json({"type": "error", "message": str(e)})
        except:
            pass

@app.websocket("/ws/{char_id}")
async def websocket_endpoint(websocket: WebSocket, char_id: int):
    await websocket.accept()
    pool = app.state.pool
    try:
        while True:
            message = await websocket.receive_json()
            response = ""
            updated = False
            
            # Check for structured action or text command
            if message.get("type") == "action":
                action = message.get("action")
                if action == "toggle_advance":
                    # key here refers to the identifier used by frontend. 
                    # If I update frontend to use ID, this should be an int.
                    # Or it could be the new 'key' string.
                    # Let's support ID if int, or name lookup if string (but name is ambiguous now).
                    # Actually, let's enforce ID or Key.
                    # Let's assume frontend sends { id: 123 }.
                    node_identifier = message.get("id")
                    
                    if node_identifier:
                        node_id = int(node_identifier)
                        exists_row = await pool.fetchrow(
                            "SELECT id FROM character_advances WHERE character_id = $1 AND advance_id = $2", 
                            char_id, node_id
                        )
                        
                        if exists_row:
                            # Remove
                            cost = await pool.fetchval("SELECT cost FROM ability_nodes WHERE id = $1", node_id)
                            await pool.execute(
                                "DELETE FROM character_advances WHERE id = $1", 
                                exists_row['id']
                            )
                            async with pool.acquire() as conn:
                                await conn.execute(
                                    "UPDATE characters SET points_used = GREATEST(0, points_used - $1) WHERE id = $2",
                                    cost or 0, char_id
                                )
                            # Maybe fetch name for response
                            response = f"Removed advance (ID: {node_id})"
                        else:
                            # Add
                            await pool.execute(
                                "INSERT INTO character_advances (character_id, advance_id) VALUES ($1, $2)", 
                                char_id, node_id
                            )
                            response = f"Added advance (ID: {node_id})"
                            
                            # Update points
                            cost = await pool.fetchval("SELECT cost FROM ability_nodes WHERE id = $1", node_id)
                            async with pool.acquire() as conn:
                                await conn.execute("UPDATE characters SET points_used = points_used + $1 WHERE id = $2", cost or 0, char_id)

                        updated = True
            
            elif message.get("type") == "command":
                text = message.get("text", "").lower()
                response = f"Command recognized: {text}"
                # Simple Health Parser
                # "Take X damage"
                damage_match = re.search(r'(take|suffer)\s+(\d+)', text)
                heal_match = re.search(r'(heal|recover)\s+(\d+)', text)
                set_match = re.search(r'set\s+health\s+(?:to\s+)?(\d+)', text)
                
                delta = 0
                set_val = None
                
                if damage_match:
                    delta = -int(damage_match.group(2))
                    response = f"Taking {-delta} damage."
                elif heal_match:
                    delta = int(heal_match.group(2))
                    response = f"Healing {delta} points."
                elif set_match:
                    set_val = int(set_match.group(1))
                    response = f"Health set to {set_val}."
                
                if delta != 0 or set_val is not None:
                     async with pool.acquire() as conn:
                        # Get current
                        curr = await conn.fetchval("SELECT health FROM characters WHERE id = $1", char_id)
                        max_hp = await conn.fetchval("SELECT max_health FROM characters WHERE id = $1", char_id) or 25
                        
                        if set_val is not None:
                            new_val = set_val
                        else:
                            new_val = curr + delta
                            
                        # Clamp?
                        new_val = max(0, min(new_val, max_hp))
                        
                        await conn.execute("UPDATE characters SET health = $1 WHERE id = $2", new_val, char_id)
                        updated = True

            if updated:
                async with pool.acquire() as conn:
                    updated_character = await get_character_internal(conn, char_id)
                await websocket.send_json({"response": response, "character": updated_character.model_dump()})
                await broadcast_tabletop(app, {"type": "character_update", "payload": updated_character.model_dump()})
            else:
                await websocket.send_json({"response": response})

    except WebSocketDisconnect:
        print(f"Client #{char_id} disconnected")
    except Exception as e:
        print(f"WebSocket error for client #{char_id}: {e}")
        await websocket.send_json({"error": str(e)})


# Dungeon World Endpoints

@app.get("/dw/reference-moves", response_model=List[DWReferenceMove])
async def list_reference_moves(
    hero_class: Optional[str] = None, 
    type: Optional[str] = None
):
    pool = app.state.pool
    async with pool.acquire() as conn:
        query = "SELECT * FROM dw_reference_moves WHERE 1=1"
        args = []
        i = 1
        if hero_class:
            query += f" AND lower(class) = lower(${i})"
            args.append(hero_class)
            i += 1
        if type:
            query += f" AND type = ${i}"
            args.append(type)
            i += 1
            
        query += " ORDER BY class, type, name"
        rows = await conn.fetch(query, *args)
        return [DWReferenceMove(**dict(r)) for r in rows]

@app.get("/dw/options")
async def list_character_options(
    hero_class: Optional[str] = None,
    type: Optional[str] = None
):
    pool = app.state.pool
    async with pool.acquire() as conn:
        query = "SELECT * FROM dw_character_options WHERE 1=1"
        args = []
        i = 1
        if hero_class:
             # Match "Bard" against "The Bard" or "Bard"
             # i.e. class ends with hero_class (case insensitive)
             query += f" AND lower(class) LIKE '%' || lower(${i})"
             args.append(hero_class)
             i += 1
        if type:
             query += f" AND type = ${i}"
             args.append(type)
             i += 1
             
        query += " ORDER BY type, name"
        rows = await conn.fetch(query, *args)
        # Return simple list of dicts
        return [dict(r) for r in rows]

@app.post("/dw/reference-moves", response_model=DWReferenceMove)
async def create_reference_move(move: DWReferenceMoveCreate):
    pool = app.state.pool
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""
            INSERT INTO dw_reference_moves (name, description, class, type)
            VALUES ($1, $2, $3, $4)
            RETURNING *
        """, move.name, move.description, move.class_name, move.type)
        return DWReferenceMove(**dict(row))

@app.put("/dw/reference-moves/{move_id}", response_model=DWReferenceMove)
async def update_reference_move(move_id: int, update: DWReferenceMoveUpdate):
    pool = app.state.pool
    update_data = update.model_dump(exclude_unset=True)
    
    if not update_data:
        async with pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM dw_reference_moves WHERE id = $1", move_id)
            if not row: raise HTTPException(status_code=404, detail="Move not found")
            return DWReferenceMove(**dict(row))

    set_clauses = []
    values = []
    
    if 'class_name' in update_data:
        update_data['class'] = update_data.pop('class_name')
        
    for i, (key, value) in enumerate(update_data.items(), start=1):
        set_clauses.append(f"{key} = ${i}")
        values.append(value)
        
    values.append(move_id)
    query = f"UPDATE dw_reference_moves SET {', '.join(set_clauses)} WHERE id = ${len(values)} RETURNING *"
    
    async with pool.acquire() as conn:
        row = await conn.fetchrow(query, *values)
        if not row:
             raise HTTPException(status_code=404, detail="Move not found")
        return DWReferenceMove(**dict(row))

@app.delete("/dw/reference-moves/{move_id}", status_code=204)
async def delete_reference_move(move_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        result = await conn.execute("DELETE FROM dw_reference_moves WHERE id = $1", move_id)
        if result == "DELETE 0":
            raise HTTPException(status_code=404, detail="Move not found")
    return None

@app.post("/dw/characters", response_model=DWCharacter)
async def create_dw_character(char: DWCharacterCreate):
    pool = app.state.pool
    async with pool.acquire() as conn:
        # Create character
        row = await conn.fetchrow("""
            INSERT INTO dw_characters (name, hero_class, level, xp, str, dex, con, "int", wis, cha, current_hp, max_hp)
            VALUES ($1, $2, 1, 0, 8, 8, 8, 8, 8, 8, 20, 20)
            RETURNING *
        """, char.name, char.hero_class)
        
        char_id = row['id']
        
        # Populate Starting Moves
        # 1. Fetch relevant reference moves
        target_moves = await conn.fetch("""
            SELECT id FROM dw_reference_moves 
            WHERE 
                (lower(class) = lower($1) AND type = 'starting')
                OR 
                (type = 'basic')
                OR 
                (type = 'special')
        """, char.hero_class)
        
        # 2. Insert into join table
        if target_moves:
             records = [(char_id, m['id']) for m in target_moves]
             await conn.executemany(
                 "INSERT INTO dw_character_moves (character_id, move_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                 records
             )
            
        return await get_dw_character_internal(conn, char_id)

@app.delete("/dw/characters/{char_id}", status_code=204)
async def delete_dw_character(char_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        row = await conn.fetchrow("DELETE FROM dw_characters WHERE id = $1 RETURNING id", char_id)
        if not row:
            raise HTTPException(status_code=404, detail="Character not found")
    await broadcast_dw_tabletop(app, {"type": "character_delete", "payload": {"id": char_id}})
    return None


@app.get("/dw/characters", response_model=List[DWCharacter])
async def list_dw_characters():
    pool = app.state.pool
    async with pool.acquire() as conn:
        rows = await conn.fetch('SELECT *, "int" as int_stat FROM dw_characters ORDER BY id')
        result = []
        for row in rows:
            data = dict(row)
            result.append(DWCharacter(**data))
        return result

@app.get("/dw/characters/{char_id}", response_model=DWCharacter)
async def get_dw_character(char_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        return await get_dw_character_internal(conn, char_id)

@app.put("/dw/characters/{char_id}", response_model=DWCharacter)
async def update_dw_character(char_id: int, update: DWCharacterUpdate):
    pool = app.state.pool
    update_data = update.model_dump(exclude_unset=True)
    
    if not update_data:
        return await get_dw_character(char_id)

    set_clauses = []
    values = []
    
    # Handle 'int_stat' -> 'int' mapping
    if 'int_stat' in update_data:
        update_data['int'] = update_data.pop('int_stat')
        
    # Handle 'strength' -> 'str' mapping
    if 'strength' in update_data:
        update_data['str'] = update_data.pop('strength')
        
    for i, (key, value) in enumerate(update_data.items(), start=1):
        # Quote "int" column
        col = f'"{key}"' if key == 'int' else key
        set_clauses.append(f"{col} = ${i}")
        values.append(value)
        
    values.append(char_id)
    
    query = f"UPDATE dw_characters SET {', '.join(set_clauses)} WHERE id = ${len(values)}"
    
    async with pool.acquire() as conn:
        await conn.execute(query, *values)
        updated_char = await get_dw_character_internal(conn, char_id)
        await broadcast_dw_tabletop(app, {"type": "character_update", "payload": updated_char.model_dump()})
        return updated_char

@app.delete("/dw/characters/{char_id}/items/{item_id}")
async def delete_dw_item(char_id: int, item_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM dw_items WHERE id = $1 AND character_id = $2", item_id, char_id)
        updated_char = await get_dw_character_internal(conn, char_id)
        await broadcast_dw_tabletop(app, {"type": "character_update", "payload": updated_char.model_dump()})
        return updated_char

@app.put("/dw/characters/{char_id}/items/{item_id}")
async def update_dw_item(char_id: int, item_id: int, item: DWItemUpdate):
    pool = app.state.pool
    update_data = item.model_dump(exclude_unset=True)
    
    if not update_data:
        async with pool.acquire() as conn:
            return await get_dw_character_internal(conn, char_id)
         
    set_clauses = []
    values = []
    for i, (key, value) in enumerate(update_data.items(), start=1):
        set_clauses.append(f"{key} = ${i}")
        values.append(value)
    
    values.append(item_id)
    values.append(char_id)
    
    query = f"UPDATE dw_items SET {', '.join(set_clauses)} WHERE id = ${len(values)-1} AND character_id = ${len(values)}"
    
    async with pool.acquire() as conn:
        await conn.execute(query, *values)
        updated_char = await get_dw_character_internal(conn, char_id)
        await broadcast_dw_tabletop(app, {"type": "character_update", "payload": updated_char.model_dump()})
        return updated_char

@app.post("/dw/characters/{char_id}/items")
async def add_dw_item(char_id: int, item: DWItemAdd):
    pool = app.state.pool
    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO dw_items (character_id, name, description, tags, weight, qty)
            VALUES ($1, $2, $3, $4, $5, $6)
        """, char_id, item.name, item.description, item.tags, item.weight, item.qty)
        updated_char = await get_dw_character_internal(conn, char_id)
        await broadcast_dw_tabletop(app, {"type": "character_update", "payload": updated_char.model_dump()})
        return updated_char

@app.get("/dw/moves", response_model=List[DWReferenceMove])
async def list_all_moves():
    pool = app.state.pool
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM dw_reference_moves ORDER BY class, type DESC, name")
        return [DWReferenceMove(**dict(r)) for r in rows]

@app.get("/dw/characters/{char_id}/available-moves", response_model=List[DWReferenceMove])
async def list_available_moves(char_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        # Get character class
        char_row = await conn.fetchrow("SELECT hero_class FROM dw_characters WHERE id = $1", char_id)
        if not char_row:
             raise HTTPException(status_code=404, detail="Character not found")
        
        hero_class = char_row['hero_class']

        # Get existing move IDs
        existing_moves = await conn.fetch("SELECT move_id FROM dw_character_moves WHERE character_id = $1", char_id)
        existing_ids = [r['move_id'] for r in existing_moves]
        
        # Build query
        query = "SELECT * FROM dw_reference_moves WHERE lower(class) = lower($1) AND type = 'advanced'"
        args = [hero_class]
        
        if existing_ids:
            query += f" AND id != ALL(${len(args) + 1}::int[])"
            args.append(existing_ids)
            
        query += " ORDER BY name"
        
        rows = await conn.fetch(query, *args)
        return [DWReferenceMove(**dict(r)) for r in rows]

@app.post("/dw/characters/{char_id}/moves")
async def add_dw_character_move(char_id: int, move_link: DWMoveLink, ignore_requirements: bool = False):
    pool = app.state.pool
    async with pool.acquire() as conn:
        # 1. Check Character & Limits
        char = await conn.fetchrow("SELECT level, hero_class FROM dw_characters WHERE id = $1", char_id)
        if not char:
             raise HTTPException(status_code=404, detail="Character not found")
             
        level = char['level']
        allowed_advances = max(0, level - 1)
        
        # Count existing advanced moves
        current_advances = await conn.fetchval("""
            SELECT count(*) 
            FROM dw_character_moves cm
            JOIN dw_reference_moves rm ON cm.move_id = rm.id
            WHERE cm.character_id = $1 AND rm.type = 'advanced'
        """, char_id)
        
        # Validate Requirements (unless ignored)
        if not ignore_requirements:
            if current_advances >= allowed_advances:
                raise HTTPException(status_code=400, detail="No advanced move slots available for this level.")

            # 2. Validate Move
            move = await conn.fetchrow("SELECT * FROM dw_reference_moves WHERE id = $1", move_link.move_id)
            if not move:
                 raise HTTPException(status_code=404, detail="Move not found")
                 
            if move['type'] != 'advanced':
                 raise HTTPException(status_code=400, detail="Only advanced moves can be added via this endpoint.")
                 
            if move['class'] and move['class'].lower() != char['hero_class'].lower():
                 raise HTTPException(status_code=400, detail="Move is not for this class")
        else:
            # Still need to verify move exists for integrity
             move = await conn.fetchrow("SELECT * FROM dw_reference_moves WHERE id = $1", move_link.move_id)
             if not move:
                 raise HTTPException(status_code=404, detail="Move not found")

        # 3. Add Move
        try:
            await conn.execute("INSERT INTO dw_character_moves (character_id, move_id) VALUES ($1, $2)", char_id, move_link.move_id)
        except asyncpg.UniqueViolationError:
            pass # Already exists, ignore
            
        updated_char = await get_dw_character_internal(conn, char_id)
        # Broadcast? The existing code for items/updates does broadcast.
        await broadcast_dw_tabletop(app, {"type": "character_update", "payload": updated_char.model_dump()})
        return updated_char

async def get_dw_character_internal(conn, char_id: int) -> DWCharacter:
    row = await conn.fetchrow("""
        SELECT *, "int" as int_stat FROM dw_characters WHERE id = $1
    """, char_id)
    
    if not row:
        raise HTTPException(status_code=404, detail="Character not found")
        
    data = dict(row)
    
    # Items
    items = await conn.fetch("SELECT * FROM dw_items WHERE character_id = $1", char_id)
    data['items'] = [dict(i) for i in items]
    
    # Moves (Joined)
    moves = await conn.fetch("""
        SELECT rm.id, rm.name, rm.description, rm.type, rm.class
        FROM dw_character_moves cm
        JOIN dw_reference_moves rm ON cm.move_id = rm.id
        WHERE cm.character_id = $1
        ORDER BY 
            CASE WHEN rm.type = 'basic' THEN 1 ELSE 2 END, 
            rm.name
    """, char_id)
    data['moves'] = [dict(m) for m in moves]
    
    return DWCharacter(**data)




# ==========================================
# UFotW: Urban Fiction of the Week Routes
# ==========================================

UFOTW_CHARACTER_SELECT_QUERY = """
    SELECT 
        c.*,
        COALESCE((
            SELECT jsonb_agg(jsonb_build_object(
                'id', rm.id,
                'key', rm.key,
                'name', rm.name,
                'description', rm.description,
                'stat', rm.stat,
                'type', rm.type
            ) ORDER BY rm.name ASC)
            FROM ufotw_character_moves cm
            JOIN ufotw_reference_moves rm ON cm.move_id = rm.id
            WHERE cm.character_id = c.id
        ), '[]'::jsonb) AS moves,
        COALESCE((
            SELECT jsonb_agg(jsonb_build_object(
                'id', co.id,
                'name', co.name,
                'description', co.description,
                'timestamp', EXTRACT(EPOCH FROM co.added_at)::int
            ) ORDER BY co.added_at ASC, co.id ASC)
            FROM ufotw_contacts co
            WHERE co.character_id = c.id
        ), '[]'::jsonb) AS contacts,
        COALESCE((
            SELECT jsonb_agg(jsonb_build_object(
                'id', it.id,
                'name', it.name,
                'description', it.description,
                'tags', to_jsonb(COALESCE(it.tags, ARRAY[]::text[])),
                'qty', it.qty
            ) ORDER BY it.name ASC)
            FROM ufotw_items it
            WHERE it.character_id = c.id
        ), '[]'::jsonb) AS items,
        COALESCE((
            SELECT jsonb_agg(jsonb_build_object(
                'id', n.id,
                'title', n.title,
                'description', n.description,
                'timestamp', EXTRACT(EPOCH FROM n.added_at)::int
            ) ORDER BY n.added_at ASC, n.id ASC)
            FROM ufotw_notes n
            WHERE n.character_id = c.id
        ), '[]'::jsonb) AS notes
    FROM ufotw_characters c
"""

def _row_to_ufotw_character(row) -> UFotWCharacter:
    data = dict(row)
    for field in ('moves', 'contacts', 'items', 'notes'):
        val = data.get(field)
        if isinstance(val, str):
            data[field] = json.loads(val)
        elif val is None:
            data[field] = []
    options_val = data.get('options')
    if isinstance(options_val, str):
        data['options'] = json.loads(options_val)
    elif options_val is None:
        data['options'] = {}
    for json_col in ('stress_types', 'wound_types', 'advances'):
        jv = data.get(json_col)
        if isinstance(jv, str):
            data[json_col] = json.loads(jv)
        elif jv is None:
            data[json_col] = []
    return UFotWCharacter(**data)

async def get_ufotw_character_internal(conn, char_id: int) -> UFotWCharacter:
    row = await conn.fetchrow(f"{UFOTW_CHARACTER_SELECT_QUERY} WHERE c.id = $1", char_id)
    if not row:
        raise HTTPException(status_code=404, detail="UFotW Character not found")
    return _row_to_ufotw_character(row)

@app.get("/ufotw/playbooks")
async def list_ufotw_playbooks():
    pool = app.state.pool
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM ufotw_playbooks ORDER BY id")
        return [dict(r) for r in rows]

@app.get("/ufotw/playbooks/{playbook_id}")
async def get_ufotw_playbook(playbook_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        pb = await conn.fetchrow("SELECT * FROM ufotw_playbooks WHERE id = $1", playbook_id)
        if not pb:
            raise HTTPException(status_code=404, detail="Playbook not found")
        advances = await conn.fetch("SELECT * FROM ufotw_playbook_advances WHERE playbook_id = $1 ORDER BY season, id", playbook_id)
        starting_moves = await conn.fetch("SELECT * FROM ufotw_reference_moves WHERE playbook = $1 AND type = 'starting' ORDER BY id", pb['name'])
        return {
            **dict(pb),
            "starting_moves": [dict(m) for m in starting_moves],
            "advances": [dict(a) for a in advances]
        }

@app.get("/ufotw/reference-moves", response_model=List[UFotWReferenceMove])
async def list_ufotw_reference_moves():
    pool = app.state.pool
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM ufotw_reference_moves ORDER BY name")
        return [UFotWReferenceMove(**dict(r)) for r in rows]

@app.post("/ufotw/characters", response_model=UFotWCharacter)
async def create_ufotw_character(char: UFotWCharacterCreate):
    pool = app.state.pool
    async with pool.acquire() as conn:
        options_json = json.dumps(char.options) if char.options else '{}'
        row = await conn.fetchrow("""
            INSERT INTO ufotw_characters (name, playbook, look, options, tough, cool, sharp, style, gravity, cohesion,
                                          playbook_hold, intel, gear, credit, momentum, xp, stress, wounds, critical, kod)
            VALUES ($1, $2, $3, $4::jsonb, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, FALSE, FALSE)
            RETURNING id
        """, char.name, char.playbook, char.look, options_json)
        char_id = row['id']

        # Populate basic moves + playbook starting moves
        moves_to_assign = await conn.fetch("""
            SELECT id FROM ufotw_reference_moves 
            WHERE type = 'basic' 
               OR (type = 'starting' AND playbook = $1)
        """, char.playbook)
        if moves_to_assign:
            records = [(char_id, m['id']) for m in moves_to_assign]
            await conn.executemany(
                "INSERT INTO ufotw_character_moves (character_id, move_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                records
            )

        new_char = await get_ufotw_character_internal(conn, char_id)
        await broadcast_ufotw_tabletop(app, {"type": "character_update", "payload": new_char.model_dump()})
        return new_char

@app.get("/ufotw/characters", response_model=List[UFotWCharacter])
async def list_ufotw_characters():
    pool = app.state.pool
    async with pool.acquire() as conn:
        rows = await conn.fetch(f"{UFOTW_CHARACTER_SELECT_QUERY} ORDER BY c.id DESC")
        return [_row_to_ufotw_character(r) for r in rows]

@app.get("/ufotw/characters/{char_id}", response_model=UFotWCharacter)
async def get_ufotw_character(char_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        return await get_ufotw_character_internal(conn, char_id)

@app.put("/ufotw/characters/{char_id}", response_model=UFotWCharacter)
async def update_ufotw_character(char_id: int, update: UFotWCharacterUpdate):
    pool = app.state.pool
    update_data = update.model_dump(exclude_unset=True)
    async with pool.acquire() as conn:
        if update_data:
            set_clauses = []
            values = []
            for i, (key, value) in enumerate(update_data.items(), start=1):
                if key in ('options', 'stress_types', 'wound_types', 'advances') and (isinstance(value, (dict, list))):
                    set_clauses.append(f"{key} = ${i}::jsonb")
                    values.append(json.dumps(value))
                else:
                    set_clauses.append(f"{key} = ${i}")
                    values.append(value)
            values.append(char_id)
            query = f"UPDATE ufotw_characters SET {', '.join(set_clauses)} WHERE id = ${len(values)}"
            result = await conn.execute(query, *values)
            if result == "UPDATE 0":
                raise HTTPException(status_code=404, detail="UFotW Character not found")

        updated_char = await get_ufotw_character_internal(conn, char_id)
        await broadcast_ufotw_tabletop(app, {"type": "character_update", "payload": updated_char.model_dump()})
        return updated_char

@app.delete("/ufotw/characters/{char_id}", status_code=204)
async def delete_ufotw_character(char_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        row = await conn.fetchrow("DELETE FROM ufotw_characters WHERE id = $1 RETURNING id", char_id)
        if not row:
            raise HTTPException(status_code=404, detail="UFotW Character not found")
    await broadcast_ufotw_tabletop(app, {"type": "character_delete", "payload": {"id": char_id}})
    return None

# Contacts
@app.post("/ufotw/characters/{char_id}/contacts", response_model=UFotWCharacter)
async def add_ufotw_contact(char_id: int, contact: UFotWContactAdd):
    pool = app.state.pool
    async with pool.acquire() as conn:
        char_exists = await conn.fetchval("SELECT 1 FROM ufotw_characters WHERE id = $1", char_id)
        if not char_exists:
            raise HTTPException(status_code=404, detail="UFotW Character not found")
        await conn.execute(
            "INSERT INTO ufotw_contacts (character_id, name, description) VALUES ($1, $2, $3)",
            char_id, contact.name, contact.description
        )
        updated_char = await get_ufotw_character_internal(conn, char_id)
        await broadcast_ufotw_tabletop(app, {"type": "character_update", "payload": updated_char.model_dump()})
        return updated_char

@app.delete("/ufotw/characters/{char_id}/contacts/{contact_id}", response_model=UFotWCharacter)
async def delete_ufotw_contact(char_id: int, contact_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        res = await conn.execute("DELETE FROM ufotw_contacts WHERE id = $1 AND character_id = $2", contact_id, char_id)
        if res == "DELETE 0":
            raise HTTPException(status_code=404, detail="Contact not found")
        updated_char = await get_ufotw_character_internal(conn, char_id)
        await broadcast_ufotw_tabletop(app, {"type": "character_update", "payload": updated_char.model_dump()})
        return updated_char

# Gear / Items
@app.post("/ufotw/characters/{char_id}/items", response_model=UFotWCharacter)
async def add_ufotw_item(char_id: int, item: UFotWItemAdd):
    pool = app.state.pool
    async with pool.acquire() as conn:
        char_exists = await conn.fetchval("SELECT 1 FROM ufotw_characters WHERE id = $1", char_id)
        if not char_exists:
            raise HTTPException(status_code=404, detail="UFotW Character not found")
        await conn.execute(
            "INSERT INTO ufotw_items (character_id, name, description, tags, qty) VALUES ($1, $2, $3, $4, $5)",
            char_id, item.name, item.description, item.tags, item.qty
        )
        updated_char = await get_ufotw_character_internal(conn, char_id)
        await broadcast_ufotw_tabletop(app, {"type": "character_update", "payload": updated_char.model_dump()})
        return updated_char

@app.put("/ufotw/characters/{char_id}/items/{item_id}", response_model=UFotWCharacter)
async def update_ufotw_item(char_id: int, item_id: int, update: UFotWItemUpdate):
    pool = app.state.pool
    async with pool.acquire() as conn:
        update_data = update.model_dump(exclude_unset=True)
        if update_data:
            set_clauses = []
            values = []
            for i, (k, v) in enumerate(update_data.items(), start=1):
                set_clauses.append(f"{k} = ${i}")
                values.append(v)
            values.extend([item_id, char_id])
            q = f"UPDATE ufotw_items SET {', '.join(set_clauses)} WHERE id = ${len(values)-1} AND character_id = ${len(values)}"
            res = await conn.execute(q, *values)
            if res == "UPDATE 0":
                raise HTTPException(status_code=404, detail="Item not found")
        updated_char = await get_ufotw_character_internal(conn, char_id)
        await broadcast_ufotw_tabletop(app, {"type": "character_update", "payload": updated_char.model_dump()})
        return updated_char

@app.delete("/ufotw/characters/{char_id}/items/{item_id}", response_model=UFotWCharacter)
async def delete_ufotw_item(char_id: int, item_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        res = await conn.execute("DELETE FROM ufotw_items WHERE id = $1 AND character_id = $2", item_id, char_id)
        if res == "DELETE 0":
            raise HTTPException(status_code=404, detail="Item not found")
        updated_char = await get_ufotw_character_internal(conn, char_id)
        await broadcast_ufotw_tabletop(app, {"type": "character_update", "payload": updated_char.model_dump()})
        return updated_char

# Notes
@app.post("/ufotw/characters/{char_id}/notes", response_model=UFotWCharacter)
async def add_ufotw_note(char_id: int, note: UFotWNoteAdd):
    pool = app.state.pool
    async with pool.acquire() as conn:
        char_exists = await conn.fetchval("SELECT 1 FROM ufotw_characters WHERE id = $1", char_id)
        if not char_exists:
            raise HTTPException(status_code=404, detail="UFotW Character not found")
        await conn.execute(
            "INSERT INTO ufotw_notes (character_id, title, description) VALUES ($1, $2, $3)",
            char_id, note.title, note.description
        )
        updated_char = await get_ufotw_character_internal(conn, char_id)
        await broadcast_ufotw_tabletop(app, {"type": "character_update", "payload": updated_char.model_dump()})
        return updated_char

@app.delete("/ufotw/characters/{char_id}/notes/{note_id}", response_model=UFotWCharacter)
async def delete_ufotw_note(char_id: int, note_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        res = await conn.execute("DELETE FROM ufotw_notes WHERE id = $1 AND character_id = $2", note_id, char_id)
        if res == "DELETE 0":
            raise HTTPException(status_code=404, detail="Note not found")
        updated_char = await get_ufotw_character_internal(conn, char_id)
        await broadcast_ufotw_tabletop(app, {"type": "character_update", "payload": updated_char.model_dump()})
        return updated_char

# Gamestate & Clocks
@app.get("/api/ufotw/gamestate", response_model=GameState)
async def get_ufotw_gamestate():
    pool = app.state.pool
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT map_image FROM ufotw_game_state ORDER BY id LIMIT 1")
        if not row:
            await conn.execute("INSERT INTO ufotw_game_state (map_image) VALUES (NULL)")
            return {"map_image": None}
        return dict(row)

@app.put("/api/ufotw/gamestate", response_model=GameState)
async def update_ufotw_gamestate(state: GameStateUpdate):
    pool = app.state.pool
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT id FROM ufotw_game_state ORDER BY id LIMIT 1")
        if not row:
            await conn.execute("INSERT INTO ufotw_game_state (map_image) VALUES ($1)", state.map_image)
        else:
            await conn.execute("UPDATE ufotw_game_state SET map_image = $1 WHERE id = $2", state.map_image, row['id'])
        res = {"map_image": state.map_image}
        await broadcast_ufotw_tabletop(app, {"type": "gamestate_update", "payload": res})
        return res

@app.get("/api/ufotw/clocks", response_model=List[Clock])
async def list_ufotw_clocks():
    pool = app.state.pool
    rows = await pool.fetch("SELECT * FROM ufotw_countdown_clocks ORDER BY id")
    return [dict(r) for r in rows]

@app.post("/api/ufotw/clocks", response_model=Clock)
async def create_ufotw_clock(clock: ClockCreate):
    pool = app.state.pool
    row = await pool.fetchrow(
        "INSERT INTO ufotw_countdown_clocks (name, filled, x, y) VALUES ($1, $2, $3, $4) RETURNING *",
        clock.name, clock.filled, clock.x, clock.y
    )
    res = dict(row)
    await broadcast_ufotw_tabletop(app, {"type": "clock_update", "payload": res})
    return res

@app.put("/api/ufotw/clocks/{clock_id}", response_model=Clock)
async def update_ufotw_clock(clock_id: int, clock: ClockUpdate):
    pool = app.state.pool
    async with pool.acquire() as conn:
        update_data = clock.model_dump(exclude_unset=True)
        if not update_data:
            row = await conn.fetchrow("SELECT * FROM ufotw_countdown_clocks WHERE id = $1", clock_id)
        else:
            set_clauses = []
            values = []
            for i, (k, v) in enumerate(update_data.items(), start=1):
                set_clauses.append(f"{k} = ${i}")
                values.append(v)
            values.append(clock_id)
            query = f"UPDATE ufotw_countdown_clocks SET {', '.join(set_clauses)} WHERE id = ${len(values)} RETURNING *"
            row = await conn.fetchrow(query, *values)
        if not row:
            raise HTTPException(status_code=404, detail="Clock not found")
        res = dict(row)
        await broadcast_ufotw_tabletop(app, {"type": "clock_update", "payload": res})
        return res

@app.delete("/api/ufotw/clocks/{clock_id}", status_code=204)
async def delete_ufotw_clock(clock_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        res = await conn.execute("DELETE FROM ufotw_countdown_clocks WHERE id = $1", clock_id)
        if res == "DELETE 0":
            raise HTTPException(status_code=404, detail="Clock not found")
    await broadcast_ufotw_tabletop(app, {"type": "clock_delete", "payload": {"id": clock_id}})
    return None

# HTML Page routes for UFotW
@app.get("/ufotw/tabletop", response_class=HTMLResponse)
async def ufotw_tabletop_page(request: Request):
    return templates.TemplateResponse(request=request, name="ufotw/ufotw_tabletop.html")

@app.get("/ufotw/select-map", response_class=HTMLResponse)
async def ufotw_select_map_page(request: Request):
    return templates.TemplateResponse(request=request, name="ufotw/ufotw_select_map.html")


### The Sprawl character endpoints

@app.post("/characters", response_model=Character)
async def create_character(char: CharacterCreate):
    pool = app.state.pool
    # Start all stats at -1 per user request
    tough = cool = sharp = style = chrome = -1
    
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """INSERT INTO characters (name, playbook, tough, cool, sharp, style, chrome, health, max_health) 
               VALUES ($1, $2, $3, $4, $5, $6, $7, 25, 25) RETURNING *""",
            char.name, char.playbook, tough, cool, sharp, style, chrome
        )
        
        # Grant free (0 CP) advances
        # ONLY grant basic moves and the specific playbook move
        basic_moves_root = await conn.fetchrow("SELECT id FROM ability_nodes WHERE key = 'basic_moves'")
        target_ids = []
        
        if basic_moves_root:
            # Get all children of "Basic Moves" node.
            bm_rows = await conn.fetch("SELECT id, key FROM ability_nodes WHERE parent_id = $1", basic_moves_root['id'])
            allowed_science = ['Netrunner', 'Driver', 'Tech', 'Juicer', 'Face']
            for r in bm_rows:
                if 'science' in r['key'].lower():
                    if char.playbook in allowed_science:
                        target_ids.append(r['id'])
                else:
                    target_ids.append(r['id'])

        # Playbook Intrinsic Moves (Cost 0)
        # Find Playbook node by key (slugified name)
        pb_slug = f"playbooks_{char.playbook.lower()}"
        pb_node = await conn.fetchrow("SELECT id FROM ability_nodes WHERE key = $1", pb_slug)
        
        if pb_node:
             target_ids.append(pb_node['id']) # Add the playbook node itself so items under it are unlockable
             # Find children of playbook with cost 0 (intrinsic moves)
             intrinsic_rows = await conn.fetch("SELECT id FROM ability_nodes WHERE parent_id = $1 AND cost = 0", pb_node['id'])
             target_ids.extend([r['id'] for r in intrinsic_rows])
             
        if target_ids:
             records = [(row['id'], tid) for tid in set(target_ids)] 
             await conn.executemany(
                "INSERT INTO character_advances (character_id, advance_id) VALUES ($1, $2)",
                records
             )

        new_char = await get_character_internal(conn, row['id'])
        await broadcast_tabletop(app, {"type": "character_update", "payload": new_char.model_dump()})
        return new_char


CHARACTER_SELECT_QUERY = """
    SELECT 
        c.*,
        COALESCE((
            SELECT jsonb_agg(jsonb_build_object(
                'id', an.id,
                'key', an.key,
                'name', an.name,
                'description', an.description,
                'cost', an.cost,
                'timestamp', EXTRACT(EPOCH FROM ca.added_at)::int
            ) ORDER BY ca.added_at ASC, an.id ASC)
            FROM character_advances ca
            JOIN ability_nodes an ON ca.advance_id = an.id
            WHERE ca.character_id = c.id
        ), '[]'::jsonb) AS advances,
        COALESCE((
            SELECT jsonb_agg(jsonb_build_object(
                'id', ci.id,
                'item_id', ci.item_id,
                'name', COALESCE(NULLIF(ci.name, ''), i.name),
                'description', COALESCE(ci.description, i.description),
                'tags', to_jsonb(COALESCE(i.tags, ARRAY[]::text[]) || COALESCE(ci.tags, ARRAY[]::text[])),
                'base_tags', to_jsonb(COALESCE(i.tags, ARRAY[]::text[])),
                'custom_tags', to_jsonb(COALESCE(ci.tags, ARRAY[]::text[])),
                'type', i.type,
                'stress', i.stress
            ) ORDER BY i.name ASC)
            FROM character_items ci
            JOIN items i ON ci.item_id = i.id
            WHERE ci.character_id = c.id
        ), '[]'::jsonb) AS items,
        COALESCE((
            SELECT jsonb_agg(jsonb_build_object(
                'id', cl.id,
                'target_name', cl.target_name,
                'value', cl.value
            ) ORDER BY cl.id ASC)
            FROM character_links cl
            WHERE cl.character_id = c.id
        ), '[]'::jsonb) AS links,
        COALESCE((
            SELECT jsonb_agg(jsonb_build_object(
                'id', co.id,
                'name', co.name,
                'description', co.description,
                'timestamp', EXTRACT(EPOCH FROM co.added_at)::int
            ) ORDER BY co.added_at ASC, co.id ASC)
            FROM contacts co
            WHERE co.character_id = c.id
        ), '[]'::jsonb) AS contacts
    FROM characters c
"""

def _row_to_character(row) -> Character:
    char_data = dict(row)
    for field in ('advances', 'items', 'links', 'contacts'):
        val = char_data.get(field)
        if isinstance(val, str):
            char_data[field] = json.loads(val)
        elif val is None:
            char_data[field] = []
    return Character(**char_data)

@app.get("/characters", response_model=List[Character])
async def list_characters():
    pool = app.state.pool
    async with pool.acquire() as conn:
        rows = await conn.fetch(f"{CHARACTER_SELECT_QUERY} ORDER BY c.id DESC")
        return [_row_to_character(row) for row in rows]

@app.get("/characters/{char_id}", response_model=Character)
async def get_character(char_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        return await get_character_internal(conn, char_id)

@app.delete("/characters/{char_id}", status_code=204)
async def delete_character(char_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        row = await conn.fetchrow("DELETE FROM characters WHERE id = $1 RETURNING name", char_id)
        if not row:
            raise HTTPException(status_code=404, detail="Character not found")
            
        # Delete links pointing TO this character
        await conn.execute("DELETE FROM character_links WHERE target_name = $1", row['name'])
        
    await broadcast_tabletop(app, {"type": "character_delete", "payload": {"id": char_id}})
    return None

@app.post("/characters/{char_id}/contacts", response_model=Character)
async def add_character_contact(char_id: int, contact: ContactAdd):
    pool = app.state.pool
    async with pool.acquire() as conn:
        char_exists = await conn.fetchval("SELECT 1 FROM characters WHERE id = $1", char_id)
        if not char_exists:
             raise HTTPException(status_code=404, detail="Character not found")
        
        await conn.execute(
            "INSERT INTO contacts (character_id, name, description) VALUES ($1, $2, $3)", 
            char_id, contact.name, contact.description
        )
        
        updated_char = await get_character_internal(conn, char_id)
        return updated_char

@app.put("/characters/{char_id}", response_model=Character)
async def update_character(char_id: int, char_update: CharacterUpdate):
    pool = app.state.pool
    update_data = char_update.model_dump(exclude_unset=True)
    if not update_data:
        return await get_character(char_id)

    set_clauses = []
    values = []
    
    complex_fields = ['advances', 'items', 'links']
    for field in complex_fields:
        if field in update_data:
            del update_data[field]
            
    if not update_data:
         return await get_character(char_id)

    for i, (key, value) in enumerate(update_data.items(), start=1):
        set_clauses.append(f"{key} = ${i}")
        values.append(value)
    
    values.append(char_id)
    query = f"UPDATE characters SET {', '.join(set_clauses)} WHERE id = ${len(values)} RETURNING *"
    
    async with pool.acquire() as conn:
        row = await conn.fetchrow(query, *values)
        if not row:
            raise HTTPException(status_code=404, detail="Character not found")
        char = await get_character_internal(conn, char_id)
        
    # Broadcast update
    await broadcast_tabletop(app, {"type": "character_update", "payload": char.model_dump()})
    return char


@app.get("/characters/{char_id}/view-advances", response_class=HTMLResponse)
async def view_advances(request: Request, char_id: int):
    # Verify char exists
    pool = app.state.pool
    row = await pool.fetchrow("SELECT id FROM characters WHERE id = $1", char_id)
    if not row:
        raise HTTPException(status_code=404, detail="Character not found")
    return templates.TemplateResponse(request=request, name="sprawl/advances.html", context={"char_id": char_id})

@app.get("/api/tree")
async def get_tree_api():
    pool = app.state.pool
    rows = await pool.fetch("SELECT * FROM ability_nodes ORDER BY id")
    
    nodes_by_id = {}
    roots = []
    
    # First pass: create nodes
    for row in rows:
        node = dict(row)
        node['children'] = []
        nodes_by_id[node['id']] = node
        
    # Second pass: assemble hierarchy
    for row in rows:
        node = nodes_by_id[row['id']]
        if row['parent_id'] is None:
            roots.append(node)
        else:
            parent = nodes_by_id.get(row['parent_id'])
            if parent:
                parent['children'].append(node)
                
    return roots
    
@app.post("/characters/{char_id}/advances", response_model=Character)
async def add_character_advance(char_id: int, advance: AdvanceAdd):
    pool = app.state.pool
    
    async with pool.acquire() as conn:
        # Check character exists
        char_exists = await conn.fetchval("SELECT 1 FROM characters WHERE id = $1", char_id)
        if not char_exists:
            raise HTTPException(status_code=404, detail="Character not found")

        # Get node info via ID
        node = await conn.fetchrow("SELECT id, name, parent_id, cost FROM ability_nodes WHERE id = $1", advance.node_id)
        if not node:
             raise HTTPException(status_code=400, detail=f"Advance ID '{advance.node_id}' not found")
        
        node_id = node['id']
        parent_id = node['parent_id']
             
        # Check if already owned
        exists = await conn.fetchval(
            "SELECT 1 FROM character_advances WHERE character_id = $1 AND advance_id = $2", 
            char_id, node_id
        )
        
        if exists:
             return await get_character_internal(conn, char_id)
        
        # Check parent requirement
        if parent_id is not None:
             parent_node = await conn.fetchrow("SELECT name, parent_id FROM ability_nodes WHERE id = $1", parent_id)
             # Only check parent if grandparent exists (i.e. parent is not a root category like "Playbooks" or "Basic Moves")
             if parent_node and parent_node['parent_id'] is not None: 
                  parent_owned = await conn.fetchval(
                      "SELECT 1 FROM character_advances WHERE character_id = $1 AND advance_id = $2",
                      char_id, parent_id
                  )
                  if not parent_owned:
                      raise HTTPException(status_code=400, detail=f"Parent advance '{parent_node['name']}' must be purchased first.")
             
        # Add advance
        await conn.execute(
            "INSERT INTO character_advances (character_id, advance_id) VALUES ($1, $2)",
            char_id, node_id
        )
        
        # Update points
        await conn.execute("UPDATE characters SET points_used = points_used + $1 WHERE id = $2", node['cost'], char_id)
        
        return await get_character_internal(conn, char_id)

async def get_character_internal(conn, char_id: int) -> Character:
    row = await conn.fetchrow(f"{CHARACTER_SELECT_QUERY} WHERE c.id = $1", char_id)
    if not row:
        raise HTTPException(status_code=404, detail="Character not found")
    return _row_to_character(row)

@app.put("/characters/{char_id}/items/{item_id}")
async def update_character_item(char_id: int, item_id: int, update: CharacterItemUpdate):
    """
    Updates the custom tags and description for a specific character item.
    """
    pool = app.state.pool
    async with pool.acquire() as conn:
        # Check ownership
        row = await conn.fetchrow("SELECT id FROM character_items WHERE id = $1 AND character_id = $2", item_id, char_id)
        if not row:
            raise HTTPException(status_code=404, detail="Item not found")
        
        if update.tags is not None:
            await conn.execute("UPDATE character_items SET tags = $1 WHERE id = $2", update.tags, item_id)
            
        if update.description is not None:
            await conn.execute("UPDATE character_items SET description = $1 WHERE id = $2", update.description, item_id)
        
        # Return updated character
        updated_character = await get_character_internal(conn, char_id)
        
    await broadcast_tabletop(app, {"type": "character_update", "payload": updated_character.model_dump()})
    return updated_character

@app.delete("/characters/{char_id}/items/{item_id}")
async def delete_character_item(char_id: int, item_id: int):
    """
    Removes an item from the character.
    """
    pool = app.state.pool
    async with pool.acquire() as conn:
        # Check ownership
        row = await conn.fetchrow("SELECT id FROM character_items WHERE id = $1 AND character_id = $2", item_id, char_id)
        if not row:
            raise HTTPException(status_code=404, detail="Item not found")
        
        await conn.execute("DELETE FROM character_items WHERE id = $1", item_id)
        
        # Return updated character
        updated_character = await get_character_internal(conn, char_id)
        
    await broadcast_tabletop(app, {"type": "character_update", "payload": updated_character.model_dump()})
    return updated_character


@app.put("/api/moves/{move_id}")
async def update_move(move_id: int, move: MoveUpdate):
    pool = app.state.pool
    async with pool.acquire() as conn:
        result = await conn.execute(
            "UPDATE ability_nodes SET description = $1 WHERE id = $2",
            move.description, move_id
        )
        if result == "UPDATE 0":
            raise HTTPException(status_code=404, detail="Move not found")
        return {"status": "ok", "id": move_id, "description": move.description}

@app.delete("/api/moves/{move_id}")
async def delete_move(move_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        # Cascade delete is handled by DB schema
        result = await conn.execute("DELETE FROM ability_nodes WHERE id = $1", move_id)
        if result == "DELETE 0":
             raise HTTPException(status_code=404, detail="Move not found")
    return {"status": "ok", "deleted": move_id}

@app.get("/api/items")
async def list_items():
    pool = app.state.pool
    rows = await pool.fetch("SELECT * FROM items ORDER BY type, name")
    return [dict(r) for r in rows]

@app.post("/characters/{char_id}/items", response_model=Character)
async def add_character_item(char_id: int, item_add: ItemAdd):
    pool = app.state.pool
    async with pool.acquire() as conn:
        char_exists = await conn.fetchval("SELECT 1 FROM characters WHERE id = $1", char_id)
        if not char_exists:
             raise HTTPException(status_code=404, detail="Character not found")
             
        item = await conn.fetchrow("SELECT name, tags FROM items WHERE id = $1", item_add.item_id)
        if not item:
             raise HTTPException(status_code=404, detail="Item not found")

        # Use provided name/tags or defaults (NULL in DB means fallback to item table in my query logic, 
        # but let's store NULL to imply 'inherit' or store snapshot?
        # My fetch logic uses coalesce.
        # If I want to allow renaming later, storing NULL is fine for "default".
        
        await conn.execute("""
            INSERT INTO character_items (character_id, item_id, name, tags)
            VALUES ($1, $2, $3, $4)
        """, char_id, item_add.item_id, item_add.name, item_add.tags)
        
        return await get_character_internal(conn, char_id)

@app.get("/characters/{char_id}/view-equipment", response_class=HTMLResponse)
async def view_equipment(request: Request, char_id: int):
    pool = app.state.pool
    char_exists = await pool.fetchval("SELECT 1 FROM characters WHERE id = $1", char_id)
    if not char_exists:
        raise HTTPException(status_code=404, detail="Character not found")
    return templates.TemplateResponse(request=request, name="equipment.html", context={"char_id": char_id})

@app.post("/characters/{char_id}/links", response_model=Character)
async def add_character_link(char_id: int, link: LinkAdd):
    pool = app.state.pool
    async with pool.acquire() as conn:
        char_exists = await conn.fetchval("SELECT 1 FROM characters WHERE id = $1", char_id)
        if not char_exists:
             raise HTTPException(status_code=404, detail="Character not found")
        
        await conn.execute("INSERT INTO character_links (character_id, target_name) VALUES ($1, $2)", char_id, link.target_name)
        
        return await get_character_internal(conn, char_id)

@app.put("/characters/{char_id}/links/{link_id}", response_model=Character)
async def update_character_link(char_id: int, link_id: int, link: LinkUpdate):
    pool = app.state.pool
    async with pool.acquire() as conn:
        char_exists = await conn.fetchval("SELECT 1 FROM characters WHERE id = $1", char_id)
        if not char_exists:
             raise HTTPException(status_code=404, detail="Character not found")
        
        link_exists = await conn.fetchval("SELECT 1 FROM character_links WHERE id = $1 AND character_id = $2", link_id, char_id)
        if not link_exists:
             raise HTTPException(status_code=404, detail="Link not found for this character")

        await conn.execute("UPDATE character_links SET value = $1 WHERE id = $2", link.value, link_id)
        
        return await get_character_internal(conn, char_id)


### Tabletop Endpoints

@app.get("/tabletop", response_class=HTMLResponse)
async def view_tabletop(request: Request):
    return FileResponse("static/sprawl/tabletop.html")

@app.get("/dw/tabletop", response_class=HTMLResponse)
async def view_dw_tabletop(request: Request):
    return FileResponse("static/dw/dw_tabletop.html")

@app.get("/select-map", response_class=HTMLResponse)
async def view_select_map(request: Request):
    return FileResponse("static/sprawl/select-map.html")

@app.get("/dw/select-map", response_class=HTMLResponse)
async def view_dw_select_map(request: Request):
    return FileResponse("static/dw/dw_select_map.html")

@app.get("/clocks", response_class=HTMLResponse)
async def view_clocks(request: Request):
    return FileResponse("static/sprawl/clocks.html")

@app.get("/api/maps")
async def list_maps():
    maps_dir = "static/maps"
    if not os.path.exists(maps_dir):
        return []
    files = [f for f in os.listdir(maps_dir) if f.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.webp'))]
    return files

@app.get("/api/clocks", response_model=List[Clock])
async def list_clocks():
    pool = app.state.pool
    rows = await pool.fetch("SELECT * FROM countdown_clocks ORDER BY id")
    return [dict(r) for r in rows]

@app.post("/api/clocks", response_model=Clock)
async def create_clock(clock: ClockCreate):
    pool = app.state.pool
    row = await pool.fetchrow(
        "INSERT INTO countdown_clocks (name, filled) VALUES ($1, $2) RETURNING *",
        clock.name, clock.filled
    )
    res = dict(row)
    await broadcast_tabletop(app, {"type": "clock_update", "payload": res})
    return res

@app.put("/api/clocks/{clock_id}", response_model=Clock)
async def update_clock(clock_id: int, clock: ClockUpdate):
    pool = app.state.pool
    async with pool.acquire() as conn:
        update_data = clock.model_dump(exclude_unset=True)
        if not update_data:
             row = await conn.fetchrow("SELECT * FROM countdown_clocks WHERE id = $1", clock_id)
        else:
             set_clauses = []
             values = []
             for i, (key, value) in enumerate(update_data.items(), start=1):
                 set_clauses.append(f"{key} = ${i}")
                 values.append(value)
             values.append(clock_id)
             row = await conn.fetchrow(
                 f"UPDATE countdown_clocks SET {', '.join(set_clauses)} WHERE id = ${len(values)} RETURNING *",
                 *values
             )
        
        if not row:
            raise HTTPException(status_code=404, detail="Clock not found")
        res = dict(row)
        await broadcast_tabletop(app, {"type": "clock_update", "payload": res})
        return res

@app.delete("/api/clocks/{clock_id}", status_code=204)
async def delete_clock(clock_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        result = await conn.execute("DELETE FROM countdown_clocks WHERE id = $1", clock_id)
        if result == "DELETE 0":
            raise HTTPException(status_code=404, detail="Clock not found")
    await broadcast_tabletop(app, {"type": "clock_delete", "payload": {"id": clock_id}})
    return None

@app.get("/api/gamestate", response_model=GameState)
async def get_gamestate():
    pool = app.state.pool
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT map_image FROM game_state ORDER BY id LIMIT 1")
        if not row:
            # Create default if not exists
            await conn.execute("INSERT INTO game_state (map_image) VALUES (NULL)")
            return {"map_image": None}
        return dict(row)

@app.put("/api/gamestate", response_model=GameState)
async def update_gamestate(state: GameStateUpdate):
    pool = app.state.pool
    async with pool.acquire() as conn:
        # Ensure row exists
        row = await conn.fetchrow("SELECT id FROM game_state ORDER BY id LIMIT 1")
        if not row:
             await conn.execute("INSERT INTO game_state (map_image) VALUES ($1)", state.map_image)
        else:
             await conn.execute("UPDATE game_state SET map_image = $1 WHERE id = $2", state.map_image, row['id'])
        
        res = {"map_image": state.map_image}
        await broadcast_tabletop(app, {"type": "gamestate_update", "payload": res})
        return res

@app.get("/api/dw/gamestate", response_model=GameState)
async def get_dw_gamestate():
    pool = app.state.pool
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT map_image FROM dw_game_state ORDER BY id LIMIT 1")
        if not row:
            # Create default if not exists
            await conn.execute("INSERT INTO dw_game_state (map_image) VALUES (NULL)")
            return {"map_image": None}
        return dict(row)

@app.put("/api/dw/gamestate", response_model=GameState)
async def update_dw_gamestate(state: GameStateUpdate):
    pool = app.state.pool
    async with pool.acquire() as conn:
        # Ensure row exists
        row = await conn.fetchrow("SELECT id FROM dw_game_state ORDER BY id LIMIT 1")
        if not row:
             await conn.execute("INSERT INTO dw_game_state (map_image) VALUES ($1)", state.map_image)
        else:
             await conn.execute("UPDATE dw_game_state SET map_image = $1 WHERE id = $2", state.map_image, row['id'])
        
        res = {"map_image": state.map_image}
        await broadcast_dw_tabletop(app, {"type": "gamestate_update", "payload": res})
        return res

@app.get("/api/dw/clocks", response_model=List[Clock])
async def list_dw_clocks():
    pool = app.state.pool
    rows = await pool.fetch("SELECT * FROM dw_countdown_clocks ORDER BY id")
    return [dict(r) for r in rows]

@app.post("/api/dw/clocks", response_model=Clock)
async def create_dw_clock(clock: ClockCreate):
    pool = app.state.pool
    row = await pool.fetchrow(
        "INSERT INTO dw_countdown_clocks (name, filled, x, y) VALUES ($1, $2, $3, $4) RETURNING *",
        clock.name, clock.filled, clock.x, clock.y
    )
    res = dict(row)
    await broadcast_dw_tabletop(app, {"type": "clock_update", "payload": res})
    return res

@app.put("/api/dw/clocks/{clock_id}", response_model=Clock)
async def update_dw_clock(clock_id: int, clock: ClockUpdate):
    pool = app.state.pool
    async with pool.acquire() as conn:
        update_data = clock.model_dump(exclude_unset=True)
        if not update_data:
             row = await conn.fetchrow("SELECT * FROM dw_countdown_clocks WHERE id = $1", clock_id)
        else:
             set_clauses = []
             values = []
             for i, (key, value) in enumerate(update_data.items(), start=1):
                 set_clauses.append(f"{key} = ${i}")
                 values.append(value)
             values.append(clock_id)
             query = f"UPDATE dw_countdown_clocks SET {', '.join(set_clauses)} WHERE id = ${len(values)} RETURNING *"
             row = await conn.fetchrow(query, *values)
        
        if not row:
            raise HTTPException(status_code=404, detail="Clock not found")
        res = dict(row)
        await broadcast_dw_tabletop(app, {"type": "clock_update", "payload": res})
        return res

@app.delete("/api/dw/clocks/{clock_id}", status_code=204)
async def delete_dw_clock(clock_id: int):
    pool = app.state.pool
    async with pool.acquire() as conn:
        result = await conn.execute("DELETE FROM dw_countdown_clocks WHERE id = $1", clock_id)
        if result == "DELETE 0":
            raise HTTPException(status_code=404, detail="Clock not found")
    await broadcast_dw_tabletop(app, {"type": "clock_delete", "payload": {"id": clock_id}})
    return None

@app.get("/api/asr/config")
async def get_asr_config():
    """
    Returns current ASR configuration and list of supported models.
    """
    return {
        "current_model": getattr(app.state, "asr_model_name", None),
        "is_loaded": getattr(app.state, "asr_model", None) is not None,
        "available_models": AVAILABLE_MODELS_METADATA,
    }

@app.post("/api/asr/config")
async def set_asr_config(config: ASRConfigRequest):
    """
    Dynamically change or load the active ASR model for the server.
    """
    canonical = resolve_model_name(config.model)
    try:
        model = get_or_load_asr_model(app, canonical)
        if model is None:
            model = load_asr_model(canonical)
            app.state.asr_models[canonical] = model
        
        app.state.asr_model = model
        app.state.asr_model_name = canonical
        return {
            "status": "success",
            "current_model": canonical,
            "message": f"Active ASR model set to {canonical}",
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to configure ASR model '{config.model}': {e}")

@app.post("/api/transcribe")
async def transcribe_audio(
    audio: UploadFile = File(...),
    model: Optional[str] = None,
):
    """
    Accepts an audio file (WAV format) and returns the transcribed text.
    Supports 'Qwen/Qwen3-ASR-1.7B-hf', 'microsoft/VibeVoice-ASR-HF', and 'mlx-community/parakeet-tdt-0.6b-v2'.
    """
    asr_model = get_or_load_asr_model(app, model)
    if asr_model is None:
        raise HTTPException(
            status_code=503,
            detail="ASR model is not loaded or configured. Ensure dependencies are installed or set ASR_MODEL."
        )

    with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as temp_audio:
        content = await audio.read()
        temp_audio.write(content)
        temp_path = temp_audio.name

    try:
        # Transcribe offloaded to thread
        result = await run_asr_transcribe(asr_model, temp_path)
        
        # Extract text from result
        text = result.text.strip()
        response_data = {"text": text}
        if hasattr(result, "parsed") and result.parsed is not None:
            response_data["parsed"] = result.parsed
        if hasattr(result, "language") and result.language is not None:
            response_data["language"] = result.language
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
        
    return response_data



if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Gibson Web Server")
    parser.add_argument("--ngrok", action="store_true", help="Start ngrok tunnel")
    parser.add_argument("--port", type=int, default=8000, help="Port to bind (default: 8000)")
    args, _ = parser.parse_known_args()

    port = int(os.environ.get("PORT", args.port))
    if args.ngrok or os.environ.get("USE_NGROK", "").lower() in ("1", "true", "yes"):
        connect_ngrok(port=port)

    config = Config()
    config.bind = [f"0.0.0.0:{port}"]
    asyncio.run(serve(app, config))
