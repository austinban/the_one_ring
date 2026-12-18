"""The Eye of Mordor: how much the Enemy has noticed the Company (``14``; core rules pp. 169-173).

Two numbers. **Eye Awareness** climbs through an Adventuring Phase as the heroes roll eyes,
gain Shadow, or witness open sorcery. The **Hunt threshold** is set by the region the Company
is in and shifted by its precautions. When Awareness meets or passes the threshold the Company
is *revealed* and the Loremaster owes a Revelation episode; once it is played out Awareness
drops back to its starting score and the tally resumes.

Every function here is a plain state change on :class:`EyeState` returning ``list[Event]``.
The module registers no hooks: the caller (the session layer) knows whether a roll was made
in combat, whether a place is safe, and which phase the campaign is in, and passes those in.

Rulings against the third printing (see the host repo's ``docs/EDGE_CASES.md``):

* **EC-035.** Each Famous Weapon or Armour adds **1** to the starting score (p. 170), not 2
  as an earlier draft of ``14.2`` said.
* **EC-036.** "Rolls an Eye" reads the **kept** Feat die. A Favoured roll that showed an Eye
  on the discarded die produced no Eye; an Ill-favoured roll keeps the Eye whenever one shows.
* **EC-037.** The Revelation is held while ``revelation_pending`` is set; Awareness keeps
  counting meanwhile, which is harmless because resolving it resets the score anyway.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum

from tor.dice import FeatFace
from tor.errors import RuleViolation
from tor.events import Event, EventKind
from tor.model.conditions import RegionType
from tor.rolls import RollResult

__all__ = [
    "REGION_THRESHOLD",
    "EyeState",
    "HuntModifier",
    "MagicLevel",
    "begin_adventuring_phase",
    "begin_fellowship_phase",
    "count_famous_items",
    "note_magic",
    "note_roll",
    "note_shadow_gain",
    "raise_awareness",
    "resolve_revelation",
    "set_hunt_modifiers",
    "set_region",
    "starting_awareness",
]

#: The Region table (p. 172).
REGION_THRESHOLD: dict[RegionType, int] = {
    RegionType.BORDER: 18,
    RegionType.WILD: 16,
    RegionType.DARK: 14,
}


class HuntModifier(StrEnum):
    """The Hunt Modifiers table (p. 172). They stack."""

    WIZARDS_BLESSING = "wizards_blessing"
    DISCREET = "discreet"
    RENOWNED = "renowned"
    HUNTED = "hunted"

    @property
    def points(self) -> int:
        return _HUNT_MODIFIER_VALUE[self]


_HUNT_MODIFIER_VALUE: dict[HuntModifier, int] = {
    HuntModifier.WIZARDS_BLESSING: 4,
    HuntModifier.DISCREET: 2,
    HuntModifier.RENOWNED: -2,
    HuntModifier.HUNTED: -4,
}


class MagicLevel(IntEnum):
    """Blatant magic by a Wizard or similar Loremaster character (p. 170)."""

    LESSER = 1
    MAJOR = 2
    POWERFUL = 3


@dataclass(slots=True)
class EyeState:
    """The Company's standing with the Eye. One per Company."""

    starting_awareness: int = 0
    awareness: int = 0
    region: RegionType = RegionType.BORDER
    modifiers: list[HuntModifier] = field(default_factory=list)
    #: Set when the threshold is reached; cleared by :func:`resolve_revelation`.
    revelation_pending: bool = False
    #: True during a Fellowship Phase: the tally is suspended, not zeroed (p. 172).
    suspended: bool = False

    def threshold(self) -> int:
        return REGION_THRESHOLD[self.region] + sum(m.points for m in self.modifiers)

    @property
    def revealed(self) -> bool:
        return self.awareness >= self.threshold()

    def view(self) -> dict[str, object]:
        return {
            "awareness": self.awareness,
            "starting_awareness": self.starting_awareness,
            "threshold": self.threshold(),
            "region": self.region.value,
            "modifiers": [m.value for m in self.modifiers],
            "revelation_pending": self.revelation_pending,
            "suspended": self.suspended,
        }


# -- starting score (p. 170) ----------------------------------------------------------------


def starting_awareness(
    culture_weights: Iterable[int], valours: Iterable[int], famous_items: int = 0
) -> int:
    """The Company's starting score.

    ``culture_weights`` is each hero's culture ``eye_awareness_weight``; only the highest
    counts. Add 1 per hero with VALOUR 4 or more and 1 per Famous Weapon or Armour carried.
    Loremaster characters travelling along are not counted, so do not pass them.
    """
    weights = list(culture_weights)
    base = max(weights, default=0)
    return base + sum(1 for v in valours if v >= 4) + max(0, famous_items)


