"""Cultural Virtues that change a fight (core rules pp. 82-87).

Each is built inline from its factory so the test reads as the rule it checks.
"""

from __future__ import annotations

import pytest
from conftest import BRUTE, build_adversary, build_hero
from test_combat_attack import duel, strike, swing

from tor.dice import ScriptedRandomness
from tor.effects.bus import EffectKind, EffectSource
from tor.effects.library import build_effect
from tor.errors import RuleViolation
from tor.model.ids import CultureId, EffectId
from tor.rules.combat import (
    CombatTask,
    Stance,
    TaskDeclaration,
    apply_task,
    resolve_task,
    set_stance,
)
from tor.rules.combat.attack import attack_target_number

SOURCE = EffectSource.culture("virtue")


def give(f, ref, effect_id: str, factory: str, params: dict) -> EffectId:
    eid = EffectId(effect_id)
    f.buses[ref].register(build_effect(eid, EffectKind.CULTURAL_VIRTUE, factory, params), SOURCE)
    return eid


def secondary(f, ref, name, task, stance, **params) -> EffectId:
    return give(f, ref, name, "secondary_action_task", {"task": task, "stance": stance, **params})


def task(f, hero, kind, *, secondary=False, companion=None, successes=6):
    decl = TaskDeclaration(actor=hero.id, task=kind, as_secondary=secondary, companion=companion)
    rng = ScriptedRandomness(feats=[10], successes=[successes] * 10)
    outcome = resolve_task(f.state, decl, ctx=f.ctx, rng=rng)
    return outcome, apply_task(f.state, outcome, ctx=f.ctx)


