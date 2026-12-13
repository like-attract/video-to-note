"""素材源状态机与定位截图接口（P2）。

只测纯逻辑与路由编排：真实下载/解码由 fake processor 替身承担，
这样测试不依赖网络、PyAV 与真实视频文件。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.video_processor import VideoProcessor


def _make_task(tmp_path: Path, notes: str, segments: list[dict]) -> tuple[str, Path]:
    task_id = "shot-task"
    directory = tmp_path / task_id
    directory.mkdir()
    (directory / "notes.md").write_text(notes, encoding="utf-8")
    (directory / "task.json").write_text(
        json.dumps({"task_id": task_id}), encoding="utf-8"
    )
    (directory / "transcript.json").write_text(
        json.dumps({"segments": segments}, ensure_ascii=False), encoding="utf-8"
    )
    return task_id, directory


def _stored_shot(directory: Path) -> dict:
    """落盘的截图状态：独立 shot_state.json，读不到时回退 task.json["shot"]。"""
    path = directory / "shot_state.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return json.loads((directory / "task.json").read_text(encoding="utf-8")).get("shot") or {}


def test_shot_state_defaults_and_merge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n", [])
    state = main.read_shot_state(task_id)
    assert state["mode"] == "off"
    assert state["quality"] == "readable"
    assert state["source"]["kind"] == "unset"
    assert state["images"] == []

    state["source"].update(kind="file", path="shot_local.mp4", ready=True)
    state["images"].append({"block_index": 1, "file": "shot_5s.jpg"})
    main.write_shot_state(task_id, state)
    again = main.read_shot_state(task_id)
    assert again["source"]["kind"] == "file"
    assert again["images"][0]["file"] == "shot_5s.jpg"
    # 其它 task.json 字段不能被覆盖
    assert again["source"]["ready"] is True


def test_resolve_shot_media_prefers_registered_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n", [])
    (directory / "shot_local.mp4").write_bytes(b"local")
    (directory / "shot_readable.mp4").write_bytes(b"readable")
    state = main.read_shot_state(task_id)
    state["source"].update(kind="file", path="shot_local.mp4")
    assert main.resolve_shot_media(task_id, state).name == "shot_local.mp4"
    state["source"].update(path=None, kind="unset")
    assert main.resolve_shot_media(task_id, state).name == "shot_readable.mp4"


def test_signatures_match() -> None:
    a = {"duration": 60.0, "audio": [40] * 10}
    assert VideoProcessor.signatures_match(a, {"duration": 61.0, "audio": [41] * 10}) is True
    assert VideoProcessor.signatures_match(a, {"duration": 300.0, "audio": [40] * 10}) is False
    assert VideoProcessor.signatures_match(a, {"duration": 60.0, "audio": [95] * 10}) is False
    assert VideoProcessor.signatures_match(None, a) is None
    assert VideoProcessor.signatures_match(None, None) is None


def test_get_shots_returns_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n\n第一段\n", [])
    client = TestClient(main.app)
    response = client.get(f"/api/task/{task_id}/shots")
    assert response.status_code == 200
    body = response.json()
    assert body["shot"]["mode"] == "off"
    assert body["can_shoot"] is True
    assert body["media_path"] is None


def test_insert_shot_writes_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    notes = "# 标题\n\n这一段讲相机参数。\n"
    task_id, directory = _make_task(
        tmp_path,
        notes,
        [{"start": 12.0, "end": 18.0, "text": "这一段讲相机参数"}],
    )
    (directory / "shot_readable.mp4").write_bytes(b"fake")
    (directory / "frames").mkdir()
    (directory / "frames" / "shot_12s.jpg").write_bytes(b"jpg")

    async def fake_extract(video_path, task_id_arg, seconds, quality="readable"):
        assert quality == "readable"
        assert seconds == pytest.approx(12.0)
        return directory / "frames" / "shot_12s.jpg"

    monkeypatch.setattr(main.video_processor, "extract_frame_at", fake_extract)
    client = TestClient(main.app)
    response = client.post(
        f"/api/task/{task_id}/shot",
        json={"block_index": 1, "offset_seconds": 0},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["seconds"] == pytest.approx(12.0)
    assert body["image_url"] == f"/api/image/{task_id}/shot_12s.jpg"
    assert "![截图](./frames/shot_12s.jpg)" in (directory / "notes.md").read_text(encoding="utf-8")
    shot = _stored_shot(directory)
    assert shot["images"][0]["file"] == "shot_12s.jpg"
    assert shot["images"][0]["seconds"] == pytest.approx(12.0)

    # 删图：正文里的引用同步消失，清单也移除
    removed = client.delete(f"/api/task/{task_id}/shot/shot_12s.jpg")
    assert removed.status_code == 200
    assert "shot_12s.jpg" not in (directory / "notes.md").read_text(encoding="utf-8")
    shot = _stored_shot(directory)
    assert shot["images"] == []
    assert not (directory / "frames" / "shot_12s.jpg").exists()


def test_insert_shot_uses_base_seconds_for_unaligned_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """未对齐的行由前端传上一处对齐时间，后端按 base_seconds 取帧。"""
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n\n未对齐的一段。\n", [])
    (directory / "shot_readable.mp4").write_bytes(b"fake")
    (directory / "frames").mkdir()
    (directory / "frames" / "shot_30s.jpg").write_bytes(b"jpg")

    async def fake_extract(video_path, task_id_arg, seconds, quality="readable"):
        assert seconds == pytest.approx(30.0)
        return directory / "frames" / "shot_30s.jpg"

    monkeypatch.setattr(main.video_processor, "extract_frame_at", fake_extract)
    client = TestClient(main.app)
    response = client.post(
        f"/api/task/{task_id}/shot",
        json={"block_index": 1, "offset_seconds": 0, "base_seconds": 30.0},
    )
    assert response.status_code == 200, response.text
    assert "![截图](./frames/shot_30s.jpg)" in (directory / "notes.md").read_text(
        encoding="utf-8"
    )


def test_upload_shot_image_replaces_block_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """本地图片替换：写入 frames/、删除同块旧图、同步归档。"""
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    notes = "# 标题\n\n这一段讲相机参数。\n\n![旧图](./frames/old.jpg)\n"
    task_id, directory = _make_task(
        tmp_path, notes, [{"start": 5.0, "end": 9.0, "text": "这一段讲相机参数"}]
    )
    (directory / "frames").mkdir()
    (directory / "frames" / "old.jpg").write_bytes(b"old")
    json_path = directory / "task.json"
    data = json.loads(json_path.read_text(encoding="utf-8"))
    data["shot"] = {
        "source": {"url": "https://www.bilibili.com/video/BV1UE4111777", "kind": "bilibili"},
        "quality": "readable",
        "media_path": "shot_readable.mp4",
        "images": [{"block_index": 1, "file": "old.jpg", "seconds": 5.0}],
    }
    json_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    client = TestClient(main.app)
    response = client.post(
        f"/api/task/{task_id}/shot/upload",
        data={"block_index": "1"},
        files={"file": ("local.png", b"\x89PNG\r\n\x1a\n", "image/png")},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["image_url"].endswith(".png")
    text = (directory / "notes.md").read_text(encoding="utf-8")
    assert "old.jpg" not in text
    assert "./frames/shot_upload_" in text
    assert not (directory / "frames" / "old.jpg").exists()
    shot = _stored_shot(directory)
    assert shot["images"][0]["source"] == "upload"


def test_upload_clipboard_image_appends_without_replacing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """剪贴板截图（replace=false）：同一块可以连插多张，文件名按块编号区分。"""
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    notes = "# 标题\n\n这一段讲相机参数。\n"
    task_id, directory = _make_task(
        tmp_path, notes, [{"start": 5.0, "end": 9.0, "text": "这一段讲相机参数"}]
    )
    (directory / "frames").mkdir()
    client = TestClient(main.app)
    png = b"\x89PNG\r\n\x1a\n"
    for _ in range(2):
        response = client.post(
            f"/api/task/{task_id}/shot/upload",
            data={"block_index": "1", "replace": "false"},
            files={"file": ("clip.png", png, "image/png")},
        )
        assert response.status_code == 200, response.text
    text = (directory / "notes.md").read_text(encoding="utf-8")
    assert text.count("./frames/clip_1_") == 2, text
    shot = _stored_shot(directory)
    assert len(shot["images"]) == 2
    assert all(item.get("source") == "clipboard" for item in shot["images"])
    assert len(list((directory / "frames").glob("clip_1_*.png"))) == 2


def test_replace_image_row_only_touches_that_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """图片行「替换」带 replace_file：只替换这一张，不按块号清扫别的图。"""
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    notes = "# 标题\n\n这一段讲相机参数。\n\n![截图](./frames/shot_12s.jpg)\n"
    task_id, directory = _make_task(
        tmp_path, notes, [{"start": 12.0, "end": 16.0, "text": "这一段讲相机参数"}]
    )
    (directory / "shot_readable.mp4").write_bytes(b"fake")
    (directory / "frames").mkdir()
    (directory / "frames" / "shot_12s.jpg").write_bytes(b"old")
    json_path = directory / "task.json"
    data = json.loads(json_path.read_text(encoding="utf-8"))
    data["shot"] = {
        "source": {"url": "https://www.bilibili.com/video/BV1UE4111777", "kind": "bilibili"},
        "quality": "readable",
        "media_path": "shot_readable.mp4",
        "images": [{"block_index": 1, "file": "shot_12s.jpg", "seconds": 12.0}],
    }
    json_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    async def fake_extract(video_path, task_id_arg, seconds, quality="readable"):
        name = f"shot_{int(seconds)}s.jpg"
        (directory / "frames" / name).write_bytes(b"new")
        return directory / "frames" / name

    monkeypatch.setattr(main.video_processor, "extract_frame_at", fake_extract)
    client = TestClient(main.app)
    response = client.post(
        f"/api/task/{task_id}/shot",
        json={"block_index": 1, "base_seconds": 15.0, "replace_file": "shot_12s.jpg"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["replaced"] == ["shot_12s.jpg"]
    text = (directory / "notes.md").read_text(encoding="utf-8")
    assert "shot_12s.jpg" not in text
    assert "shot_15s.jpg" in text
    assert not (directory / "frames" / "shot_12s.jpg").exists()
    shot = _stored_shot(directory)
    assert [item["file"] for item in shot["images"]] == ["shot_15s.jpg"]


def test_upload_with_target_file_replaces_only_that_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """图片行「换本地图」带 target_file：只替换这一张，别的图不受影响。"""
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    notes = (
        "# 标题\n\n第一段。\n\n![a](./frames/shot_5s.jpg)\n\n"
        "第二段。\n\n![b](./frames/shot_9s.jpg)\n"
    )
    task_id, directory = _make_task(tmp_path, notes, [{"start": 5.0, "end": 9.0, "text": "第一段"}])
    (directory / "frames").mkdir()
    (directory / "frames" / "shot_5s.jpg").write_bytes(b"a")
    (directory / "frames" / "shot_9s.jpg").write_bytes(b"b")
    json_path = directory / "task.json"
    data = json.loads(json_path.read_text(encoding="utf-8"))
    data["shot"] = {
        "source": {"url": "https://www.bilibili.com/video/BV1UE4111777", "kind": "bilibili"},
        "quality": "readable",
        "media_path": "shot_readable.mp4",
        "images": [
            {"block_index": 1, "file": "shot_5s.jpg", "seconds": 5.0},
            {"block_index": 3, "file": "shot_9s.jpg", "seconds": 9.0},
        ],
    }
    json_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    client = TestClient(main.app)
    response = client.post(
        f"/api/task/{task_id}/shot/upload",
        data={"block_index": "1", "target_file": "shot_5s.jpg"},
        files={"file": ("local.png", b"\x89PNG\r\n\x1a\n", "image/png")},
    )
    assert response.status_code == 200, response.text
    assert response.json()["replaced"] == ["shot_5s.jpg"]
    text = (directory / "notes.md").read_text(encoding="utf-8")
    assert "shot_5s.jpg" not in text
    assert "shot_9s.jpg" in text
    assert not (directory / "frames" / "shot_5s.jpg").exists()
    shot = _stored_shot(directory)
    files = {item["file"] for item in shot["images"]}
    assert "shot_5s.jpg" not in files
    assert "shot_9s.jpg" in files
    assert any(name.startswith("shot_upload_") for name in files)


def test_insert_shot_without_alignment_conflicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n\n完全无关的一段。\n", [])
    (directory / "shot_readable.mp4").write_bytes(b"fake")
    client = TestClient(main.app)
    response = client.post(f"/api/task/{task_id}/shot", json={"block_index": 1})
    # 没有转录 → 找不到对齐起点
    assert response.status_code == 409


def test_insert_shot_without_source_conflicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, _directory = _make_task(tmp_path, "# 标题\n", [])
    client = TestClient(main.app)
    response = client.post(f"/api/task/{task_id}/shot", json={"block_index": 0})
    assert response.status_code == 409
    assert "素材源未就绪" in response.json()["detail"]


def test_quality_switch_only_for_url_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n", [])
    (directory / "shot_local.mp4").write_bytes(b"fake")
    state = main.read_shot_state(task_id)
    state["source"].update(kind="file", path="shot_local.mp4", ready=True)
    main.write_shot_state(task_id, state)
    client = TestClient(main.app)
    response = client.post(f"/api/task/{task_id}/shots/quality", json={"quality": "sharp"})
    assert response.status_code == 409
    assert "本地文件" in response.json()["detail"]


def test_interval_route_requires_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, _directory = _make_task(tmp_path, "# 标题\n", [])
    client = TestClient(main.app)
    response = client.post(f"/api/task/{task_id}/shots/interval", json={"interval": 30})
    assert response.status_code == 409


def test_payload_derives_state_and_lists_old_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """徽标状态由 mode/source 派生；old_files 只列当前素材源之外的旧预览。"""
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n", [])
    (directory / "shot_readable.mp4").write_bytes(b"readable")
    (directory / "shot_sharp.mp4").write_bytes(b"sharp")
    state = main.read_shot_state(task_id)
    state["mode"] = "locate"
    state["source"].update(kind="file", path="shot_readable.mp4", ready=True)
    main.write_shot_state(task_id, state)

    client = TestClient(main.app)
    body = client.get(f"/api/task/{task_id}/shots").json()
    shot = body["shot"]
    assert shot["state"] == "ready"
    assert shot["old_files"] == ["shot_sharp.mp4"]
    # 派生字段不落盘
    assert "state" not in _stored_shot(directory)

    # 全清之后 old_files 为空、删除接口返回 count=0
    cleared = client.delete(f"/api/task/{task_id}/shots/old").json()
    assert cleared["count"] == 1
    assert client.get(f"/api/task/{task_id}/shots").json()["shot"]["old_files"] == []
    assert client.delete(f"/api/task/{task_id}/shots/old").json()["count"] == 0


def test_url_source_without_local_file_shows_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只有来源地址、没真正下载过 → 未下载；下载完成才 ready。"""
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n", [])
    state = main.read_shot_state(task_id)
    state["mode"] = "locate"
    # 旧任务可能残留在 url/ready=True/progress=100，但磁盘没有素材
    state["source"].update(
        kind="url", url="https://example.com/v", ready=True, progress=100
    )
    main.write_shot_state(task_id, state)
    client = TestClient(main.app)
    assert client.get(f"/api/task/{task_id}/shots").json()["shot"]["state"] == "pending"

    state = main.read_shot_state(task_id)
    state["source"].update(downloaded=True, path="shot_readable.mp4")
    (directory / "shot_readable.mp4").write_bytes(b"readable")
    main.write_shot_state(task_id, state)
    assert client.get(f"/api/task/{task_id}/shots").json()["shot"]["state"] == "ready"


