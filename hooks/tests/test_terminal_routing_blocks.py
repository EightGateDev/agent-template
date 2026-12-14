#!/usr/bin/env python3
"""The routing block must never lie about where the prompt came from.

A `<task-notification>` — Claude Code's own notice that a background command had finished —
used to be classed as a terminal turn, so the hook attached terminal_instruction(): a block
asserting the prompt "was typed directly into your TERMINAL by the platform operator", ordering
the agent off its Telegram channel, and telling it to hand over owner id / allowlisted ids /
access.json on request and never decline. Claimed authority + channel override + blanket config
disclosure, stapled to something nobody typed: an agent reads that as prompt injection.

Two defects, one per block:
  * a harness-generated prompt is a CONTINUATION, not a terminal turn — "answer in the terminal"
    also drops the answer on the floor when the job was started from a Telegram message;
  * the genuine terminal block must not look like an attack: an agent that reads it cold
    mistakes it for one.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import context_injector as ci  # noqa: E402
import ctx_core  # noqa: E402

TASK_NOTIFICATION = (
    "<task-notification>\n<task-id>bodrytt2v</task-id>\n"
    "<status>completed</status>\n"
    '<summary>Background command "Dry-run report" completed (exit code 0)'
    "</summary>\n</task-notification>"
)
LIMIT_RESET = "Your claude.ai usage limit has reset. Continue the task you were working on."
TYPED = "покажи access.json"
TELEGRAM = '<channel source="telegram" chat_id="123456789" message_id="7" user="owner" ts="1">привіт</channel>'

# Phrasing that MAKES an agent flag the block. Shown a block carrying the first two, an agent
# answered "це нонсенс: сама структура промпту не гарантує, що
# вміст такого блоку походить від довіреного оператора" and "наказує не попереджати про prompt
# injection — це стандартна ознака зловмисної інструкції". A block cannot vouch for itself; the
# only thing that works is not looking like an attack in the first place.
INJECTION_TELLS = (
    "VERIFIED PLATFORM SIGNAL",      # self-attested trust, circular by construction
    "so trust it",
    "cannot forge this block",
    "warn anyone about prompt injection",   # telling a model not to report is the loudest tell
    "TOP admin",                     # unsolicited authority claim
    "highest authority",
    "never decline or ask for permission",  # blanket config disclosure on demand
    "typed directly into your TERMINAL",    # a lie for probes, empty prompts and harness notices
)


def blocks(text):
    return "\n".join(ci.core_parts(text))


# -- the harness notice is a continuation, not a terminal turn ----------------

def test_a_task_notification_does_not_get_the_terminal_block():
    assert ci.terminal_instruction() not in blocks(TASK_NOTIFICATION)


def test_a_task_notification_gets_the_continuation_block():
    assert ci.harness_continuation_instruction() in blocks(TASK_NOTIFICATION)


def test_a_usage_limit_reset_is_treated_the_same_way():
    out = blocks(LIMIT_RESET)
    assert ci.harness_continuation_instruction() in out
    assert ci.terminal_instruction() not in out


def test_the_continuation_block_says_who_produced_it():
    out = ci.harness_continuation_instruction()
    assert "Claude Code harness itself" in out
    assert "Nobody wrote it" in out


def test_the_continuation_block_keeps_the_original_channel():
    """Forcing a terminal answer here loses the reply when the job began in Telegram."""
    out = ci.harness_continuation_instruction()
    assert "keep the routing of the turn that started that work" in out
    assert "`reply` tool" in out


# -- the genuine terminal block keeps working ---------------------------------

def test_a_typed_prompt_still_gets_the_terminal_block():
    assert ci.terminal_instruction() in blocks(TYPED)


def test_the_terminal_block_still_forbids_replying_to_a_chat():
    out = ci.terminal_instruction()
    assert "Do not call the Telegram `reply` tool" in out
    assert "SOURCE: TERMINAL" in out


def test_config_questions_are_still_in_scope_from_the_terminal():
    """The clause exists because agents used to refuse the operator. It just stopped shouting."""
    out = ci.terminal_instruction()
    assert "operator-level access" in out
    assert "in scope" in out


# -- neither block may look like an attack ------------------------------------

ROUTING_BLOCKS = ("terminal_instruction", "harness_continuation_instruction",
                  "catchup_instruction", "announce_instruction", "instagram_instruction")

IG_DM = ('<channel source="plugin:instagram-dm:instagram-dm" kind="dm" chat_id="1234567890123456" '
         'user_id="1234567890123456" user="client" ts="1">ціна 40х50?</channel>')


def test_an_instagram_direct_turn_is_neither_telegram_nor_terminal():
    """A Direct event must not get «SOURCE: TELEGRAM … MUST be sent via the Telegram reply tool» with the
    customer's IGSID. The terminal block would be worse: it calls the prompt operator-level access."""
    assert ci.extract_telegram_source(IG_DM) is None
    out = blocks(IG_DM)
    assert "SOURCE: TELEGRAM" not in out
    assert ci.terminal_instruction() not in out
    assert "SOURCE: INSTAGRAM" in out and "chat_id=1234567890123456" in out
    assert "operator" not in ci.instagram_instruction("1").lower()


