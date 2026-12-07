import threading
import difflib
import json
import re
import os
import sys
from dataclasses import asdict, dataclass, field
from typing import Annotated, Literal

import ollama
from pydantic import BaseModel, Field, StringConstraints, create_model

from backend import db
from backend.army import CATALOG, POINTS_FORMATS, UNIT_CATEGORIES, Army, can_be_warlord, is_allied, unit_category
from backend.validator import validate

MODEL = os.getenv("SERVITOR_MODEL", "qwen3:8b")
#Models offered in the chat's AI settings
MODEL_CHOICES = tuple(dict.fromkeys(("qwen3:8b", "qwen3:14b", "gemma3:12b", MODEL)))  #Keeps SERVITOR_MODEL listed
MAX_ATTEMPTS = 4          #First draft plus up to three repairs
CANDIDATE_UNITS = 20      #Retrieved datasheets offered to the LLM
MIN_CHARACTERS = 4        #Make sure the candidates include enough Warlord options (non-allied CHARACTERs)
SNIPPET_WORDS = 90        #Datasheet text shown per candidate
MAX_REPLY_TOKENS = 2048   #Num_predict caps a reply, preventing model from adding JSON entries forever
OPTIONS = {"temperature": 0, "num_ctx": 8192, "num_predict": MAX_REPLY_TOKENS}

FACTIONS = sorted({unit.faction for unit in CATALOG.values()})
DEFAULT_POINTS = 1000  #Used when neither the request nor the caller gives a battle size

_client = ollama.Client(timeout=300)


@dataclass(frozen=True)
class ModelSettings:
    #Keep each tab's choice of Ollama model separate.
    model: str = MODEL


def _small_local_model(settings):
    #Use a smaller workload for the CPU-friendly model selected on the laptop.
    return bool(settings and settings.model in {"qwen3:0.6b", "qwen3:1.7b"})

class ServitorError(RuntimeError):
    """The LLM could not be reached or returned something unusable."""

# Every list and string the LLM writes has a maximum size. Ollama enforces the schema while generating, so a model
# that starts repeating itself (qwen3:14b invented an endless owned_models list for "make me a 1k army") has to
# close the JSON instead of running into MAX_REPLY_TOKENS.
def _text(max_chars):
    return Annotated[str, StringConstraints(max_length=max_chars)]


class Preferences(BaseModel):
    faction: Literal[tuple(FACTIONS) + ("unspecified",)] = Field(
        description="Army faction the player asked for, or 'unspecified' if they did not name one")
    points_limit: Literal[tuple(POINTS_FORMATS) + ("unspecified",)] = Field(
        description="Battle size in points, or 'unspecified' if the player did not give one")
    play_style: _text(200) = Field(description="How the player wants the army to play, keeping any unit types, "
                                        "themes or tactics they mention (e.g. 'big daemon engines, melee')")
    owned_models: list[_text(60)] = Field(max_length=8,
                                          description="Units the player says they own or want to include")

@dataclass
class Pick:
    unit_id: str
    name: str
    count: int
    points: int
    reason: str
    source: str


@dataclass
class ServitorResult:
    request: str
    preferences: dict
    picks: list[Pick]
    summary: str
    total_points: int
    is_legal: bool
    errors: list[str]
    warnings: list[str]
    attempts: int
    attempt_errors: list[list[str]] = field(default_factory=list)  #Validator errors per draft, for evaluation
    auto_fixed: bool = False  #True if no draft was legal and _auto_fix trimmed the last one
    candidates: list[str] = field(default_factory=list)  #rRetrieved unit ids, kept for retrieval evaluation

    @property
    def units(self):
        """{unit_id: copies}, the format Army uses."""
        return {pick.unit_id: pick.count for pick in self.picks}

    def to_army(self):
        """Build an Army for the builder panel; only valid for legal results."""
        army = Army(points_limit=self.preferences["points_limit"])
        for pick in self.picks:
            army.add_unit(pick.unit_id, pick.count)
        return army

    def to_json(self):
        return json.dumps(asdict(self), indent=2)

class ServitorCancelled(Exception):
    """Player pressed stop."""

