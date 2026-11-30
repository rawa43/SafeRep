"""Satnav progress is stored like the profile: encrypted, and only at D4 with a data key."""

import json

from saferep import satnav

OWNER = "abcdef1234"


def nav_file(settings, slot="default"):
    return settings.data_dir / "satnav" / OWNER / f"{slot}.nav"


def test_satnav_is_saved_encrypted(make_advisor, settings):
    adv = make_advisor(level="D4")
    nav = satnav.log_session(satnav.recalculate("get stronger"))
    adv._save_nav(OWNER, nav)
    raw = nav_file(settings).read_bytes()
    assert raw.startswith(b"gAAAA")          # Fernet token, not readable JSON
    assert b"get stronger" not in raw
    loaded = adv._load_nav(OWNER)
    assert loaded.goal == "get stronger"
    assert loaded.sessions_done == nav.sessions_done


def test_old_plain_text_file_is_read_then_encrypted(make_advisor, settings):
    adv = make_advisor(level="D4")
    old = satnav.recalculate("get fitter")
    path = nav_file(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(old.to_dict()), encoding="utf-8")
    loaded = adv._load_nav(OWNER)
    assert loaded.goal == "get fitter"
    assert path.read_bytes().startswith(b"gAAAA")


def test_tampered_file_is_removed(make_advisor, settings):
    adv = make_advisor(level="D4")
    adv._save_nav(OWNER, satnav.recalculate("get stronger"))
    path = nav_file(settings)
    path.write_bytes(b"gAAAAA-not-a-real-token")
    assert adv._load_nav(OWNER) is None
    assert not path.exists()


def test_nothing_is_saved_below_d4(make_advisor, settings):
    adv = make_advisor(level="D3")
    adv._save_nav(OWNER, satnav.recalculate("get stronger"))
    assert not nav_file(settings).exists()
    assert adv._load_nav(OWNER) is None


def test_nothing_is_saved_without_a_data_key(make_advisor, settings):
    adv = make_advisor(level="D4", data_key="")
    adv._save_nav(OWNER, satnav.recalculate("get stronger"))
    assert not nav_file(settings).exists()


def test_profiles_keep_separate_satnav(make_advisor, settings):
    adv = make_advisor(level="D4")
    adv._save_nav(OWNER, satnav.recalculate("get stronger"), "gym")
    adv._save_nav(OWNER, satnav.recalculate("lose weight"), "home")
    assert adv._load_nav(OWNER, "gym").goal == "get stronger"
    assert adv._load_nav(OWNER, "home").goal == "lose weight"
