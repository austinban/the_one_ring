"""The Eye of Mordor (``14``; core rules pp. 169-173)."""

from __future__ import annotations

import pytest

from tor.dice import FeatFace, FeatValue
from tor.errors import RuleViolation
from tor.events import EventKind
from tor.model.conditions import RegionType
from tor.rolls import Degree, Outcome, RollPurpose, RollRequest, RollResult
from tor.rules.eye import (
    EyeState,
    HuntModifier,
    MagicLevel,
    begin_adventuring_phase,
    begin_fellowship_phase,
    count_famous_items,
    note_magic,
    note_roll,
    note_shadow_gain,
    raise_awareness,
    resolve_revelation,
    set_hunt_modifiers,
    set_region,
    starting_awareness,
)


def _roll(kept: FeatValue, shown: tuple[FeatValue, ...] | None = None) -> RollResult:
    return RollResult(
        request=RollRequest(purpose=RollPurpose.SKILL),
        feat_dice=shown or (kept,),
        kept_feat=kept,
        success_dice=(),
        total=0,
        outcome=Outcome.FAILURE,
        degree=Degree.NONE,
        icons=0,
    )


def _kinds(events) -> list[EventKind]:
    return [e.kind for e in events]


class TestStartingAwareness:
    def test_only_the_highest_culture_entry_counts(self) -> None:
        # A Hobbit (0), a Dwarf (1) and two Elves (2): the base is 2, not 5.
        assert starting_awareness([0, 1, 2, 2], [1, 1, 1, 1]) == 2

    def test_each_hero_of_valour_four_or_more_adds_one(self) -> None:
        assert starting_awareness([0, 0, 0], [3, 4, 6]) == 2

    def test_each_famous_item_adds_one_ec_035(self) -> None:
        assert starting_awareness([1], [1], famous_items=2) == 3

    def test_an_empty_company_starts_at_zero(self) -> None:
        assert starting_awareness([], []) == 0

    def test_famous_items_are_those_with_enchanted_or_dormant_qualities(self) -> None:
        from tor.model.gear import Upgrades

        class Item:
            def __init__(self, upgrades: Upgrades) -> None:
                self.upgrades = upgrades

        plain = Item(Upgrades())
        rewarded = Item(Upgrades(rewards=["keen"]))
        famous = Item(Upgrades(enchanted=["foe_slaying"]))
        sleeping = Item(Upgrades(dormant=["luminescence"]))
        assert count_famous_items([plain, rewarded, famous, sleeping]) == 2


class TestThreshold:
    @pytest.mark.parametrize(
        ("region", "threshold"),
        [(RegionType.BORDER, 18), (RegionType.WILD, 16), (RegionType.DARK, 14)],
    )
    def test_the_region_sets_the_threshold(self, region: RegionType, threshold: int) -> None:
        assert EyeState(region=region).threshold() == threshold

    def test_modifiers_stack(self) -> None:
        state = EyeState(region=RegionType.WILD)
        set_hunt_modifiers(state, [HuntModifier.DISCREET, HuntModifier.HUNTED])
        assert state.threshold() == 16 + 2 - 4

    def test_a_modifier_applies_once(self) -> None:
        state = EyeState()
        set_hunt_modifiers(state, [HuntModifier.WIZARDS_BLESSING] * 3)
        assert state.threshold() == 22

    def test_moving_into_a_darker_region_can_reveal_the_company(self) -> None:
        state = EyeState(awareness=15, region=RegionType.BORDER)
        assert set_region(state, RegionType.WILD) == []
        events = set_region(state, RegionType.DARK)
        assert _kinds(events) == [EventKind.COMPANY_REVEALED]
        assert state.revelation_pending


