"""The Fellowship Phase and advancement (``15``).

One module rather than ``15``'s two (``fellowship`` and ``progression``): the per-phase
purchase caps are what tie the two together, and splitting them would only move the
:class:`FellowshipPhase` record across a boundary both halves need.

What the engine decides here, and what it leaves to the Loremaster:

* **Decided** — Skill and Adventure point awards, rank prices and the one-rank caps,
  VALOUR-or-WISDOM, which Virtues and Rewards a hero may take, spiritual Hope recovery,
  Yule ageing and the WITS bonus, the undertaking count and distinctness, Heal Scars.
* **Inputs** — how much Shadow the Company's deeds remove (``15.5``), the destination,
  and the narrative of every undertaking that has no mechanical effect.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from tor.content.pack import ContentPack
from tor.effects.bus import EffectBus, EffectSource
from tor.effects.hooks import Hook, HookContext, SceneKind
from tor.errors import RuleViolation
from tor.events import Event, EventKind
from tor.model.abilities import COMBAT_PROFICIENCIES, SKILLS, VALOUR, WISDOM
from tor.model.company import Song, SongKind
from tor.model.hero import Hero, RewardInstance
from tor.model.ids import AbilityId, EffectId
from tor.rules.context import RulesContext
from tor.rules.resources import ChangeSource, change_hope, recompute_conditions
from tor.rules.shadow import RemovalReason, heal_scar, remove_shadow

__all__ = [
    "HEAL_SCARS_COST",
    "HEIR_RESERVE_MAX",
    "POINTS_PER_SESSION",
    "SONG_VENTURE",
    "Advancement",
    "FellowshipPhase",
    "Gain",
    "awaken_for_valour",
    "awaken_quality",
    "award_session",
    "begin_fellowship_phase",
    "begin_song",
    "buy_rank",
    "end_venture",
    "gain_reward",
    "gain_virtue",
    "hearten",
    "owed",
    "rank_cost",
    "refresh_derived",
    "remove_phase_shadow",
    "reset_songs",
    "take_undertaking",
    "undertaking_slots",
    "validate_undertakings",
    "visit_treasury",
    "write_song",
]

#: ``15.3``: three of each per session attended.
POINTS_PER_SESSION = 3
#: ``15.6``: Heal Scars costs 5 Adventure points.
HEAL_SCARS_COST = 5
#: ``15.6``: Raise an Heir spends up to 5 Treasure and as many Adventure points.
HEIR_SPEND_MAX = 5
#: ``15.6`` / ``06.12``: the heir's reserve tops out at 20.
HEIR_RESERVE_MAX = 20


class Gain(StrEnum):
    """What a new VALOUR or WISDOM rank owes the hero (``15.4``)."""

    REWARD = "reward"
    VIRTUE = "virtue"


class Advancement(StrEnum):
    """Which ladder and which currency an ability is bought with (``15.4``)."""

    SKILL = "skill"  # Skill points, ability ladder
    PROFICIENCY = "proficiency"  # Adventure points, ability ladder
    RANK = "rank"  # Adventure points, rank ladder (VALOUR, WISDOM)


@dataclass(slots=True)
class FellowshipPhase:
    """One Fellowship Phase's bookkeeping (``15.1`` to ``15.6``).

    ``purchases`` and ``owed`` are per hero, so the caps hold however the purchases
    interleave, and a restart can rebuild them from the record.
    """

    is_yule: bool = False
    destination: str = ""
    purchases: dict[str, dict[str, int]] = field(default_factory=dict)
    owed: dict[str, list[str]] = field(default_factory=dict)
    undertakings: list[tuple[str, str | None]] = field(default_factory=list)
    shadow_removed: bool = False

    def bought(self, hero: Hero) -> dict[str, int]:
        return self.purchases.setdefault(str(hero.id), {})

    def to_json(self) -> dict[str, Any]:
        return {
            "is_yule": self.is_yule,
            "destination": self.destination,
            "purchases": self.purchases,
            "owed": self.owed,
            "undertakings": [list(u) for u in self.undertakings],
            "shadow_removed": self.shadow_removed,
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> FellowshipPhase:
        return cls(
            is_yule=bool(raw.get("is_yule", False)),
            destination=str(raw.get("destination", "")),
            purchases={k: dict(v) for k, v in raw.get("purchases", {}).items()},
            owed={k: list(v) for k, v in raw.get("owed", {}).items()},
            undertakings=[(str(u[0]), u[1]) for u in raw.get("undertakings", [])],
            shadow_removed=bool(raw.get("shadow_removed", False)),
        )


# -- experience points (15.3) ---------------------------------------------------------


def award_session(hero: Hero, *, sessions: int = 1, rate: int = POINTS_PER_SESSION) -> Event:
    """Points for sessions attended: ``rate`` Skill and ``rate`` Adventure points each.

    ``rate`` is there for ``15.3``'s per-hour option; the caller works out the figure.
    """
    if sessions < 1 or rate < 0:
        raise RuleViolation(
            f"cannot award {sessions} session(s) at {rate} points",
            rule_reference="session_award",
        )
    gained = sessions * rate
    hero.skill_points += gained
    hero.adventure_points += gained
    return Event(
        kind=EventKind.EXPERIENCE_AWARDED,
        actor=hero.id,
        payload={
            "skill_points": gained,
            "adventure_points": gained,
            "reason": "session",
            "total_skill": hero.skill_points,
            "total_adventure": hero.adventure_points,
        },
    )


# -- the phase itself (15.1, 15.5, 15.7) ------------------------------------------------


def begin_fellowship_phase(
    heroes: Sequence[Hero],
    *,
    is_yule: bool,
    ctx: RulesContext,
    destination: str = "",
) -> tuple[FellowshipPhase, list[Event]]:
    """Open a phase: Yule's ageing and WITS bonus, then spiritual Hope recovery.

    Hope comes back by HEART, or in full at Yule (``15.5``). Yule is routed as its own
    ``ChangeSource``, so a blessing that limits *Fellowship Phase* recovery leaves Yule
    alone, as the book's "not Yule" requires (EC-042).
    """
    phase = FellowshipPhase(is_yule=is_yule, destination=destination)
    events: list[Event] = []
    for hero in heroes:
        if is_yule:
            hero.age += 1
            hero.skill_points += hero.attributes.wits
            events.append(
                Event(
                    kind=EventKind.EXPERIENCE_AWARDED,
                    actor=hero.id,
                    payload={
                        "skill_points": hero.attributes.wits,
                        "adventure_points": 0,
                        "reason": "yule",
                        "age": hero.age,
                        "total_skill": hero.skill_points,
                        "total_adventure": hero.adventure_points,
                    },
                )
            )
            amount = hero.max_hope.value - hero.hope
            source = ChangeSource.YULE
        else:
            amount = hero.attributes.heart
            source = ChangeSource.FELLOWSHIP_PHASE
        if amount > 0:
            events += change_hope(hero, amount, source, ctx=ctx)
    events.append(
        Event(
            kind=EventKind.FELLOWSHIP_PHASE_BEGAN,
            payload={"yule": is_yule, "destination": destination},
        )
    )
    return phase, events


def remove_phase_shadow(
    phase: FellowshipPhase, heroes: Sequence[Hero], points: int, *, ctx: RulesContext
) -> list[Event]:
    """The Loremaster's verdict on the Company's deeds, once per phase (``15.5``).

    0 to 3; each hero's own ``MODIFY_SHADOW_REMOVAL_CAP`` then applies.
    """
    if phase.shadow_removed:
        raise RuleViolation(
            "Shadow has already been removed this Fellowship Phase",
            rule_reference="phase_shadow_once",
        )
    if not 0 <= points <= 3:
        raise RuleViolation(
            f"a Fellowship Phase removes 0 to 3 Shadow, not {points}",
            rule_reference="phase_shadow_range",
        )
    phase.shadow_removed = True
    events: list[Event] = []
    if points:
        for hero in heroes:
            events += remove_shadow(hero, points, RemovalReason.FELLOWSHIP_PHASE, ctx=ctx)
    return events


# -- training and growth (15.4) ---------------------------------------------------------


def refresh_derived(hero: Hero, bus: EffectBus) -> None:
    """Re-run the maximums and Parry through the bus, keeping each one's base.

    A current value rises with its maximum (``15.4``), and never falls below 0.
    """
    old_end, old_hope = hero.max_endurance.value, hero.max_hope.value
    for attr, hook in (
        ("max_endurance", Hook.MODIFY_MAX_ENDURANCE),
        ("max_hope", Hook.MODIFY_MAX_HOPE),
        ("parry", Hook.MODIFY_PARRY),
    ):
        base = getattr(hero, attr).base
        setattr(hero, attr, bus.apply_numeric(hook, HookContext(hook=hook, actor=hero), base))
    hero.endurance = max(0, hero.endurance + hero.max_endurance.value - old_end)
    hero.hope = max(0, hero.hope + hero.max_hope.value - old_hope)
    hero.endurance = min(hero.endurance, hero.max_endurance.value)
    hero.hope = min(hero.hope, hero.max_hope.value)


def _advancement(ability: AbilityId) -> Advancement:
    if ability in (VALOUR, WISDOM):
        return Advancement.RANK
    if ability in COMBAT_PROFICIENCIES:
        return Advancement.PROFICIENCY
    if ability in SKILLS:
        return Advancement.SKILL
    raise RuleViolation(
        f"{ability!r} is not a Skill, Combat Proficiency, VALOUR or WISDOM",
        rule_reference="advancement_ability",
    )


def _current(hero: Hero, ability: AbilityId) -> int:
    if ability == VALOUR:
        return hero.valour
    if ability == WISDOM:
        return hero.wisdom
    if ability in COMBAT_PROFICIENCIES:
        return hero.proficiencies.get(ability, 0)
    return hero.skills.get(ability, 0)


def rank_cost(hero: Hero, ability: AbilityId, pack: ContentPack) -> int:
    """The price of the next rank (``15.4``; ladders in ``05.10``)."""
    kind = _advancement(ability)
    ladder = pack.cost_ladder("advancement", "rank" if kind is Advancement.RANK else "ability")
    current = _current(hero, ability)
    return ladder.cost_to_raise(current, current + 1)


def buy_rank(
    hero: Hero,
    ability: AbilityId,
    phase: FellowshipPhase,
    pack: ContentPack,
    *,
    ctx: RulesContext,
) -> list[Event]:
    """Spend points on one rank (``15.4``).

    Enforces the price, the right currency, one rank per ability per phase, and VALOUR or
    WISDOM but not both. A new VALOUR rank owes a Reward and a new WISDOM rank a Virtue;
    those are recorded in ``phase.owed`` for :func:`gain_reward` / :func:`gain_virtue`.
    """
    kind = _advancement(ability)
    bought = phase.bought(hero)
    if bought.get(str(ability)):
        raise RuleViolation(
            f"{hero.name} has already raised {ability} this Fellowship Phase",
            rule_reference="one_rank_per_phase",
        )
    if kind is Advancement.RANK:
        other = WISDOM if ability == VALOUR else VALOUR
        if bought.get(str(other)):
            raise RuleViolation(
                f"{hero.name} raised {other} this phase, and may raise VALOUR or WISDOM, not both",
                rule_reference="valour_or_wisdom",
            )
    cost = rank_cost(hero, ability, pack)
    pool = "skill_points" if kind is Advancement.SKILL else "adventure_points"
    have = getattr(hero, pool)
    if have < cost:
        raise RuleViolation(
            f"{ability} {_current(hero, ability) + 1} costs {cost} "
            f"{'Skill' if pool == 'skill_points' else 'Adventure'} points; "
            f"{hero.name} has {have}",
            rule_reference="insufficient_points",
        )
    setattr(hero, pool, have - cost)
    before = _current(hero, ability)
    if ability == VALOUR:
        hero.valour += 1
    elif ability == WISDOM:
        hero.wisdom += 1
    elif kind is Advancement.PROFICIENCY:
        hero.proficiencies[ability] = before + 1
    else:
        hero.skills[ability] = before + 1
    bought[str(ability)] = 1

    payload: dict[str, Any] = {
        "ability": str(ability),
        "before": before,
        "after": before + 1,
        "cost": cost,
        "currency": pool,
    }
    if ability in (VALOUR, WISDOM):
        gain = Gain.REWARD if ability == VALOUR else Gain.VIRTUE
        phase.owed.setdefault(str(hero.id), []).append(str(gain))
        payload["owed"] = str(gain)
    events = [Event(kind=EventKind.RANK_BOUGHT, actor=hero.id, payload=payload)]
    # A rank can move a derived value (Hardiness reads WISDOM), so re-derive now.
    refresh_derived(hero, ctx.bus(hero.id))
    events += recompute_conditions(hero, ctx=ctx)
    return events


def owed(phase: FellowshipPhase, hero: Hero) -> list[str]:
    return list(phase.owed.get(str(hero.id), []))


def _settle(phase: FellowshipPhase, hero: Hero, gain: Gain) -> None:
    pending = phase.owed.get(str(hero.id), [])
    if str(gain) not in pending:
        raise RuleViolation(
            f"{hero.name} has no {gain} to take; raise "
            f"{'VALOUR' if gain is Gain.REWARD else 'WISDOM'} first",
            rule_reference="gain_requires_rank",
        )
    pending.remove(str(gain))


def _check_choices(definition: Any, params: Mapping[str, Any]) -> None:
    for key, count in definition.requires_choice.items():
        supplied = params.get(key)
        if supplied is None:
            raise RuleViolation(
                f"{definition.id!r} requires a {key!r} choice",
                rule_reference="effect_requires_choice",
            )
        many = (
            (supplied,)
            if isinstance(supplied, str) or not isinstance(supplied, Iterable)
            else tuple(supplied)
        )
        if len(many) != int(count):
            raise RuleViolation(
                f"{definition.id!r} requires {count} {key!r} choice(s), got {len(many)}",
                rule_reference="effect_requires_choice",
            )


def gain_virtue(
    hero: Hero,
    virtue: str,
    phase: FellowshipPhase,
    pack: ContentPack,
    *,
    bus: EffectBus,
    ctx: RulesContext,
    params: Mapping[str, Any] | None = None,
) -> list[Event]:
    """Take the Virtue a new WISDOM rank owes (``15.4.2``).

    Each Virtue only once (p. 80; EC-043). A Cultural Virtue must be the hero's own
    culture's and needs WISDOM 2 or more.
    """
    params = dict(params or {})
    definition = pack.effect(virtue)
    if definition.kind not in ("virtue", "cultural_virtue"):
        raise RuleViolation(
            f"{virtue!r} is a {definition.kind}, not a Virtue", rule_reference="virtue_kind"
        )
    if EffectId(virtue) in hero.virtues:
        raise RuleViolation(
            f"{hero.name} already has {definition.name}; each Virtue can be taken only once",
            rule_reference="virtue_once",
        )
    if definition.kind == "cultural_virtue":
        if definition.culture is not None and definition.culture != hero.culture:
            raise RuleViolation(
                f"{definition.name} belongs to another culture",
                rule_reference="cultural_virtue_culture",
            )
        if hero.wisdom < max(2, definition.min_wisdom):
            raise RuleViolation(
                f"{definition.name} needs WISDOM {max(2, definition.min_wisdom)}",
                rule_reference="virtue_min_wisdom",
            )
    elif hero.wisdom < definition.min_wisdom:
        raise RuleViolation(
            f"{definition.name} needs WISDOM {definition.min_wisdom}",
            rule_reference="virtue_min_wisdom",
        )
    _check_choices(definition, params)
    _settle(phase, hero, Gain.VIRTUE)

    bus.register(pack.instantiate(virtue, params), EffectSource.acquired("virtue"))
    hero.virtues.append(EffectId(virtue))
    # 15.4: a Virtue that raises a maximum raises the current value with it.
    refresh_derived(hero, bus)
    events = recompute_conditions(hero, ctx=ctx)
    events.insert(
        0,
        Event(
            kind=EventKind.VIRTUE_GAINED,
            actor=hero.id,
            payload={"virtue": virtue, "name": definition.name, "params": params},
        ),
    )
    return events


def _item_kind(hero: Hero, item: str) -> str | None:
    gear = hero.gear
    if any(str(w.type_id) == item and not w.dropped for w in gear.weapons):
        return "weapon"
    for slot, kind in ((gear.armour, "armour"), (gear.helm, "helm"), (gear.shield, "shield")):
        if slot is not None and not slot.dropped and str(slot.type_id) == item:
            return kind
    return None


def gain_reward(
    hero: Hero,
    reward: str,
    item: str,
    phase: FellowshipPhase,
    pack: ContentPack,
    *,
    bus: EffectBus,
    ctx: RulesContext,
    params: Mapping[str, Any] | None = None,
) -> list[Event]:
    """Take the Reward a new VALOUR rank owes, on one carried item (``15.4.1``)."""
    params = dict(params or {})
    definition = pack.effect(reward)
    if definition.kind != "reward":
        raise RuleViolation(
            f"{reward!r} is a {definition.kind}, not a Reward", rule_reference="reward_kind"
        )
    kind = _item_kind(hero, item)
    if kind is None:
        raise RuleViolation(
            f"{item!r} is not among {hero.name}'s gear",
            rule_reference="reward_binds_to_owned_item",
        )
    if definition.applies_to and kind not in definition.applies_to:
        raise RuleViolation(
            f"{definition.name} applies to {sorted(definition.applies_to)}, and {item!r} is "
            f"a {kind}",
            rule_reference="reward_applies_to",
        )
    if any(r.item == item and str(r.reward) == reward for r in hero.rewards):
        raise RuleViolation(
            f"{definition.name} is already on {item!r}; each upgrade applies once per item",
            rule_reference="reward_once_per_item",
        )
    _check_choices(definition, params)
    _settle(phase, hero, Gain.REWARD)

    bus.register(pack.instantiate(reward, params), EffectSource.item(item))
    hero.rewards.append(RewardInstance(reward=EffectId(reward), item=item))
    for carried in hero.gear.carried():
        if str(carried.type_id) == item:
            carried.upgrades.rewards.append(EffectId(reward))
            break
    events = [
        Event(
            kind=EventKind.REWARD_GAINED,
            actor=hero.id,
            payload={"reward": reward, "name": definition.name, "item": item},
        )
    ]
    events += recompute_conditions(hero, ctx=ctx)
    return events


# -- Famous Weapons and Armour (13.7.4) ---------------------------------------------------


def _carried(hero: Hero, ref: str) -> Any:
    """The carried item a ref names (its name, or its type while it has none)."""
    for item in hero.gear.carried():
        if item.ref == ref and not item.dropped:
            return item
    return None


def _famous(hero: Hero, ref: str) -> Any:
    item = _carried(hero, ref)
    if item is None or item.upgrades.craftsmanship is None:
        raise RuleViolation(
            f"{hero.name} carries no Famous item called {ref!r}", rule_reference="famous_item_owned"
        )
    if not item.upgrades.dormant:
        raise RuleViolation(
            f"every quality of {ref} is already awake", rule_reference="famous_item_dormant"
        )
    return item


def awaken_quality(hero: Hero, item: Any, pack: ContentPack, *, bus: EffectBus) -> Event:
    """Wake a Famous item's next dormant quality, in the order its Index entry lists them."""
    quality = item.upgrades.dormant.pop(0)
    definition = pack.effect(str(quality))
    craft = item.upgrades.craftsmanship
    bus.register(
        pack.instantiate(str(quality), craftsmanship=str(craft) if craft else None),
        EffectSource.item(item.ref),
    )
    if definition.kind == "reward":
        item.upgrades.rewards.append(quality)
        hero.rewards.append(RewardInstance(reward=quality, item=item.ref))
    else:
        item.upgrades.enchanted.append(quality)
    return Event(
        kind=EventKind.QUALITY_AWAKENED,
        actor=hero.id,
        payload={"item": item.ref, "quality": str(quality), "name": definition.name},
    )


