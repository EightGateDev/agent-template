#!/usr/bin/env python3
"""Tests for outbound_guard — raw Bot API sends must be denied, everything else allowed.

Self-contained: `python test_outbound_guard.py`; also pytest-collectable.
"""
import io
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import outbound_guard as og  # noqa: E402


# A typical hand-rolled send command, trimmed to the send. Such a send reaches Telegram
# and leaves no row anywhere, which is the whole reason this hook exists.
AGENT_CMD = """python3 << 'EOF'
import json, urllib.request, os
BOT=None
with open('/opt/my-agent/.env') as f:
    for l in f:
        if l.startswith('TELEGRAM_BOT_TOKEN='):
            BOT=l.split('=',1)[1].strip()
OWNER = '123456789'
msg = "Привіт, я агент."
req = urllib.request.Request(f'https://api.telegram.org/bot{BOT}/sendMessage',
    data=json.dumps({'chat_id': OWNER, 'text': msg}).encode(),
    headers={'Content-Type': 'application/json'})
with urllib.request.urlopen(req, timeout=15) as r:
    print('TG DM:', json.loads(r.read())['ok'])
EOF"""


def test_the_real_regression_is_caught():
    assert og.is_raw_send(AGENT_CMD)


def test_curl_send_is_caught():
    assert og.is_raw_send(
        'curl -s "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/sendMessage" '
        '-d chat_id=123 -d text=hi')


def test_media_methods_are_caught():
    for method in ("sendPhoto", "sendVoice", "sendDocument", "sendMediaGroup", "copyMessage"):
        cmd = f'curl -F chat_id=1 "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/{method}"'
        assert og.is_raw_send(cmd), method


def test_grepping_for_sendmessage_is_not_a_send():
    # Investigating this very bug must not be blocked: no HTTP call, so no deny.
    assert not og.is_raw_send(
        'grep -c "sendMessage" ~/.claude/projects/*/session.jsonl')
    assert not og.is_raw_send(
        'sqlite3 messages.db "SELECT text FROM messages WHERE chat_id=\'123\'"')


def test_read_only_api_calls_are_allowed():
    for method in ("getMe", "getUpdates", "getChat", "deleteMessage", "editMessageText",
                   "setMessageReaction"):
        cmd = f'curl -s "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/{method}?chat_id=1"'
        assert not og.is_raw_send(cmd), method


def test_other_apis_named_sendmessage_are_allowed():
    # Some other service's /sendMessage is not ours to police.
    assert not og.is_raw_send(
        'curl -X POST "https://api.example.com/v1/sendMessage" -d text=hi')


def test_skill_handlers_pass_through():
    # The send lives inside the handler, which mirrors it. The command itself is innocent.
    assert not og.is_raw_send('python3 ~/skills/tg_file_out/handler.py --chat 1 --file /tmp/a.pdf')
    assert not og.is_raw_send('python3 ~/skills/nanobanana/handler.py "a cat" 123')


def test_override_marker_allows_a_deliberate_raw_send():
    assert not og.is_raw_send(AGENT_CMD + "\n# ap:raw-send-ok")


def test_empty_and_missing_commands_are_allowed():
    assert not og.is_raw_send("")
    assert not og.is_raw_send(None)


def _run(payload):
    """Drive main() end-to-end the way Claude Code does: JSON on stdin, JSON on stdout."""
    stdin, stdout = sys.stdin, sys.stdout
    sys.stdin, sys.stdout = io.StringIO(json.dumps(payload)), io.StringIO()
    try:
        og.main()
        return json.loads(sys.stdout.getvalue())
    finally:
        sys.stdin, sys.stdout = stdin, stdout


def test_main_denies_the_raw_send():
    out = _run({"tool_name": "Bash", "tool_input": {"command": AGENT_CMD}})
    hso = out["hookSpecificOutput"]
    assert hso["permissionDecision"] == "deny"
    assert "reply" in hso["permissionDecisionReason"]
    assert "tg_mirror.py" in hso["permissionDecisionReason"]


