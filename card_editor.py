#!/usr/bin/env python3
"""
Card Forge — visual editor for Warroom's systems/card/deck.json.

Run:
    python3 card_editor.py
    python3 card_editor.py /path/to/deck.json

Pure Python standard library + Tkinter (no pip dependencies).
On Ubuntu/Debian, if Tkinter is missing:
    sudo apt install python3-tk

Matches Warroom's refactored card schema (CardManager + Board + Unit):
- Sets: "Mandatory" (scheduled by exact `week`) and draw-pool sets (weighted by `base_weight`,
  drawn on the 3-week cycle: week % 3 -> intel, event, decision).
- Gating: `requires` world flags (`"flag"`, `"!flag"`, `"flag:weeks"`) and `target_unit` filters
  (all 15 Board.UNIT_FILTERS keys including `near_piece`, `near_terrain`, unit/hex tags, and stats).
- Dynamic text placeholders: `{week}`, `{unit}`, `{commander}`, `{he}`, `{him}`, `{his}`,
  `{resources}`, `{weeks}`, `{attacks_made}`, `{times_attacked}`, `{hexes_moved}`.
- Unified resolution on cards, decision `choices`, and branching `outcomes` (`if` / `else`):
  `actions` (`spawn`, `tag`, `untag`, `modify_unit`, `modify_hex`), `flags` (`"flag"`, `"!flag"`),
  and follow-up outcome `text`.
"""

import copy
import json
import os
import re
import sys

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    HAVE_TK = True
except ModuleNotFoundError:
    tk = None
    ttk = None
    filedialog = None
    messagebox = None
    HAVE_TK = False


# ──────────────────────────────────────────────────────────────────────────────
# Warroom Card Schema Constants (kept in sync with card_manager.gd & board.gd)
# ──────────────────────────────────────────────────────────────────────────────

CARD_TYPES = ["intel", "event", "decision"]
MANDATORY_SET = "Mandatory"

UNIT_TYPES = ["infantry", "logistics", "artillery"]
GENDER_OPTIONS = ["", "Male", "Female"]
TEAM_OPTIONS = [
    ("Player (1)", 1),
    ("Enemy (2)", 2),
    ("Coalition / Other (3)", 3),
]

SPAWN_NEAR_PRESETS = ["player_capital", "enemy_capital"]
HEX_NEAR_PRESETS = [
    "active_unit",
    "player_capital",
    "enemy_capital",
    "enemy_territory",
    "enemy_border",
    "allied_territory",
    "allied_border",
]
UNIT_TARGET_PRESETS = ["active_unit", "player_capital", "enemy_capital"]

NEAR_PIECE_OPTIONS = [
    "player_capital",
    "enemy_capital",
    "player_city",
    "enemy_city",
    "any_city",
    "ally_unit",
    "enemy_unit",
]

NEAR_TERRAIN_OPTIONS = [
    "plain",
    "mountain",
    "river",
    "bridge",
    "broken_bridge",
]

UNIT_FILTER_KEYS = [
    "team",
    "unit_type",
    "min_weeks",
    "max_weeks",
    "min_resources",
    "max_resources",
    "min_attacks_made",
    "min_times_attacked",
    "min_hexes_moved",
    "has_tag",
    "not_tag",
    "on_hex_tag",
    "near_piece",
    "near_terrain",
    "near_hex_tag",
]

UNIT_STAT_NAMES = [
    "resources",
    "weeks",
    "attacks_made",
    "times_attacked",
    "hexes_moved",
]
STAT_OPERATORS = [">=", "<=", "!=", "==", ">", "<"]

ACTION_TYPES = ["spawn", "tag", "untag", "modify_unit", "modify_hex", "intel_marker"]

GLOBAL_PLACEHOLDERS = ["week"]
UNIT_PLACEHOLDERS = [
    "unit",
    "commander",
    "he",
    "him",
    "his",
    "resources",
    "weeks",
    "attacks_made",
    "times_attacked",
    "hexes_moved",
]
ALL_PLACEHOLDERS = GLOBAL_PLACEHOLDERS + UNIT_PLACEHOLDERS

CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".card_forge.json")
DEFAULT_WARROOM_DECK = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "warroom", "Warroom", "systems", "card", "deck.json")
)


# ──────────────────────────────────────────────────────────────────────────────
# Pure Data Helpers & Formatting (unit-testable without Tkinter)
# ──────────────────────────────────────────────────────────────────────────────

def parse_number(raw_text, default=0):
    text = str(raw_text).strip()
    if not text:
        return default
    if re.fullmatch(r"[-+]?\d+", text):
        return int(text)
    try:
        val = float(text)
        return int(val) if val.is_integer() else val
    except ValueError:
        return default


def parse_optional_int(raw_text):
    text = str(raw_text).strip()
    if not text:
        return None
    try:
        return int(float(text))
    except ValueError:
        return None


def split_csv(raw_text):
    if isinstance(raw_text, list):
        return [str(item).strip() for item in raw_text if str(item).strip()]
    return [part.strip() for part in str(raw_text).split(",") if part.strip()]


def parse_near_value(raw_text):
    """Returns a stripped anchor string (capital, hex tag, or city name)."""
    if raw_text is None:
        return ""
    return str(raw_text).strip()


def format_near_value(value):
    if value is None:
        return ""
    if isinstance(value, list):
        return json.dumps(value)
    return str(value)


def parse_flag_token(token):
    """Splits '[!]flag[:age]' into (base_flag, inverted, min_age_or_none)."""
    raw = str(token).strip()
    inverted = raw.startswith("!")
    body = raw[1:] if inverted else raw
    if ":" in body:
        flag_name, age_part = body.split(":", 1)
        age = parse_optional_int(age_part)
        return flag_name.strip(), inverted, age
    return body.strip(), inverted, None


def extract_placeholders(text):
    if not text:
        return []
    return re.findall(r"\{([^{}]+)\}", str(text))


def render_preview_text(text, female=False, week=4):
    context = {
        "week": week,
        "unit": "Baker",
        "commander": "Col. Baker",
        "he": "she" if female else "he",
        "him": "her" if female else "him",
        "his": "her" if female else "his",
        "resources": 80,
        "weeks": 4,
        "attacks_made": 2,
        "times_attacked": 1,
        "hexes_moved": 5,
    }
    rendered = str(text or "")
    for key, val in context.items():
        rendered = rendered.replace("{" + key + "}", str(val))
    return rendered


def clean_unit_filter(raw_filter):
    if not isinstance(raw_filter, dict):
        return {}
    cleaned = {}
    for key in UNIT_FILTER_KEYS:
        if key not in raw_filter:
            continue
        val = raw_filter[key]
        if val is None or val == "" or val == []:
            continue
        cleaned[key] = val
    for extra_key, extra_val in raw_filter.items():
        if extra_key not in cleaned and extra_val not in (None, "", []):
            cleaned[extra_key] = extra_val
    return cleaned


def clean_outcome_dict(outcome):
    out = {}
    if outcome.get("else"):
        out["else"] = True
    elif "if" in outcome:
        out["if"] = list(outcome.get("if") or [])
    if outcome.get("text"):
        out["text"] = str(outcome["text"])
    if outcome.get("actions"):
        out["actions"] = list(outcome["actions"])
    if outcome.get("flags"):
        out["flags"] = list(outcome["flags"])
    for extra_key, extra_val in outcome.items():
        if extra_key not in ("if", "else", "text", "actions", "flags") and extra_val not in (None, "", [], {}):
            out[extra_key] = extra_val
    return out


def clean_choice_dict(choice):
    out = {"label": str(choice.get("label", ""))}
    cost_val = parse_optional_int(choice.get("cost")) if choice.get("cost") is not None else None
    if cost_val is not None and cost_val > 0:
        out["cost"] = cost_val
    if choice.get("requires"):
        out["requires"] = [str(item).strip() for item in choice["requires"] if str(item).strip()]
    if choice.get("actions"):
        out["actions"] = list(choice["actions"])
    if choice.get("flags"):
        out["flags"] = list(choice["flags"])
    if choice.get("outcomes"):
        out["outcomes"] = [clean_outcome_dict(item) for item in choice["outcomes"]]
    for extra_key, extra_val in choice.items():
        if extra_key not in ("label", "cost", "requires", "actions", "flags", "outcomes") and extra_val not in (None, "", [], {}):
            out[extra_key] = extra_val
    return out


def clean_card_dict(card, is_mandatory=False):
    """Normalizes key order and drops empty optional containers."""
    card_type = card.get("type", "intel")
    out = {"id": str(card.get("id", "")).strip()}

    if is_mandatory:
        out["week"] = int(parse_number(card.get("week", 0), 0))
    elif "week" in card and card["week"] is not None and str(card["week"]).strip() != "":
        out["week"] = int(parse_number(card["week"], 0))

    out["type"] = card_type

    if not is_mandatory:
        weight_val = parse_number(card.get("base_weight", 1), 1)
        out["base_weight"] = weight_val
        if bool(card.get("repeatable", False)):
            out["repeatable"] = True
        if bool(card.get("supplementary", False)):
            out["supplementary"] = True

    if card.get("requires"):
        out["requires"] = [str(item).strip() for item in card["requires"] if str(item).strip()]

    target_filter = clean_unit_filter(card.get("target_unit"))
    if target_filter:
        out["target_unit"] = target_filter

    out["text"] = str(card.get("text", ""))

    if card_type == "decision":
        raw_choices = card.get("choices") or []
        out["choices"] = [clean_choice_dict(ch) for ch in raw_choices]

    if card.get("actions"):
        out["actions"] = list(card["actions"])

    if card.get("flags"):
        out["flags"] = [str(item).strip() for item in card["flags"] if str(item).strip()]

    if card.get("outcomes"):
        out["outcomes"] = [clean_outcome_dict(item) for item in card["outcomes"]]

    known_keys = {
        "id", "week", "type", "base_weight", "repeatable", "supplementary", "requires", "target_unit",
        "text", "choices", "actions", "flags", "outcomes",
    }
    for extra_key, extra_val in card.items():
        if extra_key not in known_keys and extra_val not in (None, "", [], {}):
            out[extra_key] = extra_val
    return out


# ──────────────────────────────────────────────────────────────────────────────
# Human-Readable Summaries
# ──────────────────────────────────────────────────────────────────────────────

def unit_filter_summary(unit_filter):
    if not isinstance(unit_filter, dict) or not unit_filter:
        return "(none — card does not target a unit)"
    parts = []
    if "team" in unit_filter:
        team_num = unit_filter["team"]
        team_label = "Player" if team_num == 1 else (f"Enemy ({team_num})")
        parts.append(team_label)
    if "unit_type" in unit_filter:
        parts.append(str(unit_filter["unit_type"]))
    if "min_resources" in unit_filter or "max_resources" in unit_filter:
        low = unit_filter.get("min_resources", "")
        high = unit_filter.get("max_resources", "")
        parts.append(f"res {low}..{high}")
    if "min_weeks" in unit_filter or "max_weeks" in unit_filter:
        low = unit_filter.get("min_weeks", "")
        high = unit_filter.get("max_weeks", "")
        parts.append(f"weeks {low}..{high}")
    for stat_key, label in (
        ("min_attacks_made", "attacks>="),
        ("min_times_attacked", "attacked>="),
        ("min_hexes_moved", "moved>="),
    ):
        if stat_key in unit_filter:
            parts.append(f"{label}{unit_filter[stat_key]}")
    if "has_tag" in unit_filter:
        parts.append(f"tag:{unit_filter['has_tag']}")
    if "not_tag" in unit_filter:
        parts.append(f"!tag:{unit_filter['not_tag']}")
    if "on_hex_tag" in unit_filter:
        parts.append(f"on_hex:{unit_filter['on_hex_tag']}")
    if unit_filter.get("near_piece"):
        parts.append("near_piece:[" + ", ".join(str(item) for item in unit_filter["near_piece"]) + "]")
    if unit_filter.get("near_terrain"):
        parts.append("near_terrain:[" + ", ".join(str(item) for item in unit_filter["near_terrain"]) + "]")
    if unit_filter.get("near_hex_tag"):
        parts.append("near_hex:[" + ", ".join(str(item) for item in unit_filter["near_hex_tag"]) + "]")
    return " • ".join(parts) if parts else json.dumps(unit_filter)


def action_summary(action):
    if not isinstance(action, dict):
        return str(action)
    action_type = action.get("type", "?")
    if action_type == "spawn":
        team_num = action.get("team", 1)
        team_str = "Player" if team_num == 1 else f"Team {team_num}"
        near_str = format_near_value(action.get("near", "player_capital"))
        extras = []
        if action.get("unit_name") or action.get("name"):
            extras.append(f"name='{action.get('unit_name') or action.get('name')}'")
        if action.get("commander"):
            extras.append(f"cmdr='{action['commander']}'")
        if action.get("tags"):
            extras.append(f"tags={action['tags']}")
        if action.get("max_resources"):
            extras.append(f"max={action['max_resources']}")
        if action.get("fill"):
            extras.append("fill")
        suffix = f" ({', '.join(extras)})" if extras else ""
        return f"spawn: {action.get('unit', '?')} [{team_str}] near {near_str}{suffix}"
    if action_type == "tag":
        return f"tag active_unit: +{action.get('tag', '?')}"
    if action_type == "untag":
        return f"untag active_unit: -{action.get('tag', '?')}"
    if action_type == "modify_unit":
        target = action.get("target", "active_unit")
        if isinstance(target, dict):
            target_str = f"filter({unit_filter_summary(target)})"
        else:
            target_str = str(target)
        if action.get("kill"):
            return f"modify_unit [{target_str}]: KILL"
        delta = action.get("resources", 0)
        sign = "+" if isinstance(delta, (int, float)) and delta > 0 else ""
        return f"modify_unit [{target_str}]: resources {sign}{delta}"
    if action_type == "modify_hex":
        loc_parts = []
        if "hex" in action:
            loc_parts.append(f"hex={action['hex']}")
        elif "near" in action:
            loc_parts.append(f"near={action['near']}")
        else:
            loc_parts.append("active_unit / random")
        if action.get("exact"):
            loc_parts.append("exact")
        ops = []
        if action.get("tag"):
            ops.append(f"+tag '{action['tag']}'")
        if action.get("remove_tag"):
            ops.append(f"-tag '{action['remove_tag']}'")
        return f"modify_hex ({', '.join(loc_parts)}): {', '.join(ops) or '(no tag change)'}"
    if action_type == "intel_marker":
        unit_label = action.get("unit_type") or "any enemy"
        turns = action.get("turns", 5)
        if action.get("fake"):
            near_str = format_near_value(action.get("near", "random fogged hex"))
            return f"intel_marker (FAKE): {unit_label} near {near_str} ({turns}w)"
        inaccuracy = int(parse_number(action.get("inaccuracy", 0), 0))
        acc_str = "exact" if inaccuracy <= 0 else f"±{inaccuracy} hex"
        return f"intel_marker: {unit_label} ({acc_str}, {turns}w)"
    return f"{action_type}: {json.dumps(action)}"


def condition_summary(condition):
    if isinstance(condition, dict):
        return f"unit({unit_filter_summary(condition)})"
    return str(condition)


def outcome_summary(outcome):
    if not isinstance(outcome, dict):
        return str(outcome)
    if outcome.get("else"):
        header = "ELSE"
    else:
        conds = [condition_summary(cond) for cond in (outcome.get("if") or [])]
        header = "IF " + (" AND ".join(conds) if conds else "(empty)")
    details = []
    if outcome.get("actions"):
        details.append(f"{len(outcome['actions'])} action(s)")
    if outcome.get("flags"):
        details.append("flags=" + ",".join(str(flag) for flag in outcome["flags"]))
    if outcome.get("text"):
        snippet = str(outcome["text"]).replace("\n", " ").strip()
        if len(snippet) > 42:
            snippet = snippet[:41] + "…"
        details.append(f'"{snippet}"')
    return f"{header}  →  " + (", ".join(details) if details else "(no effect)")


# ──────────────────────────────────────────────────────────────────────────────
# Graph Layout (Longest-path layering + barycenter crossing reduction)
# ──────────────────────────────────────────────────────────────────────────────

def compute_layers(nodes, edges):
    layer = {node_id: 0 for node_id in nodes}
    for _ in range(len(nodes)):
        changed = False
        for src, dst in edges:
            if src in layer and dst in layer and layer[dst] < layer[src] + 1:
                layer[dst] = layer[src] + 1
                changed = True
        if not changed:
            break
    return layer


def layout_components(nodes, edges, node_width=184, col_width=260, row_height=92, band_gap=72, top=70):
    adjacency = {node_id: set() for node_id in nodes}
    for edge in edges:
        src, dst = edge[0], edge[1]
        if src in adjacency and dst in adjacency and src != dst:
            adjacency[src].add(dst)
            adjacency[dst].add(src)

    visited = set()
    components = []
    for node_id in sorted(nodes):
        if node_id in visited:
            continue
        comp = []
        stack = [node_id]
        visited.add(node_id)
        while stack:
            current = stack.pop()
            comp.append(current)
            for neighbour in adjacency[current]:
                if neighbour not in visited:
                    visited.add(neighbour)
                    stack.append(neighbour)
        components.append(sorted(comp))

    positions = {}
    band_labels = []
    separators = []
    band_top = top

    for comp_index, comp in enumerate(components):
        comp_set = set(comp)
        comp_edges = [(edge[0], edge[1]) for edge in edges if edge[0] in comp_set and edge[1] in comp_set and edge[0] != edge[1]]
        layer_map = compute_layers(comp, comp_edges)
        by_layer = {}
        for node_id in comp:
            by_layer.setdefault(layer_map[node_id], []).append(node_id)
        for depth in by_layer:
            by_layer[depth].sort()

        depths = sorted(by_layer)
        preds = {node_id: [] for node_id in comp}
        succs = {node_id: [] for node_id in comp}
        for src, dst in comp_edges:
            succs[src].append(dst)
            preds[dst].append(src)

        for _ in range(4):
            for depth in depths[1:]:
                prev_pos = {item: idx for idx, item in enumerate(by_layer[depth - 1])}
                cur_pos = {item: idx for idx, item in enumerate(by_layer[depth])}
                by_layer[depth].sort(
                    key=lambda item: (sum(prev_pos.get(parent, 0) for parent in preds[item]) / len(preds[item]))
                    if preds[item] else cur_pos[item]
                )
            for depth in reversed(depths[:-1]):
                next_pos = {item: idx for idx, item in enumerate(by_layer[depth + 1])}
                cur_pos = {item: idx for idx, item in enumerate(by_layer[depth])}
                by_layer[depth].sort(
                    key=lambda item: (sum(next_pos.get(child, 0) for child in succs[item]) / len(succs[item]))
                    if succs[item] else cur_pos[item]
                )

        max_rows = max((len(by_layer[depth]) for depth in depths), default=1)
        if comp_index > 0:
            separators.append(band_top - band_gap / 2)
        band_labels.append((band_top - 26, f"storyline {comp_index + 1}", comp[0]))
        for depth in depths:
            layer_nodes = by_layer[depth]
            offset = (max_rows - len(layer_nodes)) / 2.0
            for row_index, node_id in enumerate(layer_nodes):
                positions[node_id] = [40 + depth * col_width, band_top + (row_index + offset) * row_height]
        band_top += max_rows * row_height + band_gap

    graph_width = max((coords[0] for coords in positions.values()), default=200) + node_width + 60
    return positions, band_labels, separators, graph_width, components


# ──────────────────────────────────────────────────────────────────────────────
# Deck Model, Registry, Flag/Tag Graph, and Validator
# ──────────────────────────────────────────────────────────────────────────────

