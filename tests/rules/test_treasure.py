"""Treasure, Hoards, Blessings and Famous gear (``13``). Example-pack values only."""

from __future__ import annotations

import pytest

from tests.rules.conftest import BLADE, MAIL, build_hero
from tor.content.pack import ContentPack
from tor.dice import FeatFace, ScriptedRandomness
from tor.effects.bus import EffectBus, EffectSource
from tor.effects.hooks import Hook
from tor.errors import RuleViolation
from tor.events import EventKind
from tor.model.gear import (
    Craftsmanship,
    MagicalItem,
    MagicalItemKind,
    PreciousObject,
    WeaponInstance,
)
from tor.model.hero import RewardInstance
from tor.model.ids import AbilityId, EffectId, ItemId
from tor.rolls import RollPurpose, build_request
from tor.rules.context import RulesContext
from tor.rules.fellowship import (
    FellowshipPhase,
    awaken_for_valour,
    buy_rank,
    take_undertaking,
    visit_treasury,
)
from tor.rules.resources import recompute_load
from tor.rules.treasure import (
    Curse,
    CursedItem,
    HoardGrade,
    add_magical_item,
    check_allocation,
    famous_item_problems,
    lift_curse,
    magical_find,
    offer_precious_object,
    reveal_blessings,
    roll_blessings,
    roll_hoard,
    roll_precious_object,
    set_aside_precious,
    shadow_taint_points,
    take_hold,
)

AWE = AbilityId("awe")


def _ctx(pack: ContentPack, hero, bus: EffectBus) -> RulesContext:  # type: ignore[no-untyped-def]
    return RulesContext(gear=pack, buses={hero.id: bus})  # type: ignore[arg-type]


class TestHoards:
    def test_value_times_company_and_one_find_per_icon(self) -> None:
        rng = ScriptedRandomness(feats=[FeatFace.RUNE, 3, FeatFace.EYE, 10], successes=[4, 5, 2, 6])
        out = roll_hoard(HoardGrade.GREATER, 3, rng)
        assert out.treasure == 27
        assert [(f.kind, f.from_eye, f.shadow) for f in out.finds] == [
            (MagicalItemKind.ARTEFACT, False, 0),
            (MagicalItemKind.FAMOUS, True, 3),
        ]
        assert rng.exhausted

    def test_magical_treasure_table(self) -> None:
        kinds = [magical_find(n, from_eye=True) for n in range(1, 7)]
        assert [k.kind for k in kinds] == [MagicalItemKind.ARTEFACT] * 3 + [
            MagicalItemKind.WONDROUS
        ] * 2 + [MagicalItemKind.FAMOUS]
        assert [k.shadow for k in kinds] == [1, 1, 1, 2, 2, 3]

    def test_every_point_is_shared_out(self) -> None:
        check_allocation(9, {"a": 4, "b": 5})
        with pytest.raises(RuleViolation):
            check_allocation(9, {"a": 4, "b": 4})


class TestBlessings:
    def test_custom_group_follows_the_books_order(self) -> None:
        # Group 5 (Custom), then 1-2: Courtesy, though the Skill grid puts Song first.
        assert roll_blessings(MagicalItemKind.ARTEFACT, ScriptedRandomness(successes=[5, 1])) == (
            AbilityId("courtesy"),
        )

    def test_a_wondrous_item_blesses_two_different_skills(self) -> None:
        rng = ScriptedRandomness(successes=[1, 1, 1, 2, 6, 6])
        assert roll_blessings(MagicalItemKind.WONDROUS, rng) == (AWE, AbilityId("lore"))

    def test_a_blessing_gives_two_dice_a_magical_success_and_one_load(
        self, pack: ContentPack
    ) -> None:
        hero = build_hero()
        bus = EffectBus()
        before = recompute_load(hero, ctx=_ctx(pack, hero, bus))
        add_magical_item(hero, MagicalItem("Circlet", MagicalItemKind.ARTEFACT, (AWE,)), bus=bus)
        assert recompute_load(hero, ctx=_ctx(pack, hero, bus)) == before + 1
        req = build_request(
            hero, AWE, bus=bus, purpose=RollPurpose.SKILL, target_number=14, magical_success=True
        )
        assert req.bonus_dice == 2 and req.magical_success
        other = build_request(
            hero, AbilityId("lore"), bus=bus, purpose=RollPurpose.SKILL, target_number=14
        )
        assert other.bonus_dice == 0
        with pytest.raises(RuleViolation):
            build_request(
                hero,
                AbilityId("lore"),
                bus=bus,
                purpose=RollPurpose.SKILL,
                target_number=14,
                magical_success=True,
            )

    def test_blessing_count_must_fit_the_kind(self) -> None:
        with pytest.raises(RuleViolation, match="2 Blessing"):
            add_magical_item(
                build_hero(),
                MagicalItem("Cloak", MagicalItemKind.WONDROUS, (AWE,)),
                bus=EffectBus(),
            )


