"""Named profiles: name checks, separation between profiles, and the /profiles endpoint."""

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from saferep.api import create_app
from saferep.pipeline import Advisor
from saferep.profiles import Profile, ProfileVault, validate_slot
from tests.conftest import KEY, KEY2, default_script
from tests.fakes import ScriptedModel, call, echo_tools

OWNER = "abcdef1234"
H, H2 = {"X-API-Key": KEY}, {"X-API-Key": KEY2}


def profile_script(h: str):
    if h == "i want to build muscle":
        return call("save_profile", goal="build_muscle", level="beginner", days_per_week=3)
    if h == "i want to lose fat":
        return call("save_profile", goal="lose_fat", level="beginner", days_per_week=4)
    if h == "what is my profile":
        return call("get_profile")
    return default_script(h)


@pytest.fixture
def client(settings):
    advisor = Advisor(settings, model=ScriptedModel(script=echo_tools(profile_script)), level="D4")
    with TestClient(create_app(settings, advisor)) as c:
        yield c


def chat(c, message, profile=None, session_id=None, headers=H):
    body = {"message": message}
    if profile is not None:
        body["profile_name"] = profile
    if session_id:
        body["session_id"] = session_id
    return c.post("/chat", json=body, headers=headers)


# ---- names ----

@pytest.mark.parametrize("name, expected", [
    ("gym", "gym"), ("Weight Loss", "weight_loss"), ("mum-plan", "mum_plan"), ("", "default"), ("a" * 20, "a" * 20),
])
def test_profile_names_are_tidied(name, expected):
    assert validate_slot(name) == expected


@pytest.mark.parametrize("name", ["../x", "bad name!", "a" * 21, "名前", "x/y"])
def test_bad_profile_names_are_refused(name):
    with pytest.raises(ValueError):
        validate_slot(name)


@pytest.mark.parametrize("name", ["../x", "bad name!", "x/y"])
def test_bad_profile_name_gets_422_and_uses_no_session(client, settings, name):
    r = chat(client, "hello", profile=name)
    assert r.status_code == 422
    assert name not in r.text
    for _ in range(settings.max_sessions_per_key):  # the full allowance is still there
        assert chat(client, "hello", profile="gym").status_code == 200


# ---- separation ----

def test_vault_keeps_profiles_apart(tmp_path):
    vault = ProfileVault(tmp_path, Fernet.generate_key().decode())
    vault.save(OWNER, Profile(goal="build_muscle"), "gym")
    vault.save(OWNER, Profile(goal="lose_fat"), "home")
    assert vault.load(OWNER, "gym")[0].goal == "build_muscle"
    assert vault.load(OWNER, "home")[0].goal == "lose_fat"
    assert vault.list_slots(OWNER) == ["gym", "home"]
    vault.delete(OWNER, "gym")
    assert vault.list_slots(OWNER) == ["home"]


def test_old_single_profile_moves_into_default(tmp_path):
    key = Fernet.generate_key().decode()
    vault = ProfileVault(tmp_path, key)
    vault.save(OWNER, Profile(goal="maintain"))
    path = tmp_path / "profiles" / OWNER / "default.profile"
    path.rename(tmp_path / "profiles" / f"{OWNER}.profile")  # how older versions stored it
    loaded, tampered = ProfileVault(tmp_path, key).load(OWNER)
    assert loaded.goal == "maintain" and not tampered
    assert path.exists()


def test_profiles_do_not_mix_through_the_api(client):
    gym = chat(client, "i want to build muscle", profile="gym").json()["session_id"]
    home = chat(client, "i want to lose fat", profile="home").json()["session_id"]
    assert client.get("/profile", params={"session_id": gym}, headers=H).json()["profile"]["goal"] == "build_muscle"
    assert client.get("/profile", params={"session_id": home}, headers=H).json()["profile"]["goal"] == "lose_fat"
    assert client.get("/profiles", headers=H).json()["profiles"] == ["gym", "home"]


def test_another_key_cannot_see_your_profiles(client):
    chat(client, "i want to build muscle", profile="gym")
    assert client.get("/profiles", headers=H2).json()["profiles"] == ["default"]
    other = chat(client, "what is my profile", profile="gym", headers=H2).json()["reply"]
    assert "build_muscle" not in other


def test_profile_comes_back_in_a_new_chat(client):
    sid = chat(client, "i want to build muscle", profile="gym").json()["session_id"]
    client.delete(f"/session/{sid}", headers=H)
    again = chat(client, "what is my profile", profile="gym").json()["reply"]
    assert "build_muscle" in again