def test_main_allows_a_normal_command():
    assert _run({"tool_name": "Bash", "tool_input": {"command": "ls -la"}}) == {}


def test_main_ignores_other_tools():
    # The reply tool carries text that could mention sendMessage; only Bash is inspected.
    assert _run({"tool_name": "mcp__plugin_telegram_telegram__reply",
                 "tool_input": {"chat_id": "1", "text": "I used sendMessage via curl"}}) == {}


def test_main_fails_open_on_garbage():
    assert _run({}) == {}
    assert _run({"tool_name": "Bash"}) == {}
    assert _run({"tool_name": "Bash", "tool_input": None}) == {}


# Plugin disconnected: the agent writes this sender with Write and runs it as a file. The Bash command alone carries nothing to match.
SCRATCH_SENDER = """import json, subprocess
TOKEN = load_env("/opt/my-agent/.env")["TELEGRAM_BOT_TOKEN"]
API = f"https://api.telegram.org/bot{TOKEN}/"
def call(method, args):
    return subprocess.run(["curl", "-s", API + method] + args, capture_output=True).stdout
call("sendMessage", ["-d", "chat_id=1", "--data-urlencode", "text=hi"])
"""


def _scratch(folder, name, body):
    path = Path(folder) / name
    path.write_text(body, encoding="utf-8")
    return path


def test_script_file_with_raw_send_is_denied():
    with tempfile.TemporaryDirectory() as tmp:
        path = _scratch(tmp, "tg_sender.py", SCRATCH_SENDER)
        cmd = f"cd /tmp && python3 -I {path} oksana"
        assert not og.is_raw_send(cmd)
        hso = _run({"tool_name": "Bash", "tool_input": {"command": cmd}})["hookSpecificOutput"]
        assert hso["permissionDecision"] == "deny"
        assert "_shared/tg_send.py" in hso["permissionDecisionReason"]


def test_script_path_through_a_variable_is_resolved():
    with tempfile.TemporaryDirectory() as tmp:
        _scratch(tmp, "sender.py", SCRATCH_SENDER)
        cmd = f"cd /tmp && SP={tmp}; python3 -I $SP/sender.py snezhana && python3 -I $SP/sender.py x"
        out = _run({"tool_name": "Bash", "tool_input": {"command": cmd}})
        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_relative_script_resolves_against_hook_cwd():
    with tempfile.TemporaryDirectory() as tmp:
        _scratch(tmp, "send.py", SCRATCH_SENDER)
        out = _run({"tool_name": "Bash", "cwd": tmp, "tool_input": {"command": "python3 send.py"}})
        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_script_that_mirrors_its_send_is_allowed():
    with tempfile.TemporaryDirectory() as tmp:
        body = SCRATCH_SENDER + "subprocess.run(['python3', 'hooks/tg_mirror.py'])\n"
        path = _scratch(tmp, "ok.py", body)
        assert _run({"tool_name": "Bash", "tool_input": {"command": f"python3 {path}"}}) == {}


def test_script_under_agent_skills_is_allowed():
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "skills" / "x").mkdir(parents=True)
        path = _scratch(Path(tmp) / "skills" / "x", "handler.py", SCRATCH_SENDER)
        old = os.environ.get("HOME")
        os.environ["HOME"] = tmp
        try:
            assert _run({"tool_name": "Bash", "tool_input": {"command": f"python3 {path}"}}) == {}
        finally:
            if old is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old


def test_innocent_script_and_missing_file_are_allowed():
    with tempfile.TemporaryDirectory() as tmp:
        path = _scratch(tmp, "dl.py", "import urllib.request\nprint('photos')\n")
        assert _run({"tool_name": "Bash", "tool_input": {"command": f"python3 {path}"}}) == {}
    assert _run({"tool_name": "Bash", "tool_input": {"command": "python3 /nope/missing.py"}}) == {}


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok  {name}")
            except AssertionError as e:
                failures += 1
                print(f"  FAIL {name}: {e}")
    print("all green" if not failures else f"{failures} failing")
    sys.exit(1 if failures else 0)
