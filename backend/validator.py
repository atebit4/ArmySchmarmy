"""Check a whole army list against the muster rules and report every problem at once.

Army.add_unit stops at the first bad unit, which suits the manual builder. The Servitor needs the full list of
problems in one pass so it can send them back to the LLM for repair, and the evaluation needs a yes/no verdict on
hand-made legal and illegal lists. Both use validate().

Rules checked (core rules 25, Muster Armies):
    - every unit exists in the catalog and has at least 1 copy
    - one army faction, matching the requested faction if there is one (25.02, Select Units)
    - copies per datasheet name within the battle size's unit limit (25.03)
    - total points within the battle size (25.03)
    - at least one CHARACTER unit to be the Warlord (Select Units)
    - that CHARACTER has the army's faction keyword, so allied characters such as a Blood Legions Bloodthirster or a
      Deathwatch Watch Master cannot be the Warlord (Select Units; World Eaters and Black Templars army rules)
"""

from dataclasses import dataclass, field

from backend.army import CATALOG, POINTS_FORMATS, Army, can_be_warlord

# a list that leaves more than this share of the points unspent is legal but gets a warning
UNDERSPEND_WARNING = 0.10


@dataclass
class ValidationResult:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    total_points: int = 0

    @property
    def is_legal(self):
        return not self.errors


def validate(units: dict[str, int], points_limit: int, faction: str | None = None) -> ValidationResult:
    """Validate {unit_id: copies} for a battle size; faction, if given, is the faction the player asked for."""
    result = ValidationResult()
    if points_limit not in POINTS_FORMATS:
        result.errors.append(f"Points limit {points_limit} is not a battle size; use one of {sorted(POINTS_FORMATS)}.")
        return result
    if not units:
        result.errors.append("The army has no units.")
        return result

    known = {}
    for unit_id, count in units.items():
        if unit_id not in CATALOG:
            result.errors.append(f"Unknown unit id '{unit_id}'; only use ids from the candidate list.")
        elif not isinstance(count, int) or count < 1:
            result.errors.append(f"{CATALOG[unit_id].name} has {count} copies; each entry needs at least 1.")
        else:
            known[unit_id] = count

    factions = {CATALOG[unit_id].faction for unit_id in known}
    if len(factions) > 1:
        result.errors.append(f"The army mixes factions ({', '.join(sorted(factions))}); use only one.")
    if faction and factions and factions != {faction}:
        wrong = sorted(CATALOG[unit_id].name for unit_id in known if CATALOG[unit_id].faction != faction)
        result.errors.append(f"The player asked for {faction}, but these units are not {faction}: {', '.join(wrong)}.")

    # Army.unit_limit applies the EPIC HERO / BATTLELINE / DEDICATED TRANSPORT exceptions
    army = Army(points_limit=points_limit, units=known)
    for name in sorted({CATALOG[unit_id].name for unit_id in known}):
        unit = next(CATALOG[unit_id] for unit_id in known if CATALOG[unit_id].name == name)
        copies, limit = army.copies_named(name), army.unit_limit(unit)
        if copies > limit:
            result.errors.append(f"{name} has {copies} copies but {army.format_name} allows {limit}; "
                                 f"remove {copies - limit}.")

    result.total_points = army.total_points
    if result.total_points > points_limit:
        result.errors.append(f"The army costs {result.total_points} points, {result.total_points - points_limit} "
                             f"over the {points_limit}-point limit; remove or swap units.")
    elif result.total_points < points_limit * (1 - UNDERSPEND_WARNING):
        result.warnings.append(f"The army costs {result.total_points} of {points_limit} points; "
                               f"{points_limit - result.total_points} points are unspent.")

    characters = sorted({CATALOG[unit_id].name for unit_id in known if "CHARACTER" in CATALOG[unit_id].keywords})
    if known and not characters:
        result.errors.append("The army has no CHARACTER unit to be its Warlord; add one.")
    elif characters and not any(can_be_warlord(CATALOG[unit_id]) for unit_id in known):
        army_faction = faction or CATALOG[next(iter(known))].faction
        result.errors.append(f"No unit can be the Warlord: {', '.join(characters)} "
                             f"{'is an allied unit' if len(characters) == 1 else 'are allied units'}, and the Warlord "
                             f"must have the army's faction keyword; add a {army_faction} CHARACTER.")
    return result
