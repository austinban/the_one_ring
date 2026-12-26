"""Fell Abilities the Loremaster invokes, and the ones that fire on their own (``12.6``).

Content describes each ability as an effect on the creature's own bus. A paid ability is a
``spend_drive_for`` effect whose ``trigger`` says *when* it may be bought:

``on_attack``
    while the creature attacks (Fierce: ``+1d`` and Favoured; Great Leap: any stance).
``targeted_by_attack``
    while it is attacked (Snake-like Speed: the attack is Ill-favoured).
``protection_roll``
    when it rolls PROTECTION (Thick Hide: ``+2d``).
``on_turn``
    as a deed of its own during the round (Yell and Howl of Triumph, Strike Fear,
    Dreadful Spells). The book lets a creature use a Fell Ability *in addition to*
    attacking (p. 144), so this costs no action.

Paying is always the Loremaster's choice, so nothing here spends drive unasked. The free
abilities that fire at the start of a round (Fear of Fire, Hate Sunlight, Thing of
Terror) are read by :func:`round_start_effects`.

Shadow inflicted by a Fell Ability is *returned*, not applied: a Shadow test is the hero's
roll, with the hero's choice of Hope, and belongs to whoever runs the table (``11.3``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from tor.effects.hooks import ActionContribution, Hook
from tor.errors import RuleViolation, StateError
from tor.events import Event, EventKind
from tor.model.ids import CombatantId, EffectId
from tor.rules.combat.state import Combatant, CombatState
from tor.rules.context import RulesContext

__all__ = [
    "FellOffer",
    "FellUse",
    "ShadowInfliction",
    "fell_offer",
    "fell_offers",
    "round_start_effects",
    "rouse",
    "use_fell_ability",
]

ON_ATTACK = "on_attack"
TARGETED = "targeted_by_attack"
PROTECTION = "protection_roll"
ON_TURN = "on_turn"


@dataclass(frozen=True, slots=True)
class FellOffer:
    """One paid Fell Ability a creature could buy at this moment."""

    source: EffectId
    cost: int
    trigger: str
    grant: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ShadowInfliction:
    """Shadow a Fell Ability inflicts: each listed hero makes a Shadow test (``11.3``).

    ``on_fail`` names the rider for a failed test: ``"cannot_spend_hope"`` (daunted for
    the rest of the fight) or ``"unconscious_one_hour"`` (Dreadful Spells).
    """

    ability: EffectId
    points: int
    source: str
    targets: tuple[CombatantId, ...]
    on_fail: str | None = None


@dataclass(frozen=True, slots=True)
class FellUse:
    """What invoking a turn ability did. Drive has already moved; Shadow has not."""

    ability: EffectId
    actor: CombatantId
    cost: int
    restored: tuple[tuple[CombatantId, int], ...] = ()
    shadow: ShadowInfliction | None = None
    events: tuple[Event, ...] = field(default=())


def fell_offers(combatant: Combatant, trigger: str, *, ctx: RulesContext) -> list[FellOffer]:
    """Every paid Fell Ability this creature has for ``trigger``. Heroes have none."""
    if combatant.is_hero:
        return []
    offers = []
    for effect in ctx.bus(combatant.ref).effects():
        params = effect.params
        if str(params.get("trigger", "")) != trigger or "cost" not in params:
            continue
        offers.append(
            FellOffer(
                source=effect.id,
                cost=int(params.get("cost", 1)),
                trigger=trigger,
                grant=dict(params.get("grant", {})),
            )
        )
    return offers


def fell_offer(
    combatant: Combatant, ability: EffectId | str, trigger: str, *, ctx: RulesContext
) -> FellOffer:
    """The creature's ``ability`` for ``trigger``, or a refusal saying why not."""
    for offer in fell_offers(combatant, trigger, ctx=ctx):
        if str(offer.source) == str(ability):
            return offer
    raise RuleViolation(
        f"{combatant.ref} has no Fell Ability {ability!r} to use {trigger.replace('_', ' ')}",
        rule_reference="fell_ability_available",
    )


def pay(combatant: Combatant, offers: Iterable[FellOffer], *, extra: int = 0) -> None:
    """Pay for ``offers`` together, refusing all of them if the creature cannot afford all.

    ``extra`` is any other drive the same declaration spends (``+1d`` on an attack).
    """
    offers = list(offers)
    total = extra + sum(o.cost for o in offers)
    if not offers or total == 0:
        return
    adversary = combatant.adversary
    if not adversary.can_spend(total):
        raise RuleViolation(
            f"{adversary.template.name} cannot spend {total} "
            f"{adversary.template.drive_kind.value.title()} now",
            rule_reference="adversary_drive_spending",
            suggestion=(
                f"{adversary.total_drive} left, {adversary.drive_spent_this_round} of "
                f"{adversary.template.might} spent this round"
            ),
        )
    adversary.spend_drive(sum(o.cost for o in offers))


