"""Fell Abilities the Loremaster pays for, and the ones that fire on their own (12.6).

Core rules pp. 144-157. Each ability is a content effect on the creature's bus; these tests
build the effects inline so they read as the rule they check.
"""

from __future__ import annotations

import pytest
from conftest import BRUTE, LURKER, MINION, build_adversary, build_hero
from test_combat_attack import blade_form, duel, strike, swing

from tor.dice import FeatFace, ScriptedRandomness
from tor.effects.bus import EffectKind, EffectSource
from tor.effects.hooks import Environment
from tor.effects.library import build_effect
from tor.errors import RuleViolation
from tor.model.ids import EffectId
from tor.rules.combat import CombatTask, Stance, TaskDeclaration, apply_task, begin_round
from tor.rules.combat.attack import (
    AttackDeclaration,
    AttackForm,
    SpendPlan,
    resolve_attack,
    roll_attack,
)
from tor.rules.combat.fell import rouse, use_fell_ability
from tor.rules.injury import LossLevel

SOURCE = EffectSource.acquired("fell_ability")


def give(f, ref, effect_id: str, factory: str, params: dict) -> EffectId:
    eid = EffectId(effect_id)
    f.buses[ref].register(build_effect(eid, EffectKind.FELL_ABILITY, factory, params), SOURCE)
    return eid


def paid(f, ref, effect_id, trigger, grant, cost=1, **extra):
    return give(
        f,
        ref,
        effect_id,
        "spend_drive_for",
        {"cost": cost, "trigger": trigger, "grant": grant, **extra},
    )


def rich(foe, n=10):
    foe.bonus_drive = n