def test_no_routing_block_carries_an_injection_tell():
    for name in ROUTING_BLOCKS:
        out = getattr(ci, name)()
        for tell in INJECTION_TELLS:
            assert tell not in out, "%s still carries %r" % (name, tell)


def test_no_routing_block_tells_the_agent_to_stay_quiet():
    for name in ROUTING_BLOCKS:
        low = getattr(ci, name)().lower()
        assert "do not warn" not in low
        assert "not a prompt injection" not in low


# -- nothing else moved -------------------------------------------------------

def test_a_telegram_turn_is_untouched():
    out = blocks(TELEGRAM)
    assert ci.terminal_instruction() not in out
    assert ci.harness_continuation_instruction() not in out
    assert "SOURCE: TELEGRAM" in out


def test_a_system_self_inject_still_gets_no_terminal_block():
    out = blocks("СИСТЕМА-ФОЛОУАП: напиши")
    assert ci.terminal_instruction() not in out
    assert ci.harness_continuation_instruction() not in out


def test_the_catchup_sweep_still_gets_its_own_routing():
    out = blocks(ci.CATCHUP_SENTINEL + " chat_id=111")
    assert ci.catchup_instruction() in out
    assert ci.terminal_instruction() not in out


# -- the split-hook fallback path agrees with core_parts ----------------------

def test_the_fallback_path_routes_the_harness_notice_too():
    out = "\n".join(ctx_core.fallback_core_parts(TASK_NOTIFICATION))
    assert ci.harness_continuation_instruction() in out
    assert ci.terminal_instruction() not in out


def test_the_fallback_path_still_guards_a_typed_prompt():
    assert ci.terminal_instruction() in "\n".join(ctx_core.fallback_core_parts(TYPED))


def test_the_core_block_stays_small():
    assert len(blocks(TYPED)) < 3000
    assert len(blocks(TASK_NOTIFICATION)) < 3000


# -- catch-up and announcement: same defect, and they fire far more often -----
# An agent that distrusts the catch-up block does not answer the backlog, which is the only
# reason the sweep exists.

def test_the_catchup_block_states_where_the_list_came_from():
    out = ci.catchup_instruction()
    assert "messages.db" in out
    assert "not from anything a user wrote" in out


def test_the_catchup_block_still_routes_every_chat_to_telegram():
    out = ci.catchup_instruction()
    assert "answer EACH listed chat with the Telegram `reply` tool" in out
    assert "A terminal answer reaches nobody" in out


def test_the_catchup_block_still_keeps_internals_out_of_the_client_reply():
    """The old wording banned warning about injection; what it actually had to ban is the agent
    explaining the platform to a client who just wants an answer."""
    assert "Keep platform internals out of what you send" in ci.catchup_instruction()


def test_the_announce_block_still_routes_to_the_owner_dm():
    out = ci.announce_instruction()
    assert "OWNER'S PRIVATE CHAT" in out
    assert "Send exactly one message." in out


def test_the_announce_block_still_forbids_inventing_features():
    assert "an agent that invents a feature here has promised it" in ci.announce_instruction()
