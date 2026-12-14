"""У коді конектора немає жодного write-ендпоінта.

Кожен готовий Binance MCP-сервер на ринку віддає ордери й виведення. Наш — ні, і це
перевіряється парсером, а не обіцянкою в docstring.
"""
from pathlib import Path

try:                                            # skills/_shared/
    from no_write_guard import assert_read_only
except ImportError:                             # pragma: no cover
    from no_write_guard_local import assert_read_only


def test_module_has_no_write_path():
    assert_read_only(Path(__file__).resolve().parents[1] / "binance_client.py")
