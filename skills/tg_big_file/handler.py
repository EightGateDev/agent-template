#!/usr/bin/env python3
"""Fetch a Telegram file bigger than the Bot API's 20 MB download cap — or send one over its 50 MB upload cap.

download_attachment goes through the cloud Bot API, which refuses anything over 20 MB
("400: file is too big"). This logs in AS THE SAME BOT over MTProto (Telethon: the bot
token + your own api_id/api_hash from my.telegram.org) and downloads the message's file directly — up to
2 GB — into the Telegram inbox, the folder download_attachment uses.

How the bot receives messages is not touched: no logOut, no local Bot API server. The
session is opened per call with receive_updates=False (Telegram pushes no updates to it,
so it cannot take them away from the channel plugin) and closed once the file is on disk.
The session file is kept (0600) so the bot signs in once, not on every download.

Usage:
  python skills/tg_big_file/handler.py --chat <chat_id> --message <message_id>
  python skills/tg_big_file/handler.py --chat <chat_id> --message <message_id> --info
      --info: name/size/type only, nothing downloaded
Prints one JSON line: {"ok": true, "path": "...", "size": N, "name": "...", "mime": "..."}

  python skills/tg_big_file/handler.py --send <file> --chat <chat_id> [--caption "…"] [--as-file] [--dry-run]
      Sends a file up to 2 GB (a 40-minute video) as the same bot. A video goes as a playable
      video (duration/size/thumbnail from ffmpeg), --as-file sends it as a document.
      Into a channel only if the bot is its admin with «post messages» — checked before uploading.
      --dry-run: checks the chat and the rights and uploads the file to Telegram, sends nothing.
      If hooks/tg_mirror.py exists, the sent message is recorded in messages.db through it. The same file + caption to
      the same chat within 60 min is not sent twice (a long upload outlives a Bash timeout and the
      model retries) — --force sends anyway.
  Prints {"ok": true, "chat": …, "message_id": …, "size": N, "elapsed_s": …}

Exit: 0 ok · 2 bad arguments/config · 3 message or file not found · 4 no disk space · 5 Telegram error
      · 6 the bot may not post in that chat (not a member / not an admin of the channel)
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parents[2]
SESSION_DIR = AGENT_DIR / ".config" / "tg_big_file"
DISK_MARGIN = 2 * 1024 ** 3  # keep 2 GB free after the download: the box is shared
MAX_SEND_BYTES = 2000 * 1024 ** 2  # MTProto upload cap for a bot: 4000 parts × 512 KB
CAPTION_MAX = 1024
SEND_DEDUP_S = 3600
VIDEO_EXT = {".mp4", ".m4v", ".mov", ".mkv", ".webm"}


class Fail(Exception):
    def __init__(self, code: int, error: str):
        super().__init__(error)
        self.code, self.error = code, error


def env(key: str) -> str:
    """The process environment, then the agent's .env, then the Telegram channel's own .env.

    The last one is where the plugin keeps the bot token; some setups have it ONLY there."""
    value = os.environ.get(key, "").strip()
    if value:
        return value
    for path in (AGENT_DIR / ".env", state_dir() / ".env"):
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.startswith(key + "="):
                    value = line.split("=", 1)[1].strip().strip("\"'")
                    if value:
                        return value
        except OSError:
            pass
    return ""


def credentials() -> tuple[int, str, str]:
    token = env("TELEGRAM_BOT_TOKEN")
    api_id, api_hash = env("TELETHON_API_ID"), env("TELETHON_API_HASH")
    if not re.fullmatch(r"\d+:[\w-]{20,}", token):
        raise Fail(2, "TELEGRAM_BOT_TOKEN missing or malformed in .env")
    if not api_id.isdigit() or not api_hash:
        raise Fail(2, "TELETHON_API_ID / TELETHON_API_HASH missing in .env — create an app at https://my.telegram.org (API development tools) and put its api_id/api_hash there")
    return int(api_id), api_hash, token


def state_dir() -> Path:
    state = os.environ.get("TELEGRAM_STATE_DIR", "").strip()
    return Path(state) if state else AGENT_DIR / ".claude" / "channels" / "telegram"


def inbox_dir() -> Path:
    # Same dir as the Telegram plugin's INBOX_DIR — outside ~/.claude, so reading a downloaded file does
    # not re-attach .claude/CLAUDE.md as nested memory.
    explicit = os.environ.get("TELEGRAM_INBOX_DIR", "").strip()
    return Path(explicit) if explicit else AGENT_DIR / "inbox" / "telegram"


def safe_name(name: str | None, fallback: str) -> str:
    """A filename that is safe on disk and still recognisable (Cyrillic kept)."""
    name = (name or "").strip() or fallback
    name = re.sub(r"[^\w.\-]+", "_", name, flags=re.UNICODE).strip("._") or fallback
    if len(name) > 80:
        stem, dot, ext = name.rpartition(".")
        name = (stem[:70] + dot + ext[:9]) if dot and len(ext) <= 9 else name[:80]
    return name


def dest_path(chat: int, message: int, name: str, now_ms: int | None = None) -> Path:
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    return inbox_dir() / f"{now_ms}-{chat}-{message}-{name}"


def peer_for(chat: int):
    """Supergroups/channels (-100…) need a peer; private chats and basic groups do not.

    For private chats and basic groups a bot's message ids come from one shared mailbox, so
    an id alone names the message (messages.getMessages). Channel ids are per channel.
    """
    s = str(chat)
    if s.startswith("-100") and len(s) > 4:
        from telethon.tl.types import PeerChannel
        return PeerChannel(int(s[4:]))
    return None


async def fetch(chat: int, message: int, info_only: bool, timeout: int) -> dict:
    from telethon import TelegramClient, errors

    api_id, api_hash, token = credentials()
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(SESSION_DIR, 0o700)
    session = SESSION_DIR / "bot"
    client = TelegramClient(str(session), api_id, api_hash, receive_updates=False,
                            connection_retries=3, request_retries=3, timeout=30)
    try:
        await client.start(bot_token=token)
        for f in SESSION_DIR.glob("bot.session*"):
            os.chmod(f, 0o600)
        me = await client.get_me()
        if not getattr(me, "bot", False) or str(me.id) != token.split(":", 1)[0]:
            raise Fail(2, f"session {session}.session belongs to another account — delete it and retry")

        peer = peer_for(chat)
        entity = await client.get_input_entity(peer) if peer is not None else None
        msg = await client.get_messages(entity, ids=message)
        if msg is None or getattr(msg, "file", None) is None:
            raise Fail(3, f"message {message} in chat {chat}: not found or has no file")
        if msg.chat_id != chat:
            raise Fail(3, f"message {message} belongs to chat {msg.chat_id}, not {chat}")

        f = msg.file
        kind = "video" if msg.video else "voice" if msg.voice else "photo" if msg.photo else "file"
        name = safe_name(f.name, f"{kind}{f.ext or ''}")
        result = {"ok": True, "chat": chat, "message": message, "name": f.name or name,
                  "size": f.size, "mime": f.mime_type}
        if getattr(f, "duration", None):
            result["duration_s"] = f.duration
        if info_only:
            return result

        inbox = inbox_dir()
        inbox.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(inbox).free
        if f.size and free - f.size < DISK_MARGIN:
            raise Fail(4, f"not enough disk: file {f.size} B, free {free} B (keeping {DISK_MARGIN} B)")
        dest = dest_path(chat, message, name)
        part = dest.with_name(dest.name + ".part")
        try:
            await asyncio.wait_for(client.download_media(msg, file=str(part)), timeout)
            got = part.stat().st_size
            if f.size and got != f.size:
                raise Fail(5, f"download incomplete: {got} of {f.size} B")
            os.replace(part, dest)
        finally:
            if part.exists():
                part.unlink()
        result.update(path=str(dest), size=dest.stat().st_size)
        return result
    except errors.FloodWaitError as e:
        raise Fail(5, f"Telegram asks to wait {e.seconds} s (flood wait) — retry later")
    except (errors.RPCError, ConnectionError, OSError, asyncio.TimeoutError) as e:
        raise Fail(5, f"{type(e).__name__}: {e}")
    finally:
        await client.disconnect()


def send_peer(chat: int):
    """The peer to send into. A bot may address any chat by id with access_hash 0."""
    from telethon.tl.types import PeerChannel, PeerChat, PeerUser
    s = str(chat)
    if s.startswith("-100") and len(s) > 4:
        return PeerChannel(int(s[4:]))
    return PeerChat(-chat) if chat < 0 else PeerUser(chat)


def video_meta(path: Path) -> dict:
    """duration/width/height from ffprobe, else from `ffmpeg -i` (static ffmpeg builds ship no ffprobe)."""
    meta: dict = {}
    if shutil.which("ffprobe"):
        try:
            out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                  "stream=width,height:format=duration", "-of", "json", str(path)],
                                 capture_output=True, text=True, timeout=60).stdout
            d = json.loads(out or "{}")
            st = (d.get("streams") or [{}])[0]
            meta = {"duration": int(float(d.get("format", {}).get("duration") or 0)),
                    "w": int(st.get("width") or 0), "h": int(st.get("height") or 0)}
        except (OSError, ValueError, subprocess.SubprocessError):
            meta = {}
    if not meta.get("duration") and shutil.which("ffmpeg"):
        try:
            err = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path)],
                                 capture_output=True, text=True, timeout=60).stderr
        except (OSError, subprocess.SubprocessError):
            err = ""
        meta = parse_ffmpeg_info(err)
    return meta


def parse_ffmpeg_info(text: str) -> dict:
    meta = {"duration": 0, "w": 0, "h": 0}
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if m:
        meta["duration"] = int(int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]))
    m = re.search(r"Stream #.*?Video:.*?\b(\d{2,5})x(\d{2,5})\b", text)
    if m:
        meta["w"], meta["h"] = int(m[1]), int(m[2])
    return meta


def make_thumb(path: Path, duration: int) -> Path | None:
    """A 320 px JPEG frame — without it a long video shows as a grey box in the channel."""
    if not shutil.which("ffmpeg"):
        return None
    thumb = Path("/tmp") / f"tg_big_file_thumb_{os.getpid()}.jpg"
    at = str(min(max(duration // 10, 1), 30)) if duration else "1"
    try:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", at, "-i", str(path), "-frames:v", "1",
                        "-vf", "scale=320:-2", "-q:v", "5", str(thumb)], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return thumb if thumb.exists() and thumb.stat().st_size else None


def send_key(chat: int, path: Path, caption: str, as_file: bool) -> str:
    st = path.stat()
    raw = "|".join(str(x) for x in (chat, os.path.realpath(path), st.st_size, int(st.st_mtime), caption, as_file))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def journal() -> Path:
    return SESSION_DIR / "sent.jsonl"


def recent_send(key: str, now: float | None = None) -> dict | None:
    now = now if now is not None else time.time()
    try:
        lines = journal().read_text(encoding="utf-8").splitlines()[-300:]
    except OSError:
        return None
    for ln in reversed(lines):
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if d.get("key") == key and now - d.get("t", 0) < SEND_DEDUP_S:
            return d
    return None


def remember_send(key: str, chat: int, message_id: int) -> None:
    try:
        with open(journal(), "a", encoding="utf-8") as f:
            f.write(json.dumps({"key": key, "t": int(time.time()), "chat": chat, "message_id": message_id}) + "\n")
    except OSError:
        pass


def mirror(chat: int, message_id: int, text: str) -> bool:
    """The `out` row in messages.db (optional: only if hooks/tg_mirror.py is installed)."""
    hook = AGENT_DIR / "hooks" / "tg_mirror.py"
    if not hook.exists():
        return False
    try:
        r = subprocess.run([sys.executable, str(hook), "--chat", str(chat), "--message-id", str(message_id),
                            "--text", text[:4000]], capture_output=True, timeout=30,
                           env=dict(os.environ, HOME=str(AGENT_DIR)))
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


async def can_post(client, entity, chat: int) -> None:
    """Fail(6) before a 10-minute upload if the bot may not post there."""
    from telethon import errors
    from telethon.tl.functions.channels import GetChannelsRequest, GetParticipantRequest
    from telethon.tl.types import (ChannelParticipantAdmin, ChannelParticipantCreator,
                                   InputPeerSelf)
    if not str(chat).startswith("-100"):
        return  # private chat / basic group: the send itself answers, nothing to upload in vain
    try:
        ch = (await client(GetChannelsRequest([entity]))).chats[0]
        part = (await client(GetParticipantRequest(entity, InputPeerSelf()))).participant
    except (errors.ChannelPrivateError, errors.UserNotParticipantError, errors.ChannelInvalidError,
            errors.ChatAdminRequiredError, errors.PeerIdInvalidError) as e:
        raise Fail(6, f"the bot is not in chat {chat} ({type(e).__name__}) — the owner must add it"
                      " as an admin with «post messages»")
    if getattr(ch, "broadcast", False):
        rights = getattr(part, "admin_rights", None)
        if not (isinstance(part, ChannelParticipantCreator) or
                (isinstance(part, ChannelParticipantAdmin) and rights and rights.post_messages)):
            raise Fail(6, f"the bot is in channel {chat} but not an admin with «post messages» —"
                          " the owner must grant it")


async def send(path: Path, chat: int, caption: str, as_file: bool, dry_run: bool, timeout: int) -> dict:
    from telethon import TelegramClient, errors
    from telethon.tl.types import DocumentAttributeVideo

    api_id, api_hash, token = credentials()
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(SESSION_DIR, 0o700)
    session = SESSION_DIR / "bot"
    client = TelegramClient(str(session), api_id, api_hash, receive_updates=False,
                            connection_retries=3, request_retries=3, timeout=60)
    thumb = None
    started = time.time()
    try:
        await client.start(bot_token=token)
        for f in SESSION_DIR.glob("bot.session*"):
            os.chmod(f, 0o600)
        me = await client.get_me()
        if not getattr(me, "bot", False) or str(me.id) != token.split(":", 1)[0]:
            raise Fail(2, f"session {session}.session belongs to another account — delete it and retry")
        try:
            entity = await client.get_input_entity(send_peer(chat))
        except ValueError:
            raise Fail(6, f"chat {chat} is not visible to the bot — the owner must add it to that chat/channel")
        await can_post(client, entity, chat)

        size = path.stat().st_size
        is_video = path.suffix.lower() in VIDEO_EXT and not as_file
        meta = video_meta(path) if is_video else {}
        result = {"ok": True, "chat": chat, "name": path.name, "size": size}
        if meta.get("duration"):
            result["duration_s"] = meta["duration"]
        if dry_run:
            # Proves the big upload end to end (saveBigFilePart); an unattached upload expires by itself.
            await asyncio.wait_for(client.upload_file(str(path)), timeout)
            result.update(dry_run=True, sent=False, elapsed_s=round(time.time() - started, 1))
            return result

        kwargs: dict = {"caption": caption or None, "parse_mode": None, "force_document": not is_video}
        if is_video:
            kwargs["supports_streaming"] = True
            if meta.get("duration"):
                kwargs["attributes"] = [DocumentAttributeVideo(duration=meta["duration"], w=meta.get("w") or 0,
                                                               h=meta.get("h") or 0, supports_streaming=True)]
            thumb = make_thumb(path, meta.get("duration") or 0)
            if thumb:
                kwargs["thumb"] = str(thumb)
        msg = await asyncio.wait_for(client.send_file(entity, str(path), **kwargs), timeout)
        result.update(message_id=msg.id, elapsed_s=round(time.time() - started, 1))
        return result
    except errors.FloodWaitError as e:
        raise Fail(5, f"Telegram asks to wait {e.seconds} s (flood wait) — retry later")
    except (errors.ChatWriteForbiddenError, errors.ChatAdminRequiredError, errors.ChannelPrivateError,
            errors.UserIsBlockedError, errors.InputUserDeactivatedError) as e:
        raise Fail(6, f"the bot may not post in chat {chat}: {type(e).__name__}")
    except (errors.RPCError, ConnectionError, OSError, asyncio.TimeoutError) as e:
        raise Fail(5, f"{type(e).__name__}: {e}")
    finally:
        if thumb and thumb.exists():
            thumb.unlink()
        await client.disconnect()


def run_send(args) -> int:
    path = Path(args.send).expanduser()
    caption = args.caption or ""
    if args.caption_file:
        caption = Path(args.caption_file).read_text(encoding="utf-8").strip()
    if not path.is_file():
        print(json.dumps({"ok": False, "error": f"no such file: {path}"}, ensure_ascii=False)); return 3
    size = path.stat().st_size
    if size > MAX_SEND_BYTES:
        print(json.dumps({"ok": False, "error": f"file is {size} B, a bot can send up to {MAX_SEND_BYTES} B"
                          " — compress it (ffmpeg) or split it"}, ensure_ascii=False)); return 2
    if len(caption) > CAPTION_MAX:
        print(json.dumps({"ok": False, "error": f"caption is {len(caption)} chars, Telegram allows"
                          f" {CAPTION_MAX} — shorten it or send the text as a separate message"},
                         ensure_ascii=False)); return 2
    key = send_key(args.chat, path, caption, args.as_file)
    if not args.dry_run and not args.force:
        prev = recent_send(key)
        if prev:
            print(json.dumps({"ok": True, "chat": args.chat, "message_id": prev.get("message_id"),
                              "dedup": True, "note": "already sent within the last hour — --force to resend"},
                             ensure_ascii=False)); return 0
    try:
        out = asyncio.run(send(path, args.chat, caption, args.as_file, args.dry_run, args.timeout))
    except Fail as e:
        print(json.dumps({"ok": False, "error": e.error}, ensure_ascii=False)); return e.code
    if not args.dry_run:
        remember_send(key, args.chat, out["message_id"])
        out["mirrored"] = mirror(args.chat, out["message_id"], caption or f"(video) {path.name}")
    print(json.dumps(out, ensure_ascii=False))
    return 0


REEXEC_FLAG = "TG_BIG_FILE_REEXEC"


def venv_python(agent_dir: Path, have_telethon: bool, reexeced: bool) -> Path | None:
    """The interpreter to hand this call over to, or None to run here.

    Agents run skills with whatever `python`/`python3` is on their PATH — the system one on most
    boxes (some have no `python` at all and no venv on PATH) — while Telethon is installed into the
    agent's venv. So the index line `python skills/tg_big_file/handler.py …` would die on an
    ImportError exactly where it is needed. Switch once; the flag stops a loop if the venv lacks
    Telethon too. Not compared by resolved path: a venv's python is a symlink to the system one."""
    if have_telethon or reexeced:
        return None
    for name in (".venv/bin/python3", ".venv/bin/python", "venv/bin/python3"):
        cand = agent_dir / name
        if cand.exists():
            return cand
    return None