def _chat(messages, schema, settings=None, cancel:threading.Event | None = None):
    """Send messages to the LLM and parse its reply into schema (a pydantic model)."""
    settings = settings or ModelSettings()
    options = {**OPTIONS, "num_ctx": 8192} if _small_local_model(settings) else OPTIONS
    parts, done_reason = [], None
    try:
        stream = _client.chat(model=settings.model, messages=messages, format=schema.model_json_schema(),
                                options=options, think=False, stream=True)
        for chunk in stream:
            if cancel and cancel.is_set():
                stream.close()
                raise ServitorCancelled
            parts.append(chunk.message.content or "")
            done_reason = chunk.done_reason or done_reason
    except ServitorCancelled:
        raise
    except Exception:
        raise ServitorError(f"The AI request to Ollama failed. Check that Ollama is running and that "
                            f"'{settings.model}' has been pulled.") from None
    if done_reason == "length":
        raise ServitorError(f"The model's reply passed {MAX_REPLY_TOKENS} tokens and was cut off; it probably started "
                            "repeating itself. Try again, or choose a larger model in AI settings.")
    try:
        return schema.model_validate_json("".join(parts))
    except ValueError as error:
        raise ServitorError(f"The LLM returned invalid JSON: {error}") from error

# 1. extract

# "1k", "2k pts", "1,000 points", "2000pts", "1.5k": a number followed by k or a points word
_POINTS_IN_TEXT = re.compile(r"\b(\d{1,2}(?:\.\d+)?)\s*k\b|\b(\d{1,2},?\d{3})\s*-?\s*(?:pts?|points?)?\b", re.I)


def points_from_request(request: str) -> int | None:
    """Battle size the request names, read by code because the LLM often misses "1k" or "1000 points"."""
    for kilo, plain in _POINTS_IN_TEXT.findall(request):
        points = round(float(kilo) * 1000) if kilo else int(plain.replace(",", ""))
        if points in POINTS_FORMATS:
            return points
    named = [points for points, name in POINTS_FORMATS.items() if name.lower() in request.lower()]
    return named[0] if named else None


def extract_preferences(request: str, settings=None, cancel=None) -> Preferences:
    return _chat([
        {"role": "system", "content":
            "You read Warhammer 40,000 army requests and extract the player's preferences as JSON. "
            f"Factions available: {', '.join(FACTIONS)}. Battle sizes: "
            + ", ".join(f"{points} ({name})" for points, name in POINTS_FORMATS.items())
            + ". If the player gives no points or battle size, set points_limit to 'unspecified'. "
            "Only list owned_models the player actually names."},
        {"role": "user", "content": request},
    ], Preferences, settings, cancel)


def guess_faction(play_style: str) -> str:
    """Pick the faction whose datasheets are closest to the play style (used when the player names none)."""
    hits = db.search(play_style, kinds=["datasheet"], limit=30)
    votes = {}
    for rank, hit in enumerate(hits):
        if hit["faction"] in FACTIONS:
            votes[hit["faction"]] = votes.get(hit["faction"], 0) + 1 / (rank + 1)
    return max(votes, key=votes.get) if votes else FACTIONS[0]


# 2. retrieve

def _mentioned(name: str, request: str) -> bool:
    """True if a word of the name (4+ letters, e.g. 'Berzerkers' in 'Khorne Berzerkers') appears in the request."""
    words = re.findall(r"[a-z]{4,}", name.lower())
    return any(word in request.lower() for word in words)


def match_owned(names: list[str], faction: str) -> list[str]:
    """Map the player's free-text model names to catalog ids in their faction."""
    by_name = {}
    for unit in CATALOG.values():
        if unit.faction == faction:
            by_name.setdefault(unit.name.lower(), unit.id)
    ids = []
    for name in names:
        match = difflib.get_close_matches(name.lower(), by_name, n=1, cutoff=0.6)
        if match:
            ids.append(by_name[match[0]])
    return ids

def retrieve_candidates(query: str, faction: str, owned_ids: list[str], limit=CANDIDATE_UNITS) -> dict[str, dict]:
    """Return {unit_id: best matching datasheet chunk}, owned models first, then the datasheets closest to query."""
    candidates = {}

    def add(hits, only_characters=False, limit=None):
        for hit in hits:
            if limit is not None and len(candidates) >= limit:
                return
            unit_id = hit["unit_id"]
            if unit_id not in CATALOG or unit_id in candidates:
                continue
            if only_characters and not can_be_warlord(CATALOG[unit_id]):
                continue
            candidates[unit_id] = hit

    for unit_id in owned_ids:
        candidates[unit_id] = _best_chunk(unit_id, query)
    add(db.search(query, faction=faction, kinds=["datasheet"], limit=limit * 3),
        limit=limit + len(owned_ids))
    characters = sum(can_be_warlord(CATALOG[unit_id]) for unit_id in candidates)
    if characters < MIN_CHARACTERS:
        add(db.search(f"{query} leader character warlord", faction=faction,
                      kinds=["datasheet"], limit=60),
            only_characters=True, limit=len(candidates) + MIN_CHARACTERS - characters)
    return candidates

