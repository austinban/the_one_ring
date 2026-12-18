"""The Fellowship Phase and advancement (``15``). Example-pack values only."""

from __future__ import annotations

import pytest

from tests.rules.conftest import BLADE, MAIL, build_hero
from tor.content.pack import ContentPack
from tor.effects.bus import EffectBus
from tor.errors import RuleViolation
from tor.events import EventKind
from tor.model.hero import Heir, Hero
from tor.model.ids import AbilityId, CallingId
from tor.rules.context import RulesContext
from tor.rules.fellowship import (
    HEAL_SCARS_COST,
    FellowshipPhase,
    award_session,
    begin_fellowship_phase,
    buy_rank,
    gain_reward,
    gain_virtue,
    owed,
    rank_cost,
    remove_phase_shadow,
    take_undertaking,
    undertaking_slots,
    validate_undertakings,
)

AWE = AbilityId("awe")
SWORDS = AbilityId("swords")
VALOUR = AbilityId("valour")
WISDOM = AbilityId("wisdom")


def _ctx(pack: ContentPack, *heroes: Hero, bus: EffectBus | None = None) -> RulesContext:
    buses = {
        h.id: (bus if bus is not None and i == 0 else EffectBus()) for i, h in enumerate(heroes)
    }
    return RulesContext(gear=pack, buses=buses)  # type: ignore[arg-type]


class TestPoints:
    def test_a_session_awards_three_of_each(self) -> None:
        hero = build_hero()
        event = award_session(hero)
        assert (hero.skill_points, hero.adventure_points) == (3, 3)
        assert event.kind is EventKind.EXPERIENCE_AWARDED

    def test_per_hour_rate_is_the_callers_figure(self) -> None:
        hero = build_hero()
        award_session(hero, sessions=2, rate=4)
        assert hero.skill_points == 8


class TestPhase:
    def test_ordinary_phase_recovers_heart(self, pack: ContentPack) -> None:
        hero = build_hero(heart=5, hope=3)
        _, events = begin_fellowship_phase([hero], is_yule=False, ctx=_ctx(pack, hero))
        assert hero.hope == 8
        assert any(e.payload.get("source") == "fellowship_phase" for e in events)

    def test_yule_recovers_all_hope_ages_and_adds_wits(self, pack: ContentPack) -> None:
        hero = build_hero(wits=4, hope=1)
        _, events = begin_fellowship_phase([hero], is_yule=True, ctx=_ctx(pack, hero))
        assert hero.hope == hero.max_hope.value
        assert hero.age == 31
        assert hero.skill_points == 4
        # Routed apart from ordinary phases, so a "not Yule" limit skips it (EC-042).
        assert any(e.payload.get("source") == "yule" for e in events)

    def test_shadow_removal_once_and_in_range(self, pack: ContentPack) -> None:
        hero = build_hero()
        hero.shadow = 4
        phase = FellowshipPhase()
        with pytest.raises(RuleViolation):
            remove_phase_shadow(phase, [hero], 4, ctx=_ctx(pack, hero))
        remove_phase_shadow(phase, [hero], 2, ctx=_ctx(pack, hero))
        assert hero.shadow == 2
        with pytest.raises(RuleViolation, match="already"):
            remove_phase_shadow(phase, [hero], 1, ctx=_ctx(pack, hero))


class TestRanks:
    def test_skill_rank_uses_skill_points_and_the_ability_ladder(self, pack: ContentPack) -> None:
        hero = build_hero()  # every Skill at 2
        hero.skill_points = 20
        assert rank_cost(hero, AWE, pack) == 12
        buy_rank(hero, AWE, FellowshipPhase(), pack, ctx=_ctx(pack, hero))
        assert hero.skills[AWE] == 3
        assert hero.skill_points == 8

    def test_one_rank_per_skill_per_phase(self, pack: ContentPack) -> None:
        hero = build_hero()
        hero.skill_points = 50
        phase = FellowshipPhase()
        buy_rank(hero, AWE, phase, pack, ctx=_ctx(pack, hero))
        with pytest.raises(RuleViolation, match="already raised"):
            buy_rank(hero, AWE, phase, pack, ctx=_ctx(pack, hero))

    def test_proficiency_needs_adventure_points(self, pack: ContentPack) -> None:
        hero = build_hero()  # proficiencies at 3
        hero.skill_points = 50
        with pytest.raises(RuleViolation, match="Adventure"):
            buy_rank(hero, SWORDS, FellowshipPhase(), pack, ctx=_ctx(pack, hero))
        hero.adventure_points = 20
        buy_rank(hero, SWORDS, FellowshipPhase(), pack, ctx=_ctx(pack, hero))
        assert hero.proficiencies[SWORDS] == 4
        assert hero.adventure_points == 0

    def test_valour_or_wisdom_not_both(self, pack: ContentPack) -> None:
        hero = build_hero()
        hero.adventure_points = 30
        phase = FellowshipPhase()
        buy_rank(hero, VALOUR, phase, pack, ctx=_ctx(pack, hero))
        assert hero.valour == 2 and hero.adventure_points == 22
        assert owed(phase, hero) == ["reward"]
        with pytest.raises(RuleViolation, match="not both"):
            buy_rank(hero, WISDOM, phase, pack, ctx=_ctx(pack, hero))