class Deck:
    def __init__(self):
        self.data = {"sets": {}}
        self.path = None

    def load(self, path):
        with open(path, "r", encoding="utf-8") as handle:
            loaded = json.load(handle)
        if "sets" not in loaded or not isinstance(loaded["sets"], dict):
            raise ValueError("Invalid deck.json: missing top-level 'sets' dictionary.")
        self.data = loaded
        self.path = path

    def save(self, path=None, indent=2):
        target_path = path or self.path
        if not target_path:
            raise ValueError("No output path specified.")
        self.normalize_all_cards()
        with open(target_path, "w", encoding="utf-8") as handle:
            json.dump(self.data, handle, indent=indent, ensure_ascii=False)
            handle.write("\n")
        self.path = target_path

    def normalize_all_cards(self):
        for set_id, card_set in self.sets.items():
            is_mandatory = (set_id == MANDATORY_SET)
            cards = card_set.get("cards", [])
            card_set["cards"] = [clean_card_dict(card, is_mandatory=is_mandatory) for card in cards]
            if is_mandatory:
                card_set["cards"].sort(key=lambda card: int(parse_number(card.get("week", 0), 0)))

    @property
    def sets(self):
        return self.data.setdefault("sets", {})

    def set_ids(self):
        ids = list(self.sets.keys())
        if MANDATORY_SET in ids:
            return [MANDATORY_SET] + [sid for sid in ids if sid != MANDATORY_SET]
        return ids

    def cards_in(self, set_id):
        return self.sets[set_id].setdefault("cards", [])

    def iter_cards(self):
        for set_id in self.set_ids():
            card_set = self.sets[set_id]
            for card in card_set.get("cards", []):
                yield set_id, card

    def all_card_ids(self):
        return [card.get("id", "") for _, card in self.iter_cards()]

    def find_card(self, card_id):
        for set_id, card in self.iter_cards():
            if card.get("id") == card_id:
                return set_id, card
        return None, None

    # ---- mutations ----
    def add_set(self, set_id):
        clean_id = str(set_id).strip()
        if not clean_id or clean_id in self.sets:
            return False
        self.sets[clean_id] = {"cards": []}
        return True

    def rename_set(self, old_id, new_id):
        clean_new = str(new_id).strip()
        if not clean_new or old_id not in self.sets or clean_new in self.sets or old_id == MANDATORY_SET:
            return False
        rebuilt = {}
        for key, val in self.sets.items():
            rebuilt[clean_new if key == old_id else key] = val
        self.data["sets"] = rebuilt
        return True

    def delete_set(self, set_id):
        self.sets.pop(set_id, None)

    def next_mandatory_week(self):
        if MANDATORY_SET not in self.sets:
            return 0
        used_weeks = {int(parse_number(card.get("week", -1), -1)) for card in self.cards_in(MANDATORY_SET)}
        candidate = 0
        while candidate in used_weeks:
            candidate += 1
        return candidate

    def add_card(self, set_id, card_type="intel", card_id=None):
        if card_id is None:
            card_id = self._unique_id(card_type)
        is_mandatory = (set_id == MANDATORY_SET)
        card = {
            "id": card_id,
            "type": card_type,
            "text": "",
        }
        if is_mandatory:
            card["week"] = self.next_mandatory_week()
        else:
            card["base_weight"] = 1
        if card_type == "decision":
            card["choices"] = [
                {"label": "Option A"},
                {"label": "Option B"},
            ]
        self.cards_in(set_id).append(card)
        return card

    def _unique_id(self, prefix):
        existing = set(self.all_card_ids())
        index = 1
        while f"{prefix}_{index:03d}" in existing:
            index += 1
        return f"{prefix}_{index:03d}"

    def delete_card(self, card_id):
        for card_set in self.sets.values():
            cards = card_set.get("cards", [])
            for idx, card in enumerate(cards):
                if card.get("id") == card_id:
                    cards.pop(idx)
                    return True
        return False

    def duplicate_card(self, card_id):
        set_id, card = self.find_card(card_id)
        if not card:
            return None
        clone = copy.deepcopy(card)
        existing = set(self.all_card_ids())
        base_id = card.get("id", "card")
        candidate = f"{base_id}_copy"
        suffix = 2
        while candidate in existing:
            candidate = f"{base_id}_copy{suffix}"
            suffix += 1
        clone["id"] = candidate
        if set_id == MANDATORY_SET:
            clone["week"] = self.next_mandatory_week()
        self.cards_in(set_id).append(clone)
        return clone

    def move_card(self, card_id, target_set):
        source_set, card = self.find_card(card_id)
        if not card or source_set == target_set or target_set not in self.sets:
            return False
        self.cards_in(source_set).remove(card)
        if target_set == MANDATORY_SET:
            card.pop("base_weight", None)
            if "week" not in card:
                card["week"] = self.next_mandatory_week()
        else:
            card.pop("week", None)
            card.setdefault("base_weight", 1)
        self.cards_in(target_set).append(card)
        return True

    def reorder_card(self, card_id, delta):
        set_id, card = self.find_card(card_id)
        if not card:
            return False
        cards = self.cards_in(set_id)
        idx = cards.index(card)
        new_idx = idx + delta
        if 0 <= new_idx < len(cards):
            cards[idx], cards[new_idx] = cards[new_idx], cards[idx]
            return True
        return False

    def set_card_type(self, card, new_type):
        card["type"] = new_type
        if new_type == "decision":
            if not isinstance(card.get("choices"), list) or not card["choices"]:
                card["choices"] = [
                    {"label": "Option A"},
                    {"label": "Option B"},
                ]
        else:
            card.pop("choices", None)

    # ---- introspection: collect all flags, unit tags, and hex tags ----
    def iter_card_resolution_blocks(self, card):
        """Yields (source_label, options_dict) for the card, its outcomes, choices, and choice outcomes."""
        yield ("card", card)
        for idx, outcome in enumerate(card.get("outcomes") or []):
            if isinstance(outcome, dict):
                yield (f"outcome #{idx + 1}", outcome)
        for choice_idx, choice in enumerate(card.get("choices") or []):
            if not isinstance(choice, dict):
                continue
            label = choice.get("label") or f"Choice {choice_idx + 1}"
            yield (label, choice)
            for out_idx, outcome in enumerate(choice.get("outcomes") or []):
                if isinstance(outcome, dict):
                    yield (f"{label} → outcome #{out_idx + 1}", outcome)

    def _collect_card_tokens(self, card):
        """Returns dicts describing everything a single card sets, clears, and requires."""
        info = {
            "sets_flags": [],      # [(flag_name, source_label)]
            "clears_flags": [],    # [(flag_name, source_label)]
            "req_flags": [],       # [(flag_name, inverted, min_age)]
            "sets_unit_tags": set(),
            "req_unit_tags": set(),
            "sets_hex_tags": set(),
            "req_hex_tags": set(),
        }

        for req_token in (card.get("requires") or []):
            flag_name, inverted, min_age = parse_flag_token(req_token)
            if flag_name:
                info["req_flags"].append((flag_name, inverted, min_age))

        def scan_filter(unit_filter):
            if not isinstance(unit_filter, dict):
                return
            if unit_filter.get("has_tag"):
                info["req_unit_tags"].add(str(unit_filter["has_tag"]))
            if unit_filter.get("not_tag"):
                info["req_unit_tags"].add(str(unit_filter["not_tag"]))
            if unit_filter.get("on_hex_tag"):
                info["req_hex_tags"].add(str(unit_filter["on_hex_tag"]))
            for hex_tag in (unit_filter.get("near_hex_tag") or []):
                if str(hex_tag).strip():
                    info["req_hex_tags"].add(str(hex_tag).strip())

        scan_filter(card.get("target_unit"))

        for source_label, block in self.iter_card_resolution_blocks(card):
            for flag_entry in (block.get("flags") or []):
                flag_name, inverted, _ = parse_flag_token(flag_entry)
                if not flag_name:
                    continue
                if inverted:
                    info["clears_flags"].append((flag_name, source_label))
                else:
                    info["sets_flags"].append((flag_name, source_label))

            for cond in (block.get("if") or []):
                if isinstance(cond, dict):
                    scan_filter(cond)
                    continue
                text = str(cond).strip()
                if text.startswith("tag:") or text.startswith("!tag:"):
                    tag_name = text.lstrip("!")[4:].strip()
                    if tag_name:
                        info["req_unit_tags"].add(tag_name)
                elif any(op in text for op in STAT_OPERATORS):
                    continue
                else:
                    flag_name, inverted, min_age = parse_flag_token(text)
                    if flag_name:
                        info["req_flags"].append((flag_name, inverted, min_age))

            for action in (block.get("actions") or []):
                if not isinstance(action, dict):
                    continue
                action_type = action.get("type")
                if action_type == "spawn":
                    for unit_tag in (action.get("tags") or []):
                        if str(unit_tag).strip():
                            info["sets_unit_tags"].add(str(unit_tag).strip())
                    near_val = action.get("near")
                    if isinstance(near_val, str) and near_val not in SPAWN_NEAR_PRESETS and near_val.strip():
                        info["req_hex_tags"].add(near_val.strip())
                elif action_type in ("tag", "untag"):
                    if action.get("tag"):
                        info["sets_unit_tags"].add(str(action["tag"]).strip())
                elif action_type == "modify_unit":
                    if isinstance(action.get("target"), dict):
                        scan_filter(action["target"])
                elif action_type == "modify_hex":
                    if action.get("tag"):
                        info["sets_hex_tags"].add(str(action["tag"]).strip())
                    if action.get("remove_tag"):
                        info["sets_hex_tags"].add(str(action["remove_tag"]).strip())
                    near_val = action.get("near")
                    if isinstance(near_val, str) and near_val not in HEX_NEAR_PRESETS and near_val.strip():
                        info["req_hex_tags"].add(near_val.strip())
                elif action_type == "intel_marker":
                    near_val = action.get("near")
                    if isinstance(near_val, str) and near_val not in SPAWN_NEAR_PRESETS and near_val.strip():
                        info["req_hex_tags"].add(near_val.strip())

        return info

    def all_world_flags(self):
        flags = set()
        for _, card in self.iter_cards():
            info = self._collect_card_tokens(card)
            flags.update(name for name, _ in info["sets_flags"])
            flags.update(name for name, _ in info["clears_flags"])
            flags.update(name for name, _, _ in info["req_flags"])
        return sorted(flags)

    def all_unit_tags(self):
        tags = set()
        for _, card in self.iter_cards():
            info = self._collect_card_tokens(card)
            tags |= info["sets_unit_tags"] | info["req_unit_tags"]
        return sorted(tags)

    def all_hex_tags(self):
        tags = set()
        for _, card in self.iter_cards():
            info = self._collect_card_tokens(card)
            tags |= info["sets_hex_tags"] | info["req_hex_tags"]
        return sorted(tags)

    def compute_story_edges(self, include_blocks=False):
        """
        Builds directed edges between cards via world_flags, unit tags, and hex tags:
        returns list of (source_card_id, target_card_id, kind, edge_label).
        kind in {'flag', 'flag_aged', 'flag_block', 'unit_tag', 'hex_tag'}.
        """
        token_map = {}
        flag_setters = {}       # flag -> [(card_id, source_label)]
        unit_tag_setters = {}   # tag -> [card_id]
        hex_tag_setters = {}    # tag -> [card_id]

        for _, card in self.iter_cards():
            card_id = card.get("id", "")
            if not card_id:
                continue
            info = self._collect_card_tokens(card)
            token_map[card_id] = info
            for flag_name, source_label in info["sets_flags"]:
                flag_setters.setdefault(flag_name, []).append((card_id, source_label))
            for unit_tag in info["sets_unit_tags"]:
                unit_tag_setters.setdefault(unit_tag, []).append(card_id)
            for hex_tag in info["sets_hex_tags"]:
                hex_tag_setters.setdefault(hex_tag, []).append(card_id)

        edges = []
        seen_edges = set()

        for target_id, info in token_map.items():
            for flag_name, inverted, min_age in info["req_flags"]:
                for source_id, source_label in flag_setters.get(flag_name, []):
                    if source_id == target_id:
                        continue
                    if inverted:
                        if not include_blocks:
                            continue
                        kind = "flag_block"
                        label = f"!{flag_name}"
                    else:
                        kind = "flag_aged" if (min_age and min_age > 0) else "flag"
                        age_suffix = f":{min_age}w" if (min_age and min_age > 0) else ""
                        prefix = f"{source_label} → " if source_label != "card" else ""
                        label = f"{prefix}{flag_name}{age_suffix}"
                    dedup_key = (source_id, target_id, kind, flag_name)
                    if dedup_key not in seen_edges:
                        seen_edges.add(dedup_key)
                        edges.append((source_id, target_id, kind, label))

            for unit_tag in info["req_unit_tags"]:
                for source_id in unit_tag_setters.get(unit_tag, []):
                    if source_id != target_id:
                        dedup_key = (source_id, target_id, "unit_tag", unit_tag)
                        if dedup_key not in seen_edges:
                            seen_edges.add(dedup_key)
                            edges.append((source_id, target_id, "unit_tag", f"tag:{unit_tag}"))

            for hex_tag in info["req_hex_tags"]:
                if hex_tag not in hex_tag_setters:
                    continue
                for source_id in hex_tag_setters.get(hex_tag, []):
                    if source_id != target_id:
                        dedup_key = (source_id, target_id, "hex_tag", hex_tag)
                        if dedup_key not in seen_edges:
                            seen_edges.add(dedup_key)
                            edges.append((source_id, target_id, "hex_tag", f"hex:{hex_tag}"))

        return edges

    def links_for_card(self, card_id):
        """Returns (unlocks, unlocked_by, blocks) lists of 'card_id (via label)'."""
        unlocks = []
        unlocked_by = []
        blocks = []
        for src, dst, kind, label in self.compute_story_edges(include_blocks=True):
            if src == card_id:
                if kind == "flag_block":
                    blocks.append(f"{dst} ({label})")
                else:
                    unlocks.append(f"{dst} ({label})")
            elif dst == card_id and kind != "flag_block":
                unlocked_by.append(f"{src} ({label})")
        return unlocks, unlocked_by, blocks

    # ---- deck statistics ----
    def stats(self):
        per_set = {}
        pool_totals = {card_type: 0 for card_type in CARD_TYPES}
        pool_weights = {card_type: 0.0 for card_type in CARD_TYPES}
        mandatory_timeline = []
        gated_count = 0
        targeted_count = 0
        outcomes_count = 0
        choice_counts = []

        for set_id, card in self.iter_cards():
            card_type = card.get("type", "?")
            per_set.setdefault(set_id, {"intel": 0, "event": 0, "decision": 0, "weight": 0.0})
            if card_type in per_set[set_id]:
                per_set[set_id][card_type] += 1

            if set_id == MANDATORY_SET:
                mandatory_timeline.append((
                    int(parse_number(card.get("week", -1), -1)),
                    card.get("id", "?"),
                    card_type,
                ))
            else:
                weight = float(parse_number(card.get("base_weight", 0), 0))
                per_set[set_id]["weight"] += weight
                if card_type in pool_totals:
                    pool_totals[card_type] += 1
                    pool_weights[card_type] += max(0.0, weight)

            if card.get("requires"):
                gated_count += 1
            if card.get("target_unit"):
                targeted_count += 1
            has_outcomes = bool(card.get("outcomes")) or any(
                bool(ch.get("outcomes")) for ch in (card.get("choices") or []) if isinstance(ch, dict)
            )
            if has_outcomes:
                outcomes_count += 1
            if card_type == "decision":
                choice_counts.append(len(card.get("choices") or []))

        mandatory_timeline.sort(key=lambda item: item[0])
        return {
            "per_set": per_set,
            "pool_totals": pool_totals,
            "pool_weights": pool_weights,
            "mandatory_timeline": mandatory_timeline,
            "gated_count": gated_count,
            "targeted_count": targeted_count,
            "outcomes_count": outcomes_count,
            "choice_counts": choice_counts,
            "world_flags": self.all_world_flags(),
            "unit_tags": self.all_unit_tags(),
            "hex_tags": self.all_hex_tags(),
        }

    # ---- comprehensive Warroom validation ----
    def validate(self):
        issues = []
        all_ids = self.all_card_ids()
        id_counts = {}
        for cid in all_ids:
            id_counts[cid] = id_counts.get(cid, 0) + 1
        for cid, count in id_counts.items():
            if cid == "":
                issues.append(("error", "A card has an empty id."))
            elif " " in cid:
                issues.append(("warn", f"Card id '{cid}' contains spaces."))
            if count > 1:
                issues.append(("error", f"Duplicate card id '{cid}' ({count} copies)."))

        all_set_flags = set()
        for _, card in self.iter_cards():
            info = self._collect_card_tokens(card)
            all_set_flags.update(name for name, _ in info["sets_flags"])

        mandatory_weeks = {}

        def validate_filter(cid, filter_dict, context_label):
            if not isinstance(filter_dict, dict):
                issues.append(("error", f"'{cid}': {context_label} must be a dictionary."))
                return
            for key, val in filter_dict.items():
                if key not in UNIT_FILTER_KEYS:
                    issues.append(("error", f"'{cid}': unknown filter key '{key}' in {context_label} (causes runtime push_error)."))
                elif key == "unit_type" and val not in UNIT_TYPES:
                    issues.append(("warn", f"'{cid}': unknown unit_type '{val}' in {context_label}."))
                elif key == "near_piece":
                    for label in (val if isinstance(val, list) else [val]):
                        if label not in NEAR_PIECE_OPTIONS:
                            issues.append(("error", f"'{cid}': unknown near_piece '{label}' in {context_label}."))
                elif key == "near_terrain":
                    for terrain in (val if isinstance(val, list) else [val]):
                        if terrain not in NEAR_TERRAIN_OPTIONS:
                            issues.append(("error", f"'{cid}': unknown near_terrain '{terrain}' in {context_label} (causes runtime push_error)."))

        def validate_placeholders(cid, text, has_target_unit, is_mandatory, where):
            for token in extract_placeholders(text):
                if token not in ALL_PLACEHOLDERS:
                    issues.append(("warn", f"'{cid}': unknown placeholder '{{{token}}}' in {where}."))
                elif is_mandatory:
                    issues.append(("warn", f"'{cid}': Mandatory card uses '{{{token}}}' in {where}, but CardManager.next() returns Mandatory cards without text formatting."))
                elif token in UNIT_PLACEHOLDERS and not has_target_unit:
                    issues.append(("error", f"'{cid}': uses unit placeholder '{{{token}}}' in {where} without 'target_unit' on the card."))

        def validate_actions(cid, actions, has_target_unit, where):
            if not isinstance(actions, list):
                issues.append(("error", f"'{cid}': 'actions' in {where} must be a list."))
                return
            for action in actions:
                if not isinstance(action, dict):
                    issues.append(("error", f"'{cid}': non-dict action in {where}."))
                    continue
                action_type = action.get("type", "")
                if action_type not in ACTION_TYPES:
                    issues.append(("error", f"'{cid}': unknown action type '{action_type}' in {where}."))
                elif action_type == "spawn":
                    if action.get("unit") not in UNIT_TYPES:
                        issues.append(("error", f"'{cid}': spawn action has unknown unit '{action.get('unit')}' in {where}."))
                    if isinstance(action.get("near"), list):
                        issues.append(("warn", f"'{cid}': spawn action uses hardcoded [q, r] coordinates in {where} (maps are randomly generated)."))
                elif action_type in ("tag", "untag"):
                    if not str(action.get("tag", "")).strip():
                        issues.append(("error", f"'{cid}': {action_type} action missing 'tag' in {where}."))
                    if not has_target_unit:
                        issues.append(("warn", f"'{cid}': {action_type} action in {where} targets active_unit, but card has no 'target_unit'."))
                elif action_type == "modify_unit":
                    if not action.get("kill") and "resources" not in action:
                        issues.append(("warn", f"'{cid}': modify_unit in {where} sets neither 'kill' nor 'resources'."))
                    target = action.get("target")
                    if target is None and not has_target_unit:
                        issues.append(("warn", f"'{cid}': modify_unit in {where} has no 'target' and card has no 'target_unit'."))
                    elif isinstance(target, dict):
                        validate_filter(cid, target, f"{where} modify_unit.target")
                elif action_type == "modify_hex":
                    if "hex" in action:
                        issues.append(("warn", f"'{cid}': modify_hex uses hardcoded [q, r] 'hex' in {where} (maps are randomly generated)."))
                    if not action.get("tag") and not action.get("remove_tag"):
                        issues.append(("warn", f"'{cid}': modify_hex in {where} sets neither 'tag' nor 'remove_tag'."))
                    if action.get("near") == "active_unit" and not has_target_unit:
                        issues.append(("warn", f"'{cid}': modify_hex uses near='active_unit' without 'target_unit' on card."))
                elif action_type == "intel_marker":
                    unit_type = action.get("unit_type", "")
                    if unit_type and unit_type not in UNIT_TYPES:
                        issues.append(("warn", f"'{cid}': intel_marker has unknown unit_type '{unit_type}' in {where}."))
                    if "inaccuracy" in action and (parse_optional_int(action["inaccuracy"]) is None or int(parse_number(action["inaccuracy"], -1)) < 0):
                        issues.append(("warn", f"'{cid}': intel_marker 'inaccuracy' must be >= 0 in {where}."))
                    if "turns" in action and (parse_optional_int(action["turns"]) is None or int(parse_number(action["turns"], 0)) < 1):
                        issues.append(("warn", f"'{cid}': intel_marker 'turns' must be >= 1 in {where}."))

        def validate_outcomes(cid, outcomes, has_target_unit, is_mandatory, where):
            if not isinstance(outcomes, list):
                return
            saw_else = False
            for idx, outcome in enumerate(outcomes):
                if not isinstance(outcome, dict):
                    continue
                branch_where = f"{where} outcome #{idx + 1}"
                if saw_else:
                    issues.append(("warn", f"'{cid}': {branch_where} comes after an 'else' branch and will never be reached."))
                if outcome.get("else"):
                    saw_else = True
                elif "if" not in outcome or not isinstance(outcome["if"], list) or not outcome["if"]:
                    issues.append(("warn", f"'{cid}': {branch_where} has neither 'if' conditions nor 'else': true."))
                else:
                    for cond in outcome["if"]:
                        if isinstance(cond, dict):
                            if not has_target_unit:
                                issues.append(("warn", f"'{cid}': unit filter condition in {branch_where} requires 'target_unit' on card."))
                            validate_filter(cid, cond, f"{branch_where} condition")
                        else:
                            text = str(cond).strip()
                            if text.startswith("tag:") or text.startswith("!tag:"):
                                if not has_target_unit:
                                    issues.append(("warn", f"'{cid}': '{text}' in {branch_where} requires 'target_unit' on card."))
                            else:
                                matched_op = next((op for op in STAT_OPERATORS if op in text), None)
                                if matched_op:
                                    if not has_target_unit:
                                        issues.append(("warn", f"'{cid}': '{text}' in {branch_where} requires 'target_unit' on card."))
                                    stat_name, raw_val = text.split(matched_op, 1)
                                    if stat_name.strip() not in UNIT_STAT_NAMES:
                                        issues.append(("error", f"'{cid}': unknown unit stat '{stat_name.strip()}' in {branch_where}."))
                                    if parse_optional_int(raw_val) is None:
                                        issues.append(("error", f"'{cid}': non-integer stat threshold '{raw_val.strip()}' in {branch_where}."))
                if outcome.get("text"):
                    validate_placeholders(cid, outcome["text"], has_target_unit, is_mandatory, branch_where)
                if outcome.get("actions"):
                    validate_actions(cid, outcome["actions"], has_target_unit, branch_where)

        for set_id, card in self.iter_cards():
            cid = card.get("id", "?")
            card_type = card.get("type")
            is_mandatory = (set_id == MANDATORY_SET)
            has_target_unit = bool(card.get("target_unit"))

            if card_type not in CARD_TYPES:
                issues.append(("error", f"'{cid}': unknown card type '{card_type}'."))

            # Legacy schema checks
            for legacy_key in ("effects", "choice_a", "choice_b", "trigger", "dynamic_text", "protected", "weight"):
                if legacy_key in card:
                    issues.append(("error", f"'{cid}': contains legacy Fable key '{legacy_key}' (not used by new CardManager)."))

            if is_mandatory:
                if "week" not in card or parse_optional_int(card.get("week")) is None:
                    issues.append(("error", f"'{cid}': Mandatory card is missing an integer 'week'."))
                else:
                    wk = int(parse_number(card["week"], 0))
                    if wk < 0:
                        issues.append(("error", f"'{cid}': Mandatory week ({wk}) cannot be negative."))
                    if wk in mandatory_weeks:
                        issues.append(("error", f"'{cid}': duplicate Mandatory week {wk} (clashes with '{mandatory_weeks[wk]}')."))
                    mandatory_weeks[wk] = cid
            else:
                if "week" in card:
                    issues.append(("warn", f"'{cid}': has 'week' outside the 'Mandatory' set (ignored at runtime)."))
                weight = parse_number(card.get("base_weight", 0), 0)
                if not isinstance(weight, (int, float)) or weight <= 0:
                    issues.append(("warn", f"'{cid}': base_weight is {card.get('base_weight')} (<= 0 means it can never be drawn)."))

            # Requires checks
            requires = card.get("requires")
            if requires is not None:
                if not isinstance(requires, list):
                    issues.append(("error", f"'{cid}': 'requires' must be a list of flag strings."))
                else:
                    for req in requires:
                        raw_req = str(req).strip()
                        if ":" in raw_req:
                            _, age_part = raw_req.lstrip("!").split(":", 1)
                            if parse_optional_int(age_part) is None:
                                issues.append(("error", f"'{cid}': invalid flag age in requires '{raw_req}' (expected flag:weeks)."))
                        flag_name, inverted, _ = parse_flag_token(raw_req)
                        if flag_name and not inverted and flag_name not in all_set_flags:
                            issues.append(("warn", f"'{cid}': requires flag '{flag_name}', which no card in the deck ever sets."))

            if has_target_unit:
                validate_filter(cid, card["target_unit"], "target_unit")

            validate_placeholders(cid, card.get("text", ""), has_target_unit, is_mandatory, "card text")

            if card.get("actions"):
                validate_actions(cid, card["actions"], has_target_unit, "card")
            if card.get("outcomes"):
                validate_outcomes(cid, card["outcomes"], has_target_unit, is_mandatory, "card")

            if card_type == "decision":
                choices = card.get("choices")
                if not isinstance(choices, list) or len(choices) < 2:
                    issues.append(("error", f"'{cid}': decision card needs a 'choices' list with at least 2 choices."))
                else:
                    if len(choices) > 4:
                        issues.append(("warn", f"'{cid}': has {len(choices)} choices (only choice_1..choice_4 hotkeys are bound in project.godot)."))
                    for ch_idx, choice in enumerate(choices):
                        ch_where = f"choice #{ch_idx + 1}"
                        if not isinstance(choice, dict):
                            issues.append(("error", f"'{cid}': {ch_where} is not a dict."))
                            continue
                        if not str(choice.get("label", "")).strip():
                            issues.append(("warn", f"'{cid}': {ch_where} has an empty label."))
                        else:
                            validate_placeholders(cid, choice["label"], has_target_unit, is_mandatory, ch_where)
                        if "cost" in choice:
                            parsed_cost = parse_optional_int(choice["cost"])
                            if parsed_cost is None or parsed_cost < 0:
                                issues.append(("warn", f"'{cid}': {ch_where} has invalid cost '{choice['cost']}' (expected integer >= 0)."))
                        if "effects" in choice:
                            issues.append(("error", f"'{cid}': {ch_where} uses legacy 'effects' instead of 'actions'."))
                        if choice.get("actions"):
                            validate_actions(cid, choice["actions"], has_target_unit, ch_where)
                        if choice.get("outcomes"):
                            validate_outcomes(cid, choice["outcomes"], has_target_unit, is_mandatory, ch_where)
            else:
                if card.get("choices"):
                    issues.append(("warn", f"'{cid}': '{card_type}' card has 'choices' (only used on 'decision' cards)."))

        return issues