def test_quality_switch_reuses_already_downloaded_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """切到之前下过的那一档要直接复用，不能再跑一次下载。"""
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n", [])
    (directory / "shot_readable.m4s").write_bytes(b"readable")
    (directory / "shot_sharp.m4s").write_bytes(b"sharp")
    state = main.read_shot_state(task_id)
    state["mode"] = "locate"
    state["quality"] = "readable"
    state["source"].update(
        kind="url",
        url="https://example.com/v",
        path="shot_readable.m4s",
        ready=True,
        progress=100,
        downloaded=True,
    )
    main.write_shot_state(task_id, state)

    async def boom(*_args, **_kwargs):
        raise AssertionError("切到已下载的档位不应重新下载")

    monkeypatch.setattr(main.video_processor, "download_preview_video", boom)
    client = TestClient(main.app)
    response = client.post(
        f"/api/task/{task_id}/shots/quality", json={"quality": "sharp"}
    )
    assert response.status_code == 200, response.text
    shot = response.json()["shot"]
    assert shot["quality"] == "sharp"
    assert shot["state"] == "ready"
    assert shot["source"]["path"] == "shot_sharp.m4s"


def test_reveal_without_media_conflicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, _directory = _make_task(tmp_path, "# 标题\n", [])
    client = TestClient(main.app)
    response = client.post(f"/api/task/{task_id}/shots/reveal")
    assert response.status_code == 409
    assert "还没下载" in response.json()["detail"]