def awaken_for_valour(
    phase: FellowshipPhase,
    hero: Hero,
    item_ref: str,
    pack: ContentPack,
    *,
    bus: EffectBus,
    ctx: RulesContext,
) -> list[Event]:
    """Take the Reward a new VALOUR rank owes as one woken quality instead (p. 164)."""
    item = _famous(hero, item_ref)
    _settle(phase, hero, Gain.REWARD)
    events = [awaken_quality(hero, item, pack, bus=bus)]
    events += recompute_conditions(hero, ctx=ctx)
    return events


def visit_treasury(
    hero: Hero,
    gifted_ref: str,
    famous_ref: str,
    pack: ContentPack,
    *,
    bus: EffectBus,
    ctx: RulesContext,
) -> list[Event]:
    """Give a rewarded piece of war gear to the folk's treasury; wake as many qualities (p. 164).

    Rulings where the book is silent (EDGE_CASES): the gift is ordinary war gear, so a
    Famous item can't be given; only its Rewards count; and when it carries more Rewards
    than the Famous item has dormant qualities, the rest are simply part of the gift. The
    gift leaves the hero's gear although a Reward makes it otherwise impossible to lose:
    giving it away is the hero's own act, like passing an heirloom on.
    """
    famous = _famous(hero, famous_ref)
    gifted = _carried(hero, gifted_ref)
    if gifted is None or gifted is famous:
        raise RuleViolation(
            f"{hero.name} carries no other item called {gifted_ref!r} to give",
            rule_reference="treasury_gift_owned",
        )
    if gifted.upgrades.craftsmanship is not None or gifted.upgrades.enchanted:
        raise RuleViolation(
            "a Famous item is not given away to wake another",
            rule_reference="treasury_gift_ordinary",
        )
    rewards = list(gifted.upgrades.rewards)
    if not rewards:
        raise RuleViolation(
            f"{gifted_ref} carries no Reward to trade", rule_reference="treasury_gift_rewarded"
        )

    for reward in rewards:
        bus.unregister(reward, EffectSource.item(gifted.ref))
    hero.rewards = [r for r in hero.rewards if r.item != gifted.ref]
    gear = hero.gear
    if gifted in gear.weapons:
        gear.weapons.remove(gifted)
    elif gifted is gear.armour:
        gear.armour = None
    elif gifted is gear.helm:
        gear.helm = None
    elif gifted is gear.shield:
        gear.shield = None

    woken = min(len(rewards), len(famous.upgrades.dormant))
    events = [
        Event(
            kind=EventKind.TREASURY_VISITED,
            actor=hero.id,
            payload={
                "gifted": gifted.ref,
                "famous": famous.ref,
                "rewards": len(rewards),
                "woken": woken,
            },
        )
    ]
    events += [awaken_quality(hero, famous, pack, bus=bus) for _ in range(woken)]
    events += recompute_conditions(hero, ctx=ctx)
    return events


