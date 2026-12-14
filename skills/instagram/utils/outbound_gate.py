"""Агентська перевірка тексту перед відправкою в Direct — необов'язкова, на рівні конкретного агента.

Якщо в агента є `skills/custom/outbound_gate.py` з функцією `check(recipient_id, text) -> str | None`,
`send_dm` викликає її перед кожним текстом і відмовляє з поверненою причиною. Файлу немає — перевірки немає.

Навіщо: правило «що не можна слати співрозмовнику» (службовий рядок, сума без обіцяної знижки) не має жити
в скриптах самої моделі, які можна просто не викликати. Тут воно стоїть у точці, повз яку текст не пройде.

Зламаний файл перевірки (синтаксис, виняток) пишемо в stderr і НЕ блокуємо: помилка в перевірці не має
зупинити продажі всього агента.
"""
import importlib.util
import os
import sys
from pathlib import Path


def agent_dir() -> Path:
    env = os.environ.get("AGENT_DIR")
    return Path(env) if env else Path(__file__).resolve().parents[3]


def refusal(recipient_id: str, text: str) -> str | None:
    path = agent_dir() / "skills" / "custom" / "outbound_gate.py"
    if not text or not path.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location("agent_outbound_gate", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        why = mod.check(recipient_id, text)
        return str(why) if why else None
    except Exception as e:  # noqa: BLE001 — див. docstring: не блокуємо через зламану перевірку
        print(f"outbound_gate: {type(e).__name__}: {e}", file=sys.stderr)
        return None
