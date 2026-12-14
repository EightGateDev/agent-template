"""vikunja-mcp 0.1.0 `task_update` обнуляв repeat_after (Vikunja POST = заміна): щоденні
задачі ставали разовими й мовчали. patch_mcp_keep_recurrence.py повертає повтор у тіло
оновлення — крім виклику з done:true, і не чіпає незнайомий пакет: або правка, або нічого."""
import json
import shutil
import subprocess

import pytest

import patch_mcp_keep_recurrence as p

# Дослівний фрагмент dist/tools/tasks.js з @aimbitgmbh/vikunja-mcp@0.1.0 .
TASKS = """async function taskUpdate(client, args) {
    const params = TaskUpdateSchema.parse(args);
    try {
        // Get current task state
        const taskBefore = await client.getTask(params.id);
        // Build update payload - always send all fields to preserve existing values
        // Only override fields that are explicitly provided
        const updateData = {
            title: params.title !== undefined ? params.title : taskBefore.title,
            description: params.description !== undefined ? params.description : taskBefore.description,
            done: params.done !== undefined ? params.done : taskBefore.done,
            due_date: params.dueDate !== undefined ? (0, helpers_js_1.parseDate)(params.dueDate) : taskBefore.due_date,
            priority: params.priority !== undefined ? params.priority : taskBefore.priority,
            percent_done: params.percentDone !== undefined ? params.percentDone : taskBefore.percent_done,
        };
        // Update task
        const taskAfter = await client.updateTask(params.id, updateData);
        return taskAfter;
    }
    catch (error) {
        throw error;
    }
}
"""


def _pkg(tmp_path, tasks=TASKS):
    tools = tmp_path / "dist" / "tools"
    tools.mkdir(parents=True)
    (tools / "tasks.js").write_text(tasks)
    return tools / "tasks.js"


def test_patches_once_and_is_idempotent(tmp_path):
    f = _pkg(tmp_path)
    assert p.patch_dir(str(tmp_path), check=True) == "would-patch"
    assert f.read_text() == TASKS                       # --check нічого не пише
    assert p.patch_dir(str(tmp_path)) == "patched"
    t = f.read_text()
    assert p.MARK in t and "'repeat_after'" in t and "'repeat_mode'" in t and "'reminders'" in t
    assert t.index(p.MARK) < t.index("client.updateTask(params.id, updateData)")
    assert "params.done !== true" in t                  # done:true лишається «закрити»
    assert p.patch_dir(str(tmp_path)) == "already"
    assert f.read_text() == t


def test_unknown_package_left_untouched(tmp_path):
    f = _pkg(tmp_path, tasks="nothing to see")
    assert p.patch_dir(str(tmp_path)).startswith("mismatch")
    assert f.read_text() == "nothing to see"


@pytest.mark.skipif(shutil.which("node") is None, reason="node не встановлено")
def test_patched_update_keeps_recurrence_unless_closing(tmp_path):
    """Справжній JS: пропатчений taskUpdate викликається з підставним клієнтом."""
    f = _pkg(tmp_path)
    p.patch_dir(str(tmp_path))
    js = """
    const TaskUpdateSchema = {parse: (a) => a};
    const helpers_js_1 = {parseDate: (d) => d};
    const calls = [];
    const client = {
      getTask: async () => ({title: 'T', description: 'd', done: false, due_date: '2026-12-03T10:00:00Z',
                             priority: 4, percent_done: 0, repeat_after: 86400, repeat_mode: 0,
                             start_date: null, hex_color: 'ff0000', reminders: [{reminder: '2026-12-03T09:00:00Z'}]}),
      updateTask: async (id, data) => { calls.push(data); return {}; },
    };
    """ + f.read_text() + """
    (async () => {
      await taskUpdate(client, {id: 1, description: 'new'});
      await taskUpdate(client, {id: 1, done: true});
      console.log(JSON.stringify(calls));
    })();
    """
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    keep, close = json.loads(out.stdout)
    assert keep["repeat_after"] == 86400 and keep["repeat_mode"] == 0 and keep["hex_color"] == "ff0000", keep
    assert keep["reminders"] and "start_date" not in keep, keep   # null не шлемо
    assert keep["description"] == "new", keep
    assert "repeat_after" not in close, close                     # done:true — закриття, як і було