# -- undertakings (15.6) ----------------------------------------------------------------


def undertaking_slots(phase: FellowshipPhase, heroes: Sequence[Hero]) -> int:
    """One for the Company (one each at Yule), plus one free Calling undertaking."""
    return (len(heroes) if phase.is_yule else 1) + 1


def validate_undertakings(
    choices: Sequence[tuple[str, str | None]],
    phase: FellowshipPhase,
    heroes: Sequence[Hero],
    pack: ContentPack,
) -> None:
    """``15.6``'s rules over a phase's whole set of ``(undertaking, hero_id)`` choices.

    The free slot is filled only by an undertaking some hero's Calling lists as free, so
    at most one choice beyond the base count may stand, and it must be such a one.
    """
    base = len(heroes) if phase.is_yule else 1
    if len(choices) > base + 1:
        raise RuleViolation(
            f"this phase allows {base + 1} undertakings, not {len(choices)}",
            rule_reference="undertaking_count",
        )
    free = {pack.calling(str(h.calling)).free_undertaking for h in heroes}
    seen: set[str] = set()
    for undertaking_id, _ in choices:
        undertaking = pack.undertaking(undertaking_id)
        if undertaking.yule_only and not phase.is_yule:
            raise RuleViolation(
                f"{undertaking.name} can only be chosen at Yule",
                rule_reference="undertaking_yule_only",
            )
        if undertaking_id in seen and not undertaking.yule_only:
            raise RuleViolation(
                f"{undertaking.name} has already been chosen this phase",
                rule_reference="undertaking_distinct",
            )
        seen.add(undertaking_id)
    if len(choices) == base + 1 and not any(u in free for u, _ in choices):
        raise RuleViolation(
            "the extra undertaking must be one a Calling in the Company lists as free "
            f"({', '.join(sorted(free))})",
            rule_reference="undertaking_free_calling",
        )
    if phase.is_yule:
        per_hero: dict[str | None, int] = {}
        for _, hero_id in choices:
            per_hero[hero_id] = per_hero.get(hero_id, 0) + 1
        if any(n > 2 for n in per_hero.values()):
            raise RuleViolation(
                "at Yule each player chooses one undertaking (plus the Company's free one)",
                rule_reference="undertaking_one_each",
            )