def _same_kind(actor: Combatant, other: Combatant, grant: Mapping[str, Any]) -> bool:
    """ "All other Orcs in the fight" (p. 147): a creature sharing a type with the yeller."""
    kinds = {str(k) for k in grant.get("allies_types", ())} or {
        str(k) for k in actor.adversary.template.creature_types
    }
    return bool(kinds & {str(k) for k in other.adversary.template.creature_types})


def use_fell_ability(
    state: CombatState,
    actor_ref: CombatantId,
    ability: EffectId | str,
    *,
    ctx: RulesContext,
    target: CombatantId | None = None,
) -> FellUse:
    """Invoke one ``on_turn`` Fell Ability (``12.6``): pay, then report what it does.

    Yell and Howl of Triumph restore 1 point to every *other* creature of the listed kinds
    still in the fight (p. 147, p. 157). Strike Fear reaches every hero in the fight; the
    table cannot see who is in sight, so the Loremaster leaves out anyone who is not.
    Dreadful Spells names one hero, ``target``.
    """
    if state.over:
        raise StateError("this fight is already decided")
    actor = state.combatant(actor_ref)
    if actor.is_hero:
        raise RuleViolation(
            "only adversaries have Fell Abilities", rule_reference="fell_ability_available"
        )
    if not actor.active:
        raise StateError(f"{actor.ref} is no longer in the fight")
    offer = fell_offer(actor, ability, ON_TURN, ctx=ctx)
    grant = offer.grant

    one_hero = grant.get("targets") == "one_hero"
    if grant.get("inflict_shadow") and one_hero:
        chosen = None if target is None else state.combatants.get(target)
        if chosen is None or not chosen.is_hero or not chosen.active:
            raise RuleViolation(
                f"{offer.source} needs a hero still in the fight as its target",
                rule_reference="fell_ability_target",
            )
    pay(actor, [offer])

    restored: list[tuple[CombatantId, int]] = []
    if amount := int(grant.get("restore_drive_to_allies", 0)):
        for other in state.active_adversaries():
            if other.ref == actor.ref or not _same_kind(actor, other, grant):
                continue
            gained = other.adversary.restore_drive(amount)
            if gained:
                restored.append((other.ref, gained))

    shadow = None
    if points := int(grant.get("inflict_shadow", 0)):
        targets = (
            (target,)
            if one_hero and target is not None
            else tuple(c.ref for c in state.active_heroes())
        )
        shadow = ShadowInfliction(
            ability=offer.source,
            points=points,
            source=str(grant.get("source", "dread")),
            targets=targets,
            on_fail=grant.get("on_fail"),
        )

    event = Event(
        kind=EventKind.FELL_ABILITY,
        payload={
            "ability": str(offer.source),
            "actor": str(actor.ref),
            "cost": offer.cost,
            "restored": {str(r): n for r, n in restored},
            "shadow": None if shadow is None else [str(t) for t in shadow.targets],
        },
    )
    return FellUse(
        ability=offer.source,
        actor=actor.ref,
        cost=offer.cost,
        restored=tuple(restored),
        shadow=shadow,
        events=(event,),
    )


def round_start_effects(
    state: CombatState, combatant: Combatant, contributions: Iterable[Any]
) -> list[Event]:
    """Apply the free Fell Abilities that fire as a round begins (p. 147, p. 152).

    Fear of Fire and Hate Sunlight drain 1 point when their circumstance holds; Thing of
    Terror inflicts Dread on every hero in the first round. Drive lost this way is not a
    spend, so it does not count against the creature's Might for the round.

    Shadow is reported in the event's payload (``points``, ``source``, ``on_fail`` and the
    ``shadow`` targets) for the table to turn into Shadow tests.
    """
    events: list[Event] = []
    if combatant.is_hero:
        return events
    adversary = combatant.adversary
    for contribution in contributions:
        if not isinstance(contribution, ActionContribution):
            continue
        payload = contribution.payload
        when = payload.get("when")
        if contribution.action == "drain_drive":
            if when == "full_sunlight":
                holds = state.environment.full_sunlight
            elif when == "engaged_with_burning_item":
                holds = any(
                    ref in state.combatants and state.combatant(ref).bears_fire
                    for ref in combatant.engaged_with
                )
            else:
                holds = False
            if holds and (lost := adversary.lose_drive(int(payload.get("amount", 1)))):
                events.append(
                    Event(
                        kind=EventKind.FELL_ABILITY,
                        payload={
                            "ability": str(contribution.source),
                            "actor": str(combatant.ref),
                            "drained": lost,
                        },
                    )
                )
        elif contribution.action == "inflict_shadow":
            if when == "first_round" and state.round_number != 1:
                continue
            events.append(
                Event(
                    kind=EventKind.FELL_ABILITY,
                    payload={
                        "ability": str(contribution.source),
                        "actor": str(combatant.ref),
                        "shadow": [str(c.ref) for c in state.active_heroes()],
                        "points": int(payload.get("points", 1)),
                        "source": str(payload.get("source", "dread")),
                        "on_fail": payload.get("on_fail"),
                    },
                )
            )
    return events


