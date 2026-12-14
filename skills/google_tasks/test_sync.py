"""Two owners, two mirrors, and the ways a task list gets duplicated or reopened."""
import pytest

import sync


def vk(tid, title="Подзвонити", owner="alice", done=False, desc=""):
    labels = [{"title": f"for:{owner}"}] if owner else []
    return {"id": tid, "title": title, "done": done, "description": desc,
            "labels": labels}


def gt(gid, title="Подзвонити", vk_id=None, status="needsAction", notes=None):
    if notes is None:
        notes = f"[vk:{vk_id}]" if vk_id else ""
    return {"id": gid, "title": title, "status": status, "notes": notes}


# --- routing by label --------------------------------------------------------

def test_owner_comes_from_the_for_label():
    assert sync.owner_of(vk(1, owner="bob")) == "bob"
    assert sync.owner_of(vk(1, owner="")) == ""


def test_a_task_for_one_owner_never_reaches_the_other():
    tasks = [vk(1, "Олі", owner="alice"), vk(2, "Бобу", owner="bob")]
    assert [t["title"] for t in sync.plan(tasks, [], "alice")["to_google"]] == ["Олі"]
    assert [t["title"] for t in sync.plan(tasks, [], "bob")["to_google"]] == ["Бобу"]


def test_an_unlabelled_task_is_the_agents_own_and_is_not_mirrored():
    assert sync.plan([vk(1, owner="")], [], "alice")["to_google"] == []


# --- the marker, not the title ----------------------------------------------

def test_marker_round_trip():
    notes = sync.with_marker("<p>Текст</p>", 42)
    assert "Текст" in notes and "<p>" not in notes
    assert sync.marker_of(notes) == "42"


def test_marker_survives_an_empty_description():
    assert sync.marker_of(sync.with_marker("", 7)) == "7"


def test_a_renamed_task_is_not_duplicated():
    """Somebody fixes a typo in the Google app; title matching would re-create it."""
    actions = sync.plan([vk(1, "Подзвонити Олі")], [gt("g1", "Подзвонити Олі!!", vk_id=1)], "alice")
    assert actions["to_google"] == []


def test_a_task_google_does_not_have_is_created_there():
    actions = sync.plan([vk(1)], [], "alice")
    assert [t["id"] for t in actions["to_google"]] == [1]


def test_history_is_not_mirrored():
    """A task already closed before the first sync does not need to appear."""
    assert sync.plan([vk(1, done=True)], [], "alice")["to_google"] == []


# --- closing, both directions ------------------------------------------------

def test_closing_in_the_tracker_closes_it_in_google():
    actions = sync.plan([vk(1, done=True)], [gt("g1", vk_id=1)], "alice")
    assert [g["id"] for g in actions["close_in_google"]] == ["g1"]


def test_closing_in_google_closes_it_in_the_tracker():
    actions = sync.plan([vk(1)], [gt("g1", vk_id=1, status="completed")], "alice")
    assert [t["id"] for t in actions["close_in_vikunja"]] == [1]


def test_a_task_closed_on_both_sides_needs_nothing():
    actions = sync.plan([vk(1, done=True)], [gt("g1", vk_id=1, status="completed")], "alice")
    assert not any(actions.values())


def test_nothing_is_ever_reopened():
    """Reopening is a human act; a sync that argued with the owner would be worse
    than one that occasionally leaves a task closed."""
    actions = sync.plan([vk(1, done=True)], [gt("g1", vk_id=1)], "alice")
    for key, value in actions.items():
        assert key == "close_in_google" or not value


def test_a_completed_google_task_for_another_owner_is_left_alone():
    actions = sync.plan([vk(1, owner="bob")], [gt("g1", vk_id=1, status="completed")], "alice")
    assert actions["close_in_vikunja"] == []


# --- what the owner types straight into Google -------------------------------

def test_a_task_the_owner_typed_in_google_is_surfaced():
    actions = sync.plan([], [gt("g1", "Забрати машину", notes="")], "alice")
    assert [g["title"] for g in actions["to_vikunja"]] == ["Забрати машину"]


def test_an_empty_google_row_is_not_a_task():
    assert sync.plan([], [gt("g1", "   ", notes="")], "alice")["to_vikunja"] == []


def test_a_completed_google_extra_is_not_resurrected():
    actions = sync.plan([], [gt("g1", "Старе", notes="", status="completed")], "alice")
    assert actions["to_vikunja"] == []


# --- the summary line --------------------------------------------------------

def test_summary_says_nothing_happened_when_nothing_did():
    assert "змін немає" in sync.summarise(sync.plan([], [], "alice"), "alice")


def test_summary_counts_both_directions():
    actions = sync.plan([vk(1), vk(2, done=True)],
                        [gt("g2", vk_id=2), gt("g9", "Своє", notes="")], "alice")
    line = sync.summarise(actions, "alice")
    assert "1 нових" in line and "1 закрити" in line


def test_html_is_stripped_for_google_notes():
    assert sync.strip_html("<p>Привіт <b>світ</b></p>") == "Привіт світ"
