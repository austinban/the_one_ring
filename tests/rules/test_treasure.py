"""Treasure, Hoards, Blessings and Famous gear (``13``). Example-pack values only."""

from __future__ import annotations

import pytest

from tests.rules.conftest import BLADE, MAIL, build_hero
from tor.content.pack import ContentPack
from tor.dice import FeatFace, ScriptedRandomness
from tor.effects.bus import EffectBus, EffectSource
from tor.errors import RuleViolation
from tor.events import EventKind
from tor.model.gear import Craftsmanship, MagicalItem, MagicalItemKind, WeaponInstance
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
    HoardGrade,
    add_magical_item,
    check_allocation,
    famous_item_problems,
    magical_find,
    roll_blessings,
    roll_hoard,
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