def test_upload_prompts_when_duration_differs_without_signature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """旧任务没有音频指纹时用时长兜底，差超过 1 秒要弹确认，确认后写入新基线。"""
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n", [])
    state = main.read_shot_state(task_id)
    state["mode"] = "locate"
    state["baseline_duration"] = 30.0
    state["source"].update(kind="file", path="old.mp4", ready=True, duration=30.0)
    (directory / "old.mp4").write_bytes(b"old")
    main.write_shot_state(task_id, state)

    async def no_signature(_path):
        return None

    durations = {"value": 90.0}

    async def fake_duration(_path):
        return durations["value"]

    monkeypatch.setattr(main.video_processor, "timeline_signature", no_signature)
    monkeypatch.setattr(main.video_processor, "media_duration", fake_duration)
    client = TestClient(main.app)

    conflict = client.post(
        f"/api/task/{task_id}/shots/source",
        files={"file": ("other.mp4", b"fake-video", "video/mp4")},
    )
    assert conflict.status_code == 409, conflict.text
    body = conflict.json()
    assert body["code"] == "timeline_mismatch"
    assert body["source"]["duration"] == pytest.approx(90.0)
    # 未确认时不能留下半截文件
    assert not (directory / "shot_local.mp4").exists()

    accepted = client.post(
        f"/api/task/{task_id}/shots/source?confirm=true",
        files={"file": ("other.mp4", b"fake-video", "video/mp4")},
    )
    assert accepted.status_code == 200, accepted.text
    payload = accepted.json()
    assert payload["shot"]["state"] == "ready"
    assert payload["baseline_created"] is False
    assert _stored_shot(directory)[
        "baseline_duration"
    ] == pytest.approx(90.0)