def _best_chunk(unit_id, query):
    """The datasheet chunk of unit_id closest to query (owned units may not be in the top search hits)."""
    rows = db.connect().execute("SELECT * FROM chunks WHERE unit_id = ? AND kind = 'datasheet'", (unit_id,)).fetchall()
    if not rows:
        return {"unit_id": unit_id, "text": "", "source": "", "name": CATALOG[unit_id].name}
    query_vector = db.embedding_model().encode(query, normalize_embeddings=True)
    texts = db.embedding_model().encode([row["text"] for row in rows], normalize_embeddings=True)
    return dict(rows[int((texts @ query_vector).argmax())])


def retrieve_detachments(play_style: str, faction: str, limit=3):
    return db.search(play_style, faction=faction, kinds=["detachment"], limit=limit)

# 3. draft, 4. validate, 5. repair

def _draft_schema(candidate_ids):
    entry = create_model("Entry",
                         unit_id=(Literal[tuple(candidate_ids)], ...),
                         count=(int, Field(ge=1, le=6, description="copies of this unit")),
                         reason=(_text(500), Field(description="why this unit fits the request, citing its datasheet")))
    return create_model("Draft", units=(list[entry], Field(max_length=25)),
                        summary=(_text(800), Field(description="two or three sentences on how the army plays; "
                                                         "do not state point totals")))


def _candidate_block(candidates, points_limit, snippet_words=SNIPPET_WORDS):
    army = Army(points_limit=points_limit)
    lines = []
    for unit_id, chunk in candidates.items():
        unit = CATALOG[unit_id]
        keywords = ", ".join(sorted(unit.keywords))
        allied = " | ALLIED (cannot be Warlord)" if is_allied(unit) else ""
        snippet = " ".join(chunk["text"].split()[:snippet_words])
        lines.append(f"- id: {unit_id} | {unit.name} | {unit.points} pts each | max {army.unit_limit(unit)} "
                     f"copies | keywords: {keywords}{allied}\n  datasheet: {snippet}")
    return "\n".join(lines)

def _system_prompt(faction, points_limit, candidates, detachments, snippet_words=SNIPPET_WORDS):
    detachment_text = "\n".join(f"- {chunk['name']}: {' '.join(chunk['text'].split()[:80])}"
                                for chunk in detachments) or "(none retrieved)"
    return (
        "You are the Servitor, a Warhammer 40,000 army planner. Build one army list as JSON.\n"
        "Rules you must follow:\n"
        f"- Use only {faction} units, chosen by id from CANDIDATES. Never invent units.\n"
        f"- Total points (points each x count, summed) must not exceed {points_limit}; aim for "
        f"{int(points_limit * 0.9)}-{points_limit}.\n"
        "- Do not exceed a unit's 'max copies'. List each unit id once and use count for copies.\n"
        "- Include at least one CHARACTER unit that is not marked ALLIED, to be the Warlord.\n"
        "- Each reason must be grounded in that unit's datasheet text or keywords below; do not invent abilities.\n\n"
        f"CANDIDATES:\n{_candidate_block(candidates, points_limit, snippet_words)}\n\n"
        f"DETACHMENTS that may suit the request:\n{detachment_text}"
    )