def craven_loss(foe: Combatant, task: str, *, ctx: RulesContext) -> int:
    """Drive a creature loses when a Combat Task reaches it (Craven, p. 147)."""
    hook_ctx = ctx.hook_context(Hook.STANCE_OPTIONS, foe.actor, task=task)
    lost = 0
    for contribution in ctx.bus(foe.ref).collect(Hook.STANCE_OPTIONS, hook_ctx):
        if (
            isinstance(contribution, ActionContribution)
            and contribution.action == "lose_drive_when_task"
            and contribution.payload.get("task") == task
        ):
            lost += foe.adversary.lose_drive(int(contribution.payload.get("amount", 1)))
    return lost


def rouse(state: CombatState, ref: CombatantId) -> None:
    """A companion's SONG roll wakes a hero laid senseless by Dreadful Spells (p. 152)."""
    combatant = state.combatant(ref)
    if not combatant.unconscious:
        raise RuleViolation(f"{ref} is not unconscious", rule_reference="rouse_unconscious")
    combatant.unconscious = False


# -- Dull-witted (p. 151) -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SpecialTask:
    """A task a creature's own Fell Ability opens to heroes, such as outwitting a Troll."""

    source: EffectId
    task: str
    ability: str
    stance: str
    drain: int
    per_icon: int


def special_tasks(foe: Combatant, ctx: RulesContext) -> list[SpecialTask]:
    """The special tasks ``foe`` invites (``STANCE_OPTIONS`` ``special_task``)."""
    hook_ctx = ctx.hook_context(Hook.STANCE_OPTIONS, foe.actor)
    found: list[SpecialTask] = []
    for c in ctx.bus(foe.ref).collect(Hook.STANCE_OPTIONS, hook_ctx):
        if isinstance(c, ActionContribution) and c.action == "special_task":
            p = c.payload
            found.append(
                SpecialTask(
                    source=EffectId(str(c.source)),
                    task=str(p.get("task", "")),
                    ability=str(p.get("ability", "")),
                    stance=str(p.get("stance", "")),
                    drain=int(p.get("drain_drive", 0)),
                    per_icon=int(p.get("per_icon", 0)),
                )
            )
    return found


def check_special_task(
    state: CombatState, hero_ref: CombatantId, foe_ref: CombatantId, ctx: RulesContext
) -> SpecialTask:
    """The hero may attempt the foe's special task now: their main action, in its stance."""
    hero, foe = state.combatant(hero_ref), state.combatant(foe_ref)
    if not hero.is_hero or not foe.active or foe.is_hero:
        raise RuleViolation(
            "a hero attempts this against an adversary still in the fight",
            rule_reference="special_task_target",
        )
    tasks = special_tasks(foe, ctx)
    if not tasks:
        raise RuleViolation(
            f"{foe_ref} invites no special task", rule_reference="special_task_none"
        )
    task = tasks[0]
    if hero.stance is None or hero.stance.value != task.stance:
        raise RuleViolation(
            f"this task is attempted from a {task.stance} stance",
            rule_reference="special_task_stance",
        )
    if hero.main_action_used:
        raise RuleViolation("the hero has already acted this round", rule_reference="main_action")
    return task


def resolve_special_task(
    state: CombatState,
    hero_ref: CombatantId,
    foe_ref: CombatantId,
    task: SpecialTask,
    *,
    succeeded: bool,
    icons: int,
) -> list[Event]:
    """Apply the outcome of the hero's roll: on a success the creature loses drive."""
    hero, foe = state.combatant(hero_ref), state.combatant(foe_ref)
    hero.spend_main_action()
    if not succeeded:
        return []
    amount = task.drain + task.per_icon * icons
    lost = foe.adversary.lose_drive(amount)
    return [
        Event(
            kind=EventKind.FELL_ABILITY,
            actor=foe_ref,
            payload={"actor": str(foe_ref), "ability": str(task.source), "drained": lost},
        )
    ]
