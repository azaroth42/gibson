from pydantic import BaseModel
from typing import Optional, List, Dict, Any

class CharacterCreate(BaseModel):
    name: str
    playbook: str

class Character(BaseModel):
    id: int
    name: str
    playbook: str
    tough: int = 0
    cool: int = 0
    sharp: int = 0
    style: int = 0
    chrome: int = 0
    health: int = 0
    max_health: int = 0
    experience: int = 0
    points_used: int = 0
    x: Optional[int] = None
    y: Optional[int] = None
    options: Dict[str, Any] = {}
    advances: List[Dict[str, Any]] = []
    items: List[Dict[str, Any]] = []
    notes: List[Dict[str, Any]] = []
    links: List[Dict[str, Any]] = []
    contacts: List[Dict[str, Any]] = []

class CharacterUpdate(BaseModel):
    name: Optional[str] = None
    playbook: Optional[str] = None
    tough: Optional[int] = None
    cool: Optional[int] = None
    sharp: Optional[int] = None
    style: Optional[int] = None
    chrome: Optional[int] = None
    health: Optional[int] = None
    max_health: Optional[int] = None
    experience: Optional[int] = None
    points_used: Optional[int] = None
    x: Optional[int] = None
    y: Optional[int] = None
    options: Optional[Dict[str, Any]] = None
    # advances/items updates logic might be complex, generic for now
    advances: Optional[List[Dict[str, Any]]] = None
    items: Optional[List[Dict[str, Any]]] = None

class CharacterItemUpdate(BaseModel):
    tags: Optional[List[str]] = None
    description: Optional[str] = None

class ItemAdd(BaseModel):
    item_id: int
    name: Optional[str] = None
    tags: Optional[List[str]] = None

class LinkAdd(BaseModel):
    target_name: str

class LinkUpdate(BaseModel):
    value: int

class Clock(BaseModel):
    id: int
    name: str
    filled: int
    x: Optional[int] = None
    y: Optional[int] = None
    options: Optional[Dict[str, Any]] = None

class ClockCreate(BaseModel):
    name: str
    filled: int = 0
    x: Optional[int] = None
    y: Optional[int] = None
    options: Optional[Dict[str, Any]] = None

class ClockUpdate(BaseModel):
    name: Optional[str] = None
    filled: Optional[int] = None
    x: Optional[int] = None
    y: Optional[int] = None
    options: Optional[Dict[str, Any]] = None

class GameState(BaseModel):
    map_image: Optional[str] = None

class GameStateUpdate(BaseModel):
    map_image: Optional[str] = None

class AdvanceAdd(BaseModel):
    node_id: int

class MoveUpdate(BaseModel):
    description: str

class ContactAdd(BaseModel):
    name: str
    description: Optional[str] = None

from pydantic import Field

class DWCharacterCreate(BaseModel):
    name: str
    hero_class: str

class DWCharacter(BaseModel):
    id: int
    name: str
    hero_class: str
    level: int = 1
    xp: int = 0
    strength: int = Field(default=10, alias="str")
    dex: int = 10
    con: int = 10
    int_stat: int = Field(default=10, alias="int")
    wis: int = 10
    cha: int = 10
    current_hp: int = 10
    max_hp: int = 10
    armor: int = 0
    damage_die: str = "d6"
    alignment: Optional[str] = None
    look: Optional[str] = None
    race: Optional[str] = None
    coin: int = 0
    x: Optional[int] = None
    y: Optional[int] = None
    options: Dict[str, Any] = {}
    items: List[Dict[str, Any]] = []
    moves: List[Dict[str, Any]] = []

class DWCharacterUpdate(BaseModel):
    name: Optional[str] = None
    hero_class: Optional[str] = None
    level: Optional[int] = None
    xp: Optional[int] = None
    strength: Optional[int] = Field(default=None, alias="str")
    dex: Optional[int] = None
    con: Optional[int] = None
    int_stat: Optional[int] = Field(default=None, alias="int")
    wis: Optional[int] = None
    cha: Optional[int] = None
    current_hp: Optional[int] = None
    max_hp: Optional[int] = None
    armor: Optional[int] = None
    damage_die: Optional[str] = None
    alignment: Optional[str] = None
    look: Optional[str] = None
    race: Optional[str] = None
    coin: Optional[int] = None
    x: Optional[int] = None
    y: Optional[int] = None
    options: Optional[Dict[str, Any]] = None