def test_bili_login_state_returns_actionable_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """nav 返回 -101 时必须给出「去重新扫码」的提示，不能静默降级到 480P。"""

    class FakeResponse:
        def __init__(self, payload: dict) -> None:
            self._payload = payload

        def read(self) -> bytes:
            return json.dumps(self._payload).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(request, timeout=0):
        return FakeResponse({"code": -101, "data": {"isLogin": False}})

    monkeypatch.setattr("backend.video_processor.urllib.request.urlopen", fake_urlopen)
    logged_in, warning = VideoProcessor.bili_login_state({"sessdata": "expired"})
    assert logged_in is False
    assert "重新扫码" in warning

    def fake_boom(request, timeout=0):
        raise OSError("network down")

    monkeypatch.setattr("backend.video_processor.urllib.request.urlopen", fake_boom)
    logged_in, warning = VideoProcessor.bili_login_state(None)
    assert logged_in is True and warning == ""


@pytest.mark.asyncio
async def test_download_shot_source_surfaces_login_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """下载器带回的登录态提示要落到任务日志；清晰度不足时面板给分辨率提示。"""
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n", [])
    main.tasks[task_id] = main.new_task()

    class FakeProcessor:
        async def download_preview_video(
            self, url, target_id, cookie=None, quality="readable", notes=None,
            progress=None, should_abort=None,
        ):
            if notes is not None:
                notes.append("登录态失效，请重新扫码")
            return directory / "shot_preview.mp4"

        async def media_duration(self, path):
            return 12.0

        async def timeline_signature(self, path):
            return None

        @staticmethod
        def media_dimensions(path):
            return (810, 480)

        @staticmethod
        def signatures_match(a, b):
            return None

    monkeypatch.setattr(main, "video_processor", FakeProcessor())
    await main._download_shot_source(task_id, "https://www.bilibili.com/video/BV1x", "sharp")
    state = main.read_shot_state(task_id)
    assert "480P" in (state["source"]["warning"] or "")
    assert any("登录态失效" in line for line in main.tasks[task_id]["logs"])


