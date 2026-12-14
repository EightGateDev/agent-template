#!/usr/bin/env python3
"""PreToolUse(Bash): deny `pgrep -f` / `pkill -f` whose pattern matches the command's own shell.

Claude Code runs every Bash call as `bash -c "<snapshot> && eval '<command>'"`, so the pattern
text is part of that shell's own command line. `pgrep -f "send_job.py"` therefore always finds at
least the shell that asked: a `while pgrep -f …; do sleep …; done` waiter never ends, an
`if pgrep -f …` check is always «yes», and `pkill -f …` kills the command that runs it.

It is not hypothetical: such a waiter can spin for weeks, block everything chained behind it and
hold a background shell so that every injected prompt reads the agent as busy. A written rule in
MISTAKES does not stop it. This check is mechanical, not a judgement: the pattern either can
match itself or not.

Allowed: a pattern whose regex does not match the command text itself — typically a character class
(`pgrep -f "[s]end57.py"`) with the plain text appearing nowhere else in the command; `-x` / `--exact`
(the whole command line must match); a pattern from a variable (cannot be judged here). The real
fix is usually to wait on the PID: `wait $PID` or `while kill -0 $PID 2>/dev/null; do sleep 5; done`.
"""
import json
import re
import shlex
import sys

_OVERRIDE = "# ap:pgrep-self-ok"
_CALL_RE = re.compile(r"(?<![\w.-])(pgrep|pkill)(?![\w-])([^;&|()\n`]*)")
_REASON = (
    "⛔ `{tool} -f {pattern}` знаходить САМ СЕБЕ: команда йде як `bash -c \"…\"`, і шаблон є в її власному "
    "рядку. Тому цикл `while pgrep -f …` ніколи не закінчиться, `if pgrep -f …` завжди «так», а `pkill -f` "
    "уб'є саму команду (очікувач крутиться тижнями, і все, що за ним у ланцюжку, не запускається).\n"
    "Як правильно:\n"
    "  • чекати фонову команду PID-ом: `cmd & PID=$!; …; wait $PID` або `while kill -0 $PID 2>/dev/null; do sleep 5; done`;\n"
    "  • якщо без шаблону ніяк — перша літера в дужках: `{tool} -f \"{bracketed}\"`, і той самий текст без дужок "
    "не повинен стояти деінде в цій же команді (`rm -f …`, назва логу);\n"
    "  • навмисно інакше — маркер `{override}` у команді."
)


def _allow():
    print(json.dumps({}))


def _deny(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))


def _bracketed(pattern: str) -> str:
    for i, ch in enumerate(pattern):
        if ch.isalnum():
            return f"{pattern[:i]}[{ch}]{pattern[i + 1:]}"
    return pattern


def self_matching_call(command: str):
    """(tool, pattern) of the first `pgrep/pkill -f` that would match its own shell, else None."""
    if not command or _OVERRIDE in command:
        return None
    for m in _CALL_RE.finditer(command):
        tool, rest = m.group(1), m.group(2)
        try:
            toks = shlex.split(rest, posix=True)
        except ValueError:
            toks = rest.split()
        # Stop at shell keywords that end a loop/if condition: `while pgrep -f x; do` is cut at `;`
        # by the regex, but `while pgrep -f x do` style typos and redirections still leave tails.
        args = []
        for t in toks:
            if t in ("do", "then", "done", "fi") or t.startswith((">", "<", "2>", "&>")):
                break
            args.append(t)
        flags = [t for t in args if t.startswith("-")]
        full = any(t == "--full" or (not t.startswith("--") and "f" in t[1:] and t[1:].isalpha())
                   for t in flags)
        exact = any(t == "--exact" or (not t.startswith("--") and "x" in t[1:] and t[1:].isalpha())
                    for t in flags)
        if not full or exact:
            continue
        positional = [t for t in args if not t.startswith("-")]
        if not positional:
            continue
        pattern = positional[-1]
        if pattern.startswith("$"):
            continue
        # The question is literally «does this regex match the shell's own command line», and that
        # line contains the command. Brackets alone are not enough: `pkill -f "[_]tmp_x"; rm -f _tmp_x.py`
        # still kills itself, because `_tmp_x` stands in the same command.
        try:
            hits_self = re.search(pattern, command) is not None
        except re.error:
            hits_self = "[" not in pattern
        if hits_self:
            return tool, pattern
    return None


def main():
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        return _allow()
    if data.get("tool_name") != "Bash":
        return _allow()
    try:
        command = (data.get("tool_input") or {}).get("command") or ""
        hit = self_matching_call(command)
        if hit:
            tool, pattern = hit
            return _deny(_REASON.format(tool=tool, pattern=shlex.quote(pattern),
                                        bracketed=_bracketed(pattern), override=_OVERRIDE))
    except Exception:
        return _allow()
    return _allow()


if __name__ == "__main__":
    main()
