"""最近任务清理：刷新校验本地文件 + 批量删除。"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import main


def _seed_task(tmp_path: Path, task_id: str, *, with_files: bool = True) -> Path:
    directory = tmp_path / task_id
    if with_files:
        directory.mkdir()
        (directory / "task.json").write_text(
            json.dumps({"task_id": task_id, "title": task_id}, ensure_ascii=False),
            encoding="utf-8",
        )
    return directory


def test_list_tasks_verify_prunes_missing_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(main.video_processor, "work_dir", tmp_path)
    saved = dict(main.tasks)
    main.tasks.clear()
    _seed_task(tmp_path, "keep-me")
    orphan = "missing-files"
    main.tasks[orphan] = {"task_id": orphan, "status": "completed", "created_at": "2026-01-01T00:00:00"}
    main.tasks["keep-me"] = {"task_id": "keep-me", "status": "completed", "created_at": "2026-01-02T00:00:00"}
    try:
        client = TestClient(main.app)
        plain = client.get("/api/tasks")
        assert plain.status_code == 200
        ids = [item["task_id"] for item in plain.json()["tasks"]]
        assert orphan in ids

        verified = client.get("/api/tasks", params={"verify": 1})
        assert verified.status_code == 200
        body = verified.json()
        assert body["pruned"] == [orphan]
        assert [item["task_id"] for item in body["tasks"]] == ["keep-me"]
        assert orphan not in main.tasks
    finally:
        main.tasks.clear()
        main.tasks.update(saved)


def test_batch_delete_removes_directories_and_skips_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(main.video_processor, "work_dir", tmp_path)
    saved = dict(main.tasks)
    main.tasks.clear()
    a = _seed_task(tmp_path, "task-a")
    b = _seed_task(tmp_path, "task-b")
    for task_id in ("task-a", "task-b"):
        main.tasks[task_id] = {"task_id": task_id, "status": "completed"}
    try:
        client = TestClient(main.app)
        response = client.post(
            "/api/tasks/delete",
            json={"task_ids": ["task-a", "task-b", "ghost"]},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert sorted(body["deleted"]) == ["task-a", "task-b"]
        assert body["skipped"] == [{"task_id": "ghost", "reason": "not_found"}]
        assert not a.exists() and not b.exists()
        assert "task-a" not in main.tasks
    finally:
        main.tasks.clear()
        main.tasks.update(saved)