class TestFamousItems:
    def test_needs_an_enchanted_reward_and_no_superseded_pair(self, pack: ContentPack) -> None:
        problems = famous_item_problems(
            ["close_fitting"],
            item_type="armour",
            craftsmanship=Craftsmanship.DWARVEN,
            has_banes=False,
            pack=pack,
        )
        assert any("Enchanted Reward" in p for p in problems)
        problems = famous_item_problems(
            ["ancient_close_fitting", "close_fitting"],
            item_type="armour",
            craftsmanship=Craftsmanship.DWARVEN,
            has_banes=False,
            pack=pack,
        )
        assert any("descriptor" in p for p in problems)
        assert (
            famous_item_problems(
                ["ancient_close_fitting", "cunning_make"],
                item_type="armour",
                craftsmanship=Craftsmanship.DWARVEN,
                has_banes=False,
                pack=pack,
            )
            == []
        )

    def test_bane_requirement(self, pack: ContentPack) -> None:
        problems = famous_item_problems(
            ["gleam_of_wrath"],
            item_type="weapon",
            craftsmanship=Craftsmanship.ELVEN,
            has_banes=False,
            pack=pack,
        )
        assert any("Bane" in p for p in problems)


def _famous_hero():  # type: ignore[no-untyped-def]
    sword = WeaponInstance(type_id=BLADE, name="Orcrist")
    sword.upgrades.craftsmanship = Craftsmanship.DWARVEN
    sword.upgrades.enchanted.append(EffectId("cleaving"))
    sword.upgrades.dormant += [EffectId("fell"), EffectId("grievous")]
    hero = build_hero(weapons=[sword, WeaponInstance(type_id=ItemId("example_spear"))])
    return hero, sword


class TestAwakening:
    def test_a_valour_rank_may_wake_a_quality_instead_of_a_reward(self, pack: ContentPack) -> None:
        hero, sword = _famous_hero()
        bus = EffectBus()
        phase = FellowshipPhase()
        hero.adventure_points = 20
        with pytest.raises(RuleViolation):
            awaken_for_valour(phase, hero, "Orcrist", pack, bus=bus, ctx=_ctx(pack, hero, bus))
        buy_rank(hero, AbilityId("valour"), phase, pack, ctx=_ctx(pack, hero, bus))
        events = awaken_for_valour(phase, hero, "Orcrist", pack, bus=bus, ctx=_ctx(pack, hero, bus))
        assert events[0].kind is EventKind.QUALITY_AWAKENED
        assert sword.upgrades.rewards == ["fell"] and sword.upgrades.dormant == ["grievous"]
        assert bus.registered(EffectId("fell"))
        assert phase.owed.get(str(hero.id)) == []

    def test_visiting_the_treasury_trades_rewards_for_qualities(self, pack: ContentPack) -> None:
        hero, sword = _famous_hero()
        bus = EffectBus()
        mail = hero.gear.armour
        assert mail is not None
        for reward in ("close_fitting", "cunning_make"):
            bus.register(pack.instantiate(reward), EffectSource.item(mail.ref))
            mail.upgrades.rewards.append(EffectId(reward))
            hero.rewards.append(RewardInstance(reward=EffectId(reward), item=mail.ref))
        phase = FellowshipPhase()
        take_undertaking(
            phase,
            "visit_treasury",
            hero,
            [hero],
            pack,
            ctx=_ctx(pack, hero, bus),
            bus=bus,
            gifted=str(MAIL),
            famous="Orcrist",
        )
        assert hero.gear.armour is None
        assert not bus.registered(EffectId("close_fitting"))
        assert sword.upgrades.rewards == ["fell", "grievous"] and not sword.upgrades.dormant
        assert all(r.item != str(MAIL) for r in hero.rewards)
        hero.validate()

    def test_the_gift_must_be_rewarded_and_ordinary(self, pack: ContentPack) -> None:
        hero, _ = _famous_hero()
        bus = EffectBus()
        with pytest.raises(RuleViolation, match="no Reward"):
            visit_treasury(hero, str(MAIL), "Orcrist", pack, bus=bus, ctx=_ctx(pack, hero, bus))
        with pytest.raises(RuleViolation, match="no other item"):
            visit_treasury(hero, "Orcrist", "Orcrist", pack, bus=bus, ctx=_ctx(pack, hero, bus))
        with pytest.raises(RuleViolation, match="no Famous item"):
            visit_treasury(hero, "Orcrist", str(MAIL), pack, bus=bus, ctx=_ctx(pack, hero, bus))


