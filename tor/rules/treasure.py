"""Treasure, Hoards and Magical Treasure (``13``; core rules pp. 158-169).

Hoards and the Magical Treasure rolls that follow them, the Blessings carried by
Marvellous Artefacts and Wondrous Items, and the checks a Famous Weapon or Armour's
qualities must pass. Waking a Famous item's dormant qualities belongs to the Fellowship
Phase (``tor.rules.fellowship``), where both ways of doing it happen.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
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
from tor.rules.context import RulesContext
from tor.rules.shadow import RemovalReason, ShadowSource, gain_shadow, remove_shadow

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
        if not item.revealed:
            continue  # an unknown Blessing cannot be called on for a magical success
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


# -- Cursed items (13.8, pp. 167-168) -------------------------------------------------------


class Curse(StrEnum):
    """The book's example Curses (p. 167-168), in its order."""

    WEAKNESS = "curse_of_weakness"
    DARKEN = "darken"
    HUNTED = "hunted"
    ILL_LUCK = "ill_luck"
    ILL_OMEN = "ill_omen"
    MALICE = "malice"
    OWNED = "owned"
    SHADOW_TAINT = "shadow_taint"
    WEAKENING = "weakening"


#: Curses whose whole effect is the Loremaster's to play out: who comes hunting, and what
#: happens in the owner's presence, are story, not numbers.
NARRATIVE_CURSES = frozenset({Curse.HUNTED, Curse.OWNED})

#: Attributes a Weakening curse may raise the TN of (p. 168).
WEAKENING_TN = 2


@dataclass(frozen=True, slots=True)
class CursedItem:
    """What a Curse needs to know of the item that carries it.

    ``qualities`` is a Famous item's Enchanted Rewards, woken or dormant: Shadow Taint
    counts them once, when the curse takes hold, so a quality waking later does not deepen
    it (EC-054). ``concerns`` are the rolls Malice forbids Hope on — the Blessed Skills, or
    the weapon's Combat Proficiency; ``purposes`` covers the armour's PROTECTION roll.
    """

    ref: str
    kind: MagicalItemKind
    blessings: tuple[AbilityId, ...] = ()
    qualities: int = 0
    concerns: tuple[str, ...] = ()
    purposes: tuple[str, ...] = ()


def curse_source(item: CursedItem) -> EffectSource:
    """A curse's effects stand apart from the item's Blessings, so lifting one leaves those."""
    return EffectSource.item(f"{item.ref}#curse")


def shadow_taint_points(item: CursedItem) -> int:
    """1 per Blessing on an artefact or wondrous item; 2 per Enchanted Reward on Famous gear."""
    if item.kind is MagicalItemKind.FAMOUS:
        return 2 * item.qualities
    return len(item.blessings)


def worst_flaw(hero: Hero, pack: ContentPack) -> EffectId:
    """The last Flaw on the hero's own Shadow Path — what a Curse of Weakness displays."""
    if hero.shadow_path is None:
        raise RuleViolation(f"{hero.name} has no Shadow Path", rule_reference="curse_of_weakness")
    return EffectId(str(pack.shadow_path(str(hero.shadow_path)).steps[-1]))


def curse_effects(
    curse: Curse,
    item: CursedItem,
    hero: Hero,
    pack: ContentPack,
    *,
    attribute: str | None = None,
) -> list[tuple[EffectId, Effect]]:
    """The effects a curse registers while it holds. Narrative curses register none."""
    base = f"curse_{item.ref}_{curse.value}".replace(" ", "_").replace(":", "_").lower()
    eid = EffectId(base)

    def made(factory: str, params: Mapping[str, object]) -> list[tuple[EffectId, Effect]]:
        return [(eid, build_effect(eid, EffectKind.CURSE, factory, params))]

    match curse:
        case Curse.WEAKNESS:
            flaw = worst_flaw(hero, pack)
            return [(flaw, pack.instantiate(str(flaw)))]
        case Curse.DARKEN:
            # "all appropriate rolls ... lose (1d)" — the Loremaster decides when it is
            # revealed by making the curse take hold or not (EC-054).
            return made("numeric_modifier", {"hook": "MODIFY_ROLL_REQUEST", "delta": -1})
        case Curse.ILL_LUCK:
            return made("set_flag", {"hook": "MODIFY_ROLL_REQUEST", "flag": "eye_is_auto_failure"})
        case Curse.ILL_OMEN:
            return made("numeric_modifier", {"hook": "MODIFY_COUNCIL_ROLL", "delta": -1})
        case Curse.MALICE:
            parts: list[Mapping[str, object]] = []
            if item.concerns:
                parts.append({"abilities": list(item.concerns)})
            parts += [{"purpose": p} for p in item.purposes]
            if not parts:
                return []
            return made(
                "set_flag",
                {"hook": "MODIFY_ROLL_REQUEST", "flag": "no_hope", "predicate": {"any_of": parts}},
            )
        case Curse.SHADOW_TAINT:
            return made(
                "numeric_modifier",
                {"hook": "MODIFY_SHADOW_FLOOR", "delta": shadow_taint_points(item)},
            )
        case Curse.WEAKENING:
            if attribute not in {"strength", "heart", "wits"}:
                raise RuleViolation(
                    "a Weakening curse raises the TN of STRENGTH, HEART or WITS",
                    rule_reference="weakening_attribute",
                )
            return made(
                "numeric_modifier",
                {"hook": "MODIFY_ATTRIBUTE_TN", "delta": WEAKENING_TN, "attribute": attribute},
            )
        case _:
            return []


