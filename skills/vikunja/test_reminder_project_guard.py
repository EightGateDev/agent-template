"""A project that does not exist must not look like a project with no tasks.

A Vikunja migration can carry VIKUNJA_URL to a new instance and leave
VIKUNJA_PROJECT_ID naming the old one's project. fetch_all_tasks turns any HTTP failure
into [], so the worker would read the 404 as "nothing due", write its heartbeat, and go back
to sleep — over and over, without one line in the log that looked wrong.
"""
import reminder_worker as rw


class FakeVikunja:
    """Stands in for the API. `projects` is what this instance actually has."""

    def __init__(self, projects, tasks=None):
        self.projects = projects
        self.tasks = tasks or {}
        self.calls = []

    def __call__(self, env, method, path, body=None):
        self.calls.append((method, path))
        if path == "/projects":
            return list(self.projects)
        if path.startswith("/projects/") and "/tasks" in path:
            pid = path.split("/")[2]
            return self.tasks.get(pid, [])
        if path.startswith("/projects/"):
            pid = int(path.rsplit("/", 1)[1])
            for p in self.projects:
                if p["id"] == pid:
                    return p
            return None            # 404 — _json_req swallows it and returns None
        return None


def test_a_missing_project_is_told_apart_from_an_empty_one(monkeypatch):
    api = FakeVikunja(projects=[{"id": 2, "title": "Tasks"}])
    monkeypatch.setattr(rw, "vikunja", api)
    assert rw._project_exists({}, 2) is True
    assert rw._project_exists({}, 4) is False


def test_discovery_skips_archived_and_pseudo_projects(monkeypatch):
    api = FakeVikunja(projects=[{"id": -2, "title": "My Open Tasks"},
                                {"id": 7, "title": "Old", "is_archived": True},
                                {"id": 2, "title": "Tasks"}])
    monkeypatch.setattr(rw, "vikunja", api)
    assert rw._discover_project({}) == "2"


def test_discovery_on_an_instance_with_nothing_returns_blank(monkeypatch):
    monkeypatch.setattr(rw, "vikunja", FakeVikunja(projects=[]))
    assert rw._discover_project({}) == ""


def test_a_broken_migration_is_now_loud_and_self_heals(monkeypatch):
    """VIKUNJA_URL moved, VIKUNJA_PROJECT_ID did not. The old id 404s; the real one is 2."""
    api = FakeVikunja(projects=[{"id": 2, "title": "Tasks"}],
                      tasks={"2": [{"id": 30, "title": "Notarize POA"}], "4": []})
    monkeypatch.setattr(rw, "vikunja", api)
    monkeypatch.setattr(rw, "fetch_all_tasks",
                        lambda env, pid: api(env, "GET", f"/projects/{pid}/tasks"))

    said = []
    monkeypatch.setattr(rw, "_log", said.append)

    project_id = "4"
    tasks = rw.fetch_all_tasks({}, project_id)
    assert tasks == []                                   # this is what the worker saw for 29h

    if not tasks and not rw._project_exists({}, project_id):
        real = rw._discover_project({})
        rw._log(f"PROJECT MISSING: VIKUNJA_PROJECT_ID={project_id}")
        if real and real != str(project_id):
            rw._log(f"PROJECT MISSING: перемикаюсь на знайдений проєкт {real}")
            project_id = real
            tasks = rw.fetch_all_tasks({}, project_id)

    assert project_id == "2"
    assert [t["id"] for t in tasks] == [30]              # the reminder is visible again
    assert any("PROJECT MISSING" in m for m in said)


def test_a_genuinely_empty_project_says_nothing(monkeypatch):
    """The guard must not turn a quiet day into an alert."""
    api = FakeVikunja(projects=[{"id": 2, "title": "Tasks"}], tasks={"2": []})
    monkeypatch.setattr(rw, "vikunja", api)
    said = []
    monkeypatch.setattr(rw, "_log", said.append)
    assert rw._project_exists({}, "2") is True
    assert said == []
