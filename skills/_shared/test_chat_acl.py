"""chat_acl: what an agent may read back from messages.db — the chats the plugin's gate() delivers.

messages.db takes every inbound line BEFORE the gate (the log must show who knocked), so a group
the bot was added to by anyone lands there in full. An agent must not read out a message from
a group nobody had allowed, even if its owner asks whether it saw it.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chat_acl  # noqa: E402

OWNER = "100000001"
ALLOWED_GROUP = "-1001000000001"
NEW_GROUP = "-1001000000002"


def _state(tmp_path, access, business=None):
    (tmp_path / "access.json").write_text(json.dumps(access), encoding="utf-8")
    if business is not None:
        (tmp_path / "business_chats.json").write_text(json.dumps(business), encoding="utf-8")
    return chat_acl.load(tmp_path)


def test_a_group_nobody_allowed_is_not_readable_even_for_the_owners_own_line(tmp_path):
    acl = _state(tmp_path, {"dmPolicy": "allowlist", "allowFrom": [OWNER], "groups": {}})
    assert not chat_acl.chat_ok(acl, NEW_GROUP)
    assert not chat_acl.row_ok(acl, NEW_GROUP, OWNER, "in")


def test_the_owners_dm_and_an_allowed_group_are_readable(tmp_path):
    acl = _state(tmp_path, {"dmPolicy": "allowlist", "allowFrom": [OWNER],
                            "groups": {ALLOWED_GROUP: {"requireMention": True, "allowFrom": []}}})
    assert chat_acl.row_ok(acl, OWNER, OWNER, "in") and chat_acl.row_ok(acl, OWNER, "", "out")
    assert chat_acl.row_ok(acl, ALLOWED_GROUP, "42", "in")
    assert chat_acl.row_ok(acl, f"{ALLOWED_GROUP}:7", "42", "in"), "a forum row is logged as <group>:<thread>"


def test_a_strangers_dm_is_not_readable(tmp_path):
    acl = _state(tmp_path, {"dmPolicy": "pairing", "allowFrom": [OWNER], "groups": {}})
    assert not chat_acl.chat_ok(acl, "100000099")


def test_a_groups_own_allowfrom_hides_the_others_lines_but_not_the_agents(tmp_path):
    acl = _state(tmp_path, {"allowFrom": [OWNER], "groups": {ALLOWED_GROUP: {"allowFrom": [OWNER]}}})
    assert chat_acl.row_ok(acl, ALLOWED_GROUP, OWNER, "in")
    assert not chat_acl.row_ok(acl, ALLOWED_GROUP, "42", "in")
    assert chat_acl.row_ok(acl, ALLOWED_GROUP, "", "out")
    assert chat_acl.chat_ok(acl, ALLOWED_GROUP)


def test_an_empty_group_policy_still_counts_as_allowed_like_in_the_plugin(tmp_path):
    acl = _state(tmp_path, {"allowFrom": [OWNER], "groups": {ALLOWED_GROUP: {}}})
    assert chat_acl.row_ok(acl, ALLOWED_GROUP, "42", "in")


def test_the_owners_business_chats_are_readable(tmp_path):
    acl = _state(tmp_path, {"allowFrom": [OWNER], "groups": {}}, business={"100000042": {"name": "Contact"}})
    assert chat_acl.row_ok(acl, "100000042", "100000042", "in")


def test_no_readable_access_json_or_a_disabled_bot_reads_nothing(tmp_path):
    assert chat_acl.load(tmp_path) is None
    assert not chat_acl.chat_ok(None, OWNER) and not chat_acl.row_ok(None, OWNER, OWNER, "in")
    (tmp_path / "access.json").write_text("{not json", encoding="utf-8")
    assert chat_acl.load(tmp_path) is None
    assert _state(tmp_path, {"dmPolicy": "disabled", "allowFrom": [OWNER]}) is None
