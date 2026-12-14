"""vikunja-mcp 0.1.0 показував термін задачі лише датою — агент не бачив години нагадування.
patch_mcp_due_time.py веде всі чотири місця на formatDueDate і нічого не
ламає, коли пакет інший: або всі правки, або жодної."""
import patch_mcp_due_time as p

HELPERS = """exports.formatDate = formatDate;
function formatDate(dateStr) {
}
        lines.push(`Due: ${formatDate(task.due_date)}`);
            info.push(`Due: ${formatDate(task.due_date)}`);
"""
TASKS = """            lines.push(`Due Date: ${task.due_date.split('T')[0]}`);
            lines.push((0, helpers_js_1.formatBeforeAfter)('Due Date', taskBefore.due_date?.split('T')[0], taskAfter.due_date?.split('T')[0]));
"""


def _pkg(tmp_path, helpers=HELPERS, tasks=TASKS):
    tools = tmp_path / "dist" / "tools"
    tools.mkdir(parents=True)
    (tools / "helpers.js").write_text(helpers)
    (tools / "tasks.js").write_text(tasks)
    return tools


def test_patches_all_due_spots_once(tmp_path):
    tools = _pkg(tmp_path)
    assert p.patch_dir(str(tmp_path), check=True) == "would-patch"
    assert (tools / "helpers.js").read_text() == HELPERS
    assert p.patch_dir(str(tmp_path)) == "patched"
    h, t = (tools / "helpers.js").read_text(), (tools / "tasks.js").read_text()
    assert h.count("formatDueDate(task.due_date)") == 2 and "function formatDueDate" in h
    assert "exports.formatDueDate = formatDueDate;" in h
    assert "split('T')[0]" not in t and t.count("helpers_js_1.formatDueDate") == 3
    assert p.patch_dir(str(tmp_path)) == "already"
    assert (tools / "helpers.js").read_text() == h


def test_unknown_package_left_untouched(tmp_path):
    tools = _pkg(tmp_path, tasks="nothing to see")
    assert p.patch_dir(str(tmp_path)).startswith("mismatch")
    assert (tools / "helpers.js").read_text() == HELPERS
