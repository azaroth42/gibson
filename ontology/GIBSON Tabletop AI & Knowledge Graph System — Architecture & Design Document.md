# **Architecture & Design Document: GIBSON Tabletop AI & Knowledge Graph System**

**Status:** Architecture Draft (v0.1 — Phase 1 Scribe & Campaign KG)  
**Target Stack:** Python 3.12+ (FastAPI \+ mlx-audio \+ OpenCV \+ MCP) · PostgreSQL 16+ \+ pgvector (GIBSON System of Record) · QLever / Oxigraph (Lore Knowledge Graph) · Local MLX Models (Nemotron-3-Diarization, Nemotron-3.5-ASR, Qwen3.8-27B) \+ Optional Frontier Cloud LLM (Gemini 3.8 Flash) · Browser Canvas / WebGL Projector Renderer

# **1\. Vision & Design Philosophy**

## **System Overview**

This document specifies the architecture for expanding **GIBSON**—an established PostgreSQL-backed character sheet manager and tabletop projector display engine—into a multi-modal, edge-computed tabletop intelligence platform. GIBSON integrates an overhead audio/vision capture pipeline, streaming speaker-attributed speech-to-text, a gated bi-temporal World-Lore Knowledge Graph, and LLM-driven Game Master (GM) assistance (session summaries, campaign Q\&A, prep/adventure planning, and live co-piloting). The initial targeted ruleset is focused on fiction-first tabletop RPGs, specifically *Dungeon World Lite* / *Powered by the Apocalypse* (PbtA) systems, where narrative commitments ("established by the fiction") directly dictate mechanical triggers and legal moves.

## **Two-Phase Data Flywheel**

The deployment strategy follows a strict two-phase data flywheel to ensure zero-leakage training data and guaranteed ground truth:

* **Phase 1: Human-GM Scribe, Campaign Encyclopedia & Co-Pilot Assistant.** The system acts as a passive, non-intrusive co-pilot during human-run tabletop sessions. It processes audio and physical tabletop state, generates structured session transcripts, indexes evolving world lore, tracks unresolved narrative hooks ("Open Blanks"), and suggests soft/hard moves or move choice cards onto the projector surface. At the conclusion of each session, the human GM completes a structured 10-minute diff-review pass.  
* **Phase 2: Autonomous AI GM & Replay Benchmark.** Every recorded session—combining synchronized audio, physical surface events, GIBSON character state deltas, and the human GM's validated post-session diffs—forms an immutable, point-in-time (`as_of`) actual-play corpus. This dataset serves as a benchmark and fine-tuning suite to evaluate and train an autonomous AI GM agent capable of running full sessions while maintaining absolute narrative consistency and mechanical compliance.

```
       [ Human Live Play ]
               │
               ▼
┌──────────────────────────────┐
│  Phase 1: Edge Audio / Visual│
│   Extraction & State Sync    │
└──────────────┬───────────────┘
               │
               ▼
┌──────────────────────────────┐
│ 10-Min GM Post-Session Diff  │
│      & Lore Ratification     │
└──────────────┬───────────────┘
               │
               ▼
┌──────────────────────────────┐     Fine-Tuning &     ┌──────────────────────────────┐
│  Immutable "As-Of" Actual-   ├─────────────────────►│ Phase 2: Autonomous AI GM &  │
│  Play Training Corpus        │     Benchmarking     │ Zero-Leakage Replay Harness  │
└──────────────────────────────┘                      └──────────────────────────────┘
```

## **Core Engineering Principles**