class TestGains:
    def _wise(self, pack: ContentPack) -> tuple[Hero, FellowshipPhase, EffectBus]:
        hero = build_hero()
        hero.adventure_points = 8
        phase = FellowshipPhase()
        buy_rank(hero, WISDOM, phase, pack, ctx=_ctx(pack, hero))
        return hero, phase, EffectBus()

    def test_virtue_needs_a_wisdom_rank(self, pack: ContentPack) -> None:
        hero = build_hero()
        bus = EffectBus()
        with pytest.raises(RuleViolation, match="raise WISDOM"):
            gain_virtue(
                hero, "confidence", FellowshipPhase(), pack, bus=bus, ctx=_ctx(pack, hero, bus=bus)
            )

    def test_virtue_raising_a_maximum_raises_current(self, pack: ContentPack) -> None:
        hero, phase, bus = self._wise(pack)
        before = (hero.max_endurance.value, hero.endurance)
        gain_virtue(hero, "hardiness", phase, pack, bus=bus, ctx=_ctx(pack, hero, bus=bus))
        assert hero.max_endurance.value == before[0] + 2
        assert hero.endurance == before[1] + 2
        assert owed(phase, hero) == []

    def test_each_virtue_only_once(self, pack: ContentPack) -> None:
        hero, phase, bus = self._wise(pack)
        hero.virtues.append("hardiness")  # type: ignore[arg-type]
        with pytest.raises(RuleViolation, match="only once"):
            gain_virtue(hero, "hardiness", phase, pack, bus=bus, ctx=_ctx(pack, hero, bus=bus))

    def test_cultural_virtue_own_culture_at_wisdom_two(self, pack: ContentPack) -> None:
        hero, phase, bus = self._wise(pack)  # WISDOM now 2
        with pytest.raises(RuleViolation, match="another culture"):
            gain_virtue(
                hero, "second_cv_wisdom", phase, pack, bus=bus, ctx=_ctx(pack, hero, bus=bus)
            )
        gain_virtue(hero, "example_cv_guard", phase, pack, bus=bus, ctx=_ctx(pack, hero, bus=bus))
        assert "example_cv_guard" in hero.virtues

    def test_virtue_choices_are_required(self, pack: ContentPack) -> None:
        hero, phase, bus = self._wise(pack)
        with pytest.raises(RuleViolation, match="requires"):
            gain_virtue(hero, "mastery", phase, pack, bus=bus, ctx=_ctx(pack, hero, bus=bus))

    def test_reward_on_owned_matching_item_once(self, pack: ContentPack) -> None:
        hero = build_hero()
        hero.adventure_points = 16
        phase = FellowshipPhase()
        bus = EffectBus()
        buy_rank(hero, VALOUR, phase, pack, ctx=_ctx(pack, hero, bus=bus))
        with pytest.raises(RuleViolation, match="applies to"):
            gain_reward(
                hero, "fell", str(MAIL), phase, pack, bus=bus, ctx=_ctx(pack, hero, bus=bus)
            )
        gain_reward(hero, "fell", str(BLADE), phase, pack, bus=bus, ctx=_ctx(pack, hero, bus=bus))
        assert hero.gear.weapons[0].upgrades.rewards == ["fell"]
        hero.validate()
        phase2 = FellowshipPhase()
        hero.adventure_points = 12
        buy_rank(hero, VALOUR, phase2, pack, ctx=_ctx(pack, hero, bus=bus))
        with pytest.raises(RuleViolation, match="once per item"):
            gain_reward(
                hero, "fell", str(BLADE), phase2, pack, bus=bus, ctx=_ctx(pack, hero, bus=bus)
            )