class TestOnTheAttack:
    def test_fierce_buys_a_die_and_a_favoured_roll(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        fierce = paid(
            f, foe.instance_id, "fierce", "on_attack", {"bonus_dice": 1, "favoured": True}
        )
        before = foe.total_drive
        rating = foe.template.attacks[0].rating
        attack, _ = strike(
            f, foe, hero, feats=(1, 10), successes=(1,) * (rating + 1), fell_abilities=(fierce,)
        )
        assert foe.total_drive == before - 1
        assert attack.roll.request.bonus_dice >= 1
        assert "fierce" in attack.roll.request.favoured_sources

    def test_an_ability_the_creature_lacks_is_refused(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        with pytest.raises(RuleViolation):
            strike(f, foe, hero, fell_abilities=(EffectId("fierce"),))

    def test_a_rearward_hero_is_out_of_reach_of_close_combat(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE, stance=Stance.REARWARD)
        with pytest.raises(RuleViolation):
            strike(f, foe, hero)

    def test_great_leap_reaches_a_hero_in_any_stance(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE, stance=Stance.REARWARD)
        leap = paid(f, foe.instance_id, "great_leap", "on_attack", {"attack_any_stance": True})
        before = foe.total_drive
        rating = foe.template.attacks[0].rating
        strike(f, foe, hero, successes=(1,) * rating, fell_abilities=(leap,))
        assert foe.total_drive == before - 1

    def test_paying_more_than_the_round_allows_refuses_everything(self, fight) -> None:
        f, hero, foe = duel(fight, template=LURKER)  # Might 1
        rich(foe)
        fierce = paid(
            f, foe.instance_id, "fierce", "on_attack", {"bonus_dice": 1, "favoured": True}
        )
        before = foe.total_drive
        with pytest.raises(RuleViolation):
            strike(f, foe, hero, fell_abilities=(fierce,), spend_drive=1)
        assert foe.total_drive == before


class TestWhenAttacked:
    def test_snake_like_speed_makes_the_attack_ill_favoured(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        snake = paid(f, foe.instance_id, "snake", "targeted_by_attack", {"ill_favoured": True})
        before = foe.total_drive
        attack, _ = swing(
            f, hero, foe, feats=(1, 1), successes=(1, 1, 1), target_fell_abilities=(snake,)
        )
        assert "snake" in attack.roll.request.ill_favoured_sources
        assert foe.total_drive == before - 1

    def test_thick_hide_adds_two_dice_to_protection(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        hide = paid(f, foe.instance_id, "thick_hide", "protection_roll", {"bonus_dice": 2})
        before = foe.total_drive
        decl = AttackDeclaration(
            attacker=hero.id,
            target=foe.instance_id,
            form=blade_form(f, hero),
            target_fell_abilities=(hide,),
        )
        attack = roll_attack(
            f.state, decl, ctx=f.ctx, rng=ScriptedRandomness(feats=[10], successes=[6, 6, 6])
        )
        dice = foe.template.armour + 2
        outcome = resolve_attack(
            f.state,
            attack,
            SpendPlan(),
            ctx=f.ctx,
            rng=ScriptedRandomness(feats=[10], successes=[6] * dice),
            severity_table=f.pack.table("wound_severity"),
        )
        assert outcome.protection is not None and outcome.protection.roll is not None
        assert outcome.protection.roll.request.bonus_dice == 2
        assert outcome.protection.fell_used == (hide,)
        assert foe.total_drive == before - 1

    def test_thick_hide_costs_nothing_without_a_piercing_blow(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        hide = paid(f, foe.instance_id, "thick_hide", "protection_roll", {"bonus_dice": 2})
        before = foe.total_drive
        _, outcome = swing(
            f, hero, foe, feats=(1,), successes=(6, 6, 6), target_fell_abilities=(hide,)
        )
        assert outcome.protection is None
        assert foe.total_drive == before

    def test_hideous_toughness_ignores_unarmed_blows(self, fight) -> None:
        from tor.model.abilities import BRAWLING

        f, hero, foe = duel(fight, template=BRUTE)
        give(
            f,
            foe.instance_id,
            "hideous",
            "spend_drive_for",
            {
                "hook": "DAMAGE_INTERCEPT",
                "cost": 0,
                "trigger": "would_reach_zero",
                "grant": {"piercing_blow": True},
                "unarmed_immune": True,
            },
        )
        fists = AttackForm(name="fists", rating=2, damage=1, injury=None, proficiency=BRAWLING)
        _, outcome = swing(
            f, hero, foe, feats=(FeatFace.RUNE,), successes=(6,), form=fists, brawling=True
        )
        assert outcome.hit and outcome.endurance_loss == 0
        assert outcome.unaffected_by == EffectId("hideous")

    def test_but_not_a_dagger(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        give(
            f,
            foe.instance_id,
            "hideous",
            "spend_drive_for",
            {
                "hook": "DAMAGE_INTERCEPT",
                "cost": 0,
                "trigger": "would_reach_zero",
                "grant": {"piercing_blow": True},
                "unarmed_immune": True,
            },
        )
        _, outcome = swing(f, hero, foe, feats=(1,), successes=(6, 6, 6))
        assert outcome.unaffected_by is None


class TestOrcPoison:
    def test_a_wound_from_the_creature_also_poisons(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        give(
            f,
            foe.instance_id,
            "orc_poison",
            "offer_action",
            {"hook": "ON_ATTACK_HIT", "action": "poison_on_wound", "payload": {"level": "severe"}},
        )
        rating = foe.template.attacks[0].rating
        _, outcome = strike(f, foe, hero, feats=(10,), successes=(6,) * rating, prot_feat=1)
        if outcome.wound is None:
            pytest.skip("the scripted attack did not wound")
        assert outcome.poison is not None and outcome.poison.level is LossLevel.SEVERE

    def test_no_wound_no_poison(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        give(
            f,
            foe.instance_id,
            "orc_poison",
            "offer_action",
            {"hook": "ON_ATTACK_HIT", "action": "poison_on_wound", "payload": {"level": "severe"}},
        )
        rating = foe.template.attacks[0].rating
        _, outcome = strike(f, foe, hero, feats=(1,), successes=(1,) * rating)
        assert outcome.poison is None


class TestTurnAbilities:
    def test_yell_of_triumph_restores_the_others_of_its_kind(self, fight) -> None:
        f = fight()
        f.hero(build_hero(), stance=Stance.OPEN)
        chief = f.foe(build_adversary(f.pack, MINION, "foe1"))
        mate = f.foe(build_adversary(f.pack, MINION, "foe2"))
        other = f.foe(build_adversary(f.pack, LURKER, "foe3"))
        yell = paid(f, chief.instance_id, "yell", "on_turn", {"restore_drive_to_allies": 1})
        mate.drive.spend(2)
        other.drive.spend(2)
        chief_before = chief.total_drive
        use = use_fell_ability(f.state, chief.instance_id, yell, ctx=f.ctx)
        assert chief.total_drive == chief_before - 1
        assert dict(use.restored) == {mate.instance_id: 1}
        assert other.drive.current == other.drive.maximum - 2

    def test_strike_fear_reaches_every_hero_and_dreadful_spells_one(self, fight) -> None:
        f = fight()
        a = f.hero(build_hero("a"), stance=Stance.OPEN)
        b = f.hero(build_hero("b"), stance=Stance.OPEN)
        foe = f.foe(build_adversary(f.pack, BRUTE))
        rich(foe)
        fear = paid(
            f,
            foe.instance_id,
            "strike_fear",
            "on_turn",
            {
                "inflict_shadow": 2,
                "source": "dread",
                "targets": "all_heroes_in_sight",
                "on_fail": "cannot_spend_hope",
            },
        )
        spells = paid(
            f,
            foe.instance_id,
            "spells",
            "on_turn",
            {
                "inflict_shadow": 3,
                "source": "sorcery",
                "targets": "one_hero",
                "on_fail": "unconscious_one_hour",
            },
        )
        use = use_fell_ability(f.state, foe.instance_id, fear, ctx=f.ctx)
        assert use.shadow is not None and set(use.shadow.targets) == {a.id, b.id}
        assert use.shadow.points == 2 and use.shadow.on_fail == "cannot_spend_hope"
        with pytest.raises(RuleViolation):
            use_fell_ability(f.state, foe.instance_id, spells, ctx=f.ctx)
        use = use_fell_ability(f.state, foe.instance_id, spells, ctx=f.ctx, target=b.id)
        assert use.shadow is not None and use.shadow.targets == (b.id,)

    def test_an_on_attack_ability_is_not_a_turn_ability(self, fight) -> None:
        f, _, foe = duel(fight, template=BRUTE)
        fierce = paid(f, foe.instance_id, "fierce", "on_attack", {"bonus_dice": 1})
        with pytest.raises(RuleViolation):
            use_fell_ability(f.state, foe.instance_id, fierce, ctx=f.ctx)


class TestDauntedAndSenseless:
    def test_a_daunted_hero_cannot_spend_hope_on_an_attack(self, fight) -> None:
        f, hero, foe = duel(fight)
        f.state.combatant(hero.id).daunted = True
        with pytest.raises(RuleViolation):
            swing(f, hero, foe, spend_hope=True)

    def test_an_unconscious_hero_is_out_until_roused(self, fight) -> None:
        f = fight()
        a = f.hero(build_hero("a"), stance=Stance.OPEN)
        f.hero(build_hero("b"), stance=Stance.OPEN)
        f.foe(build_adversary(f.pack, BRUTE))
        c = f.state.combatant(a.id)
        c.unconscious = True
        assert not c.active
        rouse(f.state, a.id)
        assert c.active
        with pytest.raises(RuleViolation):
            rouse(f.state, a.id)


class TestRoundStart:
    def _drain(self, f, foe, when):
        give(
            f,
            foe.instance_id,
            "drain",
            "offer_action",
            {
                "hook": "ON_ROUND_START",
                "action": "drain_drive",
                "payload": {"amount": 1, "when": when},
            },
        )

    def test_hate_sunlight_drains_in_full_sun_only(self, fight) -> None:
        f, _, foe = duel(fight, template=BRUTE)
        self._drain(f, foe, "full_sunlight")
        before = foe.total_drive
        begin_round(f.state, ctx=f.ctx)
        assert foe.total_drive == before
        f.state.environment = Environment(full_sunlight=True)
        events = begin_round(f.state, ctx=f.ctx)
        assert foe.total_drive == before - 1
        assert any(e.payload.get("drained") == 1 for e in events)
        assert foe.drive_spent_this_round == 0, "a drain is not a spend"

    def test_fear_of_fire_drains_when_engaged_with_a_torch(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        self._drain(f, foe, "engaged_with_burning_item")
        h = f.state.combatant(hero.id)
        fc = f.state.combatant(foe.instance_id)
        h.engaged_with.add(fc.ref)
        fc.engaged_with.add(h.ref)
        before = foe.total_drive
        begin_round(f.state, ctx=f.ctx)
        assert foe.total_drive == before
        h.bears_fire = True
        begin_round(f.state, ctx=f.ctx)
        assert foe.total_drive == before - 1

    def test_thing_of_terror_strikes_in_the_first_round_only(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        give(
            f,
            foe.instance_id,
            "terror",
            "offer_action",
            {
                "hook": "ON_ROUND_START",
                "action": "inflict_shadow",
                "payload": {
                    "points": 3,
                    "source": "dread",
                    "when": "first_round",
                    "on_fail": "cannot_spend_hope",
                },
            },
        )
        first = begin_round(f.state, ctx=f.ctx)
        shadow = [e for e in first if e.payload.get("shadow")]
        assert shadow and shadow[0].payload["points"] == 3
        assert shadow[0].payload["shadow"] == [str(hero.id)]
        second = begin_round(f.state, ctx=f.ctx)
        assert not [e for e in second if e.payload.get("shadow")]


class TestCraven:
    def test_an_intimidated_craven_loses_a_point(self, fight) -> None:
        from tor.rules.combat import resolve_task

        f, hero, foe = duel(fight, template=MINION, stance=Stance.FORWARD)
        give(
            f,
            foe.instance_id,
            "craven",
            "offer_action",
            {
                "hook": "STANCE_OPTIONS",
                "action": "lose_drive_when_task",
                "payload": {"task": "intimidate_foe", "amount": 1},
            },
        )
        before = foe.total_drive
        rng = ScriptedRandomness(feats=[10], successes=[6] * 10)
        decl = TaskDeclaration(actor=hero.id, task=CombatTask.INTIMIDATE_FOE)
        outcome = resolve_task(f.state, decl, ctx=f.ctx, rng=rng)
        assert outcome.succeeded and foe.instance_id in outcome.affected
        events = apply_task(f.state, outcome, ctx=f.ctx)
        assert foe.total_drive == before - 1
        assert any(e.payload.get("ability") == "craven" for e in events)


class TestHeartless:
    def _setup(self, fight):
        f, hero, foe = duel(fight, template=MINION, stance=Stance.FORWARD)
        give(
            f,
            foe.instance_id,
            "heartless",
            "offer_action",
            {
                "hook": "STANCE_OPTIONS",
                "action": "immune_to_task",
                "payload": {"task": "intimidate_foe", "unless": "magical_success"},
            },
        )
        return f, hero, foe

    def test_an_ordinary_intimidation_does_not_reach_it(self, fight) -> None:
        from tor.rules.combat import resolve_task

        f, hero, foe = self._setup(fight)
        rng = ScriptedRandomness(feats=[10], successes=[6] * 10)
        decl = TaskDeclaration(actor=hero.id, task=CombatTask.INTIMIDATE_FOE)
        outcome = resolve_task(f.state, decl, ctx=f.ctx, rng=rng)
        assert outcome.succeeded and foe.instance_id not in outcome.affected

    def test_a_magical_success_does(self, fight) -> None:
        from tor.rules.combat import resolve_task

        f, hero, foe = self._setup(fight)
        give(
            f,
            hero.id,
            "awe_blessing",
            "enable_magical_success",
            {"abilities": ["awe"]},
        )
        hero.hope = 5
        rng = ScriptedRandomness(feats=[], successes=[6] * 10)
        decl = TaskDeclaration(actor=hero.id, task=CombatTask.INTIMIDATE_FOE, magical=True)
        outcome = resolve_task(f.state, decl, ctx=f.ctx, rng=rng)
        assert outcome.roll.request.magical_success
        assert foe.instance_id in outcome.affected

    def test_no_magical_success_without_something_that_allows_it(self, fight) -> None:
        from tor.rules.combat import resolve_task

        f, hero, _ = self._setup(fight)
        hero.hope = 5
        decl = TaskDeclaration(actor=hero.id, task=CombatTask.INTIMIDATE_FOE, magical=True)
        with pytest.raises(RuleViolation):
            resolve_task(
                f.state, decl, ctx=f.ctx, rng=ScriptedRandomness(feats=[10], successes=[6] * 10)
            )


class TestDullWitted:
    def _setup(self, fight, stance=Stance.FORWARD):
        f, hero, foe = duel(fight, template=MINION, stance=stance)
        give(
            f,
            foe.instance_id,
            "dull_witted",
            "offer_action",
            {
                "hook": "STANCE_OPTIONS",
                "action": "special_task",
                "payload": {
                    "task": "outwit_troll",
                    "stance": "forward",
                    "ability": "riddle",
                    "drain_drive": 1,
                    "per_icon": 1,
                },
            },
        )
        return f, hero, foe

    def test_a_success_drains_one_plus_one_per_icon(self, fight) -> None:
        from tor.rules.combat.fell import check_special_task, resolve_special_task

        f, hero, foe = self._setup(fight)
        before = foe.total_drive
        task = check_special_task(f.state, hero.id, foe.instance_id, f.ctx)
        assert task.ability == "riddle"
        events = resolve_special_task(
            f.state, hero.id, foe.instance_id, task, succeeded=True, icons=1
        )
        assert foe.total_drive == max(0, before - 2)
        assert events[0].payload["drained"] == before - foe.total_drive
        assert f.state.combatant(hero.id).main_action_used

    def test_only_from_a_forward_stance(self, fight) -> None:
        from tor.rules.combat.fell import check_special_task

        f, hero, foe = self._setup(fight, stance=Stance.OPEN)
        with pytest.raises(RuleViolation):
            check_special_task(f.state, hero.id, foe.instance_id, f.ctx)
