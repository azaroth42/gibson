// Hold pools for UFotW: shared by the character sheet, the GM panel and the tabletop.
//
// A character's pools:
//   'playbook'  the playbook's own hold (Sorcery, Destiny, ...), stored in playbook_hold, max 6
//   'intel', 'gear'  stored in their own columns
//   anything else (Power, Plan, Defense, ...) is a named pool in character.hold; a pool at 0 disappears
// Changes go through POST /ufotw/characters/{id}/hold, which adds or sets one pool in a single step.

// One colour per kind of hold, so pools are easy to tell apart on the projected table.
const HOLD_COLORS = {
    // playbook hold
    Destiny: '#eab308', Grace: '#60a5fa', Essence: '#22d3ee', Charm: '#ec4899', Grit: '#a16207',
    Sneaky: '#475569', Clues: '#0ea5e9', Planning: '#14b8a6', Luck: '#22c55e', Mind: '#c084fc',
    Data: '#3b82f6', Blood: '#dc2626', Rage: '#ea580c', Sorcery: '#7c3aed',
    // other pools
    Power: '#f59e0b', Plan: '#10b981', Intel: '#0891b2', Gear: '#78716c', Momentum: '#84cc16',
    Doom: '#991b1b',
};
const HOLD_EXTRA_COLORS = ['#e11d48', '#84cc16', '#06b6d4', '#d946ef', '#f97316', '#6366f1', '#65a30d', '#be185d'];

function holdColor(name) {
    if (HOLD_COLORS[name]) return HOLD_COLORS[name];
    let h = 0;
    for (const ch of name || '') h = (h * 31 + ch.charCodeAt(0)) >>> 0;
    return HOLD_EXTRA_COLORS[h % HOLD_EXTRA_COLORS.length];
}

// Pools some playbooks always have, even at 0 (shown on the sheet and the table).
const PLAYBOOK_EXTRA_POOLS = { 'The Witch': ['Power'] };

// Pools offered when adding hold by hand.
const COMMON_POOLS = [
    { name: 'Plan', hint: "Here's the Plan (the Mastermind's plan)" },
    { name: 'Power', hint: 'Summon Power (The Witch)' },
];

// The playbook hold's name, from its start-of-episode move: "hold 3 Sorcery" -> Sorcery.
function playbookHoldNames(referenceMoves) {
    const names = {};
    (referenceMoves || []).forEach(m => {
        if (m.type !== 'starting' || !/start of each episode/i.test(m.description || '')) return;
        const match = /[Hh]old 3 ([A-Z][\w']*)/.exec(m.description || '');
        if (match && m.playbook) names[m.playbook] = match[1];
    });
    return names;
}

// Every pool a character has. persistent pools show even when empty.
function characterPools(c, holdNames) {
    const pools = [{ key: 'playbook', name: (holdNames && holdNames[c.playbook]) || 'Playbook hold',
                     value: c.playbook_hold || 0, persistent: true, max: 6, playbook: true }];
    const hold = c.hold || {};
    (PLAYBOOK_EXTRA_POOLS[c.playbook] || []).forEach(name =>
        pools.push({ key: name, name, value: hold[name] || 0, persistent: true }));
    Object.entries(hold).forEach(([name, value]) => {
        if (!pools.some(p => p.key === name)) pools.push({ key: name, name, value, persistent: false });
    });
    pools.push({ key: 'intel', name: 'Intel', value: c.intel || 0, persistent: false });
    pools.push({ key: 'gear', name: 'Gear', value: c.gear || 0, persistent: false });
    return pools;
}

async function changeHold(charId, pool, delta) {
    const res = await fetch(`/ufotw/characters/${charId}/hold`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pool, delta })
    });
    if (!res.ok) throw new Error(await res.text());
    return res.json();
}

async function setHoldForEveryone(pool, value) {
    const res = await fetch('/ufotw/hold/everyone', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pool, value })
    });
    if (!res.ok) throw new Error(await res.text());
    return res.json();
}

// The Group's shared pools (Gear Pool, Knowledge Pool, Momentum Pool), stored on ufotw_group.
function groupPools(g) {
    return [
        { key: 'gear', name: 'Gear', value: (g && g.gear) || 0 },
        { key: 'intel', name: 'Intel', value: (g && g.intel) || 0 },
        { key: 'momentum', name: 'Momentum', value: (g && g.momentum) || 0 },
    ];
}

// One round token.
function holdTokenHtml(name, size = 24) {
    return `<span class="hold-token" style="--hold-color:${holdColor(name)}; width:${size}px; height:${size}px;"></span>`;
}

// A character's paddock: one fenced pen per pool, each with its name and a token per hold.
function paddockHtml(c, holdNames, { showEmpty = true } = {}) {
    const pools = characterPools(c, holdNames).filter(p => p.value > 0 || (showEmpty && p.persistent));
    return pensHtml(c.name, pools);
}

// The Group's paddock: only pools with hold in them; '' when there are none (no paddock).
function groupPaddockHtml(g) {
    const pools = groupPools(g).filter(p => p.value > 0);
    return pools.length ? pensHtml('The Group', pools) : '';
}

function pensHtml(title, pools) {
    return `
        <div class="paddock-name">${title}</div>
        <div class="paddock-pens">
            ${pools.map(p => `
                <div class="pen" style="--hold-color:${holdColor(p.name)}">
                    <div class="pen-label">${p.name}${p.value > 6 ? ` <span class="pen-count">${p.value}</span>` : ''}</div>
                    <div class="pen-tokens">${Array.from({ length: p.value }, () => holdTokenHtml(p.name)).join('') || '<span class="pen-empty"></span>'}</div>
                </div>`).join('')}
        </div>`;
}

// Shared look for tokens and pens (injected once per page).
(function injectHoldStyles() {
    if (document.getElementById('hold-styles')) return;
    const style = document.createElement('style');
    style.id = 'hold-styles';
    style.textContent = `
        .hold-token {
            display: inline-block;
            border-radius: 50%;
            background: radial-gradient(circle at 35% 30%, rgba(255,255,255,0.75) 0 12%, var(--hold-color) 38%, color-mix(in srgb, var(--hold-color) 60%, black) 100%);
            border: 2px solid rgba(255,255,255,0.9);
            box-shadow: 0 2px 4px rgba(0,0,0,0.55);
            flex-shrink: 0;
        }
        .pen {
            border: 4px double color-mix(in srgb, var(--hold-color) 55%, #5b3a1a);
            border-radius: 10px;
            background: rgba(20, 24, 33, 0.72);
            padding: 4px 6px 6px;
            min-width: 64px;
        }
        .pen-label {
            font-family: system-ui, sans-serif;
            font-size: 13px;
            font-weight: 700;
            letter-spacing: 0.3px;
            color: #fff;
            text-shadow: 0 1px 2px #000;
            margin-bottom: 4px;
            text-align: center;
            white-space: nowrap;
        }
        .pen-count { opacity: 0.8; font-weight: 600; }
        .pen-tokens {
            display: grid;
            grid-template-columns: repeat(3, 24px);
            gap: 4px;
            justify-content: center;
            min-height: 24px;
        }
        .pen-empty { width: 24px; height: 24px; }
    `;
    document.head.appendChild(style);
})();