def main(argv: list[str] | None = None) -> int:
    try:
        import telethon  # noqa: F401
        have_telethon = True
    except ImportError:
        have_telethon = False
    if argv is None:
        target = venv_python(AGENT_DIR, have_telethon, bool(os.environ.get(REEXEC_FLAG)))
        if target is not None:
            os.environ[REEXEC_FLAG] = "1"
            os.execv(str(target), [str(target), str(Path(__file__).resolve()), *sys.argv[1:]])
    if not have_telethon:
        print(json.dumps({"ok": False, "error": "Telethon is not installed: pip install -r "
                          "skills/tg_big_file/requirements.txt into the agent venv"}, ensure_ascii=False))
        return 2

    ap = argparse.ArgumentParser(description="Download a Telegram file over 20 MB or send one over 50 MB (up to 2 GB).")
    ap.add_argument("--chat", required=True, type=int, help="chat_id from the <channel> tag / the target chat")
    ap.add_argument("--message", type=int, help="message_id of the message with the file (download)")
    ap.add_argument("--info", action="store_true", help="name/size/type only, no download")
    ap.add_argument("--send", metavar="FILE", help="send this file (up to 2 GB) to --chat")
    ap.add_argument("--caption", default="", help="caption for --send (plain text, up to 1024 chars)")
    ap.add_argument("--caption-file", help="caption for --send from a file")
    ap.add_argument("--as-file", action="store_true", help="--send a video as a document, not a playable video")
    ap.add_argument("--dry-run", action="store_true", help="--send: check chat/rights and upload, send nothing")
    ap.add_argument("--force", action="store_true", help="--send even if the same file went there within an hour")
    ap.add_argument("--timeout", type=int, default=None, help="timeout, s (default 1800 download / 3600 send)")
    args = ap.parse_args(argv)
    if (args.send is None) == (args.message is None):
        ap.error("give either --message (download) or --send FILE")
    if args.timeout is None:
        args.timeout = 3600 if args.send else 1800

    import fcntl  # POSIX only — imported here so the helpers stay importable in tests anywhere
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    # One session file, one user at a time: Telethon keeps it in SQLite.
    with open(SESSION_DIR / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.send:
            return run_send(args)
        try:
            out = asyncio.run(fetch(args.chat, args.message, args.info, args.timeout))
        except Fail as e:
            print(json.dumps({"ok": False, "error": e.error}, ensure_ascii=False))
            return e.code
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