@pytest.mark.asyncio
async def test_download_shot_source_clears_stale_warning_on_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """拿到档位要求的清晰度后，旧的登录态提示必须清掉（用户反馈一直挂着）。"""
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n", [])
    main.tasks[task_id] = main.new_task()
    state = main.read_shot_state(task_id)
    state["source"]["warning"] = "B 站登录态已失效或未导入"
    main.write_shot_state(task_id, state)

    seen_progress: list[tuple[int, int]] = []

    class FakeProcessor:
        async def download_preview_video(
            self, url, target_id, cookie=None, quality="readable", notes=None,
            progress=None, should_abort=None,
        ):
            if progress is not None:
                progress(512, 1024)
                seen_progress.append((512, 1024))
            return directory / "shot_sharp.mp4"

        async def media_duration(self, path):
            return 12.0

        async def timeline_signature(self, path):
            return None

        @staticmethod
        def media_dimensions(path):
            return (1920, 1080)

        @staticmethod
        def signatures_match(a, b):
            return None

    monkeypatch.setattr(main, "video_processor", FakeProcessor())
    await main._download_shot_source(task_id, "https://www.bilibili.com/video/BV1x", "sharp")
    state = main.read_shot_state(task_id)
    assert state["source"]["warning"] is None
    assert state["source"]["progress"] == 100
    assert seen_progress == [(512, 1024)]

