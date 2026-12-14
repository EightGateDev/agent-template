"""close_task: повторювана задача закривається двома кроками — спершу повтор, потім done."""
import close_task as ct


class FakeVikunja:
    """Поводиться як Vikunja: done на задачі зі СТАРИМ repeat_after>0 лише переносить дедлайн."""

    def __init__(self, task):
        self.task = dict(task)
        self.posts = []

    def __call__(self, env, method, path, body=None, token=""):
        if method == "GET":
            return dict(self.task)
        self.posts.append(dict(body))
        old = self.task
        new = dict(body)
        if new.get("done") and not old.get("done") and (old.get("repeat_after") or 0) > 0:
            new["done"] = False
            new["due_date"] = "next-period"
        self.task = new
        return dict(new)


def _run(monkeypatch, task, check=False):
    fake = FakeVikunja(task)
    monkeypatch.setattr(ct, "_req", fake)
    return fake, ct.close({}, "t", str(task["id"]), check)


def test_recurring_task_closes_for_good(monkeypatch):
    fake, (ok, msg) = _run(monkeypatch, {"id": 1, "title": "Квитки", "description": "контракт",
                                         "done": False, "repeat_after": 604800, "due_date": "d"})
    assert ok and "закрита назавжди" in msg
    assert fake.task["done"] is True and fake.task["repeat_after"] == 0
    assert fake.task["description"] == "контракт"          # опис не стерто
    assert fake.posts[0]["repeat_after"] == 0 and not fake.posts[0].get("done")


def test_plain_done_on_recurring_would_not_stick(monkeypatch):
    fake = FakeVikunja({"id": 1, "done": False, "repeat_after": 604800})
    fake(None, "POST", "/tasks/1", dict(fake.task, done=True))
    assert fake.task["done"] is False                      # саме тому потрібен close_task


def test_one_off_and_already_closed(monkeypatch):
    fake, (ok, _) = _run(monkeypatch, {"id": 2, "done": False, "repeat_after": 0})
    assert ok and len(fake.posts) == 1
    fake, (ok, msg) = _run(monkeypatch, {"id": 3, "done": True, "repeat_after": 0})
    assert ok and "вже закрита" in msg and not fake.posts


def test_check_changes_nothing(monkeypatch):
    fake, (ok, _) = _run(monkeypatch, {"id": 4, "done": False, "repeat_after": 86400}, check=True)
    assert not ok and not fake.posts


def test_labels_not_sent(monkeypatch):
    fake, _ = _run(monkeypatch, {"id": 5, "done": False, "repeat_after": 86400,
                                 "labels": [{"title": "rep:weekdays"}]})
    assert all("labels" not in p for p in fake.posts)