class TestSmallFolk:
    def test_two_more_parry_against_an_engaged_foe(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        give(
            f,
            hero.id,
            "small_folk",
            "numeric_modifier",
            {
                "hook": "MODIFY_PARRY",
                "delta": 2,
                "predicate": {"flag": "engaged_with_bigger_creature"},
            },
        )
        h, c = f.state.combatant(hero.id), f.state.combatant(foe.instance_id)
        apart = attack_target_number(c, h, ctx=f.ctx)
        h.engaged_with.add(c.ref)
        c.engaged_with.add(h.ref)
        assert attack_target_number(c, h, ctx=f.ctx) == apart + 2

    def test_rearward_with_only_one_companion_in_close_combat(self, fight) -> None:
        f = fight()
        hob = f.hero(build_hero("hob"), stance=None)
        f.hero(build_hero("pal"), stance=Stance.FORWARD)
        f.foe(build_adversary(f.pack, BRUTE))
        with pytest.raises(RuleViolation):
            set_stance(f.state, hob.id, Stance.REARWARD, ctx=f.ctx)
        give(
            f,
            hob.id,
            "small_folk_rear",
            "set_flag",
            {"hook": "STANCE_OPTIONS", "flag": "rearward_relaxed"},
        )
        set_stance(f.state, hob.id, Stance.REARWARD, ctx=f.ctx)
        assert f.state.combatant(hob.id).stance is Stance.REARWARD

    def test_but_never_when_the_enemy_outnumbers_them_too_far(self, fight) -> None:
        f = fight()
        hob = f.hero(build_hero("hob"), stance=None)
        f.hero(build_hero("pal"), stance=Stance.FORWARD)
        for i in range(5):
            f.foe(build_adversary(f.pack, BRUTE, f"foe{i}"))
        give(
            f,
            hob.id,
            "small_folk_rear",
            "set_flag",
            {"hook": "STANCE_OPTIONS", "flag": "rearward_relaxed"},
        )
        with pytest.raises(RuleViolation):
            set_stance(f.state, hob.id, Stance.REARWARD, ctx=f.ctx)


class TestHighDestiny:
    def _destined(self, f, hero):
        give(
            f,
            hero.id,
            "high_destiny",
            "set_flag",
            {
                "hook": "WOUND_INTERCEPT",
                "flag": "deadly_wound_saved",
                "usage": {"scope": "career", "limit": 1},
            },
        )

    def test_the_first_deadly_wound_leaves_the_hero_alive(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        self._destined(f, hero)
        hero.conditions.wounded = True
        rating = foe.template.attacks[0].rating
        _, outcome = strike(f, foe, hero, feats=(10,), successes=(6,) * rating, prot_feat=1)
        assert outcome.wound is not None
        assert outcome.wound.saved_by == EffectId("high_destiny")
        assert not outcome.wound.dying

    def test_only_once(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        self._destined(f, hero)
        hero.conditions.wounded = True
        rating = foe.template.attacks[0].rating
        strike(f, foe, hero, feats=(10,), successes=(6,) * rating, prot_feat=1)
        _, outcome = strike(f, foe, hero, feats=(10,), successes=(6,) * rating, prot_feat=1)
        assert outcome.wound is not None and outcome.wound.dying


class TestDragonSlayer:
    def test_favoured_against_might_two_or_more(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)  # Might 2
        give(
            f,
            hero.id,
            "dragon_slayer",
            "favour_rolls",
            {"purpose": "attack", "predicate": {"flag": "target_might_2_plus"}},
        )
        attack, _ = swing(f, hero, foe, feats=(1, 1), successes=(1, 1, 1))
        assert "dragon_slayer" in attack.roll.request.favoured_sources


class TestSecondaryActions:
    def test_baruk_khazad_intimidates_and_favours_the_next_attack(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE, stance=Stance.FORWARD)
        secondary(
            f,
            hero.id,
            "baruk",
            "intimidate_foe",
            "forward",
            usage={"scope": "combat", "limit": 1},
            grant={"attack_favoured": True},
        )
        task(f, hero, CombatTask.INTIMIDATE_FOE, secondary=True)
        c = f.state.combatant(hero.id)
        assert c.secondary_action_used and not c.main_action_used
        attack, _ = swing(f, hero, foe, feats=(1, 1), successes=(1,) * 4)
        assert "baruk" in attack.roll.request.favoured_sources
        assert c.round_flags.attack_favoured == ""

    def test_once_per_combat(self, fight) -> None:
        f, hero, _ = duel(fight, template=BRUTE, stance=Stance.FORWARD)
        secondary(
            f,
            hero.id,
            "baruk",
            "intimidate_foe",
            "forward",
            usage={"scope": "combat", "limit": 1},
            grant={"attack_favoured": True},
        )
        task(f, hero, CombatTask.INTIMIDATE_FOE, secondary=True)
        f.state.combatant(hero.id).secondary_action_used = False
        with pytest.raises(RuleViolation):
            task(f, hero, CombatTask.INTIMIDATE_FOE, secondary=True)

    def test_royalty_revealed_inspires_the_company_next_round(self, fight) -> None:
        f = fight()
        king = f.hero(build_hero("king"), stance=Stance.OPEN)
        pal = f.hero(build_hero("pal"), stance=Stance.FORWARD)
        f.foe(build_adversary(f.pack, BRUTE))
        secondary(
            f,
            king.id,
            "royalty",
            "rally_comrades",
            "open",
            usage={"scope": "combat", "limit": 1},
            grant={"company_inspired_next_round": True},
        )
        task(f, king, CombatTask.RALLY_COMRADES, secondary=True)
        for ref in (king.id, pal.id):
            assert f.state.combatant(ref).pending_flags.inspired == "royalty"

    def test_deadly_archery_needs_a_bow(self, fight) -> None:
        f, hero, _ = duel(fight, template=BRUTE, stance=Stance.REARWARD)
        secondary(f, hero.id, "archery", "prepare_shot", "rearward", weapons=["example_bow"])
        with pytest.raises(RuleViolation):
            task(f, hero, CombatTask.PREPARE_SHOT, secondary=True)

    def test_dwarf_friend_shields_the_dwarf_focus_and_back(self, fight) -> None:
        f = fight()
        barding = f.hero(build_hero("bard"), stance=Stance.DEFENSIVE)
        dwarf = f.hero(build_hero("dwarf"), stance=Stance.DEFENSIVE)
        f.foe(build_adversary(f.pack, BRUTE))
        dwarf.culture = CultureId("dwarves")
        barding.fellowship_focus = [dwarf.id]
        secondary(
            f,
            barding.id,
            "dwarf_friend",
            "protect_companion",
            "defensive",
            companion_focus_culture="dwarves",
        )
        task(f, barding, CombatTask.PROTECT_COMPANION, secondary=True, companion=dwarf.id)
        assert f.state.combatant(barding.id).secondary_action_used
        task(f, dwarf, CombatTask.PROTECT_COMPANION, secondary=True, companion=barding.id)
        assert f.state.combatant(dwarf.id).secondary_action_used

    def test_but_not_a_companion_who_is_not_the_focus(self, fight) -> None:
        f = fight()
        barding = f.hero(build_hero("bard"), stance=Stance.DEFENSIVE)
        other = f.hero(build_hero("other"), stance=Stance.DEFENSIVE)
        f.foe(build_adversary(f.pack, BRUTE))
        other.culture = CultureId("dwarves")
        secondary(
            f,
            barding.id,
            "dwarf_friend",
            "protect_companion",
            "defensive",
            companion_focus_culture="dwarves",
        )
        with pytest.raises(RuleViolation):
            task(f, barding, CombatTask.PROTECT_COMPANION, secondary=True, companion=other.id)