def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return {}


def update_config(**kwargs):
    cfg = load_config()
    cfg.update(kwargs)
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as handle:
            json.dump(cfg, handle, indent=2)
    except Exception:
        pass


# ──────────────────────────────────────────────────────────────────────────────
# Tkinter GUI (only defined when Tkinter is available)
# ──────────────────────────────────────────────────────────────────────────────

if HAVE_TK:

    class ModalDialog(tk.Toplevel):
        def __init__(self, app, title, parent=None, width=560):
            super().__init__(parent or app)
            self.app = app
            self.result = None
            self.title(title)
            self.transient(parent or app)
            self.resizable(True, True)
            self.minsize(width, 160)
            self.body = ttk.Frame(self, padding=10)
            self.body.pack(fill="both", expand=True)

        def add_buttons(self):
            bar = ttk.Frame(self, padding=(10, 6))
            bar.pack(fill="x")
            ttk.Button(bar, text="Cancel", command=self.destroy).pack(side="right")
            ttk.Button(bar, text="OK", command=self._ok).pack(side="right", padx=6)
            self.bind("<Escape>", lambda _event: self.destroy())

        def _ok(self):
            raise NotImplementedError

        def wait(self):
            self.grab_set()
            self.wait_window()
            return self.result


    class ListEditor(ttk.Frame):
        """Listbox + Add/Edit/Dup/Remove/Up/Down bound to a list of dicts."""

        def __init__(self, parent, items, summary_fn, on_add, on_edit, on_change=None, height=4):
            super().__init__(parent)
            self.items = list(items)
            self.summary_fn = summary_fn
            self.on_add = on_add
            self.on_edit = on_edit
            self.on_change = on_change

            self.listbox = tk.Listbox(self, height=height, activestyle="dotbox")
            self.listbox.grid(row=0, column=0, rowspan=3, sticky="nsew")
            self.listbox.bind("<Double-Button-1>", lambda _event: self._edit())
            self.columnconfigure(0, weight=1)
            self.rowconfigure(2, weight=1)

            btns_top = ttk.Frame(self)
            btns_top.grid(row=0, column=1, sticky="ew", padx=(4, 0))
            ttk.Button(btns_top, text="+ Add", width=7, command=self._add).pack(side="left", padx=1)
            ttk.Button(btns_top, text="Edit", width=6, command=self._edit).pack(side="left", padx=1)
            ttk.Button(btns_top, text="Dup", width=5, command=self._dup).pack(side="left", padx=1)

            btns_bot = ttk.Frame(self)
            btns_bot.grid(row=1, column=1, sticky="ew", padx=(4, 0), pady=(2, 0))
            ttk.Button(btns_bot, text="Remove", width=7, command=self._remove).pack(side="left", padx=1)
            ttk.Button(btns_bot, text="▲", width=3, command=lambda: self._move(-1)).pack(side="left", padx=1)
            ttk.Button(btns_bot, text="▼", width=3, command=lambda: self._move(1)).pack(side="left", padx=1)

            self._refresh()

        def set_items(self, items):
            self.items = list(items)
            self._refresh()

        def get_items(self):
            return list(self.items)

        def _notify(self):
            if self.on_change:
                self.on_change()

        def _refresh(self):
            self.listbox.delete(0, "end")
            for item in self.items:
                self.listbox.insert("end", self.summary_fn(item))

        def _selected_index(self):
            selection = self.listbox.curselection()
            return selection[0] if selection else None

        def _add(self):
            created = self.on_add()
            if created is not None:
                self.items.append(created)
                self._refresh()
                self.listbox.selection_clear(0, "end")
                self.listbox.selection_set("end")
                self._notify()

        def _edit(self):
            idx = self._selected_index()
            if idx is None:
                return
            updated = self.on_edit(copy.deepcopy(self.items[idx]))
            if updated is not None:
                self.items[idx] = updated
                self._refresh()
                self.listbox.selection_set(idx)
                self._notify()

        def _dup(self):
            idx = self._selected_index()
            if idx is None:
                return
            self.items.insert(idx + 1, copy.deepcopy(self.items[idx]))
            self._refresh()
            self.listbox.selection_set(idx + 1)
            self._notify()

        def _remove(self):
            idx = self._selected_index()
            if idx is None:
                return
            self.items.pop(idx)
            self._refresh()
            self._notify()

        def _move(self, delta):
            idx = self._selected_index()
            if idx is None:
                return
            new_idx = idx + delta
            if 0 <= new_idx < len(self.items):
                self.items[idx], self.items[new_idx] = self.items[new_idx], self.items[idx]
                self._refresh()
                self.listbox.selection_set(new_idx)
                self._notify()


    class FlagBarWidget(ttk.Frame):
        """
        Intuitive multi-flag editor: active flags appear as removable chips on top,
        with a single add bar below (type or pick a flag, optional `!` toggle, optional `:weeks`,
        press Enter or click `+ Add Flag`).
        """

        def __init__(self, parent, app, allow_age=False, initial=None, on_change=None):
            super().__init__(parent)
            self.app = app
            self.allow_age = allow_age
            self.on_change = on_change
            self._flags = [str(item).strip() for item in (initial or []) if str(item).strip()]

            # Row 0: active flag chips
            self.chips_frame = ttk.Frame(self)
            self.chips_frame.grid(row=0, column=0, sticky="ew", pady=(0, 3))

            # Row 1: single add-flag bar
            add_row = ttk.Frame(self)
            add_row.grid(row=1, column=0, sticky="ew")

            self.pick_var = tk.StringVar()
            self.combo = ttk.Combobox(add_row, textvariable=self.pick_var, width=20,
                                      postcommand=self._refresh_dropdown)
            self.combo.pack(side="left", fill="x", expand=True, padx=(0, 4))
            self.combo.bind("<Return>", lambda _event: self._append_flag())

            self.invert_var = tk.BooleanVar(value=False)
            invert_label = "NOT (!)" if allow_age else "Clear (!)"
            ttk.Checkbutton(add_row, text=invert_label, variable=self.invert_var).pack(side="left", padx=2)

            self.age_var = tk.StringVar()
            if allow_age:
                ttk.Label(add_row, text="Age:").pack(side="left", padx=(4, 1))
                age_entry = ttk.Entry(add_row, textvariable=self.age_var, width=4)
                age_entry.pack(side="left", padx=(0, 2))
                age_entry.bind("<Return>", lambda _event: self._append_flag())
                ttk.Label(add_row, text="w").pack(side="left", padx=(0, 4))

            ttk.Button(add_row, text="+ Add Flag", width=10, command=self._append_flag).pack(side="left", padx=2)
            self.columnconfigure(0, weight=1)
            self._render_chips()

        def _refresh_dropdown(self):
            self.combo["values"] = self.app.deck.all_world_flags()

        def _build_pending_tokens(self):
            raw = self.pick_var.get().strip()
            if not raw:
                return []
            tokens = []
            for part in split_csv(raw):
                has_bang = part.startswith("!")
                flag_name = part.lstrip("!").strip()
                if not flag_name:
                    continue
                inverted = has_bang or self.invert_var.get()
                token = ("!" if inverted else "") + flag_name
                if self.allow_age and ":" not in token and self.age_var.get().strip():
                    age_val = parse_optional_int(self.age_var.get())
                    if age_val is not None and age_val > 0:
                        token += f":{age_val}"
                tokens.append(token)
            return tokens

        def _append_flag(self):
            added = False
            for token in self._build_pending_tokens():
                if token not in self._flags:
                    self._flags.append(token)
                    added = True
            self.pick_var.set("")
            self.invert_var.set(False)
            self.age_var.set("")
            if added:
                self._render_chips()
                if self.on_change:
                    self.on_change()
            self.combo.focus_set()

        def _remove_flag(self, token):
            if token in self._flags:
                self._flags.remove(token)
                self._render_chips()
                if self.on_change:
                    self.on_change()

        def _render_chips(self):
            for child in self.chips_frame.winfo_children():
                child.destroy()
            if not self._flags:
                ttk.Label(self.chips_frame, text="(no flags)", foreground="#888").pack(side="left")
                return
            for token in self._flags:
                ttk.Button(
                    self.chips_frame,
                    text=f"{token}  ×",
                    command=lambda flag_token=token: self._remove_flag(flag_token),
                ).pack(side="left", padx=(0, 4), pady=1)

        def set_flags(self, flags):
            self._flags = [str(item).strip() for item in (flags or []) if str(item).strip()]
            self.pick_var.set("")
            self.invert_var.set(False)
            self.age_var.set("")
            self._render_chips()

        def get_flags(self):
            result = list(self._flags)
            for token in self._build_pending_tokens():
                if token not in result:
                    result.append(token)
            return result


    class PlaceholderBar(ttk.Frame):
        """Row of one-click buttons that insert `{variable}` tokens into a Text or Entry widget."""

        def __init__(self, parent, target_widget, compact=False):
            super().__init__(parent)
            self.target_widget = target_widget
            tokens = ["week", "unit", "commander", "he", "him", "his", "resources", "weeks"]
            if not compact:
                tokens += ["attacks_made", "times_attacked", "hexes_moved"]
            ttk.Label(self, text="Insert:", foreground="#666").pack(side="left", padx=(0, 4))
            for token in tokens:
                ttk.Button(
                    self,
                    text="{" + token + "}",
                    command=lambda name=token: self._insert("{" + name + "}"),
                ).pack(side="left", padx=1, pady=1)

        def _insert(self, snippet):
            widget = self.target_widget
            try:
                if isinstance(widget, tk.Text):
                    widget.insert("insert", snippet)
                    widget.focus_set()
                else:
                    pos = widget.index("insert")
                    widget.insert(pos, snippet)
                    widget.focus_set()
            except Exception:
                pass


    # ── Structured Dialogs ───────────────────────────────────────────────────

    class UnitFilterDialog(ModalDialog):
        """Structured editor for Board.UNIT_FILTERS (target_unit, modify_unit target, outcome condition)."""

        def __init__(self, app, unit_filter=None, title="Unit Filter", default_team_hint="Player (1) by default", parent=None):
            super().__init__(app, title, parent=parent, width=620)
            initial = clean_unit_filter(unit_filter or {})
            self.raw_mode = tk.BooleanVar(value=False)
            self._current = dict(initial)

            top = ttk.Frame(self.body)
            top.pack(fill="x", pady=(0, 6))
            ttk.Label(top, text=f"All set fields must match ({default_team_hint}).",
                      foreground="#666").pack(side="left")
            ttk.Checkbutton(top, text="Raw JSON", variable=self.raw_mode,
                            command=self._rebuild).pack(side="right")

            self.content = ttk.Frame(self.body)
            self.content.pack(fill="both", expand=True)
            self.raw_text = None
            self._rebuild()
            self.add_buttons()
            self.wait()

        def _rebuild(self):
            if self.raw_text is not None and not self.raw_mode.get():
                try:
                    self._current = json.loads(self.raw_text.get("1.0", "end-1c"))
                except Exception:
                    pass
            elif not self.raw_mode.get() and hasattr(self, "team_var"):
                self._current = self._collect_form()

            for child in self.content.winfo_children():
                child.destroy()

            if self.raw_mode.get():
                self.raw_text = tk.Text(self.content, height=14, width=60, wrap="word")
                self.raw_text.pack(fill="both", expand=True)
                self.raw_text.insert("1.0", json.dumps(self._current, indent=2, ensure_ascii=False))
                return

            self.raw_text = None
            data = self._current
            form = ttk.Frame(self.content)
            form.pack(fill="both", expand=True)
            form.columnconfigure(1, weight=1)
            form.columnconfigure(3, weight=1)

            # Team & Unit Type
            team_choices = [("Any / Default", ""), ("Player (1)", "1"), ("Enemy (2)", "2")]
            team_val = str(data.get("team", ""))
            team_display = next((lbl for lbl, code in team_choices if code == team_val), "Any / Default")
            self.team_var = tk.StringVar(value=team_display)
            self._team_map = {lbl: code for lbl, code in team_choices}

            ttk.Label(form, text="team").grid(row=0, column=0, sticky="e", padx=4, pady=3)
            ttk.Combobox(form, textvariable=self.team_var, values=[lbl for lbl, _ in team_choices],
                         state="readonly", width=18).grid(row=0, column=1, sticky="w", padx=4, pady=3)

            self.unit_type_var = tk.StringVar(value=str(data.get("unit_type", "")))
            ttk.Label(form, text="unit_type").grid(row=0, column=2, sticky="e", padx=4, pady=3)
            ttk.Combobox(form, textvariable=self.unit_type_var, values=[""] + UNIT_TYPES,
                         width=16).grid(row=0, column=3, sticky="w", padx=4, pady=3)

            # Numeric ranges
            self.num_vars = {}
            num_layout = [
                (1, 0, "min_resources"), (1, 2, "max_resources"),
                (2, 0, "min_weeks"),     (2, 2, "max_weeks"),
                (3, 0, "min_attacks_made"), (3, 2, "min_times_attacked"),
                (4, 0, "min_hexes_moved"),
            ]
            for row_idx, col_idx, field_key in num_layout:
                var = tk.StringVar(value="" if data.get(field_key) is None else str(data.get(field_key)))
                self.num_vars[field_key] = var
                ttk.Label(form, text=field_key).grid(row=row_idx, column=col_idx, sticky="e", padx=4, pady=3)
                ttk.Entry(form, textvariable=var, width=10).grid(row=row_idx, column=col_idx + 1, sticky="w", padx=4, pady=3)

            # Unit & hex tags
            known_unit_tags = self.app.deck.all_unit_tags()
            known_hex_tags = self.app.deck.all_hex_tags()

            self.has_tag_var = tk.StringVar(value=str(data.get("has_tag", "")))
            self.not_tag_var = tk.StringVar(value=str(data.get("not_tag", "")))
            ttk.Label(form, text="has_tag").grid(row=5, column=0, sticky="e", padx=4, pady=3)
            ttk.Combobox(form, textvariable=self.has_tag_var, values=known_unit_tags, width=18).grid(row=5, column=1, sticky="ew", padx=4, pady=3)
            ttk.Label(form, text="not_tag").grid(row=5, column=2, sticky="e", padx=4, pady=3)
            ttk.Combobox(form, textvariable=self.not_tag_var, values=known_unit_tags, width=18).grid(row=5, column=3, sticky="ew", padx=4, pady=3)

            self.on_hex_tag_var = tk.StringVar(value=str(data.get("on_hex_tag", "")))
            self.near_hex_tag_var = tk.StringVar(value=", ".join(data.get("near_hex_tag") or []))
            ttk.Label(form, text="on_hex_tag").grid(row=6, column=0, sticky="e", padx=4, pady=3)
            ttk.Combobox(form, textvariable=self.on_hex_tag_var, values=known_hex_tags, width=18).grid(row=6, column=1, sticky="ew", padx=4, pady=3)
            ttk.Label(form, text="near_hex_tag (csv)").grid(row=6, column=2, sticky="e", padx=4, pady=3)
            ttk.Combobox(form, textvariable=self.near_hex_tag_var, values=known_hex_tags, width=18).grid(row=6, column=3, sticky="ew", padx=4, pady=3)

            # Checkboxes for near_piece
            piece_box = ttk.LabelFrame(self.content, text="near_piece (adjacent hex must contain ALL checked)", padding=6)
            piece_box.pack(fill="x", pady=(8, 4))
            selected_pieces = set(data.get("near_piece") or [])
            self.piece_vars = {}
            for idx, piece_label in enumerate(NEAR_PIECE_OPTIONS):
                var = tk.BooleanVar(value=(piece_label in selected_pieces))
                self.piece_vars[piece_label] = var
                ttk.Checkbutton(piece_box, text=piece_label, variable=var).grid(
                    row=idx // 4, column=idx % 4, sticky="w", padx=6, pady=2
                )

            # Checkboxes for near_terrain
            terrain_box = ttk.LabelFrame(self.content, text="near_terrain (adjacent hex/edge must match ALL checked)", padding=6)
            terrain_box.pack(fill="x", pady=4)
            selected_terrains = set(data.get("near_terrain") or [])
            self.terrain_vars = {}
            for idx, terrain_label in enumerate(NEAR_TERRAIN_OPTIONS):
                var = tk.BooleanVar(value=(terrain_label in selected_terrains))
                self.terrain_vars[terrain_label] = var
                ttk.Checkbutton(terrain_box, text=terrain_label, variable=var).grid(
                    row=0, column=idx, sticky="w", padx=6, pady=2
                )

        def _collect_form(self):
            out = {}
            team_code = self._team_map.get(self.team_var.get(), "")
            if team_code:
                out["team"] = int(team_code)
            if self.unit_type_var.get().strip():
                out["unit_type"] = self.unit_type_var.get().strip()
            for field_key, var in self.num_vars.items():
                parsed = parse_optional_int(var.get())
                if parsed is not None:
                    out[field_key] = parsed
            if self.has_tag_var.get().strip():
                out["has_tag"] = self.has_tag_var.get().strip()
            if self.not_tag_var.get().strip():
                out["not_tag"] = self.not_tag_var.get().strip()
            if self.on_hex_tag_var.get().strip():
                out["on_hex_tag"] = self.on_hex_tag_var.get().strip()
            near_pieces = [lbl for lbl, var in self.piece_vars.items() if var.get()]
            if near_pieces:
                out["near_piece"] = near_pieces
            near_terrains = [lbl for lbl, var in self.terrain_vars.items() if var.get()]
            if near_terrains:
                out["near_terrain"] = near_terrains
            near_hexes = split_csv(self.near_hex_tag_var.get())
            if near_hexes:
                out["near_hex_tag"] = near_hexes
            return out

        def _ok(self):
            if self.raw_text is not None:
                try:
                    parsed = json.loads(self.raw_text.get("1.0", "end-1c"))
                    if not isinstance(parsed, dict):
                        raise ValueError("Filter JSON must be an object.")
                    self.result = clean_unit_filter(parsed)
                except Exception as exc:
                    messagebox.showerror("Invalid JSON", str(exc), parent=self)
                    return
            else:
                self.result = self._collect_form()
            self.destroy()


    class ActionDialog(ModalDialog):
        """Editor for Warroom's 5 card actions: spawn, tag, untag, modify_unit, modify_hex."""

        def __init__(self, app, action=None, parent=None):
            super().__init__(app, "Card Action", parent=parent, width=580)
            initial = copy.deepcopy(action) if isinstance(action, dict) and action else {"type": "spawn", "unit": "infantry", "team": 1, "near": "player_capital"}
            self._current = initial
            self.type_var = tk.StringVar(value=initial.get("type", "spawn"))
            self.raw_mode = tk.BooleanVar(value=(initial.get("type") not in ACTION_TYPES))

            top = ttk.Frame(self.body)
            top.pack(fill="x", pady=(0, 6))
            ttk.Label(top, text="Action type:").pack(side="left")
            type_cb = ttk.Combobox(top, textvariable=self.type_var, values=ACTION_TYPES, state="readonly", width=16)
            type_cb.pack(side="left", padx=6)
            type_cb.bind("<<ComboboxSelected>>", lambda _event: self._on_type_switched())
            ttk.Checkbutton(top, text="Raw JSON", variable=self.raw_mode,
                            command=self._rebuild).pack(side="right")

            self.form_frame = ttk.Frame(self.body)
            self.form_frame.pack(fill="both", expand=True)
            self.raw_text = None
            self._filter_target = initial.get("target") if isinstance(initial.get("target"), dict) else {}
            self._rebuild()
            self.add_buttons()
            self.wait()

        def _on_type_switched(self):
            new_type = self.type_var.get()
            defaults = {
                "spawn": {"type": "spawn", "unit": "infantry", "team": 1, "near": "player_capital"},
                "tag": {"type": "tag", "tag": ""},
                "untag": {"type": "untag", "tag": ""},
                "modify_unit": {"type": "modify_unit"},
                "modify_hex": {"type": "modify_hex", "near": "active_unit"},
                "intel_marker": {"type": "intel_marker", "inaccuracy": 0},
            }
            self._current = defaults.get(new_type, {"type": new_type})
            self._rebuild()

        def _rebuild(self):
            for child in self.form_frame.winfo_children():
                child.destroy()

            action_type = self.type_var.get()
            data = dict(self._current)
            data["type"] = action_type

            if self.raw_mode.get() or action_type not in ACTION_TYPES:
                self.raw_text = tk.Text(self.form_frame, height=12, width=54, wrap="word")
                self.raw_text.pack(fill="both", expand=True)
                self.raw_text.insert("1.0", json.dumps(data, indent=2, ensure_ascii=False))
                return

            self.raw_text = None
            form = ttk.Frame(self.form_frame)
            form.pack(fill="both", expand=True)
            form.columnconfigure(1, weight=1)

            known_unit_tags = self.app.deck.all_unit_tags()
            known_hex_tags = self.app.deck.all_hex_tags()

            if action_type == "spawn":
                self.unit_var = tk.StringVar(value=data.get("unit", "infantry"))
                ttk.Label(form, text="unit").grid(row=0, column=0, sticky="e", padx=4, pady=3)
                ttk.Combobox(form, textvariable=self.unit_var, values=UNIT_TYPES, state="readonly", width=16).grid(row=0, column=1, sticky="w", padx=4, pady=3)

                val_to_lbl = {code: lbl for lbl, code in TEAM_OPTIONS}
                self.team_var = tk.StringVar(value=val_to_lbl.get(data.get("team", 1), TEAM_OPTIONS[0][0]))
                ttk.Label(form, text="team").grid(row=1, column=0, sticky="e", padx=4, pady=3)
                ttk.Combobox(form, textvariable=self.team_var, values=[lbl for lbl, _ in TEAM_OPTIONS], state="readonly", width=20).grid(row=1, column=1, sticky="w", padx=4, pady=3)

                self.near_var = tk.StringVar(value=format_near_value(data.get("near", "player_capital")))
                ttk.Label(form, text="near").grid(row=2, column=0, sticky="e", padx=4, pady=3)
                ttk.Combobox(form, textvariable=self.near_var, values=SPAWN_NEAR_PRESETS + known_hex_tags).grid(row=2, column=1, sticky="ew", padx=4, pady=3)
                ttk.Label(form, text="capital, hex tag, or city name", foreground="#777").grid(row=2, column=2, sticky="w", padx=4)

                self.unit_name_var = tk.StringVar(value=str(data.get("unit_name") or data.get("name") or ""))
                ttk.Label(form, text="unit_name").grid(row=3, column=0, sticky="e", padx=4, pady=3)
                ttk.Entry(form, textvariable=self.unit_name_var).grid(row=3, column=1, sticky="ew", padx=4, pady=3)
                ttk.Label(form, text="optional (blank = auto phonetic name)", foreground="#777").grid(row=3, column=2, sticky="w", padx=4)

                self.commander_var = tk.StringVar(value=str(data.get("commander", "")))
                ttk.Label(form, text="commander").grid(row=4, column=0, sticky="e", padx=4, pady=3)
                ttk.Entry(form, textvariable=self.commander_var).grid(row=4, column=1, sticky="ew", padx=4, pady=3)

                self.gender_var = tk.StringVar(value=str(data.get("gender", "")))
                ttk.Label(form, text="gender").grid(row=5, column=0, sticky="e", padx=4, pady=3)
                ttk.Combobox(form, textvariable=self.gender_var, values=GENDER_OPTIONS, state="readonly", width=12).grid(row=5, column=1, sticky="w", padx=4, pady=3)

                self.max_res_var = tk.StringVar(value="" if data.get("max_resources") is None else str(data.get("max_resources")))
                ttk.Label(form, text="max_resources").grid(row=6, column=0, sticky="e", padx=4, pady=3)
                ttk.Entry(form, textvariable=self.max_res_var, width=10).grid(row=6, column=1, sticky="w", padx=4, pady=3)

                self.fill_var = tk.BooleanVar(value=bool(data.get("fill", False)))
                ttk.Checkbutton(form, text="fill (spawn at full max_resources)", variable=self.fill_var).grid(row=7, column=1, sticky="w", padx=4, pady=3)

                self.tags_var = tk.StringVar(value=", ".join(data.get("tags") or []))
                ttk.Label(form, text="tags (csv)").grid(row=8, column=0, sticky="e", padx=4, pady=3)
                ttk.Combobox(form, textvariable=self.tags_var, values=known_unit_tags).grid(row=8, column=1, sticky="ew", padx=4, pady=3)

            elif action_type in ("tag", "untag"):
                verb = "Adds a tag to" if action_type == "tag" else "Removes a tag from"
                ttk.Label(form, text=f"{verb} the card's matched target_unit (active_unit).",
                          foreground="#666").grid(row=0, column=0, columnspan=2, sticky="w", padx=4, pady=(0, 6))
                self.tag_var = tk.StringVar(value=str(data.get("tag", "")))
                ttk.Label(form, text="tag").grid(row=1, column=0, sticky="e", padx=4, pady=3)
                ttk.Combobox(form, textvariable=self.tag_var, values=known_unit_tags).grid(row=1, column=1, sticky="ew", padx=4, pady=3)

            elif action_type == "modify_unit":
                target_val = data.get("target")
                init_mode = "filter" if isinstance(target_val, dict) else ("named" if target_val else "active")
                self.target_mode_var = tk.StringVar(value=init_mode)
                self.target_name_var = tk.StringVar(value=str(target_val) if isinstance(target_val, str) else "active_unit")
                self._filter_target = copy.deepcopy(target_val) if isinstance(target_val, dict) else {}

                ttk.Label(form, text="target").grid(row=0, column=0, sticky="ne", padx=4, pady=3)
                target_box = ttk.Frame(form)
                target_box.grid(row=0, column=1, sticky="ew", padx=4, pady=3)
                ttk.Radiobutton(target_box, text="Card's target_unit (active_unit)", value="active",
                                variable=self.target_mode_var).pack(anchor="w")

                named_row = ttk.Frame(target_box)
                named_row.pack(fill="x", pady=2)
                ttk.Radiobutton(named_row, text="Named piece / capital:", value="named",
                                variable=self.target_mode_var).pack(side="left")
                ttk.Combobox(named_row, textvariable=self.target_name_var,
                             values=UNIT_TARGET_PRESETS, width=20).pack(side="left", padx=6)

                filter_row = ttk.Frame(target_box)
                filter_row.pack(fill="x", pady=2)
                ttk.Radiobutton(filter_row, text="Random unit matching filter:", value="filter",
                                variable=self.target_mode_var).pack(side="left")
                self.filter_lbl = ttk.Label(filter_row, text=unit_filter_summary(self._filter_target), foreground="#555")
                self.filter_lbl.pack(side="left", padx=6)
                ttk.Button(filter_row, text="Edit Filter…", command=self._edit_unit_target_filter).pack(side="left")

                self.resources_delta_var = tk.StringVar(value="" if data.get("resources") is None else str(data.get("resources")))
                ttk.Label(form, text="resources delta").grid(row=1, column=0, sticky="e", padx=4, pady=4)
                res_row = ttk.Frame(form)
                res_row.grid(row=1, column=1, sticky="w", padx=4, pady=4)
                ttk.Entry(res_row, textvariable=self.resources_delta_var, width=10).pack(side="left")
                ttk.Label(res_row, text="(+ restores, − depletes; reaching 0 kills unit or neutralises city)",
                          foreground="#777").pack(side="left", padx=6)

                self.kill_var = tk.BooleanVar(value=bool(data.get("kill", False)))
                ttk.Checkbutton(form, text="kill unit immediately (ignored on cities)",
                                variable=self.kill_var).grid(row=2, column=1, sticky="w", padx=4, pady=3)

            elif action_type == "modify_hex":
                self.hex_near_var = tk.StringVar(value=str(data.get("near", "active_unit")))
                self.hex_exact_var = tk.BooleanVar(value=bool(data.get("exact", False)))

                ttk.Label(form, text="near anchor").grid(row=0, column=0, sticky="e", padx=4, pady=3)
                near_row = ttk.Frame(form)
                near_row.grid(row=0, column=1, sticky="ew", padx=4, pady=3)
                ttk.Combobox(near_row, textvariable=self.hex_near_var,
                             values=[""] + HEX_NEAR_PRESETS + known_hex_tags, width=20).pack(side="left")
                ttk.Checkbutton(near_row, text="exact anchor hex (not adjacent empty)",
                                variable=self.hex_exact_var).pack(side="left", padx=8)

                self.hex_add_tag_var = tk.StringVar(value=str(data.get("tag", "")))
                self.hex_rem_tag_var = tk.StringVar(value=str(data.get("remove_tag", "")))
                ttk.Label(form, text="add tag").grid(row=1, column=0, sticky="e", padx=4, pady=3)
                ttk.Combobox(form, textvariable=self.hex_add_tag_var, values=known_hex_tags).grid(row=1, column=1, sticky="ew", padx=4, pady=3)
                ttk.Label(form, text="remove_tag").grid(row=2, column=0, sticky="e", padx=4, pady=3)
                ttk.Combobox(form, textvariable=self.hex_rem_tag_var, values=known_hex_tags).grid(row=2, column=1, sticky="ew", padx=4, pady=3)

            elif action_type == "intel_marker":
                self.intel_fake_var = tk.BooleanVar(value=bool(data.get("fake", False)))
                ttk.Checkbutton(
                    form, text="fake / decoy sighting (places ghost even if no enemy is there)",
                    variable=self.intel_fake_var,
                ).grid(row=0, column=1, columnspan=2, sticky="w", padx=4, pady=3)

                self.intel_unit_type_var = tk.StringVar(value=str(data.get("unit_type", "")))
                ttk.Label(form, text="unit_type").grid(row=1, column=0, sticky="e", padx=4, pady=3)
                ttk.Combobox(form, textvariable=self.intel_unit_type_var, values=[""] + UNIT_TYPES, width=16).grid(row=1, column=1, sticky="w", padx=4, pady=3)
                ttk.Label(form, text="blank = any hidden enemy (or infantry if fake)", foreground="#777").grid(row=1, column=2, sticky="w", padx=4)

                self.intel_inaccuracy_var = tk.StringVar(value=str(data.get("inaccuracy", 0)))
                ttk.Label(form, text="inaccuracy").grid(row=2, column=0, sticky="e", padx=4, pady=3)
                ttk.Entry(form, textvariable=self.intel_inaccuracy_var, width=8).grid(row=2, column=1, sticky="w", padx=4, pady=3)
                ttk.Label(form, text="0 = exact hex, 1 = within 1 hex (ignored if fake)", foreground="#777").grid(row=2, column=2, sticky="w", padx=4)

                self.intel_near_var = tk.StringVar(value=format_near_value(data.get("near", "")))
                ttk.Label(form, text="near (fake)").grid(row=3, column=0, sticky="e", padx=4, pady=3)
                ttk.Combobox(form, textvariable=self.intel_near_var, values=[""] + SPAWN_NEAR_PRESETS + known_hex_tags).grid(row=3, column=1, sticky="ew", padx=4, pady=3)
                ttk.Label(form, text="optional anchor for fake marker (blank = random fogged hex)", foreground="#777").grid(row=3, column=2, sticky="w", padx=4)

                self.intel_turns_var = tk.StringVar(value="" if data.get("turns") is None else str(data.get("turns")))
                ttk.Label(form, text="turns").grid(row=4, column=0, sticky="e", padx=4, pady=3)
                ttk.Entry(form, textvariable=self.intel_turns_var, width=8).grid(row=4, column=1, sticky="w", padx=4, pady=3)
                ttk.Label(form, text="blank = default 5 turns (50% opacity, -10%/turn)", foreground="#777").grid(row=4, column=2, sticky="w", padx=4)

        def _edit_unit_target_filter(self):
            res = UnitFilterDialog(self.app, self._filter_target, title="modify_unit Target Filter",
                                   default_team_hint="Player (1) unless team is set", parent=self).result
            if res is not None:
                self._filter_target = res
                self.target_mode_var.set("filter")
                self.filter_lbl.config(text=unit_filter_summary(res))

        def _ok(self):
            if self.raw_text is not None:
                try:
                    parsed = json.loads(self.raw_text.get("1.0", "end-1c"))
                    if not isinstance(parsed, dict):
                        raise ValueError("Action JSON must be an object.")
                    parsed.setdefault("type", self.type_var.get())
                    self.result = parsed
                except Exception as exc:
                    messagebox.showerror("Invalid JSON", str(exc), parent=self)
                    return
                self.destroy()
                return

            action_type = self.type_var.get()
            out = {"type": action_type}

            if action_type == "spawn":
                lbl_to_val = {lbl: code for lbl, code in TEAM_OPTIONS}
                out["unit"] = self.unit_var.get() or "infantry"
                out["team"] = lbl_to_val.get(self.team_var.get(), 1)
                near_val = parse_near_value(self.near_var.get())
                if near_val != "":
                    out["near"] = near_val
                if self.unit_name_var.get().strip():
                    out["unit_name"] = self.unit_name_var.get().strip()
                if self.commander_var.get().strip():
                    out["commander"] = self.commander_var.get().strip()
                if self.gender_var.get().strip():
                    out["gender"] = self.gender_var.get().strip()
                max_res = parse_optional_int(self.max_res_var.get())
                if max_res is not None:
                    out["max_resources"] = max_res
                if self.fill_var.get():
                    out["fill"] = True
                tags = split_csv(self.tags_var.get())
                if tags:
                    out["tags"] = tags

            elif action_type in ("tag", "untag"):
                tag_name = self.tag_var.get().strip()
                if not tag_name:
                    messagebox.showwarning("Missing tag", "Please enter a tag name.", parent=self)
                    return
                out["tag"] = tag_name

            elif action_type == "modify_unit":
                mode = self.target_mode_var.get()
                if mode == "named" and self.target_name_var.get().strip():
                    out["target"] = self.target_name_var.get().strip()
                elif mode == "filter" and self._filter_target:
                    out["target"] = self._filter_target
                if self.kill_var.get():
                    out["kill"] = True
                res_delta = parse_optional_int(self.resources_delta_var.get())
                if res_delta is not None and res_delta != 0:
                    out["resources"] = res_delta

            elif action_type == "modify_hex":
                if self.hex_near_var.get().strip():
                    out["near"] = self.hex_near_var.get().strip()
                if self.hex_exact_var.get():
                    out["exact"] = True
                if self.hex_add_tag_var.get().strip():
                    out["tag"] = self.hex_add_tag_var.get().strip()
                if self.hex_rem_tag_var.get().strip():
                    out["remove_tag"] = self.hex_rem_tag_var.get().strip()

            elif action_type == "intel_marker":
                if self.intel_fake_var.get():
                    out["fake"] = True
                    near_val = parse_near_value(self.intel_near_var.get())
                    if near_val != "":
                        out["near"] = near_val
                else:
                    inacc = parse_optional_int(self.intel_inaccuracy_var.get())
                    out["inaccuracy"] = max(0, inacc) if inacc is not None else 0
                if self.intel_unit_type_var.get().strip():
                    out["unit_type"] = self.intel_unit_type_var.get().strip()
                turns = parse_optional_int(self.intel_turns_var.get())
                if turns is not None and turns >= 1:
                    out["turns"] = turns

            self.result = out
            self.destroy()


    class ConditionDialog(ModalDialog):
        """Builds a single condition inside an outcome's `if` list."""

        def __init__(self, app, condition=None, parent=None):
            super().__init__(app, "Outcome Condition", parent=parent, width=520)
            self._filter_cond = copy.deepcopy(condition) if isinstance(condition, dict) else {}

            init_kind = "flag"
            init_flag = ""
            init_flag_inv = False
            init_flag_age = ""
            init_tag = ""
            init_tag_inv = False
            init_stat = "resources"
            init_op = ">="
            init_stat_val = "40"

            if isinstance(condition, dict):
                init_kind = "filter"
            elif isinstance(condition, str) and condition.strip():
                text = condition.strip()
                if text.startswith("tag:") or text.startswith("!tag:"):
                    init_kind = "tag"
                    init_tag_inv = text.startswith("!")
                    init_tag = text.lstrip("!")[4:].strip()
                else:
                    matched_op = next((op for op in STAT_OPERATORS if op in text), None)
                    if matched_op:
                        init_kind = "stat"
                        lhs, rhs = text.split(matched_op, 1)
                        init_stat = lhs.strip()
                        init_op = matched_op
                        init_stat_val = rhs.strip()
                    else:
                        init_kind = "flag"
                        fname, inv, age = parse_flag_token(text)
                        init_flag = fname
                        init_flag_inv = inv
                        init_flag_age = "" if age is None else str(age)

            self.kind_var = tk.StringVar(value=init_kind)

            # 1. World flag
            flag_row = ttk.Frame(self.body)
            flag_row.pack(fill="x", pady=4)
            ttk.Radiobutton(flag_row, text="World flag:", value="flag", variable=self.kind_var, width=16).pack(side="left")
            self.flag_inv_var = tk.BooleanVar(value=init_flag_inv)
            ttk.Checkbutton(flag_row, text="! (NOT)", variable=self.flag_inv_var,
                            command=lambda: self.kind_var.set("flag")).pack(side="left", padx=2)
            self.flag_name_var = tk.StringVar(value=init_flag)
            ttk.Combobox(flag_row, textvariable=self.flag_name_var, values=app.deck.all_world_flags(), width=18).pack(side="left", padx=4)
            ttk.Label(flag_row, text="min weeks:").pack(side="left")
            self.flag_age_var = tk.StringVar(value=init_flag_age)
            ttk.Entry(flag_row, textvariable=self.flag_age_var, width=5).pack(side="left", padx=4)

            # 2. Active unit tag
            tag_row = ttk.Frame(self.body)
            tag_row.pack(fill="x", pady=4)
            ttk.Radiobutton(tag_row, text="Active unit tag:", value="tag", variable=self.kind_var, width=16).pack(side="left")
            self.tag_inv_var = tk.BooleanVar(value=init_tag_inv)
            ttk.Checkbutton(tag_row, text="! (NOT)", variable=self.tag_inv_var,
                            command=lambda: self.kind_var.set("tag")).pack(side="left", padx=2)
            self.tag_name_var = tk.StringVar(value=init_tag)
            ttk.Combobox(tag_row, textvariable=self.tag_name_var, values=app.deck.all_unit_tags(), width=20).pack(side="left", padx=4)

            # 3. Active unit stat comparison
            stat_row = ttk.Frame(self.body)
            stat_row.pack(fill="x", pady=4)
            ttk.Radiobutton(stat_row, text="Active unit stat:", value="stat", variable=self.kind_var, width=16).pack(side="left")
            self.stat_name_var = tk.StringVar(value=init_stat)
            ttk.Combobox(stat_row, textvariable=self.stat_name_var, values=UNIT_STAT_NAMES, state="readonly", width=15).pack(side="left", padx=2)
            self.stat_op_var = tk.StringVar(value=init_op)
            ttk.Combobox(stat_row, textvariable=self.stat_op_var, values=STAT_OPERATORS, state="readonly", width=5).pack(side="left", padx=2)
            self.stat_val_var = tk.StringVar(value=init_stat_val)
            ttk.Entry(stat_row, textvariable=self.stat_val_var, width=8).pack(side="left", padx=4)

            # 4. Full unit filter dictionary
            filt_row = ttk.Frame(self.body)
            filt_row.pack(fill="x", pady=4)
            ttk.Radiobutton(filt_row, text="Unit filter dict:", value="filter", variable=self.kind_var, width=16).pack(side="left")
            self.filt_lbl = ttk.Label(filt_row, text=unit_filter_summary(self._filter_cond), foreground="#555")
            self.filt_lbl.pack(side="left", padx=4)
            ttk.Button(filt_row, text="Edit Filter…", command=self._edit_filter).pack(side="right")

            self.add_buttons()
            self.wait()

        def _edit_filter(self):
            res = UnitFilterDialog(self.app, self._filter_cond, title="Outcome Unit Condition",
                                   default_team_hint="team not checked unless set", parent=self).result
            if res is not None:
                self._filter_cond = res
                self.kind_var.set("filter")
                self.filt_lbl.config(text=unit_filter_summary(res))

        def _ok(self):
            kind = self.kind_var.get()
            if kind == "flag":
                fname = self.flag_name_var.get().strip().lstrip("!")
                if not fname:
                    messagebox.showwarning("Missing flag", "Enter a world flag name.", parent=self)
                    return
                token = ("!" if self.flag_inv_var.get() else "") + fname
                age = parse_optional_int(self.flag_age_var.get())
                if age is not None and age > 0:
                    token += f":{age}"
                self.result = token
            elif kind == "tag":
                tname = self.tag_name_var.get().strip()
                if not tname:
                    messagebox.showwarning("Missing tag", "Enter a unit tag name.", parent=self)
                    return
                self.result = ("!tag:" if self.tag_inv_var.get() else "tag:") + tname
            elif kind == "stat":
                val = parse_optional_int(self.stat_val_var.get())
                if val is None:
                    messagebox.showwarning("Invalid value", "Stat comparison value must be an integer.", parent=self)
                    return
                self.result = f"{self.stat_name_var.get()} {self.stat_op_var.get()} {val}"
            elif kind == "filter":
                if not self._filter_cond:
                    messagebox.showwarning("Empty filter", "Configure at least one field in the unit filter.", parent=self)
                    return
                self.result = self._filter_cond
            self.destroy()


    class OutcomeDialog(ModalDialog):
        """Edits one branching outcome (`if` conditions or `else`, plus `text`, `flags`, `actions`)."""

        def __init__(self, app, outcome=None, parent=None):
            super().__init__(app, "Branching Outcome", parent=parent, width=640)
            initial = copy.deepcopy(outcome) if isinstance(outcome, dict) else {}
            self.is_else_var = tk.BooleanVar(value=bool(initial.get("else", False)))

            mode_bar = ttk.Frame(self.body)
            mode_bar.pack(fill="x", pady=(0, 6))
            ttk.Radiobutton(mode_bar, text="IF all conditions hold", value=False,
                            variable=self.is_else_var, command=self._toggle_mode).pack(side="left")
            ttk.Radiobutton(mode_bar, text="ELSE (fallback branch)", value=True,
                            variable=self.is_else_var, command=self._toggle_mode).pack(side="left", padx=12)

            self.cond_box = ttk.LabelFrame(self.body, text="Conditions (ALL must match)", padding=6)
            self.cond_box.pack(fill="x", pady=4)
            self.cond_editor = ListEditor(
                self.cond_box,
                initial.get("if") or [],
                summary_fn=condition_summary,
                on_add=lambda: ConditionDialog(app, None, parent=self).result,
                on_edit=lambda item: ConditionDialog(app, item, parent=self).result,
                height=3,
            )
            self.cond_editor.pack(fill="x")

            txt_box = ttk.LabelFrame(self.body, text="Follow-up outcome text (appended on intel/event, shown on decision choice)", padding=6)
            txt_box.pack(fill="x", pady=4)
            self.text_widget = tk.Text(txt_box, height=3, wrap="word")
            self.text_widget.insert("1.0", str(initial.get("text", "")))
            PlaceholderBar(txt_box, self.text_widget, compact=True).pack(fill="x", pady=(0, 3))
            self.text_widget.pack(fill="x")

            flags_box = ttk.LabelFrame(self.body, text="World flags to set / !clear when this branch matches", padding=6)
            flags_box.pack(fill="x", pady=4)
            self.flags_bar = FlagBarWidget(flags_box, app, allow_age=False, initial=initial.get("flags") or [])
            self.flags_bar.pack(fill="x")

            act_box = ttk.LabelFrame(self.body, text="Actions when this branch matches", padding=6)
            act_box.pack(fill="both", expand=True, pady=4)
            self.actions_editor = ListEditor(
                act_box,
                initial.get("actions") or [],
                summary_fn=action_summary,
                on_add=lambda: ActionDialog(app, None, parent=self).result,
                on_edit=lambda item: ActionDialog(app, item, parent=self).result,
                height=3,
            )
            self.actions_editor.pack(fill="both", expand=True)

            self._toggle_mode()
            self.add_buttons()
            self.wait()

        def _toggle_mode(self):
            if self.is_else_var.get():
                self.cond_box.pack_forget()
            else:
                self.cond_box.pack(fill="x", pady=4, before=self.body.winfo_children()[2])

        def _ok(self):
            out = {}
            if self.is_else_var.get():
                out["else"] = True
            else:
                conds = self.cond_editor.get_items()
                if not conds:
                    messagebox.showwarning("No conditions", "Add at least one IF condition, or switch to ELSE.", parent=self)
                    return
                out["if"] = conds
            outcome_text = self.text_widget.get("1.0", "end-1c").strip()
            if outcome_text:
                out["text"] = outcome_text
            actions = self.actions_editor.get_items()
            if actions:
                out["actions"] = actions
            flags = self.flags_bar.get_flags()
            if flags:
                out["flags"] = flags
            self.result = out
            self.destroy()


    class SearchPicker(ModalDialog):
        """Type-to-filter picker over card IDs."""

        def __init__(self, app, title, items, prompt="Type to filter:", parent=None):
            super().__init__(app, title, parent=parent, width=420)
            self.items = sorted(items)
            ttk.Label(self.body, text=prompt).pack(anchor="w")
            self.query_var = tk.StringVar()
            entry = ttk.Entry(self.body, textvariable=self.query_var)
            entry.pack(fill="x", pady=(2, 4))
            self.listbox = tk.Listbox(self.body, height=12)
            self.listbox.pack(fill="both", expand=True)
            self._refill()
            entry.bind("<KeyRelease>", lambda _event: self._refill())
            entry.bind("<Return>", lambda _event: self._ok())
            entry.bind("<Down>", lambda _event: (self.listbox.focus_set(), self.listbox.selection_set(0)))
            self.listbox.bind("<Double-Button-1>", lambda _event: self._ok())
            self.listbox.bind("<Return>", lambda _event: self._ok())
            entry.focus_set()
            self.add_buttons()
            self.wait()

        def _refill(self):
            query = self.query_var.get().strip().lower()
            self.listbox.delete(0, "end")
            for item in self.items:
                if query in item.lower():
                    self.listbox.insert("end", item)
            if self.listbox.size():
                self.listbox.selection_clear(0, "end")
                self.listbox.selection_set(0)

        def _ok(self):
            selection = self.listbox.curselection()
            if selection:
                self.result = self.listbox.get(selection[0])
            elif self.listbox.size():
                self.result = self.listbox.get(0)
            self.destroy()


    # ── Scrollable Frame Helper ──────────────────────────────────────────────

    class ScrollableFrame(ttk.Frame):
        def __init__(self, parent):
            super().__init__(parent)
            self.canvas = tk.Canvas(self, highlightthickness=0)
            self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
            self.inner = ttk.Frame(self.canvas, padding=8)

            self.inner.bind(
                "<Configure>",
                lambda _event: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
            )
            self._win_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
            self.canvas.bind(
                "<Configure>",
                lambda event: self.canvas.itemconfigure(self._win_id, width=event.width),
            )
            self.canvas.configure(yscrollcommand=self.scrollbar.set)

            self.canvas.pack(side="left", fill="both", expand=True)
            self.scrollbar.pack(side="right", fill="y")

            # Linux & Windows/macOS mousewheel support
            self.canvas.bind_all("<Button-4>", lambda event: self._scroll(-1, event), add="+")
            self.canvas.bind_all("<Button-5>", lambda event: self._scroll(1, event), add="+")
            self.canvas.bind_all("<MouseWheel>", lambda event: self._scroll(-1 if event.delta > 0 else 1, event), add="+")

        def _scroll(self, units, event):
            widget = event.widget
            # Don't hijack scrolling inside Listbox/Text widgets that scroll themselves
            if isinstance(widget, (tk.Listbox, tk.Text)):
                return
            try:
                if str(widget).startswith(str(self)):
                    self.canvas.yview_scroll(units, "units")
            except Exception:
                pass


    # ── Main Application Window ──────────────────────────────────────────────

    class CardForgeApp(tk.Tk):
        def __init__(self, start_path=None):
            super().__init__()
            self.title("Card Forge — Warroom Deck Editor")
            self.geometry("1260x840")
            self.minsize(980, 660)

            self.deck = Deck()
            self.current_id = None
            self._loading_card = False
            self.dirty = False
            self._undo_stack = []
            self._redo_stack = []

            self._target_unit = {}
            self._choice_widgets = []

            self._build_menu()
            self._build_layout()

            cfg = load_config()
            if not (start_path and os.path.exists(start_path)):
                last_deck = cfg.get("last_deck")
                if last_deck and os.path.exists(last_deck):
                    start_path = last_deck
                elif os.path.exists(DEFAULT_WARROOM_DECK):
                    start_path = DEFAULT_WARROOM_DECK

            if start_path and os.path.exists(start_path):
                self._open(start_path)
            else:
                self.deck.add_set(MANDATORY_SET)
                self.deck.add_set("general")
                self._refresh_tree()
            self.protocol("WM_DELETE_WINDOW", self._on_close)

        # ---- menu & shortcuts ----
        def _build_menu(self):
            menubar = tk.Menu(self)

            file_menu = tk.Menu(menubar, tearoff=0)
            file_menu.add_command(label="New Deck", command=self._new_deck)
            file_menu.add_command(label="Open deck.json…", command=self._open_dialog, accelerator="Ctrl+O")
            if os.path.exists(DEFAULT_WARROOM_DECK):
                file_menu.add_command(
                    label="Open Warroom deck.json",
                    command=lambda: self._open(DEFAULT_WARROOM_DECK),
                )
            file_menu.add_command(label="Save", command=self._save, accelerator="Ctrl+S")
            file_menu.add_command(label="Save As…", command=self._save_as)
            file_menu.add_separator()
            file_menu.add_command(label="Exit", command=self._on_close)
            menubar.add_cascade(label="File", menu=file_menu)

            edit_menu = tk.Menu(menubar, tearoff=0)
            edit_menu.add_command(label="Undo", command=self._undo, accelerator="Ctrl+Z")
            edit_menu.add_command(label="Redo", command=self._redo, accelerator="Ctrl+Y")
            edit_menu.add_separator()
            edit_menu.add_command(label="New Set…", command=self._new_set)
            edit_menu.add_command(label="New Intel Card", command=lambda: self._new_card("intel"), accelerator="Ctrl+1")
            edit_menu.add_command(label="New Event Card", command=lambda: self._new_card("event"), accelerator="Ctrl+2")
            edit_menu.add_command(label="New Decision Card", command=lambda: self._new_card("decision"), accelerator="Ctrl+3")
            edit_menu.add_command(label="Duplicate Card", command=self._dup_card, accelerator="Ctrl+D")
            edit_menu.add_command(label="Delete Selected", command=self._del_selected)
            menubar.add_cascade(label="Edit", menu=edit_menu)

            tools_menu = tk.Menu(menubar, tearoff=0)
            tools_menu.add_command(label="Validate Deck", command=self._validate, accelerator="F5")
            tools_menu.add_command(label="Deck Statistics & Flag Registry", command=self._statistics)
            tools_menu.add_command(label="Story & Flag Graph", command=self._story_graph, accelerator="Ctrl+G")
            tools_menu.add_command(label="Story Map (Text)", command=self._story_map)
            menubar.add_cascade(label="Tools", menu=tools_menu)

            self.config(menu=menubar)
            self.bind("<Control-s>", lambda _event: self._save())
            self.bind("<Control-o>", lambda _event: self._open_dialog())
            self.bind("<Control-z>", lambda _event: self._undo())
            self.bind("<Control-y>", lambda _event: self._redo())
            self.bind("<Control-d>", lambda _event: self._dup_card())
            self.bind("<Control-g>", lambda _event: self._story_graph())
            self.bind("<Control-1>", lambda _event: self._new_card("intel"))
            self.bind("<Control-2>", lambda _event: self._new_card("event"))
            self.bind("<Control-3>", lambda _event: self._new_card("decision"))
            self.bind("<F5>", lambda _event: self._validate())
            self._bind_text_shortcuts()

        def _bind_text_shortcuts(self):
            def select_all(event):
                widget = event.widget
                if isinstance(widget, tk.Text):
                    widget.tag_add("sel", "1.0", "end-1c")
                    widget.mark_set("insert", "end-1c")
                    widget.see("insert")
                else:
                    widget.selection_range(0, "end")
                    widget.icursor("end")
                return "break"

            def trigger_virtual(event, virtual_name):
                event.widget.event_generate(virtual_name)
                return "break"

            for widget_class in ("Text", "Entry", "TEntry", "TCombobox"):
                for key in ("<Control-a>", "<Control-A>"):
                    self.bind_class(widget_class, key, select_all)
                for key in ("<Control-c>", "<Control-C>"):
                    self.bind_class(widget_class, key, lambda event: trigger_virtual(event, "<<Copy>>"))
                for key in ("<Control-x>", "<Control-X>"):
                    self.bind_class(widget_class, key, lambda event: trigger_virtual(event, "<<Cut>>"))
                for key in ("<Control-v>", "<Control-V>"):
                    self.bind_class(widget_class, key, lambda event: trigger_virtual(event, "<<Paste>>"))

        # ---- undo / dirty tracking ----
        def _push_undo(self):
            snapshot = json.dumps(self.deck.data)
            if not self._undo_stack or self._undo_stack[-1] != snapshot:
                self._undo_stack.append(snapshot)
                if len(self._undo_stack) > 40:
                    self._undo_stack.pop(0)
                self._redo_stack.clear()

        def _mark_dirty(self):
            if not self.dirty:
                self.dirty = True
                self._update_title()

        def _update_title(self):
            filename = os.path.basename(self.deck.path) if self.deck.path else "untitled"
            star = " *" if self.dirty else ""
            self.title(f"Card Forge — {filename}{star}")

        def _undo(self):
            if isinstance(self.focus_get(), tk.Text):
                return
            self._commit_current()
            if len(self._undo_stack) < 2:
                return
            current_snap = self._undo_stack.pop()
            self._redo_stack.append(current_snap)
            self.deck.data = json.loads(self._undo_stack[-1])
            self._mark_dirty()
            self._reload_after_history()

        def _redo(self):
            if isinstance(self.focus_get(), tk.Text):
                return
            if not self._redo_stack:
                return
            next_snap = self._redo_stack.pop()
            self._undo_stack.append(next_snap)
            self.deck.data = json.loads(next_snap)
            self._mark_dirty()
            self._reload_after_history()

        def _reload_after_history(self):
            keep_id = self.current_id
            self.current_id = None
            self._refresh_tree()
            if keep_id and self.deck.find_card(keep_id)[1] is not None:
                self._load_card(keep_id)
                try:
                    self.tree.selection_set("card:" + keep_id)
                except Exception:
                    pass

        # ---- main layout ----
        def _build_layout(self):
            paned = ttk.Panedwindow(self, orient="horizontal")
            paned.pack(fill="both", expand=True)

            # Left sidebar: search + toolbar + set/card tree
            left = ttk.Frame(paned, padding=4)
            search_row = ttk.Frame(left)
            search_row.pack(fill="x", pady=(0, 3))
            self.search_var = tk.StringVar()
            self.search_var.trace_add("write", lambda *_: self._refresh_tree())
            search_entry = ttk.Entry(search_row, textvariable=self.search_var)
            search_entry.pack(side="left", fill="x", expand=True)
            self.type_filter_var = tk.StringVar(value="All")
            type_filter_cb = ttk.Combobox(
                search_row, textvariable=self.type_filter_var,
                values=["All"] + CARD_TYPES, state="readonly", width=9,
            )
            type_filter_cb.pack(side="left", padx=(4, 0))
            type_filter_cb.bind("<<ComboboxSelected>>", lambda _event: self._refresh_tree())

            bar_top = ttk.Frame(left)
            bar_top.pack(fill="x", pady=(0, 2))
            ttk.Button(bar_top, text="+ Set", width=6, command=self._new_set).pack(side="left", padx=1)
            ttk.Button(bar_top, text="+ Intel", width=7, command=lambda: self._new_card("intel")).pack(side="left", padx=1)
            ttk.Button(bar_top, text="+ Event", width=7, command=lambda: self._new_card("event")).pack(side="left", padx=1)
            ttk.Button(bar_top, text="+ Decision", width=9, command=lambda: self._new_card("decision")).pack(side="left", padx=1)

            bar_bot = ttk.Frame(left)
            bar_bot.pack(fill="x", pady=(0, 3))
            ttk.Button(bar_bot, text="Dup", width=6, command=self._dup_card).pack(side="left", padx=1)
            ttk.Button(bar_bot, text="Del", width=6, command=self._del_selected).pack(side="left", padx=1)
            ttk.Button(bar_bot, text="▲", width=3, command=lambda: self._move_selected_card(-1)).pack(side="left", padx=1)
            ttk.Button(bar_bot, text="▼", width=3, command=lambda: self._move_selected_card(1)).pack(side="left", padx=1)
            ttk.Button(bar_bot, text="Validate", command=self._validate).pack(side="right", padx=1)

            tree_wrap = ttk.Frame(left)
            tree_wrap.pack(fill="both", expand=True)
            self.tree = ttk.Treeview(tree_wrap, show="tree")
            tree_scroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
            self.tree.configure(yscrollcommand=tree_scroll.set)
            self.tree.pack(side="left", fill="both", expand=True)
            tree_scroll.pack(side="right", fill="y")

            self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
            self._drag = {"card": None, "moved": False}
            self.tree.bind("<ButtonPress-1>", self._tree_press, add="+")
            self.tree.bind("<B1-Motion>", self._tree_drag, add="+")
            self.tree.bind("<ButtonRelease-1>", self._tree_drop, add="+")
            paned.add(left, weight=1)

            # Right pane: Notebook (Visual Editor | Raw Card JSON) + Story Links + Status
            right = ttk.Frame(paned, padding=6)
            paned.add(right, weight=3)

            self.notebook = ttk.Notebook(right)
            self.notebook.pack(fill="both", expand=True)
            self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

            self.visual_scroll = ScrollableFrame(self.notebook)
            self.notebook.add(self.visual_scroll, text="  Visual Editor  ")
            self._build_visual_editor(self.visual_scroll.inner)

            raw_tab = ttk.Frame(self.notebook, padding=8)
            self.notebook.add(raw_tab, text="  Raw Card JSON  ")
            self._build_raw_tab(raw_tab)

            links_box = ttk.LabelFrame(right, text="Flag & Tag Story Links", padding=6)
            links_box.pack(fill="x", pady=(6, 2))
            self.lbl_unlocks = ttk.Label(links_box, text="Unlocks: —", wraplength=860, justify="left")
            self.lbl_unlocks.pack(anchor="w")
            self.lbl_unlocked_by = ttk.Label(links_box, text="Requires flags/tags from: —", wraplength=860, justify="left")
            self.lbl_unlocked_by.pack(anchor="w")

            status_bar = ttk.Frame(right)
            status_bar.pack(fill="x", pady=(2, 0))
            self.status = ttk.Label(status_bar, text="", foreground="#666")
            self.status.pack(side="left")
            ttk.Button(status_bar, text="Save (Ctrl+S)", command=self._save).pack(side="right")
            ttk.Button(status_bar, text="Story Graph (Ctrl+G)", command=self._story_graph).pack(side="right", padx=6)

        def _build_visual_editor(self, parent):
            # 1. Header Metadata
            header = ttk.LabelFrame(parent, text="Card Identity & Draw Schedule", padding=8)
            header.pack(fill="x", pady=(0, 6))
            header.columnconfigure(1, weight=1)

            self.v_id = tk.StringVar()
            self.v_type = tk.StringVar(value="intel")
            self.v_set = tk.StringVar()
            self.v_week = tk.StringVar(value="0")
            self.v_weight = tk.StringVar(value="1")
            self.v_repeatable = tk.BooleanVar(value=False)
            self.v_supplementary = tk.BooleanVar(value=False)

            row0 = ttk.Frame(header)
            row0.grid(row=0, column=0, columnspan=2, sticky="ew")
            ttk.Label(row0, text="id:").pack(side="left")
            ttk.Entry(row0, textvariable=self.v_id, width=28).pack(side="left", padx=(4, 14))

            ttk.Label(row0, text="type:").pack(side="left")
            type_cb = ttk.Combobox(row0, textvariable=self.v_type, values=CARD_TYPES, state="readonly", width=11)
            type_cb.pack(side="left", padx=(4, 14))
            type_cb.bind("<<ComboboxSelected>>", lambda _event: self._on_type_change())

            ttk.Label(row0, text="set:").pack(side="left")
            self.set_cb = ttk.Combobox(row0, textvariable=self.v_set, state="readonly", width=18)
            self.set_cb.pack(side="left", padx=4)
            self.set_cb.bind("<<ComboboxSelected>>", lambda _event: self._on_set_change())

            # Dynamic schedule row: either Mandatory `week` OR draw-pool `base_weight`
            self.schedule_frame = ttk.Frame(header)
            self.schedule_frame.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0))
            self._rebuild_schedule_row(is_mandatory=False)

            # 2. Prompt Text + Placeholders + Live Preview side-by-side
            text_pane = ttk.Frame(parent)
            text_pane.pack(fill="x", pady=(0, 6))
            text_pane.columnconfigure(0, weight=3)
            text_pane.columnconfigure(1, weight=2)

            prompt_box = ttk.LabelFrame(text_pane, text="Card Text", padding=6)
            prompt_box.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
            self.txt = tk.Text(prompt_box, height=5, wrap="word", undo=True)
            PlaceholderBar(prompt_box, self.txt).pack(fill="x", pady=(0, 4))
            self.txt.pack(fill="both", expand=True)
            self.txt.bind("<KeyRelease>", lambda _event: self._refresh_live_preview())

            preview_box = ttk.LabelFrame(text_pane, text="In-Game Preview", padding=6)
            preview_box.grid(row=0, column=1, sticky="nsew", padx=(4, 0))
            p_top = ttk.Frame(preview_box)
            p_top.pack(fill="x")
            self.lbl_preview_type = ttk.Label(p_top, text="Intel", font=("TkDefaultFont", 10, "bold"))
            self.lbl_preview_type.pack(side="left")
            self.preview_female_var = tk.BooleanVar(value=False)
            ttk.Checkbutton(p_top, text="Test Female pronouns (she/her)",
                            variable=self.preview_female_var,
                            command=self._refresh_live_preview).pack(side="right")
            self.lbl_preview_body = ttk.Label(
                preview_box, text="", wraplength=300, justify="left", foreground="#222",
            )
            self.lbl_preview_body.pack(fill="x", pady=(4, 4), anchor="w")
            self.preview_choices_frame = ttk.Frame(preview_box)
            self.preview_choices_frame.pack(fill="x")

            # 3. Gating: Requires (world flags) + Target Unit filter
            gate_box = ttk.LabelFrame(parent, text="Draw Requirements & Target Unit", padding=8)
            gate_box.pack(fill="x", pady=(0, 6))
            gate_box.columnconfigure(1, weight=1)

            ttk.Label(gate_box, text="requires flags:").grid(row=0, column=0, sticky="w", padx=(0, 6), pady=2)
            self.requires_bar = FlagBarWidget(gate_box, self, allow_age=True)
            self.requires_bar.grid(row=0, column=1, sticky="ew", pady=2)

            ttk.Label(gate_box, text="target_unit:").grid(row=1, column=0, sticky="w", padx=(0, 6), pady=(6, 2))
            tu_row = ttk.Frame(gate_box)
            tu_row.grid(row=1, column=1, sticky="ew", pady=(6, 2))
            self.lbl_target_unit = ttk.Label(tu_row, text="(none — card does not target a unit)", foreground="#555")
            self.lbl_target_unit.pack(side="left")
            ttk.Button(tu_row, text="Clear", width=6, command=self._clear_target_unit).pack(side="right", padx=2)
            ttk.Button(tu_row, text="Edit Filter…", command=self._edit_target_unit).pack(side="right", padx=2)

            # 4. Dynamic Body: either Intel/Event resolution OR Decision choices + card-level hooks
            self.resolution_container = ttk.Frame(parent)
            self.resolution_container.pack(fill="both", expand=True)

        def _build_raw_tab(self, parent):
            top = ttk.Frame(parent)
            top.pack(fill="x", pady=(0, 4))
            ttk.Label(top, text="Edit the selected card directly as JSON:", foreground="#666").pack(side="left")
            ttk.Button(top, text="Apply JSON to Card", command=self._apply_raw_tab).pack(side="right")
            self.raw_card_text = tk.Text(parent, wrap="none", font=("Courier", 10), undo=True)
            self.raw_card_text.pack(fill="both", expand=True)

        def _rebuild_schedule_row(self, is_mandatory):
            for child in self.schedule_frame.winfo_children():
                child.destroy()
            if is_mandatory:
                ttk.Label(self.schedule_frame, text="Mandatory week:").pack(side="left")
                ttk.Entry(self.schedule_frame, textvariable=self.v_week, width=8).pack(side="left", padx=6)
                ttk.Label(
                    self.schedule_frame,
                    text="Drawn automatically on this exact week (0 = game start). Ignores base_weight & requires.",
                    foreground="#666",
                ).pack(side="left", padx=4)
            else:
                ttk.Label(self.schedule_frame, text="base_weight:").pack(side="left")
                ttk.Entry(self.schedule_frame, textvariable=self.v_weight, width=8).pack(side="left", padx=6)
                for preset in (1, 5, 10, 25, 100):
                    ttk.Button(
                        self.schedule_frame, text=str(preset), width=4,
                        command=lambda val=preset: self.v_weight.set(str(val)),
                    ).pack(side="left", padx=1)
                ttk.Checkbutton(
                    self.schedule_frame,
                    text="repeatable",
                    variable=self.v_repeatable,
                ).pack(side="left", padx=6)
                ttk.Checkbutton(
                    self.schedule_frame,
                    text="supplementary",
                    variable=self.v_supplementary,
                ).pack(side="left", padx=4)
                cycle_hint = {"intel": "week % 3 == 0", "event": "week % 3 == 1", "decision": "week % 3 == 2"}.get(
                    self.v_type.get(), ""
                )
                ttk.Label(
                    self.schedule_frame,
                    text=f"({cycle_hint})",
                    foreground="#666",
                ).pack(side="left", padx=4)

        # ---- loading & committing a card ----
        def _load_card(self, card_id):
            set_id, card = self.deck.find_card(card_id)
            if not card:
                return
            self._loading_card = True
            self.current_id = card_id
            is_mandatory = (set_id == MANDATORY_SET)

            self.v_id.set(card.get("id", ""))
            self.v_type.set(card.get("type", "intel"))
            self.v_set.set(set_id)
            self.v_week.set(str(card.get("week", 0)))
            self.v_weight.set(str(card.get("base_weight", 1)))
            self.v_repeatable.set(bool(card.get("repeatable", False)))
            self.v_supplementary.set(bool(card.get("supplementary", False)))
            self._rebuild_schedule_row(is_mandatory)

            self.txt.delete("1.0", "end")
            self.txt.insert("1.0", card.get("text", ""))

            self.requires_bar.set_flags(card.get("requires") or [])
            self._target_unit = clean_unit_filter(copy.deepcopy(card.get("target_unit") or {}))
            self.lbl_target_unit.config(text=unit_filter_summary(self._target_unit))

            self._build_resolution_ui(card)
            self._sync_raw_tab(card, is_mandatory)
            self._refresh_links(card_id)
            self._refresh_live_preview()
            self._loading_card = False

        def _build_resolution_ui(self, card):
            for child in self.resolution_container.winfo_children():
                child.destroy()
            self._choice_widgets = []

            if card.get("type") == "decision":
                choices_header = ttk.Frame(self.resolution_container)
                choices_header.pack(fill="x", pady=(2, 4))
                ttk.Label(choices_header, text="Decision Choices", font=("TkDefaultFont", 10, "bold")).pack(side="left")
                ttk.Button(choices_header, text="+ Add Choice", command=self._add_choice).pack(side="left", padx=8)
                ttk.Label(choices_header, text="(1–4 hotkeys bound in-game)", foreground="#777").pack(side="left")

                choices = card.get("choices")
                if not isinstance(choices, list) or not choices:
                    choices = [{"label": "Option A"}, {"label": "Option B"}]
                    card["choices"] = choices

                for idx, choice in enumerate(choices):
                    self._create_choice_panel(self.resolution_container, idx, len(choices), choice)

                # Optional card-level actions/flags on draw for decision cards
                card_hook = ttk.LabelFrame(self.resolution_container, text="On-Draw Card Flags / Actions (optional, fires before choice is picked)", padding=6)
                card_hook.pack(fill="x", pady=(8, 4))
                self.card_flags_bar = FlagBarWidget(card_hook, self, allow_age=False, initial=card.get("flags") or [])
                self.card_flags_bar.pack(fill="x", pady=(0, 4))
                self.card_actions_editor = ListEditor(
                    card_hook,
                    card.get("actions") or [],
                    summary_fn=action_summary,
                    on_add=lambda: ActionDialog(self, None).result,
                    on_edit=lambda item: ActionDialog(self, item).result,
                    height=2,
                )
                self.card_actions_editor.pack(fill="x")
                self.card_outcomes_editor = None
            else:
                act_box = ttk.LabelFrame(self.resolution_container, text="Actions (applied immediately when drawn)", padding=6)
                act_box.pack(fill="x", pady=3)
                self.card_actions_editor = ListEditor(
                    act_box,
                    card.get("actions") or [],
                    summary_fn=action_summary,
                    on_add=lambda: ActionDialog(self, None).result,
                    on_edit=lambda item: ActionDialog(self, item).result,
                    height=4,
                )
                self.card_actions_editor.pack(fill="x")

                flag_box = ttk.LabelFrame(self.resolution_container, text="World Flags to Set / !Clear", padding=6)
                flag_box.pack(fill="x", pady=3)
                self.card_flags_bar = FlagBarWidget(flag_box, self, allow_age=False, initial=card.get("flags") or [])
                self.card_flags_bar.pack(fill="x")

                out_box = ttk.LabelFrame(self.resolution_container, text="Branching Outcomes (if / else — first matching branch appends text & runs actions/flags)", padding=6)
                out_box.pack(fill="x", pady=3)
                self.card_outcomes_editor = ListEditor(
                    out_box,
                    card.get("outcomes") or [],
                    summary_fn=outcome_summary,
                    on_add=lambda: OutcomeDialog(self, None).result,
                    on_edit=lambda item: OutcomeDialog(self, item).result,
                    height=3,
                )
                self.card_outcomes_editor.pack(fill="x")

        def _create_choice_panel(self, parent, index, total, choice):
            box = ttk.LabelFrame(parent, text=f"Choice {index + 1}", padding=6)
            box.pack(fill="x", pady=4)

            top = ttk.Frame(box)
            top.pack(fill="x")
            ttk.Label(top, text="label:").pack(side="left")
            label_var = tk.StringVar(value=str(choice.get("label", "")))
            label_var.trace_add("write", lambda *_: self._refresh_live_preview())
            label_entry = ttk.Entry(top, textvariable=label_var)
            label_entry.pack(side="left", fill="x", expand=True, padx=6)

            if index > 0:
                ttk.Button(top, text="▲", width=3, command=lambda idx=index: self._move_choice(idx, -1)).pack(side="left", padx=1)
            if index < total - 1:
                ttk.Button(top, text="▼", width=3, command=lambda idx=index: self._move_choice(idx, 1)).pack(side="left", padx=1)
            ttk.Button(top, text="Dup", width=5, command=lambda idx=index: self._dup_choice(idx)).pack(side="left", padx=1)
            ttk.Button(top, text="✕", width=3, command=lambda idx=index: self._remove_choice(idx)).pack(side="left", padx=1)

            PlaceholderBar(box, label_entry, compact=True).pack(fill="x", pady=(2, 4))

            cost_row = ttk.Frame(box)
            cost_row.pack(fill="x", pady=2)
            ttk.Label(cost_row, text="cost:", width=9).pack(side="left")
            cost_var = tk.StringVar(value="" if not choice.get("cost") else str(choice["cost"]))
            cost_var.trace_add("write", lambda *_: self._refresh_live_preview())
            ttk.Entry(cost_row, textvariable=cost_var, width=10).pack(side="left")
            ttk.Label(cost_row, text="capital resources (greyed out in-game if player can't afford)", foreground="#777").pack(side="left", padx=6)

            req_row = ttk.Frame(box)
            req_row.pack(fill="x", pady=2)
            ttk.Label(req_row, text="requires:", width=9).pack(side="left")
            requires_bar = FlagBarWidget(req_row, self, allow_age=True, initial=choice.get("requires") or [])
            requires_bar.pack(side="left", fill="x", expand=True)

            flag_row = ttk.Frame(box)
            flag_row.pack(fill="x", pady=2)
            ttk.Label(flag_row, text="flags:", width=9).pack(side="left")
            flags_bar = FlagBarWidget(flag_row, self, allow_age=False, initial=choice.get("flags") or [])
            flags_bar.pack(side="left", fill="x", expand=True)

            cols = ttk.Frame(box)
            cols.pack(fill="x", pady=(4, 0))
            cols.columnconfigure(0, weight=1)
            cols.columnconfigure(1, weight=1)

            act_sub = ttk.LabelFrame(cols, text="Actions", padding=4)
            act_sub.grid(row=0, column=0, sticky="nsew", padx=(0, 3))
            actions_ed = ListEditor(
                act_sub,
                choice.get("actions") or [],
                summary_fn=action_summary,
                on_add=lambda: ActionDialog(self, None).result,
                on_edit=lambda item: ActionDialog(self, item).result,
                height=3,
            )
            actions_ed.pack(fill="both", expand=True)

            out_sub = ttk.LabelFrame(cols, text="Branching Outcomes (if / else)", padding=4)
            out_sub.grid(row=0, column=1, sticky="nsew", padx=(3, 0))
            outcomes_ed = ListEditor(
                out_sub,
                choice.get("outcomes") or [],
                summary_fn=outcome_summary,
                on_add=lambda: OutcomeDialog(self, None).result,
                on_edit=lambda item: OutcomeDialog(self, item).result,
                height=3,
            )
            outcomes_ed.pack(fill="both", expand=True)

            self._choice_widgets.append({
                "label_var": label_var,
                "cost_var": cost_var,
                "requires_bar": requires_bar,
                "flags_bar": flags_bar,
                "actions_ed": actions_ed,
                "outcomes_ed": outcomes_ed,
            })

        def _commit_current(self):
            if self._loading_card or not self.current_id:
                return
            set_id, card = self.deck.find_card(self.current_id)
            if not card:
                return

            before_json = json.dumps(card, sort_keys=True)
            is_mandatory = (set_id == MANDATORY_SET)

            new_id = self.v_id.get().strip() or self.current_id
            card_type = self.v_type.get() or "intel"

            updated = {
                "id": new_id,
                "type": card_type,
                "text": self.txt.get("1.0", "end-1c"),
            }
            if is_mandatory:
                updated["week"] = int(parse_number(self.v_week.get(), 0))
            else:
                updated["base_weight"] = parse_number(self.v_weight.get(), 1)
                if self.v_repeatable.get():
                    updated["repeatable"] = True
                if self.v_supplementary.get():
                    updated["supplementary"] = True

            req_flags = self.requires_bar.get_flags()
            if req_flags:
                updated["requires"] = req_flags
            if self._target_unit:
                updated["target_unit"] = copy.deepcopy(self._target_unit)

            if card_type == "decision":
                choices = []
                for cw in self._choice_widgets:
                    ch = {"label": cw["label_var"].get()}
                    cost_val = parse_optional_int(cw["cost_var"].get())
                    if cost_val is not None and cost_val > 0:
                        ch["cost"] = cost_val
                    ch_requires = cw["requires_bar"].get_flags()
                    if ch_requires:
                        ch["requires"] = ch_requires
                    ch_actions = cw["actions_ed"].get_items()
                    ch_flags = cw["flags_bar"].get_flags()
                    ch_outcomes = cw["outcomes_ed"].get_items()
                    if ch_actions:
                        ch["actions"] = ch_actions
                    if ch_flags:
                        ch["flags"] = ch_flags
                    if ch_outcomes:
                        ch["outcomes"] = ch_outcomes
                    choices.append(ch)
                updated["choices"] = choices

            if hasattr(self, "card_actions_editor") and self.card_actions_editor is not None:
                c_actions = self.card_actions_editor.get_items()
                if c_actions:
                    updated["actions"] = c_actions
            if hasattr(self, "card_flags_bar") and self.card_flags_bar is not None:
                c_flags = self.card_flags_bar.get_flags()
                if c_flags:
                    updated["flags"] = c_flags
            if hasattr(self, "card_outcomes_editor") and self.card_outcomes_editor is not None:
                c_outcomes = self.card_outcomes_editor.get_items()
                if c_outcomes:
                    updated["outcomes"] = c_outcomes

            cleaned = clean_card_dict(updated, is_mandatory=is_mandatory)
            card.clear()
            card.update(cleaned)

            if new_id != self.current_id:
                self.current_id = new_id

            after_json = json.dumps(card, sort_keys=True)
            if after_json != before_json:
                self._push_undo()
                self._mark_dirty()
                self._refresh_tree(keep_selection=True)
                self._refresh_links(self.current_id)
                self._sync_raw_tab(card, is_mandatory)

        def _sync_raw_tab(self, card, is_mandatory):
            self.raw_card_text.delete("1.0", "end")
            self.raw_card_text.insert(
                "1.0",
                json.dumps(clean_card_dict(card, is_mandatory=is_mandatory), indent=2, ensure_ascii=False),
            )

        def _on_tab_changed(self, _event):
            if not self.current_id:
                return
            if self.notebook.index("current") == 1:
                self._commit_current()
                set_id, card = self.deck.find_card(self.current_id)
                if card:
                    self._sync_raw_tab(card, is_mandatory=(set_id == MANDATORY_SET))

        def _apply_raw_tab(self):
            if not self.current_id:
                return
            set_id, card = self.deck.find_card(self.current_id)
            if not card:
                return
            try:
                parsed = json.loads(self.raw_card_text.get("1.0", "end-1c"))
                if not isinstance(parsed, dict) or not str(parsed.get("id", "")).strip():
                    raise ValueError("Card JSON must be an object with a non-empty 'id'.")
            except Exception as exc:
                messagebox.showerror("Invalid JSON", str(exc))
                return
            cleaned = clean_card_dict(parsed, is_mandatory=(set_id == MANDATORY_SET))
            card.clear()
            card.update(cleaned)
            self.current_id = card["id"]
            self._push_undo()
            self._mark_dirty()
            self._refresh_tree(keep_selection=True)
            self._load_card(self.current_id)
            self._set_status(f"Applied raw JSON to '{self.current_id}'.")

        def _refresh_live_preview(self):
            female = self.preview_female_var.get()
            card_type = self.v_type.get() or "intel"
            self.lbl_preview_type.config(text=card_type.capitalize())
            raw_text = self.txt.get("1.0", "end-1c")
            self.lbl_preview_body.config(text=render_preview_text(raw_text, female=female))

            for child in self.preview_choices_frame.winfo_children():
                child.destroy()
            if card_type == "decision":
                for idx, cw in enumerate(self._choice_widgets):
                    lbl = render_preview_text(cw["label_var"].get() or f"Choice {idx + 1}", female=female)
                    cost_val = parse_optional_int(cw["cost_var"].get())
                    cost_suffix = f" (Cost: {cost_val})" if (cost_val is not None and cost_val > 0) else ""
                    ttk.Button(self.preview_choices_frame, text=f"[{idx + 1}] {lbl}{cost_suffix}").pack(fill="x", pady=1)

        # ---- choice manipulation ----
        def _add_choice(self):
            if not self.current_id:
                return
            self._commit_current()
            _, card = self.deck.find_card(self.current_id)
            if card and card.get("type") == "decision":
                choices = card.setdefault("choices", [])
                choices.append({"label": f"Option {len(choices) + 1}"})
                self._push_undo()
                self._mark_dirty()
                self._load_card(self.current_id)

        def _dup_choice(self, idx):
            if not self.current_id:
                return
            self._commit_current()
            _, card = self.deck.find_card(self.current_id)
            if card and isinstance(card.get("choices"), list) and 0 <= idx < len(card["choices"]):
                card["choices"].insert(idx + 1, copy.deepcopy(card["choices"][idx]))
                self._push_undo()
                self._mark_dirty()
                self._load_card(self.current_id)

        def _move_choice(self, idx, delta):
            if not self.current_id:
                return
            self._commit_current()
            _, card = self.deck.find_card(self.current_id)
            choices = card.get("choices") if card else None
            if isinstance(choices, list) and 0 <= idx + delta < len(choices):
                choices[idx], choices[idx + delta] = choices[idx + delta], choices[idx]
                self._push_undo()
                self._mark_dirty()
                self._load_card(self.current_id)

        def _remove_choice(self, idx):
            if not self.current_id:
                return
            self._commit_current()
            _, card = self.deck.find_card(self.current_id)
            choices = card.get("choices") if card else None
            if not isinstance(choices, list):
                return
            if len(choices) <= 2:
                messagebox.showinfo("Choices", "A decision card needs at least 2 choices.")
                return
            choices.pop(idx)
            self._push_undo()
            self._mark_dirty()
            self._load_card(self.current_id)

        # ---- target_unit editing ----
        def _edit_target_unit(self):
            res = UnitFilterDialog(self, self._target_unit, title="Card target_unit Filter").result
            if res is not None:
                self._target_unit = res
                self.lbl_target_unit.config(text=unit_filter_summary(self._target_unit))
                self._commit_current()

        def _clear_target_unit(self):
            self._target_unit = {}
            self.lbl_target_unit.config(text=unit_filter_summary(self._target_unit))
            self._commit_current()

        def _on_type_change(self):
            if not self.current_id:
                return
            self._commit_current()
            set_id, card = self.deck.find_card(self.current_id)
            if card:
                self.deck.set_card_type(card, self.v_type.get())
                self._push_undo()
                self._mark_dirty()
                self._rebuild_schedule_row(is_mandatory=(set_id == MANDATORY_SET))
                self._load_card(self.current_id)
                self._refresh_tree(keep_selection=True)

        def _on_set_change(self):
            if not self.current_id:
                return
            self._commit_current()
            target_set = self.v_set.get()
            if self.deck.move_card(self.current_id, target_set):
                self._push_undo()
                self._mark_dirty()
                self._refresh_tree(keep_selection=True)
                self._load_card(self.current_id)

        def _refresh_links(self, card_id):
            unlocks, unlocked_by, blocks = self.deck.links_for_card(card_id)
            unlock_str = ", ".join(unlocks) if unlocks else "—"
            if blocks:
                unlock_str += "   |   Blocks: " + ", ".join(blocks)
            self.lbl_unlocks.config(text="Unlocks: " + unlock_str)
            self.lbl_unlocked_by.config(text="Requires flags/tags from: " + (", ".join(unlocked_by) if unlocked_by else "—"))

        # ---- tree & search filtering ----
        def _card_badges(self, set_id, card):
            badges = []
            if set_id == MANDATORY_SET and "week" in card:
                badges.append(f"w{card['week']}")
            if card.get("repeatable"):
                badges.append("🔁")
            if card.get("target_unit"):
                badges.append("🎯")
            if card.get("requires"):
                badges.append("🔒")
            has_flags = bool(card.get("flags")) or any(
                bool(ch.get("flags")) for ch in (card.get("choices") or []) if isinstance(ch, dict)
            )
            if has_flags:
                badges.append("🚩")
            has_outcomes = bool(card.get("outcomes")) or any(
                bool(ch.get("outcomes")) for ch in (card.get("choices") or []) if isinstance(ch, dict)
            )
            if has_outcomes:
                badges.append("🔀")
            return (" ".join(badges) + " ") if badges else ""

        def _card_matches_search(self, card, query, type_filter):
            if type_filter != "All" and card.get("type") != type_filter:
                return False
            if not query:
                return True
            haystack = json.dumps(card, ensure_ascii=False).lower()
            return query in haystack

        def _refresh_tree(self, keep_selection=False):
            query = self.search_var.get().strip().lower() if hasattr(self, "search_var") else ""
            type_filter = self.type_filter_var.get() if hasattr(self, "type_filter_var") else "All"

            self.tree.delete(*self.tree.get_children())
            for set_id in self.deck.set_ids():
                cards = self.deck.cards_in(set_id)
                visible_cards = [c for c in cards if self._card_matches_search(c, query, type_filter)]
                if (query or type_filter != "All") and not visible_cards:
                    continue
                prefix = "📅 " if set_id == MANDATORY_SET else "📁 "
                set_node = self.tree.insert(
                    "", "end", iid="set:" + set_id,
                    text=f"{prefix}{set_id} ({len(visible_cards)})", open=True,
                )
                for card in visible_cards:
                    cid = card.get("id", "?")
                    short_type = card.get("type", "?")[:3]
                    badges = self._card_badges(set_id, card)
                    self.tree.insert(
                        set_node, "end", iid="card:" + cid,
                        text=f"  [{short_type}] {badges}{cid}",
                    )
            self.set_cb.configure(values=self.deck.set_ids())
            if keep_selection and self.current_id:
                try:
                    self.tree.selection_set("card:" + self.current_id)
                except Exception:
                    pass

        def _on_tree_select(self, _event):
            selection = self.tree.selection()
            if not selection:
                return
            iid = selection[0]
            if iid.startswith("card:"):
                picked_id = iid[5:]
                if picked_id != self.current_id:
                    self._commit_current()
                    self._load_card(picked_id)

        def _tree_press(self, event):
            iid = self.tree.identify_row(event.y)
            self._drag = {"card": iid[5:] if iid.startswith("card:") else None, "moved": False}

        def _tree_drag(self, _event):
            if self._drag.get("card"):
                self._drag["moved"] = True
                self.tree.configure(cursor="exchange")

        def _tree_drop(self, event):
            self.tree.configure(cursor="")
            source_card = self._drag.get("card")
            moved = self._drag.get("moved")
            self._drag = {"card": None, "moved": False}
            if not (source_card and moved):
                return
            target = self.tree.identify_row(event.y)
            if not target:
                return
            if target.startswith("set:"):
                target_set = target[4:]
            elif target.startswith("card:"):
                target_set, _ = self.deck.find_card(target[5:])
            else:
                return
            cur_set, _ = self.deck.find_card(source_card)
            if target_set and target_set != cur_set:
                self._commit_current()
                self.deck.move_card(source_card, target_set)
                self._push_undo()
                self._mark_dirty()
                self._refresh_tree()
                self._load_card(source_card)
                try:
                    self.tree.selection_set("card:" + source_card)
                except Exception:
                    pass

        # ---- set / card CRUD ----
        def _selected_set(self):
            selection = self.tree.selection()
            if selection:
                iid = selection[0]
                if iid.startswith("set:"):
                    return iid[4:]
                if iid.startswith("card:"):
                    sid, _ = self.deck.find_card(iid[5:])
                    return sid
            non_mandatory = [sid for sid in self.deck.set_ids() if sid != MANDATORY_SET]
            if non_mandatory:
                return non_mandatory[0]
            return self.deck.set_ids()[0] if self.deck.set_ids() else None

        def _new_set(self):
            name = _ask_string(self, "New Card Set", "Set name (use 'Mandatory' for week-scheduled cards):")
            if name:
                if self.deck.add_set(name):
                    self._push_undo()
                    self._mark_dirty()
                    self._refresh_tree()
                else:
                    messagebox.showinfo("Set", f"Set '{name}' already exists.")

        def _new_card(self, card_type="intel"):
            set_id = self._selected_set()
            if not set_id:
                self.deck.add_set("general")
                set_id = "general"
            self._commit_current()
            created = self.deck.add_card(set_id, card_type=card_type)
            self._push_undo()
            self._mark_dirty()
            self._refresh_tree()
            self._load_card(created["id"])
            try:
                self.tree.selection_set("card:" + created["id"])
                self.tree.see("card:" + created["id"])
            except Exception:
                pass

        def _dup_card(self):
            if not self.current_id:
                return
            self._commit_current()
            clone = self.deck.duplicate_card(self.current_id)
            if clone:
                self._push_undo()
                self._mark_dirty()
                self._refresh_tree()
                self._load_card(clone["id"])
                try:
                    self.tree.selection_set("card:" + clone["id"])
                    self.tree.see("card:" + clone["id"])
                except Exception:
                    pass

        def _move_selected_card(self, delta):
            if not self.current_id:
                return
            self._commit_current()
            if self.deck.reorder_card(self.current_id, delta):
                self._push_undo()
                self._mark_dirty()
                self._refresh_tree(keep_selection=True)

        def _del_selected(self):
            selection = self.tree.selection()
            if not selection:
                return
            iid = selection[0]
            if iid.startswith("card:"):
                cid = iid[5:]
                if messagebox.askyesno("Delete Card", f"Delete card '{cid}'?"):
                    self.deck.delete_card(cid)
                    self.current_id = None
                    self._push_undo()
                    self._mark_dirty()
                    self._refresh_tree()
            elif iid.startswith("set:"):
                sid = iid[4:]
                count = len(self.deck.cards_in(sid))
                if messagebox.askyesno("Delete Set", f"Delete set '{sid}' and all {count} card(s) inside it?"):
                    self.deck.delete_set(sid)
                    self.current_id = None
                    self._push_undo()
                    self._mark_dirty()
                    self._refresh_tree()

        # ---- file IO ----
        def _new_deck(self):
            if self.dirty and not messagebox.askyesno("Unsaved Changes", "Discard unsaved changes and create a new deck?"):
                return
            self.deck = Deck()
            self.deck.add_set(MANDATORY_SET)
            self.deck.add_set("general")
            self.current_id = None
            self.dirty = False
            self._undo_stack = [json.dumps(self.deck.data)]
            self._redo_stack.clear()
            self._refresh_tree()
            self._update_title()

        def _open_dialog(self):
            if self.dirty and not messagebox.askyesno("Unsaved Changes", "Discard unsaved changes and open another deck?"):
                return
            picked = filedialog.askopenfilename(title="Open deck.json", filetypes=[("JSON", "*.json"), ("All", "*.*")])
            if picked:
                self._open(picked)

        def _open(self, path):
            try:
                self.deck.load(path)
            except Exception as exc:
                messagebox.showerror("Open Failed", str(exc))
                return
            self.current_id = None
            self.dirty = False
            self._undo_stack = [json.dumps(self.deck.data)]
            self._redo_stack.clear()
            self._refresh_tree()
            first_ids = self.deck.all_card_ids()
            if first_ids:
                self._load_card(first_ids[0])
                try:
                    self.tree.selection_set("card:" + first_ids[0])
                except Exception:
                    pass
            update_config(last_deck=os.path.abspath(path))
            self._update_title()
            self._set_status(f"Opened {path} ({len(first_ids)} cards)")

        def _save(self):
            self._commit_current()
            if not self.deck.path:
                return self._save_as()
            try:
                self.deck.save()
                self.dirty = False
                self._update_title()
                self._refresh_tree(keep_selection=True)
                self._set_status(f"Saved {self.deck.path}")
            except Exception as exc:
                messagebox.showerror("Save Failed", str(exc))

        def _save_as(self):
            self._commit_current()
            picked = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("JSON", "*.json")])
            if picked:
                try:
                    self.deck.save(picked)
                    self.dirty = False
                    update_config(last_deck=os.path.abspath(picked))
                    self._update_title()
                    self._set_status(f"Saved {picked}")
                except Exception as exc:
                    messagebox.showerror("Save Failed", str(exc))

        # ---- Tools: Validation, Statistics, Flag Story Graph, Story Map ----
        def _validate(self):
            self._commit_current()
            issues = self.deck.validate()
            win = tk.Toplevel(self)
            win.title("Deck Validation")
            win.geometry("740x480")
            txt = tk.Text(win, wrap="word", padx=8, pady=8)
            txt.pack(fill="both", expand=True)
            if not issues:
                txt.insert("end", "✓ No problems found — all cards match Warroom's CardManager & Board schema.\n")
            else:
                errors = [msg for sev, msg in issues if sev == "error"]
                warns = [msg for sev, msg in issues if sev == "warn"]
                if errors:
                    txt.insert("end", f"ERRORS ({len(errors)}):\n")
                    for msg in errors:
                        txt.insert("end", f"  • {msg}\n")
                    txt.insert("end", "\n")
                if warns:
                    txt.insert("end", f"WARNINGS ({len(warns)}):\n")
                    for msg in warns:
                        txt.insert("end", f"  • {msg}\n")
            txt.config(state="disabled")

        def _statistics(self):
            self._commit_current()
            st = self.deck.stats()
            win = tk.Toplevel(self)
            win.title("Deck Statistics & Flag Registry")
            win.geometry("680x580")
            txt = tk.Text(win, wrap="word", font=("Courier", 10), padx=8, pady=8)
            txt.pack(fill="both", expand=True)

            tot = st["pool_totals"]
            weights = st["pool_weights"]
            txt.insert("end", "DRAW POOL BALANCE (non-Mandatory cards)\n")
            txt.insert("end", "  Turn cycle: week % 3 == 0 -> intel | 1 -> event | 2 -> decision\n")
            total_w = sum(weights.values()) or 1.0
            for idx, card_type in enumerate(CARD_TYPES):
                pct = 100.0 * weights[card_type] / total_w
                bar = "█" * int(pct / 4)
                txt.insert(
                    "end",
                    f"  w%{3}=={idx}  {card_type:<9} {tot[card_type]:>3} cards   weight {weights[card_type]:>6.1f} ({pct:5.1f}%)  {bar}\n",
                )

            txt.insert("end", f"\n  Gated by requires 🔒: {st['gated_count']}   With target_unit 🎯: {st['targeted_count']}"
                              f"   With branching outcomes 🔀: {st['outcomes_count']}\n")

            if st["mandatory_timeline"]:
                txt.insert("end", "\nMANDATORY TIMELINE\n")
                for wk, cid, ctype in st["mandatory_timeline"]:
                    txt.insert("end", f"  Week {wk:<3}  [{ctype:<8}]  {cid}\n")

            txt.insert("end", "\nPER SET\n")
            txt.insert("end", f"  {'set':<20}{'int':>5}{'evt':>5}{'dec':>5}{'all':>6}{'weight':>9}\n")
            for sid in self.deck.set_ids():
                row = st["per_set"].get(sid, {})
                ni, ne, nd = row.get("intel", 0), row.get("event", 0), row.get("decision", 0)
                wt_str = "—" if sid == MANDATORY_SET else f"{row.get('weight', 0.0):.1f}"
                txt.insert("end", f"  {sid:<20}{ni:>5}{ne:>5}{nd:>5}{(ni + ne + nd):>6}{wt_str:>9}\n")

            txt.insert("end", f"\nWORLD FLAGS ({len(st['world_flags'])}): " + (", ".join(st["world_flags"]) or "(none)") + "\n")
            txt.insert("end", f"UNIT TAGS   ({len(st['unit_tags'])}): " + (", ".join(st["unit_tags"]) or "(none)") + "\n")
            txt.insert("end", f"HEX TAGS    ({len(st['hex_tags'])}): " + (", ".join(st["hex_tags"]) or "(none)") + "\n")
            txt.config(state="disabled")

        def _story_map(self):
            self._commit_current()
            win = tk.Toplevel(self)
            win.title("Story Map (Flag & Tag Chains)")
            win.geometry("720x520")
            txt = tk.Text(win, wrap="none", font=("Courier", 10), padx=8, pady=8)
            txt.pack(fill="both", expand=True)
            for sid in self.deck.set_ids():
                txt.insert("end", f"[{sid}]\n")
                for card in self.deck.cards_in(sid):
                    cid = card.get("id", "?")
                    unlocks, _, blocks = self.deck.links_for_card(cid)
                    arrow = ("  ──▶  " + ", ".join(unlocks)) if unlocks else ""
                    block_str = ("  ─✕▶  " + ", ".join(blocks)) if blocks else ""
                    badges = self._card_badges(sid, card)
                    txt.insert("end", f"   {badges}{cid} [{card.get('type', '?')}]{arrow}{block_str}\n")
                txt.insert("end", "\n")
            txt.config(state="disabled")

        def _story_graph(self):
            """Interactive visual graph of card chains connected by world_flags, unit tags, and hex tags."""
            self._commit_current()
            win = tk.Toplevel(self)
            win.title("Story & Flag Graph")
            win.geometry("1120x740")

            bar = ttk.Frame(win, padding=4)
            bar.grid(row=0, column=0, columnspan=2, sticky="ew")
            ttk.Label(bar, text="View:").pack(side="left")
            filter_var = tk.StringVar(value="All storylines")
            filter_cb = ttk.Combobox(bar, textvariable=filter_var, width=30)
            filter_cb.pack(side="left", padx=4)

            show_blocks_var = tk.BooleanVar(value=True)
            ttk.Checkbutton(bar, text="Show !flag blocks", variable=show_blocks_var,
                            command=lambda: render()).pack(side="left", padx=6)

            link_mode = tk.BooleanVar(value=False)
            status_var = tk.StringVar(value="Drag nodes to arrange · Double-click to edit · Link mode wires a shared world_flag")
            ttk.Checkbutton(
                bar, text="Flag Link Mode", variable=link_mode,
                command=lambda: status_var.set(
                    "Link mode: click source card (sets flag), then target card (requires flag)."
                    if link_mode.get() else "Drag nodes to arrange · Double-click to edit"
                ),
            ).pack(side="left", padx=6)

            find_btn = ttk.Button(bar, text="Find Card… (Ctrl+F)")
            find_btn.pack(side="left", padx=4)
            ttk.Label(bar, textvariable=status_var, foreground="#666").pack(side="left", padx=8)

            canvas = tk.Canvas(win, background="white", highlightthickness=0)
            hbar = ttk.Scrollbar(win, orient="horizontal", command=canvas.xview)
            vbar = ttk.Scrollbar(win, orient="vertical", command=canvas.yview)
            canvas.configure(xscrollcommand=hbar.set, yscrollcommand=vbar.set)
            canvas.grid(row=1, column=0, sticky="nsew")
            vbar.grid(row=1, column=1, sticky="ns")
            hbar.grid(row=2, column=0, sticky="ew")
            win.rowconfigure(1, weight=1)
            win.columnconfigure(0, weight=1)

            type_colors = {"intel": "#B5D4F4", "event": "#FAC775", "decision": "#CECBF6"}
            edge_colors = {
                "flag": "#444444",
                "flag_aged": "#1f77b4",
                "flag_block": "#d62728",
                "unit_tag": "#2ca02c",
                "hex_tag": "#9467bd",
            }
            node_w, node_h = 184, 48
            positions = {}
            drag = {"node": None, "x": 0, "y": 0}
            state = {"src": None, "pinned": set()}
            shown = {"edges": [], "cards": {}, "card_set": {}, "comps": [], "opts": []}

            def node_at(event):
                item = canvas.find_closest(canvas.canvasx(event.x), canvas.canvasy(event.y))
                for tag in canvas.gettags(item):
                    if tag.startswith("n|"):
                        return tag[2:]
                return None

            def redraw_edges():
                canvas.delete("edge")
                pair_offsets = {}
                for src, dst, kind, label in shown["edges"]:
                    if src not in positions or dst not in positions:
                        continue
                    idx = pair_offsets.get((src, dst), 0)
                    pair_offsets[(src, dst)] = idx + 1
                    y_shift = (idx - 0.5) * 12 if idx > 0 else 0

                    sx, sy = positions[src]
                    dx, dy = positions[dst]
                    dash = (4, 3) if kind in ("flag_aged", "flag_block") else ()
                    color = edge_colors.get(kind, "#555")
                    canvas.create_line(
                        sx + node_w, sy + node_h / 2 + y_shift,
                        dx, dy + node_h / 2 + y_shift,
                        arrow="last", fill=color, dash=dash, width=1.5, tags=("edge",),
                    )
                    if label:
                        mx = (sx + node_w + dx) / 2
                        my = (sy + dy) / 2 + node_h / 2 + y_shift - 8
                        short_lbl = label if len(label) <= 24 else label[:23] + "…"
                        canvas.create_text(mx, my, text=short_lbl, font=("TkDefaultFont", 8),
                                           fill=color, tags=("edge",))
                canvas.tag_lower("edge")

            def wire_flag_link(source_id, target_id):
                _, src_card = self.deck.find_card(source_id)
                _, dst_card = self.deck.find_card(target_id)
                if not src_card or not dst_card:
                    return

                dlg = ModalDialog(self, f"Link '{source_id}' → '{target_id}' via World Flag", parent=win, width=440)
                ttk.Label(dlg.body, text="Flag name:").grid(row=0, column=0, sticky="e", padx=4, pady=4)
                flag_var = tk.StringVar(value=f"{source_id}_done")
                ttk.Combobox(dlg.body, textvariable=flag_var, values=self.deck.all_world_flags(), width=24).grid(row=0, column=1, sticky="ew", padx=4, pady=4)

                ttk.Label(dlg.body, text="Delay (:weeks):").grid(row=1, column=0, sticky="e", padx=4, pady=4)
                age_var = tk.StringVar(value="")
                ttk.Entry(dlg.body, textvariable=age_var, width=8).grid(row=1, column=1, sticky="w", padx=4, pady=4)

                choice_var = tk.StringVar(value="card")
                if src_card.get("type") == "decision" and src_card.get("choices"):
                    ttk.Label(dlg.body, text="Set flag on:").grid(row=2, column=0, sticky="e", padx=4, pady=4)
                    choice_opts = [f"Choice {idx + 1}: {ch.get('label', '')}" for idx, ch in enumerate(src_card["choices"])]
                    choice_opts.append("Card on-draw")
                    choice_var.set(choice_opts[0])
                    ttk.Combobox(dlg.body, textvariable=choice_var, values=choice_opts, state="readonly", width=26).grid(row=2, column=1, sticky="ew", padx=4, pady=4)

                dlg.body.columnconfigure(1, weight=1)

                def ok():
                    fname = flag_var.get().strip().lstrip("!")
                    if not fname:
                        return
                    dlg.result = (fname, parse_optional_int(age_var.get()), choice_var.get())
                    dlg.destroy()

                dlg._ok = ok
                dlg.add_buttons()
                picked = dlg.wait()
                if not picked:
                    return

                fname, min_age, where_choice = picked
                if src_card.get("type") == "decision" and where_choice.startswith("Choice "):
                    ch_num = int(where_choice.split(":")[0].replace("Choice ", "")) - 1
                    ch_flags = src_card["choices"][ch_num].setdefault("flags", [])
                    if fname not in ch_flags:
                        ch_flags.append(fname)
                else:
                    c_flags = src_card.setdefault("flags", [])
                    if fname not in c_flags:
                        c_flags.append(fname)

                req_token = f"{fname}:{min_age}" if (min_age and min_age > 0) else fname
                dst_reqs = dst_card.setdefault("requires", [])
                if req_token not in dst_reqs:
                    dst_reqs.append(req_token)

                self._push_undo()
                self._mark_dirty()
                self._refresh_tree(keep_selection=True)
                if self.current_id in (source_id, target_id):
                    self._load_card(self.current_id)

            def render():
                canvas.delete("all")
                positions.clear()
                cards = {}
                card_set = {}
                for sid, card in self.deck.iter_cards():
                    cid = card.get("id", "")
                    cards[cid] = card
                    card_set[cid] = sid

                edges = self.deck.compute_story_edges(include_blocks=show_blocks_var.get())
                linked = sorted(set([src for src, _, _, _ in edges] + [dst for _, dst, _, _ in edges]))
                orphans = sorted(set(cards.keys()) - set(linked))

                _, _, _, _, comps = layout_components(linked, edges, node_width=node_w)
                comp_names = []
                for idx, comp in enumerate(comps):
                    comp_names.append(f"Chain {idx + 1}: {comp[0]} ({len(comp)} cards)")
                opts = ["All storylines"] + comp_names + (["Unlinked cards"] if orphans else [])
                shown.update(cards=cards, card_set=card_set, comps=comps, opts=opts)
                filter_cb["values"] = opts
                selected_opt = filter_var.get()
                if selected_opt not in opts:
                    selected_opt = "All storylines"
                    filter_var.set(selected_opt)

                if selected_opt == "Unlinked cards":
                    show_nodes, show_orphans = set(), orphans
                elif selected_opt == "All storylines":
                    show_nodes, show_orphans = set(linked), orphans
                else:
                    show_nodes, show_orphans = set(comps[opts.index(selected_opt) - 1]), []

                show_nodes |= (state["pinned"] & set(cards.keys()))
                show_orphans = [cid for cid in show_orphans if cid not in show_nodes]
                visible_edges = [edge for edge in edges if edge[0] in show_nodes and edge[1] in show_nodes]
                shown["edges"] = visible_edges

                laid_pos, labels, seps, graph_w, _ = layout_components(sorted(show_nodes), visible_edges, node_width=node_w)
                positions.update(laid_pos)

                band_top = (max((coords[1] for coords in positions.values()), default=40) + 130) if positions else 70
                if show_orphans:
                    labels = list(labels) + [(band_top - 26, "standalone cards (not yet linked by flags/tags)", "")]
                    per_row = 5
                    for idx, cid in enumerate(show_orphans):
                        positions[cid] = [40 + (idx % per_row) * 240, band_top + (idx // per_row) * 88]

                # Legend
                canvas.create_line(16, 20, 46, 20, fill="#444", arrow="last", width=1.5)
                canvas.create_text(52, 20, text="flag", anchor="w", font=("TkDefaultFont", 8))
                canvas.create_line(92, 20, 122, 20, fill="#1f77b4", arrow="last", dash=(4, 3), width=1.5)
                canvas.create_text(128, 20, text="flag:weeks", anchor="w", font=("TkDefaultFont", 8))
                canvas.create_line(204, 20, 234, 20, fill="#d62728", arrow="last", dash=(4, 3), width=1.5)
                canvas.create_text(240, 20, text="!flag block", anchor="w", font=("TkDefaultFont", 8))
                canvas.create_line(316, 20, 346, 20, fill="#2ca02c", arrow="last", width=1.5)
                canvas.create_text(352, 20, text="unit tag", anchor="w", font=("TkDefaultFont", 8))
                canvas.create_line(412, 20, 442, 20, fill="#9467bd", arrow="last", width=1.5)
                canvas.create_text(448, 20, text="hex tag", anchor="w", font=("TkDefaultFont", 8))

                for ly, ltext, _ in labels:
                    canvas.create_text(14, ly, text=ltext, anchor="w", font=("TkDefaultFont", 9, "bold"), fill="#888", tags=("sep",))
                for sy in seps:
                    canvas.create_line(8, sy, graph_w, sy, fill="#e4e4e4", dash=(2, 4), tags=("sep",))

                for cid, (nx, ny) in positions.items():
                    card = cards.get(cid, {})
                    sid = card_set.get(cid, "")
                    tag = "n|" + cid
                    is_hot = (state["src"] == cid)
                    canvas.create_rectangle(
                        nx, ny, nx + node_w, ny + node_h,
                        fill=type_colors.get(card.get("type", ""), "#D3D1C7"),
                        outline="#d62728" if is_hot else "#555",
                        width=2 if is_hot else 1,
                        tags=(tag, "node"),
                    )
                    canvas.create_text(nx + node_w / 2, ny + 15, text=cid, width=node_w - 12,
                                       font=("TkDefaultFont", 8, "bold"), fill="#1a1a1a", tags=(tag, "node"))
                    sub = f"{card.get('type', '')} · {sid}"
                    if sid == MANDATORY_SET and "week" in card:
                        sub = f"Mandatory w{card['week']} · {card.get('type', '')}"
                    canvas.create_text(nx + node_w / 2, ny + 34, text=sub,
                                       font=("TkDefaultFont", 7), fill="#444", tags=(tag, "node"))

                redraw_edges()
                canvas.tag_lower("sep")
                canvas.configure(scrollregion=canvas.bbox("all"))

            def on_press(event):
                picked = node_at(event)
                if link_mode.get():
                    if not picked:
                        return
                    if state["src"] is None:
                        state["src"] = picked
                        status_var.set(f"Source: {picked} — now click target card to require its flag")
                        render()
                    else:
                        if picked != state["src"]:
                            wire_flag_link(state["src"], picked)
                        state["src"] = None
                        render()
                    return
                drag["node"] = picked
                drag["x"] = canvas.canvasx(event.x)
                drag["y"] = canvas.canvasy(event.y)

            def on_motion(event):
                if link_mode.get() or not drag["node"] or drag["node"] not in positions:
                    return
                cx, cy = canvas.canvasx(event.x), canvas.canvasy(event.y)
                dx, dy = cx - drag["x"], cy - drag["y"]
                canvas.move("n|" + drag["node"], dx, dy)
                positions[drag["node"]][0] += dx
                positions[drag["node"]][1] += dy
                drag["x"], drag["y"] = cx, cy
                redraw_edges()

            def on_double(event):
                if link_mode.get():
                    return
                picked = node_at(event)
                if picked:
                    self._commit_current()
                    self._load_card(picked)
                    try:
                        self.tree.selection_set("card:" + picked)
                        self.tree.see("card:" + picked)
                    except Exception:
                        pass
                    self.lift()

            def find_card(_event=None):
                pick = SearchPicker(self, "Find Card", list(shown["cards"].keys()), parent=win).result
                if pick:
                    state["pinned"].add(pick)
                    render()
                    if pick in positions:
                        px, py = positions[pick]
                        bbox = canvas.bbox("all") or (0, 0, 1, 1)
                        bw = max(1, bbox[2] - bbox[0])
                        bh = max(1, bbox[3] - bbox[1])
                        canvas.xview_moveto(max(0.0, (px - 300 - bbox[0]) / bw))
                        canvas.yview_moveto(max(0.0, (py - 200 - bbox[1]) / bh))
                        ring = canvas.create_rectangle(px - 5, py - 5, px + node_w + 5, py + node_h + 5, outline="#d62728", width=3)
                        canvas.after(1400, lambda: canvas.delete(ring))

            find_btn.configure(command=find_card)
            win.bind("<Control-f>", find_card)
            canvas.bind("<Button-1>", on_press)
            canvas.bind("<B1-Motion>", on_motion)
            canvas.bind("<Double-Button-1>", on_double)
            filter_cb.bind("<<ComboboxSelected>>", lambda _event: (state["pinned"].clear(), render()))
            render()

        # ---- misc ----
        def _set_status(self, message):
            self.status.config(text=message)

        def _on_close(self):
            self._commit_current()
            if self.dirty:
                answer = messagebox.askyesnocancel("Unsaved Changes", "Save changes to deck.json before closing?")
                if answer is None:
                    return
                if answer is True:
                    self._save()
                    if self.dirty:
                        return
            self.destroy()


    def _ask_string(parent, title, prompt):
        dlg = ModalDialog(parent, title, width=380)
        var = tk.StringVar()
        ttk.Label(dlg.body, text=prompt).pack(anchor="w", pady=(0, 4))
        entry = ttk.Entry(dlg.body, textvariable=var, width=38)
        entry.pack(fill="x")
        entry.focus_set()

        def ok():
            dlg.result = var.get().strip()
            dlg.destroy()

        entry.bind("<Return>", lambda _event: ok())
        dlg._ok = ok
        dlg.add_buttons()
        return dlg.wait()


def main():
    if not HAVE_TK:
        sys.stderr.write(
            "Error: Python's tkinter module is not installed on this machine.\n"
            "On Ubuntu/Debian, install it with:\n"
            "    sudo apt install python3-tk\n"
        )
        sys.exit(1)
    start_path = sys.argv[1] if len(sys.argv) > 1 else None
    CardForgeApp(start_path).mainloop()


if __name__ == "__main__":
    main()