def register_curse(
    curse: Curse,
    item: CursedItem,
    hero: Hero,
    pack: ContentPack,
    *,
    bus: EffectBus,
    attribute: str | None = None,
) -> None:
    """Put a held curse's effects back on a rebuilt hero — no Shadow, no events."""
    for effect_id, effect in curse_effects(curse, item, hero, pack, attribute=attribute):
        if not bus.registered(effect_id):
            bus.register(effect, curse_source(item))
    if curse is Curse.WEAKNESS:
        flaw = worst_flaw(hero, pack)
        if flaw not in hero.temporary_flaws:
            hero.temporary_flaws.append(flaw)


def take_hold(
    curse: Curse,
    item: CursedItem,
    hero: Hero,
    pack: ContentPack,
    *,
    bus: EffectBus,
    ctx: RulesContext,
    attribute: str | None = None,
) -> list[Event]:
    """The curse's trigger is met and it takes hold of the bearer (p. 167).

    Shadow Taint raises the score at once and holds it there: the points "cannot be removed
    or healed" until the Curse is lifted, which a ``MODIFY_SHADOW_FLOOR`` of the same size
    keeps true through every later removal and bout of madness.
    """
    register_curse(curse, item, hero, pack, bus=bus, attribute=attribute)
    events: list[Event] = []
    if curse is Curse.SHADOW_TAINT:
        events += gain_shadow(hero, shadow_taint_points(item), ShadowSource.OTHER, ctx=ctx).events
    events.append(
        Event(
            kind=EventKind.CURSE_TAKEN_HOLD,
            actor=hero.id,
            payload={"curse": curse.value, "item": item.ref, "attribute": attribute},
        )
    )
    return events


def lift_curse(
    curse: Curse,
    item: CursedItem,
    hero: Hero,
    pack: ContentPack,
    *,
    bus: EffectBus,
    ctx: RulesContext,
    held: bool = True,
) -> list[Event]:
    """The Curse is lifted and the item is an ordinary magical item again (p. 167).

    ``held`` says whether it had taken hold; a latent curse lifted before its trigger was
    ever met has nothing to undo. Shadow Taint's points go with it — down to whatever
    floor remains, never below the Scars.
    """
    bus.unregister_source(curse_source(item))
    if curse is Curse.WEAKNESS:
        flaw = worst_flaw(hero, pack)
        if flaw in hero.temporary_flaws:
            hero.temporary_flaws.remove(flaw)
    events: list[Event] = []
    if held and curse is Curse.SHADOW_TAINT:
        events += remove_shadow(hero, shadow_taint_points(item), RemovalReason.EFFECT, ctx=ctx)
    events.append(
        Event(
            kind=EventKind.CURSE_LIFTED,
            actor=hero.id,
            payload={"curse": curse.value, "item": item.ref},
        )
    )
    return events


# -- learning an item's Blessings (p. 162, p. 123) ---------------------------------------------


def reveal_blessings(hero: Hero, item_name: str, *, bus: EffectBus) -> list[Event]:
    """The bearer learns what an item's Blessings are — by Meet Patron, Study Magical Items,
    or finding out while adventuring. From now on they may call on it for a magical success.
    """
    item = next((m for m in hero.magical_items if m.name == item_name), None)
    if item is None:
        raise RuleViolation(
            f"{hero.name} bears no item called {item_name!r}", rule_reference="magical_item"
        )
    if item.revealed:
        return []
    item.revealed = True
    for effect_id, effect in blessing_effects(item):
        if not bus.registered(effect_id):
            bus.register(effect, EffectSource.item(item.ref))
    return [
        Event(
            kind=EventKind.BLESSINGS_REVEALED,
            actor=hero.id,
            payload={"item": item.name, "blessings": [str(s) for s in item.blessings]},
        )
    ]


# -- Precious Objects (13.6, pp. 159-160) -----------------------------------------------------

#: The three Success-die tables a Precious Object is rolled up on.
PRECIOUS_TABLES = ("precious_form", "precious_material", "precious_craftsmanship")


def roll_precious_object(pack: ContentPack, rng: Randomness) -> tuple[str, str, str]:
    """Form, main material and craftsmanship, one Success die each; a material row may roll
    again for the sub-variety."""
    form, material, origin = (str(pack.table(t).resolve(rng)) for t in PRECIOUS_TABLES)
    return form, material, origin


def set_aside_precious(hoard_treasure: int, value: int) -> int:
    """Carve a Precious Object's worth out of a Hoard; returns what is left to share."""
    if value < 1:
        raise RuleViolation(
            "a Precious Object is worth at least 1", rule_reference="precious_value"
        )
    if value > hoard_treasure:
        raise RuleViolation(
            f"the Hoard holds {hoard_treasure} Treasure; a Precious Object is carved out of it",
            rule_reference="precious_value",
        )
    return hoard_treasure - value


def offer_precious_object(hero: Hero, name: str, sentimental: int) -> list[Event]:
    """Give a Precious Object to a folk whose tradition reaches back to its making (p. 160).

    It leaves the hero's hands, and they receive its worth back with a bonus for its
    sentimental value — the Loremaster's figure. A cursed one is denied that bonus (p. 167).
    The Treasure was already counted while it was carried, so only the bonus is new.
    """
    item = next((p for p in hero.precious_objects if p.name == name), None)
    if item is None:
        raise RuleViolation(
            f"{hero.name} carries no Precious Object called {name!r}",
            rule_reference="precious_object",
        )
    if sentimental < 0:
        raise RuleViolation(
            "a sentimental bonus cannot be negative", rule_reference="precious_bonus"
        )
    bonus = 0 if item.cursed else sentimental
    hero.precious_objects.remove(item)
    hero.treasure = replace(hero.treasure, carried=hero.treasure.carried + bonus)
    return [
        Event(
            kind=EventKind.PRECIOUS_OBJECT_OFFERED,
            actor=hero.id,
            payload={"name": item.name, "value": item.value, "bonus": bonus},
        )
    ]
