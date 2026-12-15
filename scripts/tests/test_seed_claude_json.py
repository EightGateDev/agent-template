import importlib.util
import json
import os
import stat

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "seed_claude_json", os.path.join(os.path.dirname(__file__), "..", "seed_claude_json.py"))
seed_mod = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(seed_mod)


def _read(d):
    return json.load(open(os.path.join(d, ".claude.json")))


def test_fresh_seed(tmp_path):
    d = str(tmp_path)
    seed_mod.seed(d)
    data = _read(d)
    assert data["hasCompletedOnboarding"] is True
    assert data["projects"][d]["hasTrustDialogAccepted"] is True
    assert data["projects"][d]["projectOnboardingSeenCount"] == 1
    assert "oauthAccount" not in data
    assert stat.S_IMODE(os.stat(os.path.join(d, ".claude.json")).st_mode) == 0o600


def test_merge_keeps_existing(tmp_path):
    d = str(tmp_path)
    json.dump({"userID": "u", "theme": "light",
               "projects": {"/other": {"x": 1}, d: {"projectOnboardingSeenCount": 5, "lastCost": 2}}},
              open(os.path.join(d, ".claude.json"), "w"))
    seed_mod.seed(d)
    data = _read(d)
    assert data["userID"] == "u" and data["theme"] == "light"
    assert data["projects"]["/other"] == {"x": 1}
    assert data["projects"][d]["projectOnboardingSeenCount"] == 5
    assert data["projects"][d]["lastCost"] == 2
    assert data["projects"][d]["hasTrustDialogAccepted"] is True


def test_invalid_json_not_overwritten(tmp_path):
    d = str(tmp_path)
    p = os.path.join(d, ".claude.json")
    open(p, "w").write("{broken")
    with pytest.raises(SystemExit):
        seed_mod.seed(d)
    assert open(p).read() == "{broken"
