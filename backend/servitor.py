"""The Servitor: turns a player's description into a legal army list with an LLM served by Ollama.

Pipeline (project proposal, section B):
    1. extract   the LLM turns free text into structured preferences (faction, points, play style, owned models)
    2. retrieve  sqlite-vec finds the datasheets closest to the play style; these become the only allowed units
    3. draft     the LLM picks units as JSON, constrained by a schema whose unit ids are the retrieved candidates
    4. validate  validator.validate() checks the draft against the muster rules
    5. repair    errors go back to the LLM until the list is legal or MAX_ATTEMPTS is reached

Configuration (environment variables):
    OLLAMA_HOST      Ollama server, default http://localhost:11434 (read by the ollama client itself)
    SERVITOR_MODEL   model name, default qwen3:8b

Try it from the repo root:
    python -m backend.servitor "2000 points of World Eaters, I want to charge in fast with lots of melee"
"""

import difflib
import json
import os
import sys
from dataclasses import asdict, dataclass, field
from typing import Literal

import ollama
from huggingface_hub import InferenceClient
from pydantic import BaseModel, Field, create_model

from backend import db
from backend.army import CATALOG, POINTS_FORMATS, Army
from backend.validator import validate

MODEL = os.getenv("SERVITOR_MODEL", "qwen3:8b")
MAX_ATTEMPTS = 4          # first draft plus up to three repairs
CANDIDATE_UNITS = 20      # retrieved datasheets offered to the LLM
MIN_CHARACTERS = 4        # make sure the candidates include enough Warlord options
SNIPPET_WORDS = 90        # datasheet text shown per candidate
OPTIONS = {"temperature": 0, "num_ctx": 16384}  # Ollama's default context is too small for the candidate list

FACTIONS = sorted({unit.faction for unit in CATALOG.values()})
DEFAULT_POINTS = 2000

_client = ollama.Client(timeout=300)


@dataclass(frozen=True)
class ModelSettings:
    # Keep a tab's provider settings separate; never include its token in repr.
    provider: str = "ollama"
    model: str = MODEL
    token: str = field(default="", repr=False)


def _small_local_model(settings):
    # Use a smaller workload for the CPU-friendly model selected on the laptop.
    return bool(settings and settings.provider == "ollama" and settings.model in {"qwen3:0.6b", "qwen3:1.7b"})


class ServitorError(RuntimeError):
    """The LLM could not be reached or returned something unusable."""


class Preferences(BaseModel):
    faction: Literal[tuple(FACTIONS) + ("unspecified",)] = Field(
        description="Army faction the player asked for, or 'unspecified' if they did not name one")
    points_limit: Literal[tuple(POINTS_FORMATS)] = Field(
        description=f"Battle size in points; {DEFAULT_POINTS} if the player did not say")
    play_style: str = Field(description="How the player wants the army to play, keeping any unit types, "
                                        "themes or tactics they mention (e.g. 'big daemon engines, melee')")
    owned_models: list[str] = Field(description="Units the player says they own or want to include")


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
    attempt_errors: list[list[str]] = field(default_factory=list)  # validator errors per draft, for evaluation
    auto_fixed: bool = False  # True if no draft was legal and _auto_fix trimmed the last one
    candidates: list[str] = field(default_factory=list)  # retrieved unit ids, kept for retrieval evaluation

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


def _chat(messages, schema, settings=None):
    """Send messages to the LLM and parse its reply into schema (a pydantic model)."""
    settings = settings or ModelSettings()
    try:
        if settings.provider == "huggingface":
            if not settings.token or not settings.model:
                raise ServitorError("Add a Hugging Face token and model in AI settings.")
            client = InferenceClient(api_key=settings.token, timeout=300)
            response = client.chat_completion(
                model=settings.model, messages=messages, temperature=0,
                response_format={"type": "json_schema", "json_schema": {
                    "name": "servitor_response", "schema": schema.model_json_schema(), "strict": True,
                }},
            )
            content = response.choices[0].message.content
        elif settings.provider == "ollama":
            options = {**OPTIONS, "num_ctx": 8192} if _small_local_model(settings) else OPTIONS
            response = _client.chat(model=settings.model, messages=messages, format=schema.model_json_schema(),
                                    options=options, think=False)
            content = response.message.content
        else:
            raise ServitorError("Unknown AI provider.")
    except ServitorError:
        raise
    except Exception:
        # Provider exceptions can contain request details, so never expose them or the token.
        raise ServitorError("The AI request failed. Check the provider, model, token, and connection; "
                            "the model must support structured JSON output.") from None
    try:
        return schema.model_validate_json(content)
    except ValueError as error:
        raise ServitorError(f"The LLM returned invalid JSON: {error}") from error


# 1. extract

def extract_preferences(request: str, settings=None) -> Preferences:
    return _chat([
        {"role": "system", "content":
            "You read Warhammer 40,000 army requests and extract the player's preferences as JSON. "
            f"Factions available: {', '.join(FACTIONS)}. Battle sizes: "
            + ", ".join(f"{points} ({name})" for points, name in POINTS_FORMATS.items())
            + f". If no size is given use {DEFAULT_POINTS}. Only list owned_models the player actually names."},
        {"role": "user", "content": request},
    ], Preferences, settings)