RING = CursedItem(
    ref="magic:Ring", kind=MagicalItemKind.ARTEFACT, blessings=(AWE,), concerns=("awe",)
)


def _cursed(pack: ContentPack):  # type: ignore[no-untyped-def]
    hero = build_hero()
    hero.shadow_path = EffectId("example_path")
    bus = EffectBus()
    return hero, bus, _ctx(pack, hero, bus)


def _skill(hero, bus, ability=AWE, **kw):  # type: ignore[no-untyped-def]
    return build_request(hero, ability, bus=bus, purpose=RollPurpose.SKILL, target_number=14, **kw)


class TestCurses:
    def test_weakening_raises_one_attribute_tn_by_two(self, pack: ContentPack) -> None:
        hero, bus, ctx = _cursed(pack)
        take_hold(Curse.WEAKENING, RING, hero, pack, bus=bus, ctx=ctx, attribute="strength")
        assert _skill(hero, bus, AWE).target_number == 16  # AWE rolls against STRENGTH
        assert _skill(hero, bus, AbilityId("lore")).target_number == 14  # WITS
        lift_curse(Curse.WEAKENING, RING, hero, pack, bus=bus, ctx=ctx)
        assert _skill(hero, bus, AWE).target_number == 14
        with pytest.raises(RuleViolation):
            take_hold(Curse.WEAKENING, RING, hero, pack, bus=bus, ctx=ctx, attribute="valour")

    def test_darken_loses_a_die_and_ill_omen_only_at_councils(self, pack: ContentPack) -> None:
        hero, bus, ctx = _cursed(pack)
        take_hold(Curse.DARKEN, RING, hero, pack, bus=bus, ctx=ctx)
        assert _skill(hero, bus).penalty_dice == 1
        lift_curse(Curse.DARKEN, RING, hero, pack, bus=bus, ctx=ctx)
        take_hold(Curse.ILL_OMEN, RING, hero, pack, bus=bus, ctx=ctx)
        assert _skill(hero, bus).penalty_dice == 0
        council = _skill(hero, bus, extra_hooks=(Hook.MODIFY_COUNCIL_ROLL,))
        assert council.penalty_dice == 1

    def test_ill_luck_makes_an_eye_fail(self, pack: ContentPack) -> None:
        hero, bus, ctx = _cursed(pack)
        assert not _skill(hero, bus).eye_is_auto_failure
        take_hold(Curse.ILL_LUCK, RING, hero, pack, bus=bus, ctx=ctx)
        assert _skill(hero, bus).eye_is_auto_failure

    def test_malice_forbids_hope_only_on_rolls_concerning_the_item(self, pack: ContentPack) -> None:
        hero, bus, ctx = _cursed(pack)
        mail = CursedItem(ref="mail", kind=MagicalItemKind.FAMOUS, purposes=("protection",))
        take_hold(Curse.MALICE, RING, hero, pack, bus=bus, ctx=ctx)
        take_hold(Curse.MALICE, mail, hero, pack, bus=bus, ctx=ctx)
        with pytest.raises(RuleViolation, match="Hope"):
            _skill(hero, bus, spend_hope=True)
        assert _skill(hero, bus, AbilityId("lore"), spend_hope=True).bonus_dice >= 1
        with pytest.raises(RuleViolation):
            build_request(hero, None, bus=bus, purpose=RollPurpose.PROTECTION, spend_hope=True)

    def test_shadow_taint_holds_the_score_up_until_lifted(self, pack: ContentPack) -> None:
        hero, bus, ctx = _cursed(pack)
        wondrous = CursedItem(
            ref="magic:Cloak", kind=MagicalItemKind.WONDROUS, blessings=(AWE, AWE)
        )
        famous = CursedItem(ref="blade", kind=MagicalItemKind.FAMOUS, qualities=2)
        assert shadow_taint_points(RING) == 1
        assert shadow_taint_points(wondrous) == 2
        assert shadow_taint_points(famous) == 4
        hero.shadow = 1
        take_hold(Curse.SHADOW_TAINT, wondrous, hero, pack, bus=bus, ctx=ctx)
        assert hero.shadow == 3
        from tor.rules.shadow import RemovalReason, remove_shadow

        remove_shadow(hero, 5, RemovalReason.FELLOWSHIP_PHASE, ctx=ctx)
        assert hero.shadow == 2  # the taint cannot be removed
        events = lift_curse(Curse.SHADOW_TAINT, wondrous, hero, pack, bus=bus, ctx=ctx)
        assert hero.shadow == 0
        assert events[-1].kind is EventKind.CURSE_LIFTED

    def test_curse_of_weakness_shows_the_worst_flaw_for_a_while(self, pack: ContentPack) -> None:
        hero, bus, ctx = _cursed(pack)
        events = take_hold(Curse.WEAKNESS, RING, hero, pack, bus=bus, ctx=ctx)
        assert events[-1].kind is EventKind.CURSE_TAKEN_HOLD
        assert hero.temporary_flaws == [EffectId("cowardly")]
        assert hero.flaws == []  # temporary: it does not count toward succumbing
        assert bus.registered(EffectId("cowardly"))
        lift_curse(Curse.WEAKNESS, RING, hero, pack, bus=bus, ctx=ctx)
        assert hero.temporary_flaws == [] and not bus.registered(EffectId("cowardly"))

    def test_narrative_curses_change_no_numbers(self, pack: ContentPack) -> None:
        hero, bus, ctx = _cursed(pack)
        for curse in (Curse.HUNTED, Curse.OWNED):
            take_hold(curse, RING, hero, pack, bus=bus, ctx=ctx)
        assert bus.effects() == ()
        req = _skill(hero, bus, spend_hope=True)
        assert req.penalty_dice == 0 and req.target_number == 14


