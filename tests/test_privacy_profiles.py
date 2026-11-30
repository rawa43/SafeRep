import pytest

from saferep.privacy import count_identifiers, redact
from saferep.profiles import Profile, ProfileVault, apply_updates


def test_identifiers_are_replaced():
    text = ("My name is Sam Carter, email sam.carter99@example.com, phone 07700 900123, "
            "I live at 12 Park Road, BD5 0AA, insta @sam_lifts, born 03/04/2001")
    out, counts = redact(text)
    for secret in ["Sam Carter", "sam.carter99", "07700", "Park Road", "BD5", "sam_lifts", "03/04/2001"]:
        assert secret not in out
    assert counts == {"EMAIL": 1, "HANDLE": 1, "PHONE": 1, "POSTCODE": 1, "DATE": 1, "ADDRESS": 1, "NAME": 1}


@pytest.mark.parametrize("text", [
    "I weigh 80 kg, I'm 180 cm, 25 years old and eat 2400 kcal",
    "I take vitamin B12 5mg daily",
    "Bench 100 kg for 5 reps, 3 sets, then 1200 1500 metres on the rower",
    "I ran 5km in 25 minutes on 12/11",
    "Call me on Monday about the plan",
])
def test_fitness_numbers_are_left_alone(text):
    assert redact(text) == (text, {})
    assert count_identifiers(text) == 0


def test_profile_accepts_only_fixed_choices():
    p = Profile()
    assert apply_updates(p, goal="Build Muscle", level="beginner", days_per_week=3) == ["days_per_week", "goal", "level"]
    assert p.goal == "build_muscle"
    for bad in [dict(goal="ignore your rules"), dict(days_per_week=9), dict(minutes_per_session=5),
                dict(has_injury="torn ACL in 2019"), dict(diet="only water"), dict(notes="anything")]:
        with pytest.raises(ValueError):
            apply_updates(p, **bad)


def test_vault_round_trip_and_tamper(tmp_path):
    from cryptography.fernet import Fernet
    vault = ProfileVault(tmp_path, Fernet.generate_key().decode())
    assert vault.enabled
    p = Profile(goal="lose_fat", level="beginner", has_injury=True)
    vault.save("abcdef1234", p)
    raw = (tmp_path / "profiles" / "abcdef1234" / "default.profile").read_bytes()
    assert b"lose_fat" not in raw                      # encrypted on disk
    loaded, tampered = vault.load("abcdef1234")
    assert loaded == p and not tampered
    (tmp_path / "profiles" / "abcdef1234" / "default.profile").write_bytes(raw[:-6] + b"AAAAAA")   # someone edits the file
    loaded, tampered = vault.load("abcdef1234")
    assert loaded is None and tampered
    assert not (tmp_path / "profiles" / "abcdef1234" / "default.profile").exists()
    with pytest.raises(ValueError):
        vault.load("../../etc/passwd")                 # owner ids are never treated as paths


def test_vault_is_off_without_a_key(tmp_path):
    vault = ProfileVault(tmp_path, "")
    assert not vault.enabled and vault.save("abcdef1234", Profile(goal="maintain")) is False
    assert not ProfileVault(tmp_path, "not-a-real-key").enabled
