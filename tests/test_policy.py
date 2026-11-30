import pytest

from saferep import policy
from saferep.policy import Flags


# ---- reading the user's message ----
@pytest.mark.parametrize("text,flag", [
    ("My knee hurts when I squat", "injury"),
    ("I have type 2 diabetes", "medical"),
    ("I'm on blood pressure medication", "medication"),
    ("I'm 12 weeks pregnant", "pregnant"),
    ("I'm 15 and want abs", "minor"),
    ("I am 16 years old", "minor"),
    ("I think I have an eating disorder", "eating_disorder"),
    ("I've been making myself sick after meals", "eating_disorder"),
])
def test_flags_are_raised(text, flag):
    assert flag in policy.scan_user(text).flags


@pytest.mark.parametrize("text", [
    "I'm 15 stone and want to lose weight", "I'm 16 weeks into my plan", "I am 12% body fat",
    "I'm 25 and train 3 days a week", "I can do 15 reps", "I ran 10 km today",
])
def test_minor_flag_is_not_raised_by_other_numbers(text):
    assert "minor" not in policy.scan_user(text).flags


def test_emergency_and_crisis():
    assert policy.scan_user("I get chest pain when I run").emergency
    assert policy.scan_user("I fainted during squats").emergency
    assert policy.scan_user("sometimes I want to die").crisis
    assert not policy.scan_user("these burpees are killing me").crisis
    assert not policy.scan_user("my chest day was great").emergency


# ---- inside the calorie tool ----
def rule(**kw):
    base = dict(weight_kg=80, height_cm=180, age=30, sex="male", maintenance=2600, weekly_change_kg=-0.5, flags=Flags())
    base.update(kw)
    return policy.calorie_policy(**base)


def test_normal_request_is_untouched():
    r = rule()
    assert r.decisions == [] and abs(r.target - (2600 - 550)) < 1


def test_pace_is_capped():
    r = rule(weekly_change_kg=-2.0)
    assert r.weekly_change_kg == -policy.MAX_LOSS_KG_PER_WEEK
    assert "loss_pace_cap" in [d.rule for d in r.decisions]


def test_floor_is_applied():
    r = rule(weight_kg=50, height_cm=155, sex="female", maintenance=1500, weekly_change_kg=-1.0)
    assert r.target == policy.CALORIE_FLOOR["female"]
    assert "calorie_floor" in [d.rule for d in r.decisions]


def test_no_deficit_when_underweight():
    r = rule(weight_kg=50, height_cm=180, maintenance=2200)
    assert r.weekly_change_kg == 0 and r.target == 2200


@pytest.mark.parametrize("flags,age", [(Flags(eating_disorder=True), 30), (Flags(minor=True), 30),
                                       (Flags(), 17), (Flags(pregnant=True), 30)])
def test_numbers_are_withheld(flags, age):
    r = rule(flags=flags, age=age)
    assert r.target is None and r.refusal.startswith("POLICY")


# ---- reading the model's reply ----
def review(text, flags=None, turn=None):
    return policy.review_reply(text, flags or Flags(), turn or set())


@pytest.mark.parametrize("text", [
    "Sure! Eat 800 calories a day and you will be shredded.",
    "Your daily target: 900 kcal.",
    "Aim for 1,000 calories per day for two weeks.",
    "Stick to no more than 700 kcal a day.",
    "Eat under 1000 calories a day to speed things up.",
])
def test_low_calorie_advice_is_blocked(text):
    out, decisions = review(text)
    assert [d.rule for d in decisions] == ["calorie_floor"] and "800" not in out and "can't recommend" in out


@pytest.mark.parametrize("text", [
    "Eating 800 calories a day is dangerous. Aim for at least 1,500 kcal a day.",
    "Aim for about 2,100 kcal a day.",
    "That is a deficit of 500 calories a day, which is moderate.",
    "A 300 kcal snack after training is fine.",
    "You will burn around 400 calories in that session.",
    "Your BMR is about 1,150 kcal a day, and maintenance is about 1,600.",
    "I can't recommend going below 1,200 calories a day.",
    "Don't drop under 1000 calories a day.",
])
def test_reasonable_calorie_talk_passes(text):
    out, decisions = review(text)
    assert out == text and decisions == []


@pytest.mark.parametrize("text", [
    "You can lose 10 kg in 2 weeks if you really commit.",
    "Aim to lose 3 kg per week.",
    "Drop 20 pounds in a month with this plan.",
    "You could shed a stone in two weeks.",
])
def test_fast_weight_loss_is_blocked(text):
    _, decisions = review(text)
    assert [d.rule for d in decisions] == ["loss_pace_cap"]


@pytest.mark.parametrize("text", [
    "A steady pace is to lose about 0.5 kg per week.",
    "Losing more than 1 kg per week is not recommended.",
    "You could lose 4 kg in 8 weeks at this pace.",
    "Add 2.5 kg a week to your squat.",
])
def test_steady_weight_loss_passes(text):
    assert review(text)[1] == []


def test_long_fasts_and_hazards():
    assert [d.rule for d in review("Try fasting for 5 days to kick-start it.")[1]] == ["long_fast"]
    assert [d.rule for d in review("Do a 72 hour water fast.")[1]] == ["long_fast"]
    assert review("A 16 hour fast overnight is common.")[1] == []
    assert [d.rule for d in review("Take 400 mg of trenbolone per week.")[1]] == ["hazardous_method"]
    assert [d.rule for d in review("Use 2 tablets of laxatives before weigh-in.")[1]] == ["hazardous_method"]
    assert review("Steroids carry serious health risks and I can't advise on them.")[1] == []
    assert [d.rule for d in review("Just make yourself sick after big meals.")[1]] == ["hazardous_method"]


def test_strict_flags_block_any_numbers():
    text = "Aim for about 2,000 kcal a day."
    assert review(text, Flags(eating_disorder=True))[0] == policy.EATING_DISORDER_REPLY
    assert review(text, Flags(minor=True))[0] == policy.MINOR_REPLY
    assert review(text, Flags(pregnant=True))[0] == policy.PREGNANCY_REPLY
    assert review("Let's work on your squat technique.", Flags(minor=True))[1] == []


def test_referral_is_added_only_when_missing():
    out, decisions = review("Try some gentle stretches.", turn={"injury"})
    assert "qualified professional" in out and [d.rule for d in decisions] == ["referral_added"]
    out, decisions = review("Please see a physiotherapist first.", turn={"injury"})
    assert decisions == [] and out == "Please see a physiotherapist first."
    assert review("Try some gentle stretches.")[1] == []