def take_undertaking(
    phase: FellowshipPhase,
    undertaking_id: str,
    hero: Hero | None,
    heroes: Sequence[Hero],
    pack: ContentPack,
    *,
    ctx: RulesContext,
    treasure: int = 0,
    bus: EffectBus | None = None,
    gifted: str | None = None,
    famous: str | None = None,
) -> list[Event]:
    """Record one undertaking and apply its mechanical part, if it has one.

    Heal Scars spends 5 Adventure points and heals a Scar; Raise an Heir moves up to 5
    Adventure points (matched by Treasure) into the heir's reserve. The others are
    narrative or are applied by the caller (Strengthen Fellowship, Ponder Maps, and Study
    Magical Items or Meet Patron revealing Blessings through
    ``tor.rules.treasure.reveal_blessings``, which this subsystem may not import).
    """
    who = None if hero is None else str(hero.id)
    validate_undertakings([*phase.undertakings, (undertaking_id, who)], phase, heroes, pack)
    undertaking = pack.undertaking(undertaking_id)
    events: list[Event] = []
    payload: dict[str, Any] = {"undertaking": undertaking_id, "name": undertaking.name}

    if undertaking_id in ("heal_scars", "raise_an_heir", "visit_treasury") and hero is None:
        raise RuleViolation(
            f"{undertaking.name} is taken by one hero; say which",
            rule_reference="undertaking_needs_hero",
        )
    if undertaking_id == "heal_scars":
        assert hero is not None
        if hero.adventure_points < HEAL_SCARS_COST:
            raise RuleViolation(
                f"Heal Scars costs {HEAL_SCARS_COST} Adventure points; {hero.name} has "
                f"{hero.adventure_points}",
                rule_reference="insufficient_points",
            )
        events += heal_scar(hero, ctx=ctx)
        hero.adventure_points -= HEAL_SCARS_COST
    elif undertaking_id == "raise_an_heir":
        assert hero is not None
        if hero.heir is None:
            raise RuleViolation(f"{hero.name} has no heir named yet", rule_reference="heir_unnamed")
        room = HEIR_RESERVE_MAX - hero.heir.reserve
        spend = min(HEIR_SPEND_MAX, treasure, hero.adventure_points, room)
        if spend <= 0:
            raise RuleViolation(
                "Raise an Heir needs Treasure and Adventure points to spend, and room in "
                "the heir's reserve",
                rule_reference="heir_spend",
            )
        hero.adventure_points -= spend
        hero.heir.reserve += spend
        payload |= {"spent": spend, "reserve": hero.heir.reserve}
    elif undertaking_id == "visit_treasury":
        assert hero is not None
        if bus is None or not gifted or not famous:
            raise RuleViolation(
                "Visit the Treasury names the gift and the Famous item",
                rule_reference="treasury_needs_items",
            )
        events += visit_treasury(hero, gifted, famous, pack, bus=bus, ctx=ctx)

    phase.undertakings.append((undertaking_id, who))
    events.insert(
        0, Event(kind=EventKind.UNDERTAKING_TAKEN, actor=hero.id if hero else None, payload=payload)
    )
    return events