def _draft_loop(messages, schema, points_limit, faction, candidate_ids, settings=None, cancel=None):
    """Draft, validate and repair (or fill unspent points) until the list is legal and near the points limit.

    Returns (draft, units, validation, errors per attempt, auto_fixed) for the best legal draft, i.e. the one that
    spends the most points. If no draft was legal, the last one is trimmed in code and auto_fixed is True."""
    history, best, last = [], None, None
    max_attempts = 2 if _small_local_model(settings) else MAX_ATTEMPTS
    for attempt in range(1, max_attempts + 1):
        if cancel and cancel.is_set():
            raise ServitorCancelled
        draft = _chat(messages, schema, settings, cancel)
        units = {}
        for entry in draft.units:  # merge repeated ids instead of letting the later one win
            units[entry.unit_id] = units.get(entry.unit_id, 0) + entry.count
        result = validate(units, points_limit, faction)
        history.append(result.errors)
        last = (draft, units, result)
        if result.is_legal and (best is None or result.total_points > best[2].total_points):
            best = last
        if (result.is_legal and not result.warnings) or attempt == max_attempts:
            break
        feedback = (_repair_prompt(units, result, points_limit, candidate_ids) if result.errors
                    else _fill_prompt(units, result, points_limit, candidate_ids))
        messages = messages + [{"role": "assistant", "content": draft.model_dump_json()},
                               {"role": "user", "content": feedback}]
    if best:
        return *best, history, False
    draft, units, _ = last
    units = _auto_fix(units, points_limit, faction, candidate_ids)
    return draft, units, validate(units, points_limit, faction), history, True


def _cost_lines(units):
    # the draft schema only allows catalog ids, so every unit_id here is in CATALOG
    costs = sorted(((CATALOG[unit_id], count) for unit_id, count in units.items()),
                   key=lambda item: -item[0].points * item[1])
    return "\n".join(f"- {unit.name} ({unit.id}): {count} x {unit.points} = {count * unit.points} pts"
                     for unit, count in costs)


def _repair_prompt(units, result, points_limit, candidate_ids=()):
    """Validator feedback plus the arithmetic small models get wrong: per-unit costs and how much to cut."""
    over = result.total_points - points_limit
    budget = (f"You must remove at least {over} points, for example by dropping or reducing the most expensive "
              f"units listed first.\n" if over > 0 else "")
    warlords = ""
    if any("Warlord" in error for error in result.errors):  # name the fix: small models keep the allied CHARACTER
        options = [CATALOG[unit_id] for unit_id in candidate_ids if can_be_warlord(CATALOG[unit_id])]
        warlords = ("Candidates that can be the Warlord (add one):\n"
                    + "\n".join(f"- {unit.name} ({unit.id}): {unit.points} pts" for unit in options) + "\n")
    return ("The rules validator rejected this list.\nErrors:\n" + "\n".join(f"- {error}" for error in result.errors)
            + f"\nCosts (total {result.total_points}/{points_limit}):\n{_cost_lines(units)}\n{budget}{warlords}"
            + "Return a corrected full list that fixes every error. Keep the units that were fine.")


def _fill_prompt(units, result, points_limit, candidate_ids):
    """The list is legal but leaves points unspent: say how many and which candidates still fit."""
    left = points_limit - result.total_points
    army = Army(points_limit=points_limit, units=dict(units))
    fits = [CATALOG[unit_id] for unit_id in candidate_ids
            if CATALOG[unit_id].points <= left and army.copies_named(CATALOG[unit_id].name)
            < army.unit_limit(CATALOG[unit_id])]
    options = "\n".join(f"- {unit.name} ({unit.id}): {unit.points} pts" for unit in fits) or "- none"
    return (f"This list is legal but costs {result.total_points}/{points_limit}, leaving {left} points unspent.\n"
            f"Costs:\n{_cost_lines(units)}\nCandidates that still fit in {left} points:\n{options}\n"
            f"Return the full list with units added that suit the request, without exceeding {points_limit} points.")


def _auto_fix(units, points_limit, faction, candidate_ids):
    """Last resort when every draft was illegal: rebuild the list copy by copy, skipping whatever breaks a rule."""
    order = [unit_id for unit_id in units if CATALOG[unit_id].faction == faction]
    characters = [unit_id for unit_id in order if can_be_warlord(CATALOG[unit_id])]
    if not characters:  # no Warlord option in the draft: take the cheapest candidate that can be one
        options = [unit_id for unit_id in candidate_ids if can_be_warlord(CATALOG[unit_id])
                   and CATALOG[unit_id].faction == faction]
        characters = [min(options, key=lambda unit_id: CATALOG[unit_id].points)] if options else []
    army = Army(points_limit=points_limit)
    for unit_id in characters[:1] + [unit_id for unit_id in order if unit_id not in characters[:1]]:
        for _ in range(units.get(unit_id, 1)):
            try:
                army.add_unit(unit_id)
            except ValueError:
                break
    return army.units


