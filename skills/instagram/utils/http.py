import requests

META_BASE = "https://graph.facebook.com/v21.0"
THREADS_BASE = "https://graph.threads.net/v1.0"


class AuthError(Exception):
    pass


class RateLimitError(Exception):
    pass


class APIError(Exception):
    pass


def _check(r: requests.Response) -> dict:
    data = r.json()
    if "error" in data:
        code = data["error"].get("code")
        msg = data["error"].get("message", "Unknown API error")
        if code == 190:
            raise AuthError(msg)
        if r.status_code == 429:
            raise RateLimitError(msg)
        raise APIError(msg)
    return data


def meta_get(path: str, token: str, params: dict | None = None) -> dict:
    p = {"access_token": token, **(params or {})}
    r = requests.get(f"{META_BASE}{path}", params=p)
    return _check(r)


def meta_post(path: str, token: str, data: dict | None = None) -> dict:
    r = requests.post(f"{META_BASE}{path}", params={"access_token": token}, json=data or {})
    return _check(r)


def threads_post(path: str, token: str, data: dict | None = None) -> dict:
    r = requests.post(f"{THREADS_BASE}{path}", params={"access_token": token}, json=data or {})
    return _check(r)


def threads_get(path: str, token: str, params: dict | None = None) -> dict:
    p = {"access_token": token, **(params or {})}
    r = requests.get(f"{THREADS_BASE}{path}", params=p)
    return _check(r)


def meta_post_form(path: str, token: str, data: dict | None = None) -> dict:
    """Form-encoded POST to the Graph API.

    Graph reads indexed/bracketed params (`attached_media[0]`, and friends) only
    from a form body — sent as JSON they arrive as an opaque blob and the edge
    silently ignores them. Multi-photo Page posts are built that way, so they go
    through here rather than meta_post().
    """
    r = requests.post(f"{META_BASE}{path}", data={"access_token": token, **(data or {})})
    return _check(r)


def meta_delete(path: str, token: str) -> dict:
    r = requests.delete(f"{META_BASE}{path}", params={"access_token": token})
    return _check(r)
