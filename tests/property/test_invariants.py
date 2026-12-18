"""Property tests (spec 19.5).

The invariants that must hold across arbitrary but valid inputs, rather than the handful a
worked example happens to cover.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from hypothesis import assume, given, settings
from hypothesis import strategies as st

from tor.dice import FEAT_FACES, FeatValue, ScriptedRandomness, SuccessDie
from tor.effects.bus import EffectBus, EffectKind, EffectSource
from tor.effects.hooks import Hook, HookContext
from tor.effects.library import build_effect
from tor.model.abilities import COMBAT_PROFICIENCIES, SKILLS
from tor.model.attributes import AttributeSet
from tor.model.conditions import (
    RegionType,
    ResourcePool,
    Season,
    StandardOfLiving,
    standard_of_living_for,
)
from tor.model.derive import DerivedStat, Modifier
from tor.model.gear import ArmourCategory, ArmourInstance, ArmourType, Gear
from tor.model.hero import Hero
from tor.model.ids import AbilityId, CallingId, CultureId, EffectId, HeroId, ItemId
from tor.rolls import (
    Degree,
    Outcome,
    RollPurpose,
    RollRequest,
    RollResult,
    build_request,
    resolve,
)
from tor.rules.contest import ContestOutcome, ResistanceContest, evaluate
from tor.rules.context import RulesContext
from tor.rules.council import (
    AudienceAttitude,
    Council,
    CouncilGoal,
    end_council,
    grade_for,
)
from tor.rules.creation import (
    AttributeChoice,
    CallingChoice,
    ExperienceChoice,
    FeatureChoice,
    GearChoice,
    IdentityChoice,
    RewardAndVirtueChoice,
    RewardChoice,
    SkillChoice,
    VirtueChoice,
    WeaponSelection,
    begin_hero,
    build_hero,
    choose_attributes,
    choose_calling,
    choose_culture,
    choose_features,
    choose_gear,
    choose_identity,
    choose_reward_and_virtue,
    choose_skills,
    spend_previous_experience,
)
from tor.rules.endeavour import (
    EndeavourGoal,
    EndeavourRoll,
    EndeavourSetup,
    TimeLimit,
    abandon,
    apply_roll,
    begin_endeavour,
    end_endeavour,
)
from tor.rules.endeavour import RollOutcome as EndeavourOutcome
from tor.rules.injury import FailureShape
from tor.rules.journey import (
    FAILED_MARCH_WARM,
    MARCHING_BASE,
    Hex,
    Journey,
    JourneyRole,
    TerrainKind,
    apply_step,
    forced_march_fatigue,
    journey_day_warnings,
    journey_days,
    marching_distance,
    resolve_step,
)
from tor.rules.resources import (
    ChangeSource,
    change_endurance,
    change_fatigue,
    change_hope,
    change_treasure,
    recompute_conditions,
    recompute_load,
)
from tor.rules.shadow import (
    RemovalReason,
    ShadowSource,
    gain_shadow,
    harden_will,
    heal_scar,
    register_shadow_conditions,
    remove_shadow,
)

LADDER: list[tuple[StandardOfLiving, int | None]] = [
    (StandardOfLiving.POOR, None),
    (StandardOfLiving.FRUGAL, 0),
    (StandardOfLiving.COMMON, 30),
    (StandardOfLiving.PROSPEROUS, 90),
    (StandardOfLiving.RICH, 180),
    (StandardOfLiving.VERY_RICH, 300),
]

ratings = st.integers(min_value=0, max_value=6)
modifiers = st.integers(min_value=-10, max_value=10)


@lru_cache(maxsize=1)
def example_pack():
    """Loaded once: hypothesis re-enters the creation walk dozens of times per test."""
    from tor.content.loader import load_pack

    return load_pack(Path(__file__).resolve().parents[2] / "content" / "example")


@st.composite
def requests(draw: st.DrawFn) -> RollRequest:
    """An arbitrary well-formed RollRequest."""
    return RollRequest(
        rating=draw(ratings),
        target_number=draw(st.one_of(st.none(), st.integers(min_value=1, max_value=30))),
        favoured_sources=tuple(draw(st.lists(st.just("f"), max_size=3))),
        ill_favoured_sources=tuple(draw(st.lists(st.just("i"), max_size=3))),
        bonus_dice=draw(modifiers),
        penalty_dice=draw(modifiers),
        weary=draw(st.booleans()),
        eye_is_auto_failure=draw(st.booleans()),
        icon_inverted=draw(st.booleans()),
        magical_success=draw(st.booleans()),
    )


def roller_for(request: RollRequest) -> ScriptedRandomness:
    """Enough dice for any policy, so resolve() never runs dry."""
    return ScriptedRandomness(
        feats=list(FEAT_FACES) * 2,
        successes=[1, 2, 3, 4, 5, 6] * (request.dice_count // 6 + 2),
    )


class TestRollPipeline:
    @given(rating=ratings, bonus=modifiers, penalty=modifiers)
    def test_dice_count_is_never_negative(self, rating: int, bonus: int, penalty: int) -> None:
        request = RollRequest(rating=rating, bonus_dice=bonus, penalty_dice=penalty)
        assert request.dice_count >= 0

    @given(request=requests())
    def test_resolve_never_raises_for_a_well_formed_request(self, request: RollRequest) -> None:
        resolve(request, roller_for(request))

    @given(request=requests())
    def test_degree_and_outcome_never_disagree(self, request: RollRequest) -> None:
        # A result that succeeded must carry a degree, and one that did not must not.
        result = resolve(request, roller_for(request))
        if result.outcome is Outcome.SUCCESS:
            assert result.degree is not Degree.NONE
        else:
            assert result.degree is Degree.NONE

    @given(request=requests())
    def test_the_kept_die_is_one_of_those_rolled(self, request: RollRequest) -> None:
        result = resolve(request, roller_for(request))
        if request.magical_success:  # core rules p. 21: no Feat die at all
            assert result.feat_dice == () and result.kept_feat is None
            return
        assert result.kept_feat in result.feat_dice
        assert len(result.feat_dice) in (1, 2)

    @given(request=requests())
    def test_exactly_the_requested_success_dice_are_rolled(self, request: RollRequest) -> None:
        result = resolve(request, roller_for(request))
        assert len(result.success_dice) == request.dice_count

    @given(request=requests())
    def test_icons_never_exceed_the_dice_rolled(self, request: RollRequest) -> None:
        result = resolve(request, roller_for(request))
        assert 0 <= result.icons <= len(result.success_dice)

    @given(request=requests(), base=st.integers(min_value=0, max_value=5))
    def test_magnitude_is_monotonic_in_icons_for_a_successful_roll(
        self, request: RollRequest, base: int
    ) -> None:
        result = resolve(request, roller_for(request))
        assume(result.succeeded)
        assert result.magnitude(base) == base + result.icons
        assert result.magnitude(base) >= result.magnitude(base) - 1

    @given(request=requests())
    def test_a_failed_roll_yields_no_magnitude_and_no_tier(self, request: RollRequest) -> None:
        result = resolve(request, roller_for(request))
        assume(not result.succeeded)
        assert result.magnitude() == 0
        assert result.tier() == 0

    @given(request=requests())
    def test_tier_is_between_zero_and_three(self, request: RollRequest) -> None:
        assert 0 <= resolve(request, roller_for(request)).tier() <= 3

    @given(request=requests())
    def test_resolution_is_deterministic_for_the_same_scripted_dice(
        self, request: RollRequest
    ) -> None:
        first = resolve(request, roller_for(request))
        second = resolve(request, roller_for(request))
        assert first == second


class TestSuccessDice:
    @given(face=st.integers(min_value=1, max_value=6))
    def test_only_the_six_is_solid_and_iconed(self, face: int) -> None:
        die = SuccessDie(face)
        assert die.has_icon == (face == 6)
        assert die.is_outlined == (face <= 3)
        # An iconed die is never outlined, which is why Weary cannot suppress an icon.
        assert not (die.has_icon and die.is_outlined)


class TestResourcePool:
    @given(
        maximum=st.integers(min_value=0, max_value=30),
        spends=st.lists(st.integers(min_value=0, max_value=5), max_size=10),
        restores=st.lists(st.integers(min_value=0, max_value=5), max_size=10),
    )
    def test_a_pool_stays_within_its_bounds(
        self, maximum: int, spends: list[int], restores: list[int]
    ) -> None:
        pool = ResourcePool(current=maximum, maximum=maximum)
        for amount in spends:
            if amount <= pool.current:
                pool.spend(amount)
            assert 0 <= pool.current <= pool.maximum
        for amount in restores:
            pool.restore(amount)
            assert 0 <= pool.current <= pool.maximum

    @given(maximum=st.integers(min_value=0, max_value=20), raised=st.integers(0, 10))
    def test_raising_a_maximum_never_lowers_the_current_value(
        self, maximum: int, raised: int
    ) -> None:
        pool = ResourcePool(current=maximum, maximum=maximum)
        before = pool.current
        pool.set_maximum(maximum + raised)
        assert pool.current >= before


class TestDerivedStats:
    @given(base=modifiers, deltas=st.lists(modifiers, max_size=6))
    def test_recomputing_is_idempotent(self, base: int, deltas: list[int]) -> None:
        stat = DerivedStat(
            base=base,
            modifiers=tuple(Modifier(EffectId(f"e{i}"), delta=d) for i, d in enumerate(deltas)),
        )
        assert stat.value == stat.value == base + sum(deltas)

    @given(base=modifiers, deltas=st.lists(modifiers, min_size=1, max_size=5))
    def test_registering_then_unregistering_restores_the_prior_value(
        self, base: int, deltas: list[int]
    ) -> None:
        """19.5 — the property that catches every effect-residue bug.

        A smashed shield, a dropped helm, an expired Strengthen Fellowship bonus: each
        must leave the derived stat exactly as it was before.
        """
        bus = EffectBus()
        ctx = HookContext(hook=Hook.MODIFY_PARRY)
        before = bus.apply_numeric(Hook.MODIFY_PARRY, ctx, base=base).value

        source = EffectSource.item("shield#1")
        for index, delta in enumerate(deltas):
            bus.register(
                build_effect(
                    EffectId(f"quality_{index}"),
                    EffectKind.REWARD,
                    "numeric_modifier",
                    {"hook": "MODIFY_PARRY", "delta": delta},
                ),
                source,
            )
        assert bus.apply_numeric(Hook.MODIFY_PARRY, ctx, base=base).value == before + sum(deltas)

        bus.unregister_source(source)
        assert bus.apply_numeric(Hook.MODIFY_PARRY, ctx, base=base).value == before


class TestStandardOfLiving:
    @given(treasure=st.integers(min_value=0, max_value=1000))
    def test_the_tier_never_falls_as_treasure_rises(self, treasure: int) -> None:
        lower = standard_of_living_for(treasure, LADDER)
        higher = standard_of_living_for(treasure + 1, LADDER)
        assert higher >= lower

    @given(treasure=st.integers(min_value=0, max_value=1000))
    def test_the_tier_is_always_a_defined_one(self, treasure: int) -> None:
        assert standard_of_living_for(treasure, LADDER) in set(StandardOfLiving)


MAIL = ItemId("example_mail")


class OneArmour:
    """A `GearIndex` holding a single suit, so Load has something to sum."""

    def __init__(self, load: int) -> None:
        self._armour = ArmourType(
            id=MAIL, name="Example Mail", protection=3, load=load, category=ArmourCategory.MAIL
        )

    def weapon(self, item_id: str) -> object:  # pragma: no cover - never reached
        raise KeyError(item_id)

    def armour_type(self, item_id: str) -> ArmourType:
        return self._armour

    def shield_type(self, item_id: str) -> object:  # pragma: no cover - never reached
        raise KeyError(item_id)


def hero_with(*, endurance: int, hope: int, shadow: int, fatigue: int) -> Hero:
    return Hero(
        id=HeroId("h"),
        name="Testfolk",
        culture=CultureId("example_folk"),
        calling=CallingId("example_calling"),
        age=30,
        attributes=AttributeSet(strength=5, heart=6, wits=3),
        skills=dict.fromkeys(SKILLS, 1),
        proficiencies=dict.fromkeys(COMBAT_PROFICIENCIES, 0),
        max_endurance=DerivedStat(base=30),
        max_hope=DerivedStat(base=20),
        parry=DerivedStat(base=15),
        endurance=endurance,
        hope=hope,
        shadow=shadow,
        fatigue=fatigue,
        gear=Gear(armour=ArmourInstance(type_id=MAIL)),
    )


class TestResourceInvariants:
    """19.5 — the conditions are a pure function of the numbers, after every change."""

    @given(
        endurance=st.integers(min_value=0, max_value=30),
        hope=st.integers(min_value=0, max_value=20),
        shadow=st.integers(min_value=0, max_value=20),
        fatigue=st.integers(min_value=0, max_value=10),
        armour_load=st.integers(min_value=0, max_value=20),
    )
    def test_weary_and_miserable_are_exactly_their_thresholds(
        self, endurance: int, hope: int, shadow: int, fatigue: int, armour_load: int
    ) -> None:
        assume(shadow <= 20)
        hero = hero_with(endurance=endurance, hope=hope, shadow=shadow, fatigue=fatigue)
        ctx = RulesContext(gear=OneArmour(armour_load), buses={hero.id: EffectBus()})

        recompute_conditions(hero, ctx=ctx)
        load = recompute_load(hero, ctx=ctx)
        assert hero.conditions.weary == (hero.endurance <= load)
        assert hero.conditions.miserable == (hero.shadow >= hero.hope)

    @given(
        deltas=st.lists(
            st.tuples(
                st.sampled_from(["endurance", "hope", "fatigue", "treasure"]),
                st.integers(min_value=-8, max_value=8),
            ),
            max_size=12,
        )
    )
    def test_invariants_hold_after_any_sequence_of_legal_changes(
        self, deltas: list[tuple[str, int]]
    ) -> None:
        hero = hero_with(endurance=30, hope=20, shadow=0, fatigue=0)
        ctx = RulesContext(gear=OneArmour(4), buses={hero.id: EffectBus()})

        for what, delta in deltas:
            if what == "endurance":
                change_endurance(hero, delta, ChangeSource.COMBAT, ctx=ctx)
            elif what == "hope":
                # A spend at zero Hope is illegal by 07.3, so only offer what is legal.
                if delta < 0 and (hero.hope == 0 or -delta > hero.hope):
                    continue
                change_hope(hero, delta, ChangeSource.EFFECT, ctx=ctx)
            elif what == "fatigue":
                change_fatigue(hero, delta, ChangeSource.JOURNEY, ctx=ctx)
            else:
                if delta < 0 and -delta > hero.treasure.carried:
                    continue
                change_treasure(hero, delta, ChangeSource.TREASURE_FOUND, ctx=ctx)

        hero.validate()
        assert 0 <= hero.endurance <= hero.max_endurance.value
        assert 0 <= hero.hope <= hero.max_hope.value
        assert 0 <= hero.shadow <= hero.max_hope.value
        assert hero.fatigue >= 0
        assert hero.treasure.carried >= 0

    @given(armour_load=st.integers(min_value=0, max_value=20))
    def test_recomputing_load_is_idempotent(self, armour_load: int) -> None:
        hero = hero_with(endurance=20, hope=10, shadow=0, fatigue=2)
        ctx = RulesContext(gear=OneArmour(armour_load), buses={hero.id: EffectBus()})
        assert recompute_load(hero, ctx=ctx) == recompute_load(hero, ctx=ctx)

    @given(delta=modifiers)
    def test_registering_then_unregistering_a_load_effect_restores_it_exactly(
        self, delta: int
    ) -> None:
        # 19.5 calls this the property that catches every effect-residue bug — a smashed
        # shield, a dropped helm, an expired bonus.
        hero = hero_with(endurance=20, hope=10, shadow=0, fatigue=0)
        bus = EffectBus()
        ctx = RulesContext(gear=OneArmour(9), buses={hero.id: bus})
        before = recompute_load(hero, ctx=ctx)

        source = EffectSource.item("mail#1")
        bus.register(
            build_effect(
                EffectId("some_reward"),
                EffectKind.REWARD,
                "numeric_modifier",
                {"hook": "MODIFY_ITEM_LOAD", "delta": delta},
            ),
            source,
        )
        recompute_load(hero, ctx=ctx)
        bus.unregister_source(source)
        assert recompute_load(hero, ctx=ctx) == before


class TestContestTermination:
    """19.5 — a ResistanceContest terminates."""

    @given(
        resistance=st.integers(min_value=1, max_value=9),
        allowed=st.integers(min_value=1, max_value=12),
        faces=st.lists(st.sampled_from(list(FEAT_FACES)), min_size=12, max_size=12),
    )
    def test_it_finishes_within_its_attempt_budget(
        self, resistance: int, allowed: int, faces: list[FeatValue]
    ) -> None:
        # 19.5 states the bound as `attempts_allowed + 1`, but `record` raises StateError
        # once the contest is finished (01.6), so the reachable bound is attempts_allowed.
        contest = ResistanceContest(resistance=resistance, attempts_allowed=allowed)
        for face in faces:
            if contest.finished:
                break
            rng = ScriptedRandomness(feats=[face], successes=[4])
            contest.record(resolve(RollRequest(rating=1, target_number=14), rng))

        assert contest.finished
        assert contest.attempts_used <= allowed

    @given(
        resistance=st.integers(min_value=1, max_value=9),
        allowed=st.one_of(st.none(), st.integers(min_value=1, max_value=6)),
    )
    def test_evaluate_always_returns_a_defined_outcome(
        self, resistance: int, allowed: int | None
    ) -> None:
        contest = ResistanceContest(resistance=resistance, attempts_allowed=allowed)
        contest.abort("disaster")
        assert evaluate(contest) in set(ContestOutcome)

    @given(
        goal=st.sampled_from(list(EndeavourGoal)),
        limit=st.sampled_from(
            [TimeLimit.NOT_ENOUGH, TimeLimit.SHORT, TimeLimit.ENOUGH, TimeLimit.PLENTY]
        ),
        rolls=st.lists(
            st.tuples(st.booleans(), st.sampled_from(list(FailureShape))),
            min_size=0,
            max_size=12,
        ),
        walk_away=st.booleans(),
    )
    @settings(max_examples=120, deadline=None)
    def test_only_a_disaster_ends_an_endeavour_in_disaster(
        self,
        goal: EndeavourGoal,
        limit: TimeLimit,
        rolls: list[tuple[bool, FailureShape]],
        walk_away: bool,
    ) -> None:
        # 09.3.2 names three ways an endeavour ends short of success: out of time, walked
        # away from, or ruined. Only the third is a Disaster, and it is final whatever the
        # budget had left. Driven through the contest directly, because what is under test
        # is the adapter's grading, not the dice.
        endeavour = begin_endeavour(
            EndeavourSetup(task="t", goal=goal, time_limit=limit, participants=(HeroId("h"),))
        )
        disaster_seen = False
        for succeeded, shape in rolls:
            if endeavour.finished:
                break
            rng = ScriptedRandomness(feats=[10 if succeeded else 1], successes=[4])
            roll = resolve(RollRequest(rating=1, target_number=14), rng)
            is_disaster = not roll.succeeded and shape is FailureShape.DISASTER
            apply_roll(
                endeavour,
                EndeavourOutcome(
                    attempt=EndeavourRoll(hero=HeroId("h"), ability=AbilityId("scan")),
                    roll=roll,
                    shape=FailureShape.SIMPLE if roll.succeeded else shape,
                    woe_available=False,
                    successes=roll.magnitude(1),
                    loss_level=None,
                ),
            )
            if is_disaster:
                disaster_seen = True
                assert endeavour.finished, "a Disaster ends it regardless of attempts left"
        if not endeavour.finished:
            if not walk_away:
                return
            abandon(endeavour, "walked away")

        result = end_endeavour(endeavour)
        assert (result.outcome is ContestOutcome.DISASTER) == disaster_seen
        assert result.resumable == (
            result.outcome in {ContestOutcome.PARTIAL, ContestOutcome.TOTAL_FAILURE}
        )

    @given(
        resistance=st.sampled_from([3, 6, 9]),
        allowed=st.integers(min_value=1, max_value=12),
        successes=st.integers(min_value=0, max_value=12),
        botched=st.booleans(),
        aborted=st.booleans(),
    )
    @settings(max_examples=80, deadline=None)
    def test_a_council_never_ends_in_total_failure(
        self, resistance: int, allowed: int, successes: int, botched: bool, aborted: bool
    ) -> None:
        # 09.2.5 gives a council three outcomes, and TOTAL_FAILURE is not one of them: a
        # Company that scored nothing is seen as a threat. The adapter's promotion has to
        # hold for every state the shared engine can be in, not only the ones a worked
        # example reaches.
        contest = ResistanceContest(
            resistance=resistance,
            attempts_allowed=allowed,
            successes=successes,
            attempts_used=allowed,
            botched_setup=botched,
        )
        if aborted:
            contest.aborted = True
        council = Council(
            goal=CouncilGoal("a boon"),
            grade=grade_for(resistance),
            audience="folk",
            participants=(HeroId("h"),),
            attitude=AudienceAttitude.OPEN,
            contest=contest,
        )
        result = end_council(council)
        assert result.outcome is not ContestOutcome.TOTAL_FAILURE
        assert result.outcome in {
            ContestOutcome.SUCCESS,
            ContestOutcome.PARTIAL,
            ContestOutcome.DISASTER,
        }
        # Woe is offered on exactly the one row 09.2.5 makes a player decision.
        assert result.woe_available == (result.outcome is ContestOutcome.PARTIAL)
        if successes >= resistance:
            assert result.outcome is ContestOutcome.SUCCESS
        elif successes == 0 or botched or aborted:
            assert result.outcome is ContestOutcome.DISASTER


class TestCreatedHeroes:
    """19.5 — every invariant I1-I10 holds after any legal walk through the pipeline.

    A hero coming off the creation pipeline is the one place the engine builds a whole
    aggregate from scratch, so it is where a breach would first show. The strategies vary
    every choice `example_folk` leaves open; the assertions are 06.10's post-conditions
    plus the two threshold properties above.
    """

    ATTRIBUTE_SETS = st.integers(min_value=1, max_value=6)
    PROFICIENCIES = st.sampled_from([AbilityId(p) for p in COMBAT_PROFICIENCIES])
    FEATURES = st.sampled_from(["bold", "eager", "fair", "wilful"])
    #: Capped at 3: 0->4 costs 11 on 05.10's Skill ladder, one more than the budget.
    SKILL_TARGETS = st.integers(min_value=0, max_value=3)

    @given(
        set_index=ATTRIBUTE_SETS,
        second_grant=PROFICIENCIES,
        features=st.lists(FEATURES, min_size=2, max_size=2, unique=True),
        awareness=SKILL_TARGETS,
        take_helm=st.booleans(),
        take_shield=st.booleans(),
        fatigue=st.integers(min_value=0, max_value=30),
    )
    @settings(max_examples=40, deadline=None)
    def test_the_post_conditions_hold_for_any_legal_walk(
        self,
        set_index: int,
        second_grant: AbilityId,
        features: list[str],
        awareness: int,
        take_helm: bool,
        take_shield: bool,
        fatigue: int,
    ) -> None:
        pack = example_pack()
        draft = begin_hero()
        draft, _ = choose_culture(draft, CultureId("example_folk"), pack)
        draft, _ = choose_attributes(draft, AttributeChoice(set_index=set_index), pack)
        draft, _ = choose_skills(
            draft,
            SkillChoice(
                favoured=(AbilityId("hunting"),),
                proficiencies=(AbilityId("swords"), second_grant),
            ),
            pack,
        )
        draft, _ = choose_features(draft, [FeatureChoice(EffectId(f)) for f in features], pack)
        draft, _ = choose_calling(
            draft,
            CallingChoice(
                CallingId("example_calling"),
                favoured=(AbilityId("battle"), AbilityId("enhearten")),
            ),
            pack,
        )
        draft, _ = spend_previous_experience(
            draft, ExperienceChoice(targets={AbilityId("awareness"): awareness}), pack
        )
        draft, _ = choose_gear(
            draft,
            GearChoice(
                weapons=(WeaponSelection(ItemId("example_blade")),),
                armour=ItemId("example_mail"),
                helm=ItemId("example_helm") if take_helm else None,
                shield=ItemId("example_buckler") if take_shield else None,
            ),
            pack,
        )
        draft, _ = choose_reward_and_virtue(
            draft,
            RewardAndVirtueChoice(
                reward=RewardChoice(EffectId("cunning_make"), ItemId("example_mail")),
                virtue=VirtueChoice(EffectId("hardiness")),
            ),
            pack,
        )
        draft, _ = choose_identity(draft, IdentityChoice(name="Property", age=30), pack)

        bus = EffectBus()
        hero = build_hero(draft, pack, bus=bus, hero_id=HeroId("p"))
        ctx = RulesContext.single(hero.id, bus=bus, gear=pack)

        hero.validate()  # I1-I10
        assert hero.endurance == hero.max_endurance.value
        assert hero.hope == hero.max_hope.value
        assert hero.shadow == 0
        assert hero.valour == hero.wisdom == 1
        assert hero.skills[AbilityId("awareness")] == awareness

        # Fatigue raises Load one-for-one (07.4), so this walks the hero across the
        # Weary threshold from either side.
        change_fatigue(hero, fatigue, ChangeSource.JOURNEY, ctx=ctx)
        load = recompute_load(hero, ctx=ctx)
        assert hero.conditions.weary == (hero.endurance <= load)
        assert hero.conditions.miserable == (hero.shadow >= hero.hope)
        hero.validate()

    @given(
        set_index=ATTRIBUTE_SETS,
        features=st.lists(FEATURES, min_size=2, max_size=2, unique=True),
    )
    @settings(max_examples=20, deadline=None)
    def test_registering_then_unregistering_the_virtue_restores_the_maximum(
        self, set_index: int, features: list[str]
    ) -> None:
        # 19.5's last property, against the one effect creation registers that moves a
        # derived stat: Hardiness is +2 max Endurance.
        pack = example_pack()
        draft = begin_hero()
        draft, _ = choose_culture(draft, CultureId("example_folk"), pack)
        draft, _ = choose_attributes(draft, AttributeChoice(set_index=set_index), pack)
        draft, _ = choose_skills(
            draft,
            SkillChoice(
                favoured=(AbilityId("hunting"),),
                proficiencies=(AbilityId("swords"), AbilityId("bows")),
            ),
            pack,
        )
        draft, _ = choose_features(draft, [FeatureChoice(EffectId(f)) for f in features], pack)
        draft, _ = choose_calling(
            draft,
            CallingChoice(
                CallingId("example_calling"),
                favoured=(AbilityId("battle"), AbilityId("enhearten")),
            ),
            pack,
        )
        draft, _ = spend_previous_experience(draft, ExperienceChoice(), pack)
        draft, _ = choose_gear(
            draft,
            GearChoice(
                weapons=(WeaponSelection(ItemId("example_blade")),),
                armour=ItemId("example_mail"),
            ),
            pack,
        )
        draft, _ = choose_reward_and_virtue(
            draft,
            RewardAndVirtueChoice(
                reward=RewardChoice(EffectId("cunning_make"), ItemId("example_mail")),
                virtue=VirtueChoice(EffectId("hardiness")),
            ),
            pack,
        )
        draft, _ = choose_identity(draft, IdentityChoice(name="Property", age=30), pack)

        bus = EffectBus()
        hero = build_hero(draft, pack, bus=bus, hero_id=HeroId("p"))
        with_virtue = hero.max_endurance.value

        bus.unregister(EffectId("hardiness"))
        hook_ctx = HookContext(hook=Hook.MODIFY_MAX_ENDURANCE, actor=hero)
        without = bus.apply_numeric(Hook.MODIFY_MAX_ENDURANCE, hook_ctx, hero.max_endurance.base)
        assert without.value == hero.max_endurance.base == with_virtue - 2


class TestShadowInvariants:
    """19.5 — `0 <= shadow <= max_hope` always, whatever sequence of legal moves ran."""

    @given(
        max_hope=st.integers(min_value=1, max_value=20),
        scars=st.integers(min_value=0, max_value=4),
        moves=st.lists(
            st.tuples(
                st.sampled_from(["gain", "remove", "harden", "heal"]),
                st.integers(min_value=0, max_value=8),
            ),
            max_size=12,
        ),
    )
    @settings(max_examples=60, deadline=None)
    def test_shadow_stays_inside_its_range_and_above_its_scars(
        self, max_hope: int, scars: int, moves: list[tuple[str, int]]
    ) -> None:
        assume(scars <= max_hope)
        hero = hero_with(endurance=10, hope=max_hope, shadow=scars, fatigue=0)
        hero.max_hope = DerivedStat(base=max_hope)
        hero.shadow_scars = scars
        bus = EffectBus()
        register_shadow_conditions(bus)
        ctx = RulesContext.single(hero.id, bus=bus, gear=OneArmour(load=0))

        for move, amount in moves:
            if move == "gain":
                gain_shadow(hero, amount, ShadowSource.MISDEED, ctx=ctx)
            elif move == "remove":
                remove_shadow(hero, amount, RemovalReason.FELLOWSHIP_PHASE, ctx=ctx)
            elif move == "harden":
                if hero.shadow < hero.max_hope.value:
                    harden_will(hero, ctx=ctx)
            elif hero.shadow_scars:
                heal_scar(hero, ctx=ctx)

            # Invariant I5 and I6, after every single move rather than only at the end.
            assert 0 <= hero.shadow <= hero.max_hope.value
            assert hero.shadow_scars <= hero.shadow
            hero.validate()

    @given(
        max_hope=st.integers(min_value=2, max_value=20),
        shadow=st.integers(min_value=0, max_value=20),
        gain=st.integers(min_value=0, max_value=30),
    )
    @settings(max_examples=60, deadline=None)
    def test_what_the_ceiling_discards_is_never_banked(
        self, max_hope: int, shadow: int, gain: int
    ) -> None:
        # I5's whole point: points beyond maximum Hope are discarded, not held over.
        assume(shadow <= max_hope)
        hero = hero_with(endurance=10, hope=max_hope, shadow=shadow, fatigue=0)
        hero.max_hope = DerivedStat(base=max_hope)
        bus = EffectBus()
        ctx = RulesContext.single(hero.id, bus=bus, gear=OneArmour(load=0))

        before = hero.shadow
        outcome = gain_shadow(hero, gain, ShadowSource.MISDEED, ctx=ctx)
        assert outcome.gained + outcome.discarded == gain
        assert hero.shadow == before + outcome.gained
        assert hero.shadow <= max_hope
        assert outcome.at_maximum == (hero.shadow == max_hope)

    @given(
        max_hope=st.integers(min_value=1, max_value=20),
        shadow=st.integers(min_value=0, max_value=20),
    )
    @settings(max_examples=40, deadline=None)
    def test_ill_favoured_on_everything_tracks_the_maximum_exactly(
        self, max_hope: int, shadow: int
    ) -> None:
        # 11.2's always-on effect, asserted as the biconditional the predicate claims.
        assume(shadow <= max_hope)
        hero = hero_with(endurance=10, hope=max_hope, shadow=shadow, fatigue=0)
        hero.max_hope = DerivedStat(base=max_hope)
        bus = EffectBus()
        register_shadow_conditions(bus)

        request = build_request(hero, AbilityId("hunting"), bus=bus, target_number=14)
        assert bool(request.ill_favoured_sources) == (shadow == max_hope)


class TestJourneyInvariants:
    """19.5 for the journey (spec 10.3, 10.7) — the path arithmetic, over arbitrary paths."""

    @staticmethod
    def _journey(path: tuple[Hex, ...], season: Season, **kwargs: object) -> Journey:
        return Journey(
            origin="A",
            destination="B",
            path=path,
            season=season,
            roles={HeroId("h"): {JourneyRole(role) for role in JourneyRole}},
            **kwargs,  # type: ignore[arg-type]
        )

    @staticmethod
    def _path(count: int, hard: int = 0) -> tuple[Hex, ...]:
        return tuple(
            Hex(
                index=i,
                terrain=TerrainKind.HARD if i < hard else TerrainKind.EASY,
                region=RegionType.WILD,
            )
            for i in range(count)
        )

    @given(
        icons=st.integers(min_value=0, max_value=6),
        season=st.sampled_from(list(Season)),
        succeeded=st.booleans(),
    )
    @settings(max_examples=60, deadline=None)
    def test_a_marching_distance_is_always_at_least_one_hex(
        self, icons: int, season: Season, succeeded: bool
    ) -> None:
        # No roll may leave the Company standing still: a failure still carries one hex.
        roll = RollResult(
            request=RollRequest(purpose=RollPurpose.MARCHING_TEST, target_number=14),
            feat_dice=(9,),
            kept_feat=9,
            success_dice=(),
            total=20 if succeeded else 1,
            outcome=Outcome.SUCCESS if succeeded else Outcome.FAILURE,
            degree=Degree.SUCCESS if succeeded else Degree.NONE,
            icons=icons,
        )
        distance = marching_distance(roll, season)
        assert distance >= 1
        if succeeded:
            assert distance == MARCHING_BASE + icons
        else:
            assert distance <= FAILED_MARCH_WARM

    @given(
        length=st.integers(min_value=1, max_value=30),
        position=st.integers(min_value=0, max_value=30),
        icons=st.integers(min_value=0, max_value=6),
        season=st.sampled_from(list(Season)),
        succeeded=st.booleans(),
    )
    @settings(max_examples=120, deadline=None)
    def test_a_step_never_walks_past_the_destination_or_backwards(
        self, length: int, position: int, icons: int, season: Season, succeeded: bool
    ) -> None:
        # The off-by-one 10.1 warns about, as a property: position stays within the path,
        # never retreats, and an event is drawn exactly when the Company has not arrived.
        assume(position < length)
        journey = self._journey(self._path(length), season, position=position)
        roll = RollResult(
            request=RollRequest(purpose=RollPurpose.MARCHING_TEST, target_number=14),
            feat_dice=(9,),
            kept_feat=9,
            success_dice=(),
            total=20 if succeeded else 1,
            outcome=Outcome.SUCCESS if succeeded else Outcome.FAILURE,
            degree=Degree.SUCCESS if succeeded else Degree.NONE,
            icons=icons,
        )
        step = resolve_step(journey, roll)
        assert position < step.position <= length
        assert step.arrived == (step.position == length)
        assert (step.event_hex is None) == step.arrived
        if step.event_hex is not None:
            assert step.event_hex is journey.path[step.position - 1]

        apply_step(journey, step)
        assert journey.position == step.position
        assert journey.remaining >= 0
        assert journey.finished == step.arrived

    @given(
        length=st.integers(min_value=1, max_value=30),
        icons=st.integers(min_value=0, max_value=6),
        season=st.sampled_from(list(Season)),
    )
    @settings(max_examples=60, deadline=None)
    def test_repeated_marches_always_terminate_in_arrival(
        self, length: int, icons: int, season: Season
    ) -> None:
        # Every march covers at least one hex, so the path is finite in the strong sense.
        journey = self._journey(self._path(length), season)
        roll = RollResult(
            request=RollRequest(purpose=RollPurpose.MARCHING_TEST, target_number=14),
            feat_dice=(1,),
            kept_feat=1,
            success_dice=(),
            total=1,
            outcome=Outcome.FAILURE,
            degree=Degree.NONE,
            icons=icons,
        )
        for _ in range(length + 1):
            if journey.finished:
                break
            apply_step(journey, resolve_step(journey, roll))
        assert journey.finished and journey.position == length

    @given(
        length=st.integers(min_value=1, max_value=30),
        hard=st.integers(min_value=0, max_value=30),
        mounted=st.booleans(),
        forced=st.booleans(),
        adjustment=st.integers(min_value=-5, max_value=5),
    )
    @settings(max_examples=120, deadline=None)
    def test_the_day_count_is_never_negative_and_never_exceeds_the_plain_rate(
        self, length: int, hard: int, mounted: bool, forced: bool, adjustment: int
    ) -> None:
        # 10.7's two reductions only ever shorten the trip, and no combination of them can
        # produce a negative number of days.
        assume(hard <= length)
        path = self._path(length, hard)
        plain = self._journey(path, Season.SUMMER, day_adjustments=adjustment)
        journey = self._journey(
            path, Season.SUMMER, mounted=mounted, forced_march=forced, day_adjustments=adjustment
        )
        assert journey_days(journey) >= 0
        assert journey_days(journey) <= journey_days(plain)
        assert bool(journey_day_warnings(journey)) == (mounted and forced)
        assert forced_march_fatigue(journey) == (journey_days(journey) if forced else 0)