class TestTriggers:
    def test_an_eye_outside_combat_adds_one(self) -> None:
        state = EyeState()
        note_roll(state, _roll(FeatFace.EYE), by_hero=True, in_combat=False)
        assert state.awareness == 1

    def test_no_eye_no_increase(self) -> None:
        state = EyeState()
        note_roll(state, _roll(FeatFace.RUNE), by_hero=True, in_combat=False)
        note_roll(state, _roll(10), by_hero=True, in_combat=False)
        assert state.awareness == 0

    def test_eyes_in_combat_do_not_count(self) -> None:
        state = EyeState()
        note_roll(state, _roll(FeatFace.EYE), by_hero=True, in_combat=True)
        assert state.awareness == 0

    def test_loremaster_rolls_do_not_count(self) -> None:
        state = EyeState()
        note_roll(state, _roll(FeatFace.EYE), by_hero=False, in_combat=False)
        assert state.awareness == 0

    def test_the_loremaster_can_grade_an_eye(self) -> None:
        state = EyeState()
        note_roll(state, _roll(FeatFace.EYE), by_hero=True, in_combat=False, weight=3)
        note_roll(state, _roll(FeatFace.EYE), by_hero=True, in_combat=False, weight=None)
        assert state.awareness == 3

    def test_a_discarded_eye_on_a_favoured_roll_does_not_count_ec_036(self) -> None:
        state = EyeState()
        note_roll(state, _roll(7, shown=(FeatFace.EYE, 7)), by_hero=True, in_combat=False)
        assert state.awareness == 0

    def test_shadow_outside_combat_adds_point_for_point(self) -> None:
        state = EyeState()
        note_shadow_gain(state, 3, in_combat=False)
        note_shadow_gain(state, 2, in_combat=True)
        assert state.awareness == 3

    @pytest.mark.parametrize(
        ("level", "points"),
        [(MagicLevel.LESSER, 1), (MagicLevel.MAJOR, 2), (MagicLevel.POWERFUL, 3)],
    )
    def test_magic_scales_with_the_spell(self, level: MagicLevel, points: int) -> None:
        state = EyeState()
        note_magic(state, level)
        assert state.awareness == points

    def test_discreet_magic_draws_nothing(self) -> None:
        state = EyeState()
        note_magic(state, MagicLevel.POWERFUL, conspicuous=False)
        assert state.awareness == 0

    def test_awareness_events_are_for_the_loremaster(self) -> None:
        events = raise_awareness(EyeState(), 1, reason="test")
        assert all(e.gm_only for e in events)


class TestRevelation:
    def test_reaching_the_threshold_reveals_the_company_once(self) -> None:
        state = EyeState(awareness=17)
        events = raise_awareness(state, 1, reason="test")
        assert EventKind.COMPANY_REVEALED in _kinds(events)
        assert state.revealed and state.revelation_pending
        # Held off until the Loremaster plays it out: no second reveal meanwhile (EC-037).
        assert EventKind.COMPANY_REVEALED not in _kinds(raise_awareness(state, 2, reason="test"))
        assert state.awareness == 20

    def test_resolving_resets_to_the_starting_score(self) -> None:
        state = EyeState(starting_awareness=3, awareness=18, revelation_pending=True)
        events = resolve_revelation(state, episode="a_weariness_of_the_heart")
        assert _kinds(events) == [EventKind.REVELATION_RESOLVED]
        assert state.awareness == 3 and not state.revelation_pending

    def test_there_is_nothing_to_resolve_while_hidden(self) -> None:
        with pytest.raises(RuleViolation):
            resolve_revelation(EyeState())

    def test_a_threshold_at_the_starting_score_reveals_again_at_once(self) -> None:
        state = EyeState(starting_awareness=10, awareness=10, region=RegionType.DARK)
        set_hunt_modifiers(state, [HuntModifier.HUNTED])  # 14 - 4 = 10
        assert state.revelation_pending
        events = resolve_revelation(state)
        assert EventKind.COMPANY_REVEALED in _kinds(events)


class TestPhases:
    def test_the_fellowship_phase_suspends_the_tally(self) -> None:
        state = EyeState(awareness=5)
        begin_fellowship_phase(state)
        assert raise_awareness(state, 4, reason="test") == []
        note_shadow_gain(state, 2, in_combat=False)
        assert state.awareness == 5

    def test_a_new_adventuring_phase_resets_to_the_new_starting_score(self) -> None:
        state = EyeState(starting_awareness=1, awareness=12, revelation_pending=True)
        begin_fellowship_phase(state)
        begin_adventuring_phase(state, 3)
        assert state.awareness == 3 and state.starting_awareness == 3
        assert not state.suspended and not state.revelation_pending
        raise_awareness(state, 1, reason="test")
        assert state.awareness == 4