def guess_faction(play_style: str) -> str:
    """Pick the faction whose datasheets are closest to the play style (used when the player names none)."""
    hits = db.search(play_style, kinds=["datasheet"], limit=30)
    votes = {}
    for rank, hit in enumerate(hits):
        if hit["faction"] in FACTIONS:
            votes[hit["faction"]] = votes.get(hit["faction"], 0) + 1 / (rank + 1)
    return max(votes, key=votes.get) if votes else FACTIONS[0]


# 2. retrieve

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
            if only_characters and "CHARACTER" not in CATALOG[unit_id].keywords:
                continue
            candidates[unit_id] = hit

    for unit_id in owned_ids:
        candidates[unit_id] = _best_chunk(unit_id, query)
    add(db.search(query, faction=faction, kinds=["datasheet"], limit=limit * 3),
        limit=limit + len(owned_ids))
    characters = sum("CHARACTER" in CATALOG[unit_id].keywords for unit_id in candidates)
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
                         reason=(str, Field(description="why this unit fits the request, citing its datasheet")))
    return create_model("Draft", units=(list[entry], ...),
                        summary=(str, Field(description="two or three sentences on how the army plays; "
                                                         "do not state point totals")))


def _candidate_block(candidates, points_limit, snippet_words=SNIPPET_WORDS):
    army = Army(points_limit=points_limit)
    lines = []
    for unit_id, chunk in candidates.items():
        unit = CATALOG[unit_id]
        keywords = ", ".join(sorted(unit.keywords))
        snippet = " ".join(chunk["text"].split()[:snippet_words])
        lines.append(f"- id: {unit_id} | {unit.name} | {unit.points} pts each | max {army.unit_limit(unit)} "
                     f"copies | keywords: {keywords}\n  datasheet: {snippet}")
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
        "- Include at least one CHARACTER unit to be the Warlord.\n"
        "- Each reason must be grounded in that unit's datasheet text or keywords below; do not invent abilities.\n\n"
        f"CANDIDATES:\n{_candidate_block(candidates, points_limit, snippet_words)}\n\n"
        f"DETACHMENTS that may suit the request:\n{detachment_text}"
    )


def _draft_loop(messages, schema, points_limit, faction, candidate_ids, settings=None):
    """Draft, validate and repair (or fill unspent points) until the list is legal and near the points limit.

    Returns (draft, units, validation, errors per attempt, auto_fixed) for the best legal draft, i.e. the one that
    spends the most points. If no draft was legal, the last one is trimmed in code and auto_fixed is True."""
    history, best, last = [], None, None
    max_attempts = 2 if _small_local_model(settings) else MAX_ATTEMPTS
    for attempt in range(1, max_attempts + 1):
        draft = _chat(messages, schema, settings)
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
        feedback = (_repair_prompt(units, result, points_limit) if result.errors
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


def _repair_prompt(units, result, points_limit):
    """Validator feedback plus the arithmetic small models get wrong: per-unit costs and how much to cut."""
    over = result.total_points - points_limit
    budget = (f"You must remove at least {over} points, for example by dropping or reducing the most expensive "
              f"units listed first.\n" if over > 0 else "")
    return ("The rules validator rejected this list.\nErrors:\n" + "\n".join(f"- {error}" for error in result.errors)
            + f"\nCosts (total {result.total_points}/{points_limit}):\n{_cost_lines(units)}\n{budget}"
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
    characters = [unit_id for unit_id in order if "CHARACTER" in CATALOG[unit_id].keywords]
    if not characters:  # no Warlord option in the draft: take the cheapest candidate CHARACTER
        options = [unit_id for unit_id in candidate_ids if "CHARACTER" in CATALOG[unit_id].keywords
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


def build_list(request: str, use_rag: bool = True, settings=None) -> ServitorResult:
    """Build an army from a free-text request. use_rag=False is the evaluation baseline: the LLM sees the whole
    faction roster by name, points and keywords, but no retrieved datasheet text."""
    preferences = extract_preferences(request, settings)
    faction = (preferences.faction if preferences.faction in FACTIONS
               else guess_faction(f"{preferences.play_style}. {request}"))
    owned_ids = match_owned(preferences.owned_models, faction)
    if use_rag:
        # the extracted play style can drop details ("big daemons"), so search with the request as well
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
        messages, _draft_schema(list(candidates)), preferences.points_limit, faction, list(candidates), settings)
    return _result(request, prefs, draft, units, validation, history, auto_fixed, candidates)


def improve_list(units: dict[str, int], points_limit: int, request: str = "", settings=None) -> ServitorResult:
    """Fix or improve an existing list (also used to evaluate error correction on deliberately illegal lists)."""
    known = [unit_id for unit_id in units if unit_id in CATALOG]
    if not known:
        raise ServitorError("The list has no known units to work from.")
    faction = CATALOG[known[0]].faction
    play_style = request or " ".join(CATALOG[unit_id].name for unit_id in known)
    preferences = Preferences(faction=faction, points_limit=points_limit, play_style=play_style,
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
        messages, _draft_schema(list(candidates)), points_limit, faction, list(candidates), settings)
    return _result(request, preferences.model_dump(), draft, merged, validation, history, auto_fixed, candidates)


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