class DWItemAdd(BaseModel):
    name: str
    description: Optional[str] = None
    tags: List[str] = []
    weight: int = 0
    qty: int = 1

class DWItemUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    tags: Optional[List[str]] = None
    weight: Optional[int] = None
    qty: Optional[int] = None

class DWMoveAdd(BaseModel):
    name: str
    description: Optional[str] = None
    type: str = 'starting'

class DWReferenceMove(BaseModel):
    id: int
    name: str
    description: str
    type: str = 'basic'
    class_name: Optional[str] = Field(None, alias="class")

class DWReferenceMoveCreate(BaseModel):
    name: str
    description: str
    type: str = 'basic'
    class_name: Optional[str] = Field(None, alias="class")


class DWReferenceMoveUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    type: Optional[str] = None
    class_name: Optional[str] = Field(None, alias="class")

class DWMoveLink(BaseModel):
    move_id: int

# ==========================================
# UFotW: Urban Fiction of the Week Models
# ==========================================

class UFotWCharacterCreate(BaseModel):
    name: str
    playbook: str
    look: Optional[str] = None
    options: Optional[Dict[str, Any]] = None

class UFotWCharacter(BaseModel):
    id: int
    name: str
    playbook: str
    look: Optional[str] = None
    tough: int = 0
    cool: int = 0
    sharp: int = 0
    style: int = 0
    gravity: int = 0
    playbook_hold: int = 0
    intel: int = 0
    gear: int = 0
    credit: int = 0
    xp: int = 0
    complication: Optional[str] = None
    complication_detail: Optional[str] = None
    conviction: Optional[str] = None
    conviction_detail: Optional[str] = None
    stress: int = 0
    wounds: int = 0
    stress_marked: List[int] = []   # which stress boxes are checked (0-based); stress is how many
    wounds_marked: List[int] = []   # which wound boxes are checked (0-based); wounds is how many
    critical: bool = False
    kod: bool = False
    x: Optional[int] = None
    y: Optional[int] = None
    moves: List[Dict[str, Any]] = []
    contacts: List[Dict[str, Any]] = []
    items: List[Dict[str, Any]] = []
    notes: List[Dict[str, Any]] = []
    options: Dict[str, Any] = {}
    finalized: bool = False
    unlocked: bool = False
    active: bool = True
    hold: Dict[str, int] = {}   # pools besides playbook_hold/intel/gear, e.g. {"Power": 3}
    hold_x: Optional[int] = None
    hold_y: Optional[int] = None
    season: int = 1
    stress_types: List[str] = []
    wound_types: List[str] = []
    advances: List[Dict[str, Any]] = []

class UFotWCharacterUpdate(BaseModel):
    name: Optional[str] = None
    playbook: Optional[str] = None
    look: Optional[str] = None
    tough: Optional[int] = None
    cool: Optional[int] = None
    sharp: Optional[int] = None
    style: Optional[int] = None
    gravity: Optional[int] = None
    playbook_hold: Optional[int] = None
    intel: Optional[int] = None
    gear: Optional[int] = None
    credit: Optional[int] = None
    xp: Optional[int] = None
    complication: Optional[str] = None
    complication_detail: Optional[str] = None
    conviction: Optional[str] = None
    conviction_detail: Optional[str] = None
    stress: Optional[int] = None
    wounds: Optional[int] = None
    stress_marked: Optional[List[int]] = None
    wounds_marked: Optional[List[int]] = None
    critical: Optional[bool] = None
    kod: Optional[bool] = None
    x: Optional[int] = None
    y: Optional[int] = None
    options: Optional[Dict[str, Any]] = None
    finalized: Optional[bool] = None
    unlocked: Optional[bool] = None
    active: Optional[bool] = None
    hold_x: Optional[int] = None
    hold_y: Optional[int] = None
    season: Optional[int] = None
    stress_types: Optional[List[str]] = None
    wound_types: Optional[List[str]] = None
    advances: Optional[List[Dict[str, Any]]] = None

