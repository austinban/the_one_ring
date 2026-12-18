"""First Aid (08.8, 08.9), checked against core rules p. 101 (EC-005 in the host project)."""

from __future__ import annotations

import pytest

from tests.rules.test_resources import make_ctx, make_hero
from tor.dice import ScriptedRandomness
from tor.errors import RuleViolation
from tor.events import EventKind
from tor.model.conditions import ConditionSet
from tor.model.ids import AbilityId
from tor.rolls import RollPurpose, RollRequest, RollResult, resolve
from tor.rules.resources import first_aid


def healing(*, success: bool, icons: int = 0) -> RollResult:
    """A two-die HEALING roll against TN 14.

    Success: Feat 10 plus two dice (6s for icons, 4s otherwise), always at least 18.
    Failure: Feat 1 plus two 1s, a total of 3.
    """
    faces = [6] * icons + [4] * (2 - icons) if success else [1, 1]
    req = RollRequest(
        ability=AbilityId("healing"),
        rating=len(faces),
        target_number=14,
        purpose=RollPurpose.FIRST_AID,
    )
    return resolve(req, ScriptedRandomness(feats=[10 if success else 1], successes=faces))


def wounded(days: int, **kw: object):
    return make_hero(conditions=ConditionSet(wounded=True), injury_days=days, **kw)


class TestInjury:
    def test_success_removes_one_day_plus_one_per_icon(self) -> None:
        hero = wounded(7)
        events = first_aid(hero, healing(success=True, icons=2), today=1, ctx=make_ctx(hero))
        assert hero.injury_days == 4  # 7 - (1 + 2)
        assert events[0].kind is EventKind.FIRST_AID_RESOLVED

    def test_never_below_one_day(self) -> None:
        hero = wounded(2)
        first_aid(hero, healing(success=True, icons=2), today=1, ctx=make_ctx(hero))
        assert hero.injury_days == 1

    def test_only_one_successful_first_aid(self) -> None:
        hero = wounded(8)
        first_aid(hero, healing(success=True), today=1, ctx=make_ctx(hero))
        with pytest.raises(RuleViolation, match="already received"):
            first_aid(hero, healing(success=True), today=5, ctx=make_ctx(hero))

    def test_failure_blocks_a_retry_until_the_next_day(self) -> None:
        hero = wounded(8)
        first_aid(hero, healing(success=False), today=3, ctx=make_ctx(hero))
        assert hero.injury_days == 8
        with pytest.raises(RuleViolation, match="a day has passed"):
            first_aid(hero, healing(success=True), today=3, ctx=make_ctx(hero))
        first_aid(hero, healing(success=True), today=4, ctx=make_ctx(hero))
        assert hero.injury_days == 7

    def test_needs_a_severe_injury(self) -> None:
        hero = make_hero()
        with pytest.raises(RuleViolation, match="no Severe injury"):
            first_aid(hero, healing(success=True), today=1, ctx=make_ctx(hero))

    def test_must_be_a_first_aid_healing_roll(self) -> None:
        hero = wounded(5)
        req = RollRequest(
            ability=AbilityId("lore"), rating=1, target_number=14, purpose=RollPurpose.FIRST_AID
        )
        roll = resolve(req, ScriptedRandomness(feats=[10], successes=[4]))
        with pytest.raises(RuleViolation, match="HEALING"):
            first_aid(hero, roll, today=1, ctx=make_ctx(hero))


class TestDying:
    def test_success_saves_and_adds_ten_days_less_removed(self) -> None:
        hero = wounded(3, endurance=0, dying=True)
        first_aid(hero, healing(success=True, icons=1), today=1, ctx=make_ctx(hero))
        assert not hero.dying and hero.endurance == 1
        assert hero.injury_days == 3 + (10 - 2)
        assert hero.first_aid_received

    def test_failure_leaves_them_dying_and_allows_another_try(self) -> None:
        hero = wounded(3, endurance=0, dying=True)
        first_aid(hero, healing(success=False), today=1, ctx=make_ctx(hero))
        assert hero.dying
        first_aid(hero, healing(success=True), today=1, ctx=make_ctx(hero))
        assert not hero.dying