class TestUndertakings:
    def test_slots(self) -> None:
        heroes = [build_hero("a"), build_hero("b"), build_hero("c")]
        assert undertaking_slots(FellowshipPhase(), heroes) == 2
        assert undertaking_slots(FellowshipPhase(is_yule=True), heroes) == 4

    def test_yule_only_outside_yule_is_refused(self, pack: ContentPack) -> None:
        with pytest.raises(RuleViolation, match="Yule"):
            validate_undertakings([("heal_scars", "hero")], FellowshipPhase(), [build_hero()], pack)

    def test_distinct_unless_yule_activity(self, pack: ContentPack) -> None:
        heroes = [build_hero("a"), build_hero("b")]
        with pytest.raises(RuleViolation, match="already been chosen"):
            validate_undertakings(
                [("write_a_song", None), ("write_a_song", None)], FellowshipPhase(), heroes, pack
            )
        validate_undertakings(
            [("heal_scars", "a"), ("heal_scars", "b")], FellowshipPhase(is_yule=True), heroes, pack
        )

    def test_extra_must_be_a_calling_freebie(self, pack: ContentPack) -> None:
        heroes = [build_hero()]  # example_calling: strengthen_fellowship
        with pytest.raises(RuleViolation, match="free"):
            validate_undertakings(
                [("write_a_song", None), ("meet_patron", None)], FellowshipPhase(), heroes, pack
            )
        validate_undertakings(
            [("write_a_song", None), ("strengthen_fellowship", None)],
            FellowshipPhase(),
            heroes,
            pack,
        )
        heroes[0].calling = CallingId("second_calling")
        validate_undertakings(
            [("write_a_song", None), ("gather_rumours", None)], FellowshipPhase(), heroes, pack
        )

    def test_heal_scars_spends_five_adventure_points(self, pack: ContentPack) -> None:
        hero = build_hero()
        hero.shadow, hero.shadow_scars = 3, 2
        phase = FellowshipPhase(is_yule=True)
        hero.adventure_points = HEAL_SCARS_COST - 1
        with pytest.raises(RuleViolation, match="costs"):
            take_undertaking(phase, "heal_scars", hero, [hero], pack, ctx=_ctx(pack, hero))
        hero.adventure_points = HEAL_SCARS_COST
        take_undertaking(phase, "heal_scars", hero, [hero], pack, ctx=_ctx(pack, hero))
        assert (hero.shadow_scars, hero.shadow, hero.adventure_points) == (1, 2, 0)
        assert phase.undertakings == [("heal_scars", "hero")]

    def test_raise_an_heir_capped_by_treasure_points_and_reserve(self, pack: ContentPack) -> None:
        hero = build_hero()
        hero.heir = Heir(name="Young One", reserve=17)
        hero.adventure_points = 9
        phase = FellowshipPhase(is_yule=True)
        take_undertaking(
            phase, "raise_an_heir", hero, [hero], pack, ctx=_ctx(pack, hero), treasure=4
        )
        assert hero.heir.reserve == 20
        assert hero.adventure_points == 6

    def test_phase_round_trips(self) -> None:
        phase = FellowshipPhase(is_yule=True, destination="Bree")
        phase.purchases["a"] = {"awe": 1}
        phase.owed["a"] = ["virtue"]
        phase.undertakings.append(("heal_scars", "a"))
        assert FellowshipPhase.from_json(phase.to_json()) == phase


class TestSongs:
    def test_write_and_sing_once(self) -> None:
        from tor.effects.hooks import SceneKind
        from tor.rules.fellowship import begin_song, reset_songs, write_song

        songs: list = []
        song = write_song(songs, "The Road Goes Ever On", "walking_song")
        with pytest.raises(RuleViolation, match="already knows"):
            write_song(songs, "the road goes ever on", "lay")
        with pytest.raises(RuleViolation, match="not a"):
            write_song(songs, "Odd", "dirge")
        with pytest.raises(RuleViolation, match="suits"):
            begin_song(song, SceneKind.COUNCIL)
        begin_song(song, SceneKind.JOURNEY)
        with pytest.raises(RuleViolation, match="already been sung"):
            begin_song(song, SceneKind.JOURNEY)
        reset_songs(songs)
        assert not song.spent

    def test_heartened_hero_ignores_weary_on_rolls(self, pack: ContentPack) -> None:
        from tor.rolls import build_request
        from tor.rules.fellowship import end_venture, hearten

        hero = build_hero()
        hero.conditions.weary = True
        assert build_request(hero, AWE, bus=EffectBus(), weary=True).weary
        hearten(hero)
        assert not build_request(hero, AWE, bus=EffectBus(), weary=True).weary
        assert hero.conditions.weary  # the condition itself stays
        end_venture([hero])
        assert build_request(hero, AWE, bus=EffectBus(), weary=True).weary