def test_insert_shot_then_replace_updates_notes_and_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同一块重复截图 = 替换：旧图从正文、清单和磁盘上一起消失，归档副本同步。"""
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    notes = "# 标题\n\n这一段讲相机参数。\n"
    task_id, directory = _make_task(
        tmp_path,
        notes,
        [{"start": 12.0, "end": 18.0, "text": "这一段讲相机参数"}],
    )
    archived = tmp_path / "workspace" / "notes" / "标题.md"
    archived.parent.mkdir(parents=True)
    archived.write_text(notes, encoding="utf-8")
    (directory / "task.json").write_text(
        json.dumps(
            {"task_id": task_id, "artifacts": {"archived_path": str(archived)}},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (directory / "shot_readable.mp4").write_bytes(b"fake")
    (directory / "frames").mkdir()
    (directory / "frames" / "shot_12s.jpg").write_bytes(b"jpg")
    (directory / "frames" / "shot_13s.jpg").write_bytes(b"jpg")
    calls = {"count": 0}

    async def fake_extract(video_path, task_id_arg, seconds, quality="readable"):
        calls["count"] += 1
        name = "shot_12s.jpg" if calls["count"] == 1 else "shot_13s.jpg"
        return directory / "frames" / name

    monkeypatch.setattr(main.video_processor, "extract_frame_at", fake_extract)
    client = TestClient(main.app)
    first = client.post(f"/api/task/{task_id}/shot", json={"block_index": 1})
    assert first.status_code == 200, first.text
    second = client.post(f"/api/task/{task_id}/shot", json={"block_index": 1})
    assert second.status_code == 200, second.text
    assert second.json()["replaced"] == ["shot_12s.jpg"]

    markdown = (directory / "notes.md").read_text(encoding="utf-8")
    assert "shot_12s.jpg" not in markdown
    assert "![截图](./frames/shot_13s.jpg)" in markdown
    shot = _stored_shot(directory)
    assert [item["file"] for item in shot["images"]] == ["shot_13s.jpg"]
    assert not (directory / "frames" / "shot_12s.jpg").exists()

    # 归档副本同步成最新正文，图片引用改写成相对任务目录
    archived_text = archived.read_text(encoding="utf-8")
    assert "shot_13s.jpg" in archived_text
    assert f"../{task_id}/frames/shot_13s.jpg" in archived_text


def test_blocks_payload_carries_images_and_segment_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    notes = "# 标题\n\n这一段讲相机参数。\n"
    task_id, directory = _make_task(
        tmp_path,
        notes,
        [{"start": 12.0, "end": 18.0, "text": "这一段讲相机参数"}],
    )
    state = main.read_shot_state(task_id)
    state["images"] = [{"block_index": 1, "file": "shot_12s.jpg"}]
    main.write_shot_state(task_id, state)
    client = TestClient(main.app)
    body = client.get(f"/api/task/{task_id}/blocks").json()
    assert body["aligned"] is True
    by_index = {entry["index"]: entry for entry in body["blocks"]}
    assert by_index[1]["segment_start"] == pytest.approx(12.0)
    assert by_index[1]["images"][0]["file"] == "shot_12s.jpg"
    assert by_index[0]["images"] == []


def test_note_route_returns_current_markdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n\n正文\n", [])
    client = TestClient(main.app)
    body = client.get(f"/api/task/{task_id}/note").json()
    assert body["markdown"] == "# 标题\n\n正文\n"

def test_paused_source_reports_paused_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, _ = _make_task(tmp_path, "# 标题\n", [])
    state = main.read_shot_state(task_id)
    state["source"].update(
        kind="url", url="https://example.com/v", downloaded=True, progress=42, paused=True
    )
    public = main._shot_public_state(task_id, state)
    assert public["state"] == "paused"


def test_pause_stops_background_download_and_keeps_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, _ = _make_task(tmp_path, "# 标题\n", [])
    started = asyncio.Event()
    calls: list[str] = []

    async def fake_download(url, tid, cookie=None, should_abort=None, notes=None,
                            quality="preview", progress=None):
        calls.append(quality)
        started.set()
        if progress:
            progress(30, 100)
        while not (should_abort and should_abort()):
            await asyncio.sleep(0.01)
        raise asyncio.CancelledError()

    monkeypatch.setattr(main.video_processor, "download_preview_video", fake_download)

    async def scenario() -> dict:
        await main._start_shot_download(task_id, "https://example.com/v", "readable")
        await asyncio.wait_for(started.wait(), 5)
        await asyncio.sleep(0.05)
        await main.pause_shot_download(task_id)
        return main.read_shot_state(task_id)

    state = asyncio.run(scenario())
    assert calls == ["readable"]
    assert state["source"]["paused"] is True
    assert state["source"]["progress"] == 30


def test_quality_switch_cancels_previous_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, _ = _make_task(tmp_path, "# 标题\n", [])
    started = asyncio.Event()
    calls: list[str] = []

    async def fake_download(url, tid, cookie=None, should_abort=None, notes=None,
                            quality="preview", progress=None):
        calls.append(quality)
        started.set()
        while not (should_abort and should_abort()):
            await asyncio.sleep(0.01)
        raise asyncio.CancelledError()

    monkeypatch.setattr(main.video_processor, "download_preview_video", fake_download)

    async def scenario() -> dict:
        await main._start_shot_download(task_id, "https://example.com/v", "readable")
        await asyncio.wait_for(started.wait(), 5)
        state = main.read_shot_state(task_id)
        state["source"].update(kind="url", url="https://example.com/v", downloaded=True)
        state["quality"] = "readable"
        main.write_shot_state(task_id, state)
        payload = {"quality": "sharp"}
        import backend.main as m
        await m.set_shot_quality(task_id, m.ShotQualityRequest(**payload))
        await asyncio.sleep(0.05)
        state = main.read_shot_state(task_id)
        return state

    state = asyncio.run(scenario())
    assert calls[0] == "readable"
    assert "sharp" in calls
    assert state["quality"] == "sharp"
    assert state["source"].get("paused") is not True


def test_shot_state_lives_outside_task_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """截图状态必须独立落盘。

    task.json 被 persist_task_runtime 高频读改写、又被 write_task_manifest 全量重写，
    截图面板再往里写第三份就会互相覆盖：写清单时抹掉进度、写进度时抹掉清单。
    """
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n\n第一段。\n", [])
    state = main.read_shot_state(task_id)
    state["mode"] = "locate"
    main.write_shot_state(task_id, state)

    stored = json.loads((directory / "task.json").read_text(encoding="utf-8"))
    assert "shot" not in stored, "截图状态不该再写进 task.json"
    assert (directory / "shot_state.json").is_file()
    assert main.read_shot_state(task_id)["mode"] == "locate"

    # 全量重写清单（重新提交任务时会发生）不能把截图状态一起抹掉
    main.write_task_manifest(
        task_id,
        main.SummarizeRequest(
            video_url="https://www.bilibili.com/video/BV1UE4111777",
            llm_config=main.LLMConfig(),
        ),
        None,
        "web",
    )
    assert main.read_shot_state(task_id)["mode"] == "locate"


def test_legacy_shot_state_in_task_json_is_still_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1.5.0 测试包把 shot 塞在 task.json 里：老任务打开时不能显示成「未启用」。"""
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n", [])
    path = directory / "task.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["shot"] = {"mode": "interval", "quality": "sharp", "interval": 45}
    path.write_text(json.dumps(payload), encoding="utf-8")

    state = main.read_shot_state(task_id)
    assert state["mode"] == "interval"
    assert state["quality"] == "sharp"
    assert state["interval"] == 45