def count_famous_items(items: Sequence[object]) -> int:
    """Carried gear bearing Enchanted or dormant qualities — the marks of a Famous item."""
    total = 0
    for item in items:
        upgrades = getattr(item, "upgrades", None)
        if upgrades is not None and (upgrades.enchanted or upgrades.dormant):
            total += 1
    return total


# -- raising the score (p. 170) -------------------------------------------------------------


def raise_awareness(state: EyeState, amount: int, *, reason: str) -> list[Event]:
    """Add ``amount`` and flag a Revelation if the threshold is now reached.

    Ignored while suspended. Never lowers the score: the book has no trigger that does.
    """
    if state.suspended or amount <= 0:
        return []
    before = state.awareness
    state.awareness += amount
    events = [
        Event(
            kind=EventKind.EYE_AWARENESS_CHANGED,
            payload={
                "reason": reason,
                "before": before,
                "after": state.awareness,
                "threshold": state.threshold(),
            },
            gm_only=True,
        )
    ]
    events.extend(_check_revelation(state))
    return events


def note_roll(
    state: EyeState,
    result: RollResult,
    *,
    by_hero: bool,
    in_combat: bool,
    weight: int | None = 1,
) -> list[Event]:
    """+1 when a hero's roll outside combat keeps an Eye, success or failure.

    ``weight`` is the Loremaster's grading: 2 or more in grave moments, ``None`` (or 0) in a
    place deemed safe.
    """
    if not by_hero or in_combat or not weight:
        return []
    if result.kept_feat is not FeatFace.EYE:
        return []
    return raise_awareness(state, weight, reason="eye_rolled")


def note_shadow_gain(state: EyeState, points: int, *, in_combat: bool) -> list[Event]:
    """+1 per Shadow point a hero gains outside combat."""
    if in_combat:
        return []
    return raise_awareness(state, points, reason="shadow_gained")


def note_magic(state: EyeState, level: MagicLevel, *, conspicuous: bool = True) -> list[Event]:
    """+1/+2/+3 for a lesser, major or powerful spell. Discreet signs and pipe-smoke: nothing."""
    if not conspicuous:
        return []
    return raise_awareness(state, int(level), reason=f"magic_{level.name.lower()}")


# -- threshold -------------------------------------------------------------------------------


def set_region(state: EyeState, region: RegionType) -> list[Event]:
    """The Company has moved into another kind of region; the threshold follows."""
    state.region = region
    return _check_revelation(state)


def set_hunt_modifiers(state: EyeState, modifiers: Iterable[HuntModifier]) -> list[Event]:
    """Replace the active precautions and circumstances. Each applies at most once."""
    chosen = list(dict.fromkeys(modifiers))
    state.modifiers = chosen
    return _check_revelation(state)


def _check_revelation(state: EyeState) -> list[Event]:
    if state.suspended or state.revelation_pending or not state.revealed:
        return []
    state.revelation_pending = True
    return [
        Event(
            kind=EventKind.COMPANY_REVEALED,
            payload={"awareness": state.awareness, "threshold": state.threshold()},
            gm_only=True,
        )
    ]


# -- revelation and phases (pp. 172-173) ----------------------------------------------------


def resolve_revelation(state: EyeState, *, episode: str | None = None) -> list[Event]:
    """The Loremaster has played out the episode: the Company is hidden again."""
    if not state.revelation_pending:
        raise RuleViolation(
            "the Company has not been revealed, so there is no Revelation to resolve",
            rule_reference="14.5",
        )
    state.revelation_pending = False
    state.awareness = state.starting_awareness
    events = [
        Event(
            kind=EventKind.REVELATION_RESOLVED,
            payload={"episode": episode, "awareness": state.awareness},
            gm_only=True,
        )
    ]
    # A threshold lowered far enough (a Dark Land, a hunted Company) can sit at or below the
    # starting score; the Company is then revealed again straight away.
    events.extend(_check_revelation(state))
    return events


def begin_fellowship_phase(state: EyeState) -> list[Event]:
    """Suspend the tally. Triggers during the Fellowship Phase are ignored."""
    state.suspended = True
    return []


def begin_adventuring_phase(state: EyeState, starting: int) -> list[Event]:
    """Recompute the starting score and reset to it; the tally resumes."""
    state.suspended = False
    state.revelation_pending = False
    state.starting_awareness = starting
    state.awareness = starting
    return [
        Event(
            kind=EventKind.EYE_AWARENESS_CHANGED,
            payload={
                "reason": "adventuring_phase",
                "after": starting,
                "threshold": state.threshold(),
            },
            gm_only=True,
        ),
        *_check_revelation(state),
    ]