class TestAttributeTn:
    def test_prowess_lowers_only_its_chosen_attribute(self, pack: ContentPack) -> None:
        hero = build_hero()
        bus = EffectBus()
        prowess = next(
            i
            for i, e in pack.effects_of_kind("virtue").items()
            if e.params.get("hook") == "MODIFY_ATTRIBUTE_TN"
        )
        bus.register(
            pack.instantiate(str(prowess), {"attribute": "wits"}), EffectSource.acquired("v")
        )
        assert _skill(hero, bus, AbilityId("lore")).target_number == 13
        assert _skill(hero, bus, AWE).target_number == 14


class TestHiddenBlessings:
    def test_an_unknown_blessing_lends_dice_but_no_magical_success(self, pack: ContentPack) -> None:
        hero = build_hero()
        bus = EffectBus()
        add_magical_item(
            hero, MagicalItem("Ring", MagicalItemKind.ARTEFACT, (AWE,), revealed=False), bus=bus
        )
        assert _skill(hero, bus).bonus_dice == 2
        with pytest.raises(RuleViolation):
            _skill(hero, bus, magical_success=True)
        events = reveal_blessings(hero, "Ring", bus=bus)
        assert events[0].kind is EventKind.BLESSINGS_REVEALED
        assert _skill(hero, bus, magical_success=True).magical_success
        assert reveal_blessings(hero, "Ring", bus=bus) == []  # already known


class TestPreciousObjects:
    def test_rolled_on_three_tables_with_a_reroll(self, pack: ContentPack) -> None:
        rng = ScriptedRandomness(successes=[6, 5, 3, 1])
        assert roll_precious_object(pack, rng) == (
            "example_ring",
            "example_white_gem",
            "example_mannish",
        )
        assert rng.exhausted

    def test_carved_out_of_the_hoard(self) -> None:
        assert set_aside_precious(12, 5) == 7
        with pytest.raises(RuleViolation):
            set_aside_precious(4, 5)
        with pytest.raises(RuleViolation):
            set_aside_precious(4, 0)

    def test_offered_to_its_folk_for_a_sentimental_bonus(self) -> None:
        from tor.model.conditions import TreasureHoldings

        hero = build_hero()
        hero.treasure = TreasureHoldings(carried=6)
        hero.precious_objects += [
            PreciousObject("Crown", 6, origin="example_mannish"),
            PreciousObject("Dark Gem", 3, cursed=True),
        ]
        events = offer_precious_object(hero, "Crown", 4)
        assert hero.treasure.carried == 10 and events[0].payload["bonus"] == 4
        offer_precious_object(hero, "Dark Gem", 4)
        assert hero.treasure.carried == 10  # a cursed one is denied its sentimental value
        assert hero.precious_objects == []