def _result(request, preferences, draft, units, validation, history, auto_fixed, candidates):
    reasons = {}
    for entry in draft.units:
        reasons.setdefault(entry.unit_id, entry.reason)
    picks = [Pick(unit_id, CATALOG[unit_id].name, count, CATALOG[unit_id].points * count,
                  reasons.get(unit_id, "Added by the rules validator to make the list legal."),
                  candidates.get(unit_id, {}).get("source", ""))
             for unit_id, count in units.items() if unit_id in CATALOG]
    return ServitorResult(request, preferences, picks, draft.summary, validation.total_points, validation.is_legal,
                          validation.errors, validation.warnings, len(history), history, auto_fixed,
                          list(candidates))



def build_list(request: str, use_rag: bool = True, settings=None, cancel=None,
               default_points: int = DEFAULT_POINTS) -> ServitorResult:
    """Build an army from a free-text request. use_rag=False is the evaluation baseline: the LLM sees the whole
    faction roster by name, points and keywords, but no retrieved datasheet text. default_points is the battle size
    used when the request names none (the chat panel passes the selected points tab)."""
    if default_points not in POINTS_FORMATS:
        raise ValueError(f"default_points must be one of {sorted(POINTS_FORMATS)}, not {default_points}.")
    preferences = extract_preferences(request, settings, cancel)
    # points named in the request win over the LLM's reading of them, which wins over the selected battle size
    points = points_from_request(request)
    if points is None:
        points = preferences.points_limit if preferences.points_limit in POINTS_FORMATS else default_points
    preferences = preferences.model_copy(update={"points_limit": points})
    faction = (preferences.faction if preferences.faction in FACTIONS
               else guess_faction(f"{preferences.play_style}. {request}"))
    # the LLM sometimes invents owned models for vague requests, so keep only names the request actually mentions
    owned_ids = match_owned([name for name in preferences.owned_models if _mentioned(name, request)], faction)
    if use_rag:
        #Stracted play style can drop details ("big daemons"), so search with the request as well
        query = f"{preferences.play_style}. {request}"
        candidates = retrieve_candidates(query, faction, owned_ids, limit=10 if _small_local_model(settings) else CANDIDATE_UNITS)
        detachments = retrieve_detachments(query, faction)
    else:
        candidates = {unit.id: {"unit_id": unit.id, "text": "", "source": ""}
                      for unit in CATALOG.values() if unit.faction == faction}
        detachments = []
    prefs = {**preferences.model_dump(), "faction": faction}
    owned_note = ("\nThe player owns these units; include them if they fit: "
                  + ", ".join(CATALOG[unit_id].name for unit_id in owned_ids)) if owned_ids else ""
    messages = [
        {"role": "system", "content": _system_prompt(faction, preferences.points_limit, candidates, detachments,
                                                       45 if _small_local_model(settings) else SNIPPET_WORDS)},
        {"role": "user", "content": f"Request: {request}\nPreferences: {json.dumps(prefs)}{owned_note}"},
    ]
    draft, units, validation, history, auto_fixed = _draft_loop(
        messages, _draft_schema(list(candidates)), preferences.points_limit, faction, list(candidates), settings, cancel)
    return _result(request, prefs, draft, units, validation, history, auto_fixed, candidates)



def improve_list(units: dict[str, int], points_limit: int, request: str = "", settings=None,
                 cancel=None) -> ServitorResult:
    """Fix or improve an existing list (also used to evaluate error correction on deliberately illegal lists)."""
    known = [unit_id for unit_id in units if unit_id in CATALOG]
    if not known:
        raise ServitorError("The list has no known units to work from.")
    faction = CATALOG[known[0]].faction
    play_style = request or " ".join(CATALOG[unit_id].name for unit_id in known)
    # built by code from the current army, so the size limits meant for LLM output don't apply
    preferences = Preferences.model_construct(faction=faction, points_limit=points_limit, play_style=play_style,
                                              owned_models=[CATALOG[unit_id].name for unit_id in known])
    candidates = retrieve_candidates(play_style, faction, [unit_id for unit_id in known
                                                            if CATALOG[unit_id].faction == faction],
                                     limit=10 if _small_local_model(settings) else CANDIDATE_UNITS)
    validation = validate(units, points_limit, faction)
    problems = "\n".join(f"- {error}" for error in validation.errors + validation.warnings) or "- none"
    current = "\n".join(f"- {unit_id} x{count}" for unit_id, count in units.items())
    messages = [
        {"role": "system", "content": _system_prompt(faction, points_limit, candidates,
                                                     retrieve_detachments(play_style, faction),
                                                     45 if _small_local_model(settings) else SNIPPET_WORDS)},
        {"role": "user", "content": f"Current list:\n{current}\nValidator findings:\n{problems}\n"
                                    f"Player request: {request or 'make this list legal and effective'}\n"
                                    "Return the improved full list, changing as little as needed."},
    ]
    draft, merged, validation, history, auto_fixed = _draft_loop(
        messages, _draft_schema(list(candidates)), points_limit, faction, list(candidates), settings, cancel)
    return _result(request, preferences.model_dump(), draft, merged, validation, history, auto_fixed, candidates)