def test_replace_image_row_keeps_the_line_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """图片行替换必须原地改 src。

    「删一行再插一行」会让后面的块整体前移，图就落到上一块去了——替换前面那张
    图时最容易撞上。这里直接断言整篇 Markdown 逐字不变、只有 src 换了。
    """
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    notes = (
        "# 标题\n\n第一段。\n\n![a](./frames/shot_5s.jpg)\n\n"
        "第二段。\n\n![b](./frames/shot_9s.jpg)\n"
    )
    task_id, directory = _make_task(tmp_path, notes, [{"start": 5.0, "end": 9.0, "text": "第一段"}])
    (directory / "shot_readable.mp4").write_bytes(b"fake")
    (directory / "frames").mkdir()
    (directory / "frames" / "shot_5s.jpg").write_bytes(b"a")
    (directory / "frames" / "shot_9s.jpg").write_bytes(b"b")
    state = main.read_shot_state(task_id)
    state["source"].update(kind="file", path="shot_readable.mp4", ready=True)
    state["images"] = [
        {"block_index": 2, "file": "shot_5s.jpg", "seconds": 5.0},
        {"block_index": 4, "file": "shot_9s.jpg", "seconds": 9.0},
    ]
    main.write_shot_state(task_id, state)

    async def fake_extract(video_path, task_id_arg, seconds, quality="readable"):
        name = f"shot_{int(seconds)}s.jpg"
        (directory / "frames" / name).write_bytes(b"new")
        return directory / "frames" / name

    monkeypatch.setattr(main.video_processor, "extract_frame_at", fake_extract)
    response = TestClient(main.app).post(
        f"/api/task/{task_id}/shot",
        json={"block_index": 2, "base_seconds": 6.0, "replace_file": "shot_5s.jpg"},
    )
    assert response.status_code == 200, response.text
    markdown = (directory / "notes.md").read_text(encoding="utf-8")
    assert markdown == (
        "# 标题\n\n第一段。\n\n![a](./frames/shot_6s.jpg)\n\n"
        "第二段。\n\n![b](./frames/shot_9s.jpg)\n"
    )
    # 第二张图仍然属于第 4 块，没有被挤到上一块
    stored = _stored_shot(directory)
    assert {item["file"]: item["block_index"] for item in stored["images"]} == {
        "shot_6s.jpg": 2,
        "shot_9s.jpg": 4,
    }


