"""A one-off that already carries `reminded` must not be labelled again on every tick.

The «delivered» branch of the tick runs before the «skip reminded one-offs» check, so old
one-offs would re-PUT the label every minute and Vikunja answers 400 code 8001
«This label already exists on the task» — hundreds of errors an hour in the worker journal.
"""
import reminder_worker as rw


class FakeVikunja:
    def __init__(self, labels):
        self.labels = labels
        self.calls = []

    def __call__(self, env, method, path, body=None):
        self.calls.append((method, path, body))
        if method == "GET" and path == "/labels":
            return list(self.labels)
        if method == "PUT" and path == "/labels":
            return {"id": 99, "title": body["title"]}
        return {}


def test_already_labelled_task_makes_no_calls(monkeypatch):
    api = FakeVikunja([{"id": 2, "title": "reminded"}])
    monkeypatch.setattr(rw, "vikunja", api)
    rw._mark_reminded_label({}, {"id": 23, "labels": [{"id": 2, "title": "reminded"}]})
    assert api.calls == []


def test_unlabelled_task_gets_the_existing_label(monkeypatch):
    api = FakeVikunja([{"id": 2, "title": "reminded"}])
    monkeypatch.setattr(rw, "vikunja", api)
    rw._mark_reminded_label({}, {"id": 23, "labels": [{"id": 5, "title": "timer"}]})
    assert api.calls == [("GET", "/labels", None), ("PUT", "/tasks/23/labels", {"label_id": 2})]


def test_label_is_created_when_missing(monkeypatch):
    api = FakeVikunja([])
    monkeypatch.setattr(rw, "vikunja", api)
    rw._mark_reminded_label({}, {"id": 7, "labels": None})
    assert api.calls[-1] == ("PUT", "/tasks/7/labels", {"label_id": 99})
