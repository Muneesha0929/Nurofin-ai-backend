from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import attributes

from app.api.v1.endpoints.workcenter import _collect_loaded_descendants
from app.models.task import Task


def test_collect_loaded_descendants_skips_unloaded_and_deleted():
    root = Task(id=1, title="Root", is_deleted=False)
    child_loaded = Task(id=2, title="Child 1", is_deleted=False)
    child_deleted = Task(id=3, title="Deleted Child", is_deleted=True)
    grandchild = Task(id=4, title="Grandchild", is_deleted=False)

    # Set loaded collections explicitly; leave grandchild.subtasks unloaded
    attributes.set_committed_value(root, "subtasks", [child_loaded, child_deleted])
    attributes.set_committed_value(child_loaded, "subtasks", [grandchild])
    assert "subtasks" in sa_inspect(grandchild).unloaded

    collected = _collect_loaded_descendants([root], max_depth=5)
    assert [t.id for t in collected] == [1, 2, 4]


def test_collect_loaded_descendants_respects_max_depth():
    nodes = [Task(id=i, title=f"T{i}", is_deleted=False) for i in range(1, 8)]
    for i in range(len(nodes) - 1):
        attributes.set_committed_value(nodes[i], "subtasks", [nodes[i + 1]])
    attributes.set_committed_value(nodes[-1], "subtasks", [])

    collected = _collect_loaded_descendants([nodes[0]], max_depth=3)
    # depth 0 -> id 1, depth 1 -> id 2, depth 2 -> id 3, depth 3 -> id 4 (stops at depth 3)
    assert [t.id for t in collected] == [1, 2, 3, 4]