1. **Single System of Record (GIBSON / PostgreSQL):** PostgreSQL owns all canonical character sheets, mechanical state updates (HP, Armor, XP, Hold, inventory tags, dice outcomes), raw session event logs, and bi-temporal lore assertions. The SPARQL triplestore (QLever) serves exclusively as a derived, highly queryable graph index; it is never the unbacked source of truth.  
2. **Deterministic State Over LLM Memory:** Math, character statistics, move triggers, inventory tracking, and spatial grid/zone coordinates are processed deterministically inside Python/PostgreSQL runtime engines—never delegated to probabilistic LLM weights or loose text summaries.  
3. **Gated Canon & Epistemic Provenance:** Untrusted LLM extractions are never permitted to write directly to world canon. Every lore assertion maintains bi-temporal validity (`valid_from`, `valid_to`), explicit authorship (`established_by` to capture Dungeon World's player-driven worldbuilding), visibility (`public` vs. `gm_secret`), and epistemic status (`canon`, `claim_or_rumor`, `gm_secret`, `candidate`).  
4. **Edge Vision & Audio Processing:** High-bandwidth raw video and multi-channel audio streams are ingested and processed entirely on the local Apple Silicon host (MacBook Pro M5 Max, 128 GB unified memory). Only structured semantic events, speaker-attributed transcript segments, and targeted keyframes cross into LLM prompt contexts.  
5. **Zero-Leakage Point-in-Time Replayability:** Every event, mechanical delta, prep note, and lore assertion is anchored to a monotonic session clock. This design enables Phase 2 evaluation suites to reconstruct historical `as_of` GM screen states without forward-looking data leakage.

# **2\. Physical Rig & Hardware Topology**

```
 Ceiling Soffit / High Beam
 ┌────────────────────────────────────────────────────────────────────────┐
 │                                                                        │
 │   [ Compute Shelf ]                                                    │
 │   ┌────────────────────────────────┐                                   │
 │   │ MacBook Pro M5 Max (128GB)     │                                   │
 │   │ (Headless: FastAPI, MLX models,│                                   │
 │   │  PostgreSQL, QLever, OpenCV)   │                                   │
 │   └───────┬────────────────┬───────┘                                   │
 │           │ HDMI           │ Active USB 3.0 (15 ft)                    │
 │           ▼                │                                           │
 │   ┌───────────────┐        │                                           │
 │   │ Projector     │        │                                           │
 │   │ (Ceiling Drop)│        │                                           │
 │   └───────┬───────┘        │                                           │
 └───────────┼────────────────┼───────────────────────────────────────────┘
             │                │
             │ Optics         │ Single Cable Run down Lamp Stem
             │ (~60" H-Dist)  ▼
             │        ┌──────────────┐
             │        │ Dual Mics /  │ Suspended from Light Fixture
             │        │ 4K Table Cam │ 32" above center of board
             │        └──────┬───────┘
             ▼               ▼
 ┌────────────────────────────────────────────────────────────────────────┐
 │ 4' x 8' Pool Table Surface + Removable Whiteboard Top                  │
 │                                                                        │
 │  [ Zone Map / Fog of War ]   [ ArUco Tokens ]   [ Player Move Cards ]  │
 └────────────────────────────────────────────────────────────────────────┘
```

* **Playing Surface & Projection:** The physical rig centers on a 4-foot by 8-foot pool table equipped with a removable 8'×4' whiteboard top. An overhead projector mounted on the ceiling soffit (\~60 inches horizontally from the table center, \~36 inches from the compute shelf) projects tactical maps, zone boundaries, dynamic Fog of War, token status halos, soft-move warnings, and PbtA move choice cards directly onto the tabletop.  
* **Compute Host (Apple Silicon M5 Max):** A MacBook Pro M5 Max (128 GB Unified Memory) is housed in a ventilated, open-slatted cradle mounted high along the soffit/structural column near the projector's ceiling power drop. Operating headless via local Web UI and Apple Screen Sharing, the host runs `mlx-audio`, OpenCV vision daemons, PostgreSQL 16+, QLever, the GIBSON FastAPI core, and local 27B–32B MLX LLMs simultaneously. The system allocates \<10% of unified memory (\~12 GB) to streaming audio/vision perception pipelines, leaving \>110 GB available for zero-thrashing local LLM inference and extraction.  
* **Primary Overhead Table Camera & Microphone Array:** A wide-angle 4K USB webcam featuring integrated dual noise-cancelling microphones (e.g., Angetube 914Max, 120° diagonal FOV, 4K@30fps, standard 1/4"-20 mount) is suspended via a 3D-printed clamp from the central finial of the billiard light fixture. Positioned **32 inches** above the center of the 4'×8' surface, its 16:9 field of view captures a \~96.9" × 54.5" area—covering the full tabletop while remaining 5–7 feet distant from projector fan noise. A single active USB 3.0 extension cable (\~15 ft) routes up the lamp stem and across the ceiling to the compute shelf. Camera autofocus, auto-white-balance, and auto-exposure are locked via software (`uvc` controls) to prevent visual hunting caused by player hand movements.  
* **Secondary ASD Camera (Optional GM-Side Mount):** An optional wide-angle USB camera is mounted at eye level near the GM's end of the table or on an adjacent structural column, facing the player seating arc. This input is dedicated to Audio-Visual Active Speaker Detection (ASD), cross-referencing lip movement with audio streams to resolve rapid cross-talk without cluttering the main overhead optical path.

# **3\. High-Level System Architecture & Data Flow**

```
==================================================================================================
1. PHYSICAL EDGE LAYER
==================================================================================================
  ┌──────────────────────────┐    ┌──────────────────────────┐    ┌──────────────────────────┐
  │ Overhead 4K Table Cam    │    │ Dual Noise-Cancel Mics   │    │ Optional Player ASD Cam  │
  │ (32" above center finial)│    │ (Integrated in Cam Mount)│    │ (Facing Player Arc)      │
  └─────────────┬────────────┘    └─────────────┬────────────┘    └─────────────┬────────────┘
                │ Raw Video                     │ Audio PCM Stream              │ Video Stream
                └───────────────────────┬───────┴───────────────────────────────┘
                                        │ Active USB 3.0
                                        ▼
==================================================================================================
2. CAPTURE & EDGE PERCEPTION LAYER (Python 3.12+ / Apple Silicon MLX on M5 Max)
==================================================================================================
  ┌────────────────────────────────────────────────────────────────────────────────────────────┐
  │ Monotonic Session Clock Coordinator (session_id, wall_clock_ms)                             │
  └─────────────┬───────────────────────────────────────────────┬──────────────────────────────┘
                │                                               │
                ▼                                               ▼
  ┌──────────────────────────┐                    ┌────────────────────────────────────────────┐
  │ OpenCV Vision Engine     │                    │ mlx-audio Streaming Pipeline               │
  │ - Board Homography Mat   │                    │ - Nemotron-3-Diarization (8 spk, 10ms frame│
  │ - ArUco / AprilTag Track │                    │ - Nemotron-3.5-ASR-Streaming-0.6b (8-bit)  │
  │ - Keyframe Settle Detect │                    │ - Optional: Light-ASD / LoCoNet Visual ASD │
  └─────────────┬────────────┘                    └─────────────┬──────────────────────────────┘
                │ Visual Events & Keyframes                     │ Utterance Events + Diarization
                └───────────────────────┬───────────────────────┘
                                        ▼
==================================================================================================
3. GIBSON CORE & STORAGE LAYER
==================================================================================================
  ┌────────────────────────────────────────────────────────────────────────────────────────────┐
  │ GIBSON Core Server (FastAPI + WebSockets + Model Context Protocol Server)                   │
  │ - Rules & Dice Engine (Dungeon World Lite Moves, Hold, Debilities, Modifiers)              │
  │ - Projector Canvas / WebGL Display Controller (Fog of War, Halos, Cards)                   │
  │ - Utterance Speech-Act Classifier (IC Action vs Worldbuilding vs Rules vs OOC Banter)       │
  └───────┬──────────────────────────────┬──────────────────────────────┬──────────────────────┘
          │                              │                              │
          ▼                              ▼                              ▼
  ┌──────────────────────────────┐ ┌──────────────────────────┐ ┌────────────────────────────┐
  │ PostgreSQL 16+ + pgvector    │ │ Outbox Event Listener    │ │ QLever Triplestore         │
  │ (System of Record)           │ │ (Transactional Outbox)   │ │ (Derived RDF Graph Index)  │
  │ - Character Sheets & State   │─┼──────────────────────────┼─► SPARQL Query Endpoint     │
  │ - Immutable Event Log        │ │ Sync Worker (RDF Diffs)  │ │ SHACL Validation Engine    │
  │ - Bi-Temporal Lore Tables    │ └──────────────────────────┘ └────────────────────────────┘
  │ - Vector Embeddings          │
  └──────────────┬───────────────┘
                 │
                 ▼
==================================================================================================
4. INTELLIGENCE & GM WORKBENCH LAYER
==================================================================================================
  ┌────────────────────────────────────────────────────────────────────────────────────────────┐
  │ Asynchronous Lore Extractor & Contradiction Gate                                          │
  │ - Micro-batch prompt over Utterances + State Events (Qwen3.8-27B MLX / Gemini 3.8 Flash)   │
  │ - SHACL Predicate Gating & Vector Entity Resolution (pgvector cosine match)               │
  │ - Temporal & Narrative Contradiction Detection                                             │
  └───────┬─────────────────────────────────────────────────────────────┬──────────────────────┘
          │                                                             │
          ▼                                                             ▼
  ┌──────────────────────────────────────────┐       ┌─────────────────────────────────────────┐
  │ Phase 1: GM Workbench & Codex            │       │ Phase 2: Shadow-GM Replay Bench         │
  │ - 10-Min Post-Session Diff-Review UI     │       │ - Zero-leakage historical "as_of" eval  │
  │ - Live Co-Pilot & GraphRAG Campaign Q&A  │       │ - Move accuracy & hard move harness     │
  │ - Prep Assistant & OpenBlank Tracker     │       │ - Autonomous GM Tool Driver Engine      │
  └──────────────────────────────────────────┘       └─────────────────────────────────────────┘
```

# **4\. Audio-Visual Capture & Speaker Attribution Pipeline**

```
Raw PCM Audio ──► [ Nemotron-3 Diarization ] ──► Speaker Channels (0..N) ┐
                                                                         ├──► [ Utterance Event ]
Overhead Cam  ──► [ Face / ASD & Mechanical ] ──► Speaker Identity      │    (Text, Speaker,
                  Correlation Prior               (Character ID / GM)    ┘     Timestamp, Speech-Act)
```

## **Monotonic Session Clock & Raw Archival**

Every session generates a unique `session_id` (UUIDv7). System components synchronize to a monotonic wall-clock timestamp (`wall_clock_ms`), recording relative milliseconds elapsed since session start (`session_start_time_utc`). Raw dual-microphone PCM audio is saved continuously to disk in uncompressed FLAC format alongside structured JSONL event manifests.

## **Streaming Diarization \+ Speaker-Masked ASR (`mlx-audio`)**

* **Diarization Engine:** Uses `mlx-community/Nemotron-3-Diarization` (99M parameters, supporting up to 8 active speakers with a 10 ms frame step). Operating within a 1.04-second streaming latency window, it generates continuous speaker activity masks.  
* **Streaming ASR:** Integrates `mlx-community/nemotron-3.5-asr-streaming-0.6b-8bit`. Using `create_speaker_streaming_session(diar)`, the system maintains isolated per-speaker acoustic decoder states, eliminating audio segmentation artifacts caused by standard silence-based Voice Activity Detection (VAD).  
* **Session-0 Speaker Calibration ("Roll Call"):** At session start, the GM initiates a 10-second clockwise roll call (*GM \-\> Player 1..N*). The pipeline pins runtime speaker IDs (`speaker_0`..`speaker_N`) to GIBSON `character_id`s or `gm_user_id`. Extracted speaker embeddings are cached locally; if an audio stream restarts, new speaker clusters are re-identified via cosine similarity against these calibrated baseline embeddings.

## **Multi-Signal Attribution Fusion**

If speaker identity confidence drops below 0.82 (e.g., during rapid crosstalk), the system applies secondary correlation heuristics:

1. **Visual Active Speaker Detection (ASD Prior):** When the player-facing camera is enabled, a lightweight visual tracker (**Light-ASD** at \~1.0M params or **LoCoNet** at \~34.3M params) calculates lip-movement/audio correlation for seated players, updating speaker likelihoods.  
2. **Mechanical Correlation Prior:** If a mechanical event (e.g., a dice roll or HP adjustment) occurs in GIBSON within \$\\pm 3.0\$ seconds of an utterance, the system increases the attribution likelihood for the character tied to that mechanical action.

## **Speech-Act & Table-Talk Classification**

Raw transcript segments pass through a fast sequence classifier (`Qwen3-4B` or `Qwen3.8-27B` 4-bit MLX model) to tag utterances into structural categories:

```
CREATE TYPE speech_act_category AS ENUM (
    'IN_CHARACTER_ACTION',   -- e.g., "I step into the shadows and draw my dagger."
    'WORLDBUILDING_ANSWER',  -- e.g., "The Silver Spire was built by dwarf renegades."
    'RULES_OR_DICE',         -- e.g., "Rolling Hack and Slash... got an 8 total."
    'GM_NARRATION',          -- e.g., "The orc chieftain swings his iron mace at your shield."
    'OOC_BANTER'             -- e.g., "Can someone pass the chips?"
);
```

Utterances tagged as `OOC_BANTER` are retained in the raw session log for completeness but are filtered out prior to knowledge graph extraction, preventing non-diegetic conversation from altering campaign lore.

# **5\. GIBSON Integration (Characters, State & Projector Engine)**

## **Synchronized Mechanical Event Log (`mechanical_events`)**

GIBSON stores core character sheet data (stats, debilities, moves, inventory tags, and current `Hold`). When players or GMs execute actions via the web interface or connected devices, GIBSON records an immutable, time-stamped entry in `mechanical_events`.

```
CREATE TABLE mechanical_events (
    event_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL REFERENCES sessions(session_id),
    wall_clock_ms BIGINT NOT NULL,
    character_id UUID REFERENCES characters(character_id),
    event_type VARCHAR(64) NOT NULL, -- 'DICE_ROLL', 'HP_CHANGE', 'MOVE_TRIGGER', 'HOLD_CONSUMED', 'ITEM_ADDED'
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_mech_events_session_time ON mechanical_events (session_id, wall_clock_ms);
```

*Example Payload (`MOVE_TRIGGER`):*

```
{
  "move_id": "hack_and_slash",
  "stat_used": "STR",
  "dice_result": [5, 3],
  "modifier": 2,
  "total": 10,
  "outcome_tier": "SUCCESS",
  "target_entity_id": "ent_orc_boss_01"
}
```

## **Projector Renderer & Spatial CV Loop**

GIBSON controls an HTML5 Canvas / WebGL overlay projected directly onto the 8'×4' whiteboard surface.

```
┌────────────────────────────────────────────────────────────────────────┐
│ Projector Output Layer (8' x 4' Tabletop Surface)                      │
│                                                                        │
│   ┌─────────────────────────┐               ┌──────────────────────┐   │
│   │ Zone 1: Crumbling Keep  │               │ Move Choice Overlay  │   │
│   │ [ dynamic Fog of War ]  │               │ (Hack & Slash: 7-9)  │   │
│   └───────────┬─────────────┘               │ [A] Deal Extra Damage│   │
│               │                             │ [B] Avoid Counter    │   │
│               ▼                             └──────────────────────┘   │
│      ┌─────────────────┐                                               │
│      │  Physical Token │ (AprilTag Mini)                               │
│      │   [ HP Halo ]   │ <-- Projected Status Ring                     │
│      └─────────────────┘                                               │
└────────────────────────────────────────────────────────────────────────┘
```

1. **Homography & Calibration:** At setup, a 4-point chessboard grid projected onto the table allows OpenCV (`cv2.findChessboardCorners` \+ `cv2.getPerspectiveTransform`) to compute a transformation matrix \$H\_{cam \\to proj}\$, mapping overhead camera pixel space to projector screen coordinates.  
2. **Miniature Tracking & Status Halos:** Overhead physical miniatures fitted with 15 mm AprilTag/ArUco bases are tracked at 30 fps. GIBSON projects dynamic status rings (HP counters, condition effects, active target indicators) directly beneath each token.  
3. **Diegetic Cards & Soft-Move Telegraphs:** When a PbtA move yields a partial success (7–9), GIBSON projects selectable move options directly onto an open area of the tabletop near the acting player's seat. When the GM telegraphs an environmental hazard, GIBSON highlights affected table zones in subtle red or amber tones.

## **Extension: Pool Table Computer Vision Module**

To support casual tabletop pool on the same physical rig, the vision pipeline can reuse the overhead camera and projection mapping for shot calculation:

```
[ Camera Frame Capture ] ──► [ HSV Felt Mask & Canny Edge ] ──► [ Circle Hough / Contour Detection ]
                                                                             │
                                                                             ▼
[ Projector Line Render ] ◄── [ Ray-Cast Reflection Engine ] ◄── [ cv2.solvePnP 3D Position ]
```

* **Glare-Free Capture Loop:** Projector output briefly drops to a single black frame for 33 ms (\$1/30\\text{ s}\$). The overhead camera captures an unilluminated keyframe to avoid optical reflection issues, then resumes standard projection.  
* **3D Ball Localization:** Using standard billiard ball dimensions (\$D \= 2.25"\$, radius \$R \= 1.125"\$, \$z \= \+1.125"\$), the pipeline applies `cv2.solvePnP` relative to the calibrated bed plane to estimate 3D positions \$(X\_i, Y\_i, Z\_i \= 1.125")\$ for all balls on the table.  
* **Physics-Based Overlay Rendering:** Using precise ball positions, the engine calculates ghost-ball target alignments, tangent lines, and multi-rail bank vectors, projecting aiming trajectories directly onto the pool felt.

# **6\. Bi-Temporal World-Lore Knowledge Graph & Extraction Pipeline**

## **Core Ontology & Entity Classes**

The world model uses an explicit schema optimized for tabletop fiction tracking:

```
                         ┌──────────────┐
                         │    Entity    │
                         └──────┬───────┘
                                │
        ┌───────────────────────┼───────────────────────┐
        ▼                       ▼                       ▼
 ┌──────────────┐        ┌──────────────┐        ┌──────────────┐
 │  Character   │        │   Location   │        │ Front / Clock│
 │ (PC / NPC)   │        │ (Region/Zone)│        │ (Impending)  │
 └──────────────┘        └──────────────┘        └──────┬───────┘
                                                        │
                                                        ▼
                                                 ┌──────────────┐
                                                 │ OpenBlank /  │
                                                 │ Contradiction│
                                                 └──────────────┘
```

* **Primary Classes:** `Character` (PC/NPC), `Faction`, `Location`, `Zone`, `Item`, `Event`, `Front` / `Danger` (with properties `Impulse`, `GrimPortents`, `ImpendingDoom`), `OpenBlank` (unresolved world details or narrative questions, matching Dungeon World's *"Draw maps, leave blanks"* guideline), and `Contradiction`.  
* **Core Predicates:** `located_in`, `allied_with`, `hostile_to`, `possesses_item`, `created_by`, `member_of`, `sub_location_of`, `threatens`, `bound_by_oath`.

## **Four Structural Dimensions per Fact**

Every assertion stored in the GIBSON knowledge graph tracks four metadata dimensions:

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│ Knowledge Fact Instance                                                                │
├──────────────────────────────┬─────────────────────────────────────────────────────────┤
│ 1. Bi-Temporal Validity      │ valid_from_turn, valid_to_turn (Fiction Timeline)       │
│                              │ recorded_at_ms, source_utterance_ids (Real-World Clock)│
├──────────────────────────────┼─────────────────────────────────────────────────────────┤

│ 2. Epistemic Status & Access │ Status: canon | gm_secret | claim_or_rumor | candidate   │
|---|---|
├──────────────────────────────┼─────────────────────────────────────────────────────────┤
│ 3. Authorship Attribution    │ established_by: gm_seed | gm_improv | player:<id>       │
│                              │ move_context: Spout Lore | Ask Question | Improv         │
├──────────────────────────────┼─────────────────────────────────────────────────────────┤
│ 4. Structural Tracking       │ OpenBlank status | Contradiction flags & pointer links  │
└──────────────────────────────┴─────────────────────────────────────────────────────────┘
```

1. **Bi-Temporal Validity:** Tracks when a fact is true in the fictional narrative (`valid_from_turn` / `valid_to_turn`), separate from when it was recorded at the table (`recorded_at_ms`). When an NPC dies or a location is destroyed, the corresponding facts are retired by setting `valid_to_turn`, preserving historical state for past-turn queries.  
2. **Epistemic Status & Visibility:**  
   * `canon`: Verified, active world truth.  
   * `gm_secret`: Hidden prep facts or active Front clocks, accessible only to the GM and hidden from player-facing recaps or displays.  
   * `claim_or_rumor`: Unverified statements made by NPCs or unreliable sources, stored as speech-attributed assertions.  
   * `candidate`: Newly extracted facts awaiting post-session GM review.  
3. **Authorship Attribution (`established_by`):** Tracks who created each narrative element—`gm_seed` (pre-campaign prep), `gm_improv` (created on the fly by the GM), or `player:<character_id>` (contributed by a player during play). This allows the system to credit player worldbuilding in subsequent sessions.  
4. **First-Class `OpenBlank` & `Contradiction` Nodes:** Narrative hooks remain in the graph as queryable `OpenBlank` entities until resolved. Conflicting statements generate an explicit `Contradiction` node for resolution rather than overwriting existing state.

## **Two-Path Gated Write Pipeline**

```
 [ Table Events Stream ]
           │
           ├──────────────────────────────────────────┐
           ▼                                          ▼
 ┌───────────────────────────────────┐    ┌───────────────────────────────────┐
 │ Path 1: Live GM Ratification      │    │ Path 2: Micro-Batch Extraction    │
 │ (1-Tap UI / Spoken Confirmation)  │    │ (60-90s Async Processing Window) │
 └─────────────────┬─────────────────┘    └─────────────────┬─────────────────┘
                   │                                        │
                   │ Direct Write                           ▼
                   │                               ┌───────────────────────────────────┐
                   │                               │ Speech-Act & OOC Filter           │
                   │                               └────────────────┬──────────────────┘
                   │                                                │
                   │                                                ▼
                   │                               ┌───────────────────────────────────┐
                   │                               │ Strict SHACL Schema Gating        │
                   │                               └────────────────┬──────────────────┘
                   │                                                │
                   │                                                ▼
                   │                               ┌───────────────────────────────────┐
                   │                               │ pgvector Entity Resolution        │
                   │                               │ (Cosine Sim & Alias Matching)     │
                   │                               └────────────────┬──────────────────┘
                   │                                                │
                   │                                                ▼
                   │                               ┌───────────────────────────────────┐
                   │                               │ Contradiction Engine              │
                   │                               └────────────────┬──────────────────┘
                   │                                                │
                   ▼                                                ▼
 ┌────────────────────────────────────────────────────────────────────────────────────┐
 │ PostgreSQL System of Record (Atomic Commit)                                        │
 └─────────────────────────────────────────┬──────────────────────────────────────────┘
                                           │
                                           ▼
 ┌────────────────────────────────────────────────────────────────────────────────────┐
 │ Transactional Outbox ──► Sync Worker ──► QLever Triplestore (Derived Index)         │
 └────────────────────────────────────────────────────────────────────────────────────┘
```

### **Path 1: Live GM Ratification**

When players offer key worldbuilding details during play, the GM can ratify the statement immediately via a single tap on the GIBSON workbench or a voice command (e.g., *"GIBSON, record that"*). The assertion writes directly to PostgreSQL with `epistemic_status = 'canon'` and `established_by = 'player:<character_id>'`.

### **Path 2: Asynchronous Micro-Batch Extraction Pipeline**

Every 60 to 90 seconds, a background pipeline processes recent transcripts, mechanical events, and active subgraphs through local `Qwen3.8-27B` (MLX) or Gemini 3.8 Flash, applying four validation stages:

1. **Speech-Act & OOC Filter:** Non-diegetic banter (`OOC_BANTER`) and unconfirmed out-of-character rules discussions are stripped from the input context.  
2. **Strict Closed-Predicate SHACL Schema Gate:** Extracted JSON triples are validated against defined schema constraints before processing.  
3. **Entity Resolution (Cosine Matching \+ Alias Lookup):** Candidate entity names are matched against existing UUIDv7 graph nodes using exact alias lookups and `pgvector` embedding similarity:  
   * *Confidence \$\\ge 0.88\$:* Auto-link to the existing `entity_id`.  
   * *Confidence \$\< 0.65\$:* Mint a new candidate `entity_id`.  
   * *Confidence \$0.65 \- 0.87\$:* Queue as an ambiguous entity match with a reversible `same_as` candidate flag for GM triage.  
4. **Temporal & Narrative Contradiction Detection:** The pipeline checks candidate facts against active triples (`valid_to_turn IS NULL`). If a contradiction occurs (e.g., an NPC declared dead is referenced as alive elsewhere), the system creates a `Contradiction` entity linking the conflicting triples for GM review.

## **Storage & Synchronization (PostgreSQL \-\> QLever)**

All canonical facts, entity definitions, and vector embeddings are committed first to PostgreSQL. A background synchronization worker consumes a transactional outbox table (`outbox_events`), generating RDF N-Triples and issuing SPARQL update commands (`DELETE DATA` / `INSERT DATA`) to QLever to maintain an in-memory graph index.

```
-- Core Bi-Temporal Lore Fact Table in PostgreSQL
CREATE TABLE lore_facts (
    fact_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    subject_id UUID NOT NULL REFERENCES entities(entity_id),
    predicate VARCHAR(128) NOT NULL,
    object_id UUID REFERENCES entities(entity_id),
    object_literal TEXT,
    
    -- Bi-temporal bounds
    valid_from_turn INT NOT NULL DEFAULT 1,
    valid_to_turn INT, -- NULL indicates currently true
    recorded_at_ms BIGINT NOT NULL,
    
    -- Epistemic & Provenance flags
    epistemic_status VARCHAR(32) NOT NULL DEFAULT 'candidate', -- 'canon', 'gm_secret', 'claim_or_rumor', 'candidate'
    visibility VARCHAR(32) NOT NULL DEFAULT 'public',          -- 'public', 'gm_only'
    established_by VARCHAR(64) NOT NULL,                        -- 'gm_seed', 'gm_improv', 'player:<char_id>'
    source_utterance_ids UUID[] DEFAULT '{}',
    
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_lore_facts_subj_pred ON lore_facts (subject_id, predicate) WHERE valid_to_turn IS NULL;
```

# **7\. GM Intelligence Layer (Phase 1 Workbench \-\> Phase 2 Autonomous GM)**

## **Phase 1: Post-Session Diff Review & Campaign Encyclopedia**

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│ Phase 1 Post-Session Triage UI                                                         │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ Proposed Entity Merges:                                                                │
│  [ Merge ]  "Lord Malakor" ──► "Malakor the Undying" (Confidence: 0.84)                 │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ Candidate Lore Extractions:                                                            │
│  [ Approve ] "Sunken Temple" -> located_in -> "Misty Vale" [Player: Valeria]           │
│  [ Demote ]  "Captain Drake" -> has_item -> "Cursed Compass" [Rumor]                    │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ Flagged Contradictions:                                                                │
│  [ Review ]  "Baron Vane" marked ALIVE by GM, but marked DEAD in Session 3 Event Log   │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

* **10-Minute Post-Session Triage UI:** Following a session, the GM opens a streamlined review interface that displays proposed entity merges, candidate lore extractions, unconfirmed rumors, and flagged narrative contradictions. The GM can approve, edit, reclassify, or reject items with one click.  
* **Hidden GM Intent Reconstruction:** Option to run an automated post-session analysis pass that correlates player moves with subsequent GM responses, inferring unstated GM moves or Front progressions (e.g., *GM Move: "Show signs of an approaching threat"*) to enrich the training corpus.  
* **GraphRAG Co-Pilot & Prep Assistant:** During session prep or live play, the GM can query campaign history using a hybrid retrieval architecture:

```
                  ┌──────────────────────────────────┐
                  │ User Query / Live Context        │
                  └────────────────┬─────────────────┘
                                   │
                 ┌─────────────────┴─────────────────┐
                 ▼                                   ▼
  ┌──────────────────────────────┐   ┌──────────────────────────────┐
  │ 1-2 Hop Subgraph Retrieval   │   │ pgvector Semantic Search     │
  │ (QLever SPARQL Endpoint)     │   │ (Lore Fact Embeddings)       │
  └──────────────┬───────────────┘   └──────────────┬───────────────┘
                 │                                   │
                 └─────────────────┬─────────────────┘
                                   ▼
                  ┌──────────────────────────────────┐
                  │ Context Aggregator & Filter      │
                  │ (Applies [PUBLIC]/[GM_SECRET]    │
                  │  & Epistemic Visibility Tags)    │
                  └────────────────┬─────────────────┘
                                   ▼
                  ┌──────────────────────────────────┐
                  │ Local LLM (Qwen3.8-27B / Gemini) │
                  └────────────────┬─────────────────┘
                                   ▼
                  ┌──────────────────────────────────┐
                  │ Grounded Answer / Campaign Codex │
                  └──────────────────────────────────┘
```

The system combines deterministic 1–2 hop subgraph queries from QLever with semantic similarity vector searches via `pgvector`. Retrieved context segments are formatted chronologically with explicit visibility headers (`[PUBLIC | PLAYER:X]` vs. `[GM_SECRET]`), providing grounded answers to canon queries (e.g., *"What do we know about the Ash Gorge cult, and who established those details?"*), highlighting unresolved `OpenBlank` hooks, and generating pre-populated Fronts or Grim Portents aligned with campaign history.

## **Phase 2: Shadow-GM Replay Bench & Autonomous AI GM**

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│ Phase 2 Shadow-GM Replay Evaluation Harness                                           │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ Replay Stream (Turn T):                                                                │
│  Audio Utterances (0..T) + Mechanical Event Log (0..T)                                 │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ Historical Context Construction:                                                       │
│  Query PostgreSQL/QLever AS OF (Turn T)  <-- Strictly prevents future-data leakage     │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ Candidate AI GM Output:                                                                │
│  Selected Action: Soft Move ("Show a hazard") | Target: Player 2                       │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ Automated Scoring Metrics:                                                             │
│  1. PbtA Rule Compliance     2. Hard Move Assertiveness on 6-     3. Canon Consistency   │
│  (Valid Move Selection)         (No passive GM stalling)          (No state conflict)  │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

* **Zero-Leakage Replay Evaluation ("Shadow GM"):** Candidate autonomous GM models are evaluated using actual-play logs from Phase 1\. The evaluation harness plays back session event streams up to turn \$T\$, querying historical graph state using `valid_from_turn <= T AND (valid_to_turn IS NULL OR valid_to_turn > T)`. This prevents future session data from leaking into the model's evaluation context.  
* **Evaluation Scoring Metrics:** Evaluates candidates across four automated dimensions:  
  1. *Move Trigger Accuracy:* Correctly identifying when a player's narrative description triggers a specific PbtA move.  
  2. *Hard Move Assertiveness:* Consistently making impactful GM moves when players roll a 6-or-less result, avoiding passive responses.  
  3. *Narrative Masking:* Narrating world events naturally without revealing raw system move names or internal mechanics in character-facing dialogue.  
  4. *Lore Consistency:* Generating responses that remain fully consistent with active knowledge graph state.  
* **Deterministic Runtime Harness for Autonomous Play:** When operating as an autonomous GM, the model does not track HP, dice math, or map state inside prose. Instead, it issues structured tool calls to GIBSON endpoints, which execute state changes deterministically and update the projector display.

n  
{  
"tool\_call": "request\_player\_roll",  
"parameters": {  
"character\_id": "char\_valeria\_01",  
"move\_id": "defy\_danger",  
"stat": "DEX",  
"reason\_prose": "The ceiling collapses above you\! Roll Defy Danger with DEX to spring clear."  
}  
}

```

## 8. Proposed Technology Stack

| Layer | Recommended Choice | Rationale |
| :--- | :--- | :--- |
| **Hardware & Compute** | Apple MacBook Pro M5 Max (128 GB Unified Memory) | Runs local 27B–32B models in unified memory alongside ASR/diarization and CV workers with low latency and low power consumption. |
| **Edge Video & Vision** | Overhead 4K USB Cam + OpenCV 4.10 + `uvc` controls | Fixed overhead perspective with locked optical parameters provides clear, consistent tabletop tracking. |
| **Audio Capture & Diarization** | Dual Noise-Cancelling Array + `mlx-community/Nemotron-3-Diarization` | Compact 99M parameter model offering sub-second speaker separation across 8 active table channels. |
| **Streaming ASR** | `mlx-community/nemotron-3.5-asr-streaming-0.6b-8bit` | Streaming 8-bit model providing real-time speech-to-text with isolated per-speaker decoder state. |
| **GIBSON Core & Engine** | Python 3.12 + FastAPI + WebSockets + MCP Server | High-performance asynchronous event handling, rule execution, and standard client communication. |
| **System of Record (SoR)** | PostgreSQL 16+ + `pgvector` | Unified relational store for character state, time-series events, bi-temporal lore, and semantic vector embeddings. |
| **Graph Triplestore** | QLever / Oxigraph | High-speed RDF triplestore supporting complex SPARQL queries over derived campaign graphs. |
| **Local LLM Inference** | `Qwen3.8-27B-Instruct` (MLX 4-bit / 8-bit) | Excellent reasoning performance and structured output compliance, operating locally within unified memory bounds. |
| **Cloud LLM (Optional)** | Gemini 3.8 Flash | High-speed, cost-effective cloud fallback for complex micro-batch extractions or long-context summaries. |
| **Projector Engine** | HTML5 Canvas / WebGL (Browser Viewport) | Low-latency display controller supporting smooth animations, fog-of-war rendering, and projected UI elements. |

## 9. Locked Architectural Decisions & Next Design Artifacts

### Locked Architectural Decisions

| Decision ID | Area | Locked Standard | Rationale |
| :--- | :--- | :--- | :--- |
| **LAD-01** | System of Record | PostgreSQL 16+ is the sole System of Record. SPARQL endpoints are derived indexes. | Prevents state divergence and simplifies data backup and transaction management. |
| **LAD-02** | Rule State Execution | All mechanical state changes, dice checks, and stat calculations execute in code, never in LLM prompts. | Eliminates math errors and enforces strict adherence to system rules. |
| **LAD-03** | Lore Gating | Extractions write to `candidate` or `claim_or_rumor` states by default, requiring GM confirmation for `canon`. | Prevents ungrounded or incorrect LLM output from polluting established campaign lore. |
| **LAD-04** | Epistemic Metadata | All lore facts require explicit `valid_from_turn`, `valid_to_turn`, `established_by`, and `visibility` values. | Preserves world history, credits player contributions, and protects hidden GM information. |
| **LAD-05** | Tabletop Vision | OpenCV processing uses locked camera exposure parameters and perspective homography matrices. | Ensures stable status projection and miniature tracking without manual adjustment during play. |
| **LAD-06** | Local Execution | Audio transcription, diarization, and core LLM co-pilot features run on the local host machine. | Ensures system availability and low latency regardless of external network connectivity. |

### Next Design Artifacts
1.  **PostgreSQL & QLever Bi-Temporal Lore DDL Specification:** Complete database schemas, foreign key structures, vector index configurations, and SPARQL update mapping scripts.
2.  **GIBSON Event Bus & Mechanical State Logger Contract:** Formal JSON Schema contracts for all mechanical events, character state mutations, and outbox event streams.
3.  **Edge Audio-Visual Capture & Calibration Pipeline Spec:** Implementation specs for OpenCV homography calibration, AprilTag tracking loops, and `mlx-audio` streaming audio setups.
4.  **Lore Extraction Prompt, Entity Resolution & Contradiction Gate Spec:** System prompts, SHACL schema definitions, and vector similarity thresholds for the extraction pipeline.
5.  **Phase 1 GM Diff-Review Workbench & GraphRAG Co-Pilot UI Spec:** UI layout and interaction patterns for post-session review and live GM assistance features.
6.  **Phase 2 Deterministic GM Tool API, Eval Suite & Fine-Tuning Spec:** API definitions for autonomous GM tool calling and evaluation metrics for offline model benchmarking.
```