class UFotWReferenceMove(BaseModel):
    id: int
    key: str
    name: str
    description: str
    stat: Optional[str] = None
    type: str = 'basic'
    playbook: Optional[str] = None
    season: Optional[int] = None

class UFotWHoldChange(BaseModel):
    """Change one hold pool. pool is 'playbook', 'intel', 'gear' or a named pool such as 'Power' or 'Plan'.
    Give delta to add/spend, or value to set it."""
    pool: str = Field(min_length=1, max_length=30)
    delta: Optional[int] = None
    value: Optional[int] = Field(default=None, ge=0)

class UFotWHoldEveryone(BaseModel):
    """Set a named pool for every active character, e.g. Here's the Plan: everyone holds 3 Plan."""
    pool: str = Field(min_length=1, max_length=30)
    value: int = Field(ge=0)

class UFotWVoiceCommand(BaseModel):
    """Words after the wake word ("Gibson, ..."), from the live transcriber or typed in the GM panel."""
    text: str = Field(min_length=1, max_length=500)
    speaker: Optional[str] = None
    dry_run: bool = False   # extract and check, but don't change anything
    # The listener's session (recordings/<session>/) and when "Gibson" was said (seconds into its audio), so the
    # command is logged next to the recording. Typed commands go to the last session the listener sent.
    session: Optional[str] = Field(default=None, pattern=r"^[\w][\w.-]*$", max_length=100)
    t: Optional[float] = None

class UFotWSessionTerms(BaseModel):
    """Extra context terms for live transcription this session (NPCs, places), comma or newline separated."""
    session_terms: str = Field(default="", max_length=4000)

class UFotWContactAdd(BaseModel):
    name: str
    description: Optional[str] = None

class UFotWContactUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None

class UFotWItemAdd(BaseModel):
    name: str
    description: Optional[str] = None
    tags: List[str] = []
    qty: int = 1

class UFotWItemUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    tags: Optional[List[str]] = None
    qty: Optional[int] = None
class UFotWNoteAdd(BaseModel):
    title: str
    description: Optional[str] = None

class UFotWGameState(BaseModel):
    map_image: Optional[str] = None
    doom: int = 0
    doom_x: Optional[int] = None   # tabletop position of the Doom paddock
    doom_y: Optional[int] = None

class UFotWGameStateUpdate(BaseModel):
    map_image: Optional[str] = None
    doom: Optional[int] = Field(default=None, ge=0)
    doom_x: Optional[int] = None
    doom_y: Optional[int] = None

class UFotWGroup(BaseModel):
    """The Group: one shared record for the whole team."""
    name: Optional[str] = None
    cohesion: int = -1
    xp: int = 0
    momentum: int = 0
    intel: int = 0
    gear: int = 0
    emotion_trigger: Optional[str] = None
    action_trigger: Optional[str] = None
    advances: List[str] = []
    hq: Dict[str, Any] = {}
    reputation: List[str] = []
    hold_x: Optional[int] = None   # tabletop position of the Group's paddock
    hold_y: Optional[int] = None

class UFotWGroupUpdate(BaseModel):
    name: Optional[str] = None
    cohesion: Optional[int] = Field(default=None, ge=-1, le=3)
    xp: Optional[int] = Field(default=None, ge=0)
    momentum: Optional[int] = Field(default=None, ge=0)
    intel: Optional[int] = Field(default=None, ge=0)
    gear: Optional[int] = Field(default=None, ge=0)
    emotion_trigger: Optional[str] = None
    action_trigger: Optional[str] = None
    advances: Optional[List[str]] = None
    hq: Optional[Dict[str, Any]] = None
    reputation: Optional[List[str]] = None
    hold_x: Optional[int] = None
    hold_y: Optional[int] = None

class UFotWDrive(BaseModel):
    """A Complication or Conviction a character can pick."""
    kind: str
    name: str
    trigger: str