#Review an existing army

REVIEW_CANDIDATES = 12    #Units outside the army offered as additions or swaps
REVIEW_KEYWORDS = ("CHARACTER", "INFANTRY", "VEHICLE", "MONSTER", "MOUNTED", "FLY", "TRANSPORT", "DAEMON")


@dataclass
class Change:
    action: str  #"Add" or "remove"
    unit_id: str
    name: str
    count: int
    points: int  #Points added (positive) or removed (negative)
    reason: str


@dataclass
class ReviewResult:
    request: str
    faction: str
    points_limit: int
    rating: int
    verdict: str
    strengths: list[str]
    weaknesses: list[str]
    changes: list[Change]
    current_total: int
    current_errors: list[str]
    proposed_units: dict[str, int] | None  #The army after the changes; None if they could not be made legal
    proposed_total: int
    attempts: int
    attempt_errors: list[list[str]] = field(default_factory=list)  #Validator errors per draft of the changes
    changes_rejected: bool = False  #LLM suggested changes but none of its drafts made a legal army

    @property
    def has_changes(self):
        return self.proposed_units is not None and bool(self.changes)


def _review_schema(candidate_ids):
    change = create_model("Change",
                          action=(Literal["add", "remove"], ...),
                          unit_id=(Literal[tuple(candidate_ids)], ...),
                          count=(int, Field(ge=1, le=3, description="copies to add or remove")),
                          reason=(_text(400), Field(description="why, citing the unit's datasheet or the army facts")))
    return create_model(
        "Review",
        rating=(int, Field(ge=1, le=10, description="how good the current army is for the player's goal, 1-10")),
        verdict=(_text(800), Field(description="two or three sentences judging the army; do not state point totals")),
        strengths=(list[_text(400)], Field(max_length=4, description="up to 4 strengths, each grounded in a datasheet or fact")),
        weaknesses=(list[_text(400)], Field(max_length=4, description="up to 4 weaknesses or gaps, each grounded in a datasheet or fact")),
        changes=(list[change], Field(max_length=4, description="up to 4 changes that would most improve the army; "
                                                 "empty if it is already strong")))


def _army_facts(units, points_limit, faction, validation):
    """What code can compute exactly, so the LLM judges instead of counting."""
    lines = [f"ARMY: {faction}, {validation.total_points}/{points_limit} pts ({POINTS_FORMATS[points_limit]})"]
    sections = {category: 0 for category in UNIT_CATEGORIES}
    keywords = {keyword: 0 for keyword in REVIEW_KEYWORDS}
    for unit_id, count in units.items():
        unit = CATALOG[unit_id]
        sections[unit_category(unit)] += unit.points * count
        for keyword in REVIEW_KEYWORDS:
            keywords[keyword] += count * (keyword in unit.keywords)
        lines.append(f"- {count} x {unit.name} ({unit_id}): {unit.points * count} pts [{unit_category(unit)}]")
    lines.append("Points by section: " + ", ".join(f"{category} {points}" for category, points in sections.items()))
    lines.append("Units by keyword: " + ", ".join(f"{keyword} {n}" for keyword, n in keywords.items()))
    warlords = sorted({CATALOG[unit_id].name for unit_id in units if can_be_warlord(CATALOG[unit_id])})
    lines.append(f"Possible Warlords: {', '.join(warlords) or 'none'}")
    lines.append("Rules validator: " + ("legal" if validation.is_legal else "ILLEGAL")
                 + "".join(f"\n- {problem}" for problem in validation.errors + validation.warnings))
    return "\n".join(lines)


def _apply_changes(units, changes):
    proposed = dict(units)
    for change in changes:
        if change.action == "add":
            proposed[change.unit_id] = proposed.get(change.unit_id, 0) + change.count
        elif change.unit_id in proposed:
            proposed[change.unit_id] -= change.count
            if proposed[change.unit_id] <= 0:
                del proposed[change.unit_id]
    return proposed