def test_shot_panel_404s_for_unknown_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """任务不存在要报 404：报 200 会让 task_id 打错时显示成「未启用」。"""
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    response = TestClient(main.app).get("/api/task/not-a-task/shots")
    assert response.status_code == 404


def test_shot_panel_404s_for_unknown_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """任务不存在要报 404：报 200 会让 task_id 打错时显示成「未启用」。"""
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    response = TestClient(main.app).get("/api/task/not-a-task/shots")
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_shot_download_uses_saved_bilibili_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """素材源下载必须带上 B 站凭据。

    不带就是匿名下载：B 站只下发 480P，还会误报「登录态已失效」——用户明明刚用
    AI 字幕跑通，日志里却出现这条提示，就是这个原因（cookie 没传进下载链路）。
    """
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n", [])
    main.tasks[task_id] = main.new_task()
    saved = {"sessdata": "S", "bili_jct": "J", "buvid3": "B"}
    monkeypatch.setattr(main.config_store, "load_bili_credentials", lambda: saved)

    seen: dict[str, object] = {}

    class FakeProcessor:
        async def download_preview_video(self, url, target_id, cookie=None, **kwargs):
            seen["cookie"] = cookie
            return directory / "shot_readable.mp4"

        async def media_duration(self, path):
            return 12.0

        async def timeline_signature(self, path):
            return None

        @staticmethod
        def media_dimensions(path):
            return (1280, 720)

        @staticmethod
        def signatures_match(a, b):
            return None

    monkeypatch.setattr(main, "video_processor", FakeProcessor())
    await main._download_shot_source(task_id, "https://www.bilibili.com/video/BV1x", "readable")
    assert seen["cookie"] == saved


@pytest.mark.asyncio
async def test_shot_download_prefers_the_cookie_passed_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """本次请求自带的凭据优先于本机保存的那份（页面上现填的还没落盘）。"""
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    task_id, directory = _make_task(tmp_path, "# 标题\n", [])
    main.tasks[task_id] = main.new_task()
    monkeypatch.setattr(
        main.config_store, "load_bili_credentials", lambda: {"sessdata": "saved"}
    )
    seen: dict[str, object] = {}

    class FakeProcessor:
        async def download_preview_video(self, url, target_id, cookie=None, **kwargs):
            seen["cookie"] = cookie
            return directory / "shot_readable.mp4"

        async def media_duration(self, path):
            return 12.0

        async def timeline_signature(self, path):
            return None

        @staticmethod
        def media_dimensions(path):
            return (1280, 720)

        @staticmethod
        def signatures_match(a, b):
            return None

    monkeypatch.setattr(main, "video_processor", FakeProcessor())
    await main._download_shot_source(
        task_id, "https://www.bilibili.com/video/BV1x", "readable", {"sessdata": "typed"}
    )
    assert seen["cookie"] == {"sessdata": "typed"}


def test_blocks_use_note_timestamps_before_fuzzy_alignment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """笔记里自带的 [MM:SS] 才是权威起点，模糊对齐只在没有时间戳时兜底。

    用户口径：「起始时间段和小标题的起始是对应的」，之前全篇都显示未对齐。
    """
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    notes = (
        "# 标题\n\n"
        "## 第一节 [00:10-00:40]\n\n"
        "这一节的第一段。[00:12] 细节。\n\n"
        "## 第二节 [00:50-01:00]\n\n"
        "第二节正文。\n"
    )
    task_id, _directory = _make_task(
        tmp_path, notes, [{"start": 99.0, "end": 100.0, "text": "完全无关的字幕"}]
    )
    body = TestClient(main.app).get(f"/api/task/{task_id}/blocks").json()
    by_index = {entry["index"]: entry for entry in body["blocks"]}
    assert by_index[1]["segment_start"] == pytest.approx(10.0)
    assert by_index[1]["time_source"] == "note"
    assert by_index[2]["segment_start"] == pytest.approx(12.0)
    assert by_index[4]["segment_start"] == pytest.approx(50.0)