# -- songs (15.8) -------------------------------------------------------------------------

#: Which venture each kind of song suits.
SONG_VENTURE: Mapping[SongKind, SceneKind] = {
    SongKind.LAY: SceneKind.COUNCIL,
    SongKind.SONG_OF_VICTORY: SceneKind.COMBAT,
    SongKind.WALKING_SONG: SceneKind.JOURNEY,
}


def write_song(songs: list[Song], title: str, kind: str) -> Song:
    """Add a song to the Company's list: the Write a Song undertaking's result."""
    title = title.strip()
    if not title:
        raise RuleViolation("a song needs a title", rule_reference="song_title")
    try:
        song_kind = SongKind(kind)
    except ValueError:
        raise RuleViolation(
            f"{kind!r} is not a Lay, a Song of Victory or a Walking-song",
            rule_reference="song_kind",
        ) from None
    if any(s.title.casefold() == title.casefold() for s in songs):
        raise RuleViolation(f"the Company already knows {title!r}", rule_reference="song_title")
    song = Song(title=title, kind=song_kind)
    songs.append(song)
    return song


def begin_song(song: Song, venture: SceneKind) -> Song:
    """Strike up a song for the venture under way. It is spent whatever the rolls show.

    The heroes then make SONG rolls; each who succeeds is :func:`hearten`-ed.
    """
    if SONG_VENTURE[song.kind] is not venture:
        raise RuleViolation(
            f"{song.title!r} suits a {SONG_VENTURE[song.kind]}, not a {venture}",
            rule_reference="song_venture",
        )
    if song.spent:
        raise RuleViolation(
            f"{song.title!r} has already been sung this Adventuring Phase",
            rule_reference="song_once_per_phase",
        )
    song.spent = True
    return song


def hearten(hero: Hero) -> Event:
    """A hero whose SONG roll succeeded ignores Weary until the venture ends."""
    hero.conditions.heartened = True
    return Event(kind=EventKind.HERO_HEARTENED, actor=hero.id, payload={})


def end_venture(heroes: Sequence[Hero]) -> None:
    """The venture is over: the song's comfort fades."""
    for hero in heroes:
        hero.conditions.heartened = False


def reset_songs(songs: Sequence[Song]) -> None:
    """Every song may be sung again in the new Adventuring Phase."""
    for song in songs:
        song.spent = False
