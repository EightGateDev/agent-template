"""Make `import doc` resolve from any cwd, and say so loudly if the renderer is missing.

fin_docs prints through `skills/fin_reports/report.py:render_pdf`. There is deliberately no
local copy of that renderer here, not even for tests: two copies of the DejaVu registration
is how a font fix lands in one skill and not the other, and a stand-in would also let the
suite go green on a tree where fin_reports is broken or gone.

fin_docs and fin_reports are meant to be installed together, so on a box the import
always resolves. If it does not, the render tests fail rather than skip — that is the honest signal —
and this warning names the cause so nobody spends an hour on the wrong file.
"""
import sys
import warnings
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

_RENDERER = HERE.parent / "fin_reports" / "report.py"
if not _RENDERER.exists():
    warnings.warn(
        f"{_RENDERER} не знайдено. fin_docs друкує PDF саме ним, тож тести рендера впадуть "
        f"із SystemExit(3) — це не баг fin_docs, а відсутній сусідній скіл (скіли ставлять "
        f"разом). Тести нумерації та суми прописом від нього не залежать і мають пройти.",
        stacklevel=1,
    )
