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

class ASRConfigRequest(BaseModel):
    model: str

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
    cohesion: int = 0
    playbook_hold: int = 0
    intel: int = 0
    gear: int = 0
    credit: int = 0
    momentum: int = 0
    xp: int = 0
    stress: int = 0
    wounds: int = 0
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
    cohesion: Optional[int] = None
    playbook_hold: Optional[int] = None
    intel: Optional[int] = None
    gear: Optional[int] = None
    credit: Optional[int] = None
    momentum: Optional[int] = None
    xp: Optional[int] = None
    stress: Optional[int] = None
    wounds: Optional[int] = None
    critical: Optional[bool] = None
    kod: Optional[bool] = None
    x: Optional[int] = None
    y: Optional[int] = None
    options: Optional[Dict[str, Any]] = None
    finalized: Optional[bool] = None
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