def review_list(units: dict[str, int], points_limit: int, request: str = "", settings=None,
                cancel=None) -> ReviewResult:
    """Judge an existing army in natural language and propose legal changes (applied only if the player accepts)."""
    known = {unit_id: count for unit_id, count in units.items() if unit_id in CATALOG}
    if not known:
        raise ServitorError("There is no army to review yet; add some units first.")
    faction = CATALOG[next(iter(known))].faction
    validation = validate(known, points_limit, faction)
    query = request or "strengths and weaknesses of " + ", ".join(CATALOG[unit_id].name for unit_id in known)
    #Army's own units come first (with their most relevant datasheet text), then possible additions
    candidates = retrieve_candidates(query, faction, list(known),
                                     limit=6 if _small_local_model(settings) else REVIEW_CANDIDATES)
    snippet_words = 45 if _small_local_model(settings) else SNIPPET_WORDS
    messages = [
        {"role": "system", "content":
            "You are the Servitor, a Warhammer 40,000 army advisor. Judge the player's ARMY honestly and suggest "
            "the few changes that would improve it most, as JSON.\n"
            "- Ground every strength, weakness and reason in the datasheet text, keywords or ARMY facts below; "
            "do not invent abilities.\n"
            "- If the rules validator found errors, your changes must fix them.\n"
            f"- Unspent points are wasted: if the army is well under {points_limit} points, use your changes to add "
            "units that suit the player's goal.\n"
            f"- After your changes the army must stay within {points_limit} points, respect each unit's 'max "
            "copies', and keep a CHARACTER that is not ALLIED as Warlord.\n"
            "- Only 'remove' units that are in the ARMY; 'add' units from CANDIDATES.\n\n"
            f"{_army_facts(known, points_limit, faction, validation)}\n\n"
            f"CANDIDATES (the army's units and possible additions):\n"
            f"{_candidate_block(candidates, points_limit, snippet_words)}"},
        {"role": "user", "content": request or "How good is my army, and what should I change?"},
    ]
    schema = _review_schema(list(candidates))
    history = []
    for attempt in range(1, MAX_ATTEMPTS + 1):
        if cancel and cancel.is_set():
            raise ServitorCancelled
        review = _chat(messages, schema, settings, cancel)
        #A "remove" of a unit that isn't in the army changes nothing, so don't show it to the player
        review.changes = [change for change in review.changes if change.action == "add" or change.unit_id in known]
        proposed = _apply_changes(known, review.changes)
        result = validate(proposed, points_limit, faction)
        history.append(result.errors)
        if result.is_legal or not review.changes:
            break
        messages = messages + [
            {"role": "assistant", "content": review.model_dump_json()},
            {"role": "user", "content": "Your changes would make the army illegal.\n"
                                        + _repair_prompt(proposed, result, points_limit, list(candidates))
                                        + "\nReturn the full review again with changes that fix every error."}]
    usable = result.is_legal and proposed != known
    changes = [Change(change.action, change.unit_id, CATALOG[change.unit_id].name, change.count,
                      CATALOG[change.unit_id].points * change.count * (1 if change.action == "add" else -1),
                      change.reason)
               for change in review.changes]
    return ReviewResult(request, faction, points_limit, review.rating, review.verdict, review.strengths,
                        review.weaknesses, changes if usable else [], validation.total_points, validation.errors,
                        proposed if usable else None, result.total_points if usable else validation.total_points,
                        len(history), history, changes_rejected=bool(review.changes) and not result.is_legal)


if __name__ == "__main__":
    result = build_list(" ".join(sys.argv[1:]) or "2000 points of World Eaters, fast melee that charges early")
    print(f"{result.preferences}\n")
    for pick in result.picks:
        print(f"{pick.count} x {pick.name} ({pick.points} pts)\n    {pick.reason}")
    print(f"\nTotal {result.total_points}/{result.preferences['points_limit']}  legal={result.is_legal}  "
          f"attempts={result.attempts}  auto_fixed={result.auto_fixed}")
    for number, errors in enumerate(result.attempt_errors[:-1], start=1):
        print(f"  draft {number}: {errors or 'legal but under budget, asked to add units'}")
    for problem in result.errors + result.warnings:
        print(f"  ! {problem}")
    print(f"\n{result.summary}")
