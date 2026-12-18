"""Hate and Resolve limits (core rules p. 143; spec 12.2).

A creature spends at most its Might in drive each round, a creature that starts a round
with none left is Weary on its attack and PROTECTION rolls, and an adversary target may
spend drive for +1d on PROTECTION.
"""

from __future__ import annotations

import pytest
from conftest import BRUTE, LURKER
from test_combat_attack import blade_form, duel, strike, swing

from tor.dice import ScriptedRandomness
from tor.errors import RuleViolation
from tor.rules.combat.attack import (
    AttackDeclaration,
    SpendPlan,
    resolve_attack,
    roll_attack,
)


class TestPerRoundCap:
    def test_a_creature_spends_no_more_than_its_might_a_round(self, fight) -> None:
        _, _, foe = duel(fight, template=LURKER)
        might = foe.template.might
        foe.bonus_drive = 10
        foe.spend_drive(might)
        assert not foe.can_spend(1)
        with pytest.raises(RuleViolation):
            foe.spend_drive(1)

    def test_the_cap_resets_as_the_round_begins(self, fight) -> None:
        _, _, foe = duel(fight, template=LURKER)
        foe.bonus_drive = 10
        foe.spend_drive(foe.template.might)
        foe.begin_round()
        assert foe.can_spend(1)
        foe.spend_drive(1)

    def test_automatic_interceptors_respect_the_cap(self, fight) -> None:
        from tor.effects.bus import EffectSource

        f, hero, foe = duel(fight, template=LURKER)
        f.register(foe.instance_id, "deathless", EffectSource.acquired("fell_ability"))
        foe.bonus_drive = 10
        foe.spend_drive(foe.template.might)
        _, outcome = swing(f, hero, foe, feats=(10,), successes=(6, 6, 6))
        assert outcome.wound.cancelled_by is None, "nothing left to spend this round"


class TestWearyCreature:
    def test_a_creature_out_of_drive_attacks_weary(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        foe.drive.spend(foe.drive.current)
        foe.begin_round()
        assert foe.weary_this_round
        attack, _ = strike(
            f, foe, hero, feats=(10,), successes=(1,) * foe.template.attacks[0].rating
        )
        assert attack.roll.request.weary

    def test_and_rolls_protection_weary(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        foe.drive.spend(foe.drive.current)
        foe.begin_round()
        _, outcome = swing(f, hero, foe, feats=(10,), successes=(6, 6, 6))
        assert outcome.protection is not None
        assert outcome.protection.roll.request.weary

    def test_spending_the_last_point_waits_for_the_next_round(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        foe.begin_round()
        foe.drive.spend(foe.drive.current)
        attack, _ = strike(
            f, foe, hero, feats=(10,), successes=(1,) * foe.template.attacks[0].rating
        )
        assert not attack.roll.request.weary


class TestProtectionDrive:
    def test_a_target_may_spend_drive_for_a_die_on_protection(self, fight) -> None:
        f, hero, foe = duel(fight, template=BRUTE)
        before = foe.total_drive
        decl = AttackDeclaration(
            attacker=hero.id,
            target=foe.instance_id,
            form=blade_form(f, hero),
            target_spend_drive=1,
        )
        attack = roll_attack(
            f.state, decl, ctx=f.ctx, rng=ScriptedRandomness(feats=[10], successes=[6, 6, 6])
        )
        armour = foe.template.armour
        prot = ScriptedRandomness(feats=[1, 1], successes=[1] * (armour + 1))
        outcome = resolve_attack(
            f.state,
            attack,
            SpendPlan(),
            ctx=f.ctx,
            rng=prot,
            severity_table=f.pack.table("wound_severity"),
        )
        assert outcome.protection is not None
        assert outcome.protection.roll.request.bonus_dice == 1
        assert len(outcome.protection.roll.success_dice) == armour + 1
        assert foe.total_drive == before - 1


class TestDeathlessReturn:
    def _give(self, f, ref, bane_suppressed: bool) -> None:
        from tor.effects.bus import EffectKind, EffectSource
        from tor.effects.library import build_effect
        from tor.model.ids import EffectId

        effect = build_effect(
            EffectId("deathless_undying"),
            EffectKind.FELL_ABILITY,
            "spend_drive_for",
            {
                "hook": "DAMAGE_INTERCEPT",
                "cost": 1,
                "trigger": "would_reach_zero",
                "grant": {"restore_full_endurance": True},
                "bane_suppressed": bane_suppressed,
            },
        )
        f.buses[ref].register(effect, EffectSource.acquired("fell_ability"))

    def test_a_bane_weapon_stops_the_return_to_full_endurance(self, fight) -> None:
        from tor.model.conditions import CreatureType

        f, hero, foe = duel(fight, template=LURKER)
        self._give(f, foe.instance_id, bane_suppressed=True)
        foe.endurance = 1
        hero.gear.weapons[0].banes = frozenset({CreatureType.SPIDERS})
        _, outcome = swing(f, hero, foe, feats=(2,), successes=(6, 6, 6))
        assert outcome.intercepted_by is None

    def test_without_one_it_returns(self, fight) -> None:
        f, hero, foe = duel(fight, template=LURKER)
        self._give(f, foe.instance_id, bane_suppressed=True)
        foe.endurance = 1
        _, outcome = swing(f, hero, foe, feats=(2,), successes=(6, 6, 6))
        assert outcome.intercepted_by == "deathless_undying"
