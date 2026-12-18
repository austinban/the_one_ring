"""Treasure, Hoards and Magical Treasure (``13``; core rules pp. 158-169).

Hoards and the Magical Treasure rolls that follow them, the Blessings carried by
Marvellous Artefacts and Wondrous Items, and the checks a Famous Weapon or Armour's
qualities must pass. Waking a Famous item's dormant qualities belongs to the Fellowship
Phase (``tor.rules.fellowship``), where both ways of doing it happen.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from tor.content.pack import ContentPack
from tor.dice import FeatFace, FeatValue, Randomness
from tor.effects.bus import Effect, EffectBus, EffectKind, EffectSource
from tor.effects.library import build_effect
from tor.errors import RuleViolation
from tor.events import Event, EventKind
from tor.model.abilities import SKILL_GROUP_ORDER, SkillGroup
from tor.model.gear import Craftsmanship, MagicalItem, MagicalItemKind
from tor.model.hero import Hero
from tor.model.ids import AbilityId, EffectId

__all__ = [
    "BLESSING_DICE",
    "BLESSING_TABLE",
    "FIND_GREED",
    "HOARD_DICE",
    "HOARD_FEAT_ROLLS",
    "HoardGrade",
    "HoardOutcome",
    "MagicalFind",
    "add_magical_item",
    "blessing_effects",
    "check_allocation",
    "famous_item_problems",
    "magical_find",
    "roll_blessings",
    "roll_hoard",
]


class HoardGrade(StrEnum):
    LESSER = "lesser"
    GREATER = "greater"
    MARVELLOUS = "marvellous"


#: Success dice for a Hoard's Treasure value, before it is multiplied by the Company (p. 158).
HOARD_DICE: Mapping[HoardGrade, int] = {
    HoardGrade.LESSER: 1,
    HoardGrade.GREATER: 2,
    HoardGrade.MARVELLOUS: 3,
}
#: Feat dice rolled for Magical Treasure (p. 158).
HOARD_FEAT_ROLLS: Mapping[HoardGrade, int] = {
    HoardGrade.LESSER: 2,
    HoardGrade.GREATER: 4,
    HoardGrade.MARVELLOUS: 6,
}
#: Shadow (Greed) a find brings when it came up on an eye (p. 159).
FIND_GREED: Mapping[MagicalItemKind, int] = {
    MagicalItemKind.ARTEFACT: 1,
    MagicalItemKind.WONDROUS: 2,
    MagicalItemKind.FAMOUS: 3,
}
#: Blessings each kind of enchanted object carries (p. 161).
BLESSING_DICE: Mapping[MagicalItemKind, int] = {
    MagicalItemKind.ARTEFACT: 1,
    MagicalItemKind.WONDROUS: 2,
    MagicalItemKind.FAMOUS: 0,
}

#: The Blessings tables (p. 162): the first Success die picks the group, the second the
#: Skill, in pairs 1-2 / 3-4 / 5-6. This is the book's order within each group, which is
#: not the Attribute order of the Skill grid: Custom lists Courtesy before Song.
BLESSING_TABLE: Mapping[SkillGroup, tuple[AbilityId, AbilityId, AbilityId]] = {
    SkillGroup.PERSONALITY: (AbilityId("awe"), AbilityId("enhearten"), AbilityId("persuade")),
    SkillGroup.MOVEMENT: (AbilityId("athletics"), AbilityId("travel"), AbilityId("stealth")),
    SkillGroup.PERCEPTION: (AbilityId("awareness"), AbilityId("insight"), AbilityId("scan")),
    SkillGroup.SURVIVAL: (AbilityId("hunting"), AbilityId("healing"), AbilityId("explore")),
    SkillGroup.CUSTOM: (AbilityId("courtesy"), AbilityId("song"), AbilityId("riddle")),
    SkillGroup.VOCATION: (AbilityId("craft"), AbilityId("battle"), AbilityId("lore")),
}

#: Bonus dice a Blessing gives on rolls with its Skill (p. 161).
BLESSING_BONUS = 2


@dataclass(frozen=True, slots=True)
class MagicalFind:
    """One piece of Magical Treasure: what it is, and whether an eye tainted it."""

    kind: MagicalItemKind
    from_eye: bool

    @property
    def shadow(self) -> int:
        return FIND_GREED[self.kind] if self.from_eye else 0


@dataclass(frozen=True, slots=True)
class HoardOutcome:
    grade: HoardGrade
    treasure: int
    finds: tuple[MagicalFind, ...]
    #: Every Feat die the Magical Treasure rolls showed, for the table to display.
    feat_dice: tuple[FeatValue, ...]


def magical_find(success: int, *, from_eye: bool) -> MagicalFind:
    """The Magical Treasure table (p. 159): 1-3 artefact, 4-5 wondrous, 6 Famous gear."""
    if not 1 <= success <= 6:
        raise ValueError(f"a Success die shows 1-6, not {success}")
    kind = (
        MagicalItemKind.ARTEFACT
        if success <= 3
        else MagicalItemKind.WONDROUS
        if success <= 5
        else MagicalItemKind.FAMOUS
    )
    return MagicalFind(kind=kind, from_eye=from_eye)


def roll_hoard(grade: HoardGrade, company_size: int, rng: Randomness) -> HoardOutcome:
    """Roll a Hoard's Treasure and its Magical Treasure (pp. 158-159).

    The Treasure value is the grade's Success dice times the number of heroes. Then the
    Feat die is rolled the grade's number of times: each rune or eye is one find, and a
    Success die on the Magical Treasure table says what it is.
    """
    if company_size < 1:
        raise RuleViolation("a Hoard is found by at least one hero", rule_reference="hoard_company")
    treasure = sum(rng.success().face for _ in range(HOARD_DICE[grade])) * company_size
    feats = tuple(rng.feat() for _ in range(HOARD_FEAT_ROLLS[grade]))
    finds = tuple(
        magical_find(rng.success().face, from_eye=face is FeatFace.EYE)
        for face in feats
        if face in (FeatFace.RUNE, FeatFace.EYE)
    )
    return HoardOutcome(grade=grade, treasure=treasure, finds=finds, feat_dice=feats)


def check_allocation(total: int, allocation: Mapping[str, int]) -> None:
    """The heroes share the Treasure as they see fit, but every point must go somewhere."""
    if any(v < 0 for v in allocation.values()):
        raise RuleViolation("no hero takes a negative share", rule_reference="hoard_allocation")
    if sum(allocation.values()) != total:
        raise RuleViolation(
            f"the shares come to {sum(allocation.values())}; the Hoard holds {total}",
            rule_reference="hoard_allocation",
        )


def roll_blessings(kind: MagicalItemKind, rng: Randomness) -> tuple[AbilityId, ...]:
    """Roll an artefact's Blessing, or a Wondrous Item's two different ones (p. 162)."""
    out: list[AbilityId] = []
    while len(out) < BLESSING_DICE[kind]:
        group = SKILL_GROUP_ORDER[rng.success().face - 1]
        skill = BLESSING_TABLE[group][(rng.success().face - 1) // 2]
        if skill not in out:  # two Blessings affect two different Skills (p. 161)
            out.append(skill)
    return tuple(out)


def blessing_effects(item: MagicalItem) -> list[tuple[EffectId, Effect]]:
    """Each Blessing: (2d) on rolls with its Skill, and a magical success allowed (p. 161)."""
    effects = []
    for skill in item.blessings:
        base = f"blessing_{item.name}_{skill}".replace(" ", "_").lower()
        effects.append(
            (
                EffectId(base),
                build_effect(
                    EffectId(base),
                    EffectKind.ITEM_BLESSING,
                    "bonus_dice",
                    {"abilities": [str(skill)], "dice": BLESSING_BONUS},
                ),
            )
        )
        effects.append(
            (
                EffectId(base + "_magic"),
                build_effect(
                    EffectId(base + "_magic"),
                    EffectKind.ITEM_BLESSING,
                    "enable_magical_success",
                    {"abilities": [str(skill)]},
                ),
            )
        )
    return effects


def add_magical_item(hero: Hero, item: MagicalItem, *, bus: EffectBus) -> list[Event]:
    """Give a hero a Marvellous Artefact or Wondrous Item and register its Blessings."""
    if item.kind is MagicalItemKind.FAMOUS:
        raise RuleViolation(
            "Famous Weapons and Armour are war gear, not enchanted objects",
            rule_reference="magical_item_kind",
        )
    if len(item.blessings) != BLESSING_DICE[item.kind]:
        raise RuleViolation(
            f"a {item.kind.value.replace('_', ' ')} carries {BLESSING_DICE[item.kind]} Blessing(s)",
            rule_reference="blessing_count",
        )
    if len(set(item.blessings)) != len(item.blessings):
        raise RuleViolation(
            "two Blessings affect two different Skills", rule_reference="blessing_distinct"
        )
    if any(m.name == item.name for m in hero.magical_items):
        raise RuleViolation(
            f"{hero.name} already bears an item called {item.name!r}",
            rule_reference="magical_item_unique",
        )
    for _, effect in blessing_effects(item):
        bus.register(effect, EffectSource.item(item.ref))
    hero.magical_items.append(item)
    return [
        Event(
            kind=EventKind.MAGICAL_ITEM_GAINED,
            actor=hero.id,
            payload={
                "name": item.name,
                "kind": item.kind.value,
                "blessings": [str(s) for s in item.blessings],
            },
        )
    ]


# -- Famous Weapons and Armour (13.7) -------------------------------------------------------

#: Most qualities a Famous item may have, Rewards and Enchanted Rewards together (p. 164).
MAX_FAMOUS_QUALITIES = 3


def famous_item_problems(
    qualities: Sequence[str],
    *,
    item_type: str,
    craftsmanship: Craftsmanship,
    has_banes: bool,
    pack: ContentPack,
) -> list[str]:
    """Everything wrong with a Famous item's qualities, not just the first (``13.7.3``).

    ``item_type`` is ``weapon``, ``armour``, ``helm`` or ``shield``. Empty means legal.
    """
    problems: list[str] = []
    if not 1 <= len(qualities) <= MAX_FAMOUS_QUALITIES:
        problems.append(f"a Famous item has 1 to {MAX_FAMOUS_QUALITIES} qualities")
    if len(set(qualities)) != len(qualities):
        problems.append("each quality applies once to the same item")
    kinds = {}
    for q in qualities:
        if q not in pack.effects:
            problems.append(f"{q!r} is not in the content pack")
            continue
        d = pack.effect(q)
        kinds[q] = d
        if d.kind not in ("reward", "enchanted_reward"):
            problems.append(f"{d.name} is a {d.kind}, not a Reward or Enchanted Reward")
            continue
        allowed = d.item_types or d.applies_to
        if allowed and item_type not in allowed:
            problems.append(f"{d.name} goes on {', '.join(allowed)}, not a {item_type}")
        if d.kind == "enchanted_reward":
            if d.craftsmanship and craftsmanship not in d.craftsmanship:
                problems.append(f"{d.name} is not of {craftsmanship.value} craftsmanship")
            needs_bane = d.requires_bane and (not d.bane_for or craftsmanship in d.bane_for)
            if needs_bane and not has_banes:
                problems.append(f"{d.name} needs a Bane on a {craftsmanship.value} item")
    if not any(d.kind == "enchanted_reward" for d in kinds.values()):
        problems.append("a Famous item has at least one Enchanted Reward")
    superseded = {str(d.supersedes) for d in kinds.values() if d.supersedes}
    for q in qualities:
        if q in superseded:
            problems.append(
                f"{kinds[q].name} shares a descriptor with an Enchanted Reward on the item"
            )
    return problems
