"""Tests for v4.1 Visual Consistency Breakthrough:
1. ImageGenerator reference-image I2I protocol & image cost tracking (SiliconFlow / DashScope / Together / Diffusers).
2. Character portrait generation service (d1-2B QC retry loop, offline Pillow card fallback, asset_bible binding) & REST endpoint.
3. Storyboard reference-image resolution, security checks, regenerate_shot_image, and auto_produce_chapter_storyboard I2I wiring.
"""

from __future__ import annotations

import base64
import io
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from src.api import helpers as api_helpers
from src.api.asset_bible_routes import router as asset_bible_router
from src.imagegen.dashscope_backend import DashScopeBackend
from src.imagegen.diffusers_backend import DiffusersBackend
from src.imagegen.image_generator import (
    ImageGenerator,
    encode_reference_image_data_uri,
)
from src.imagegen.siliconflow_backend import SiliconFlowBackend
from src.imagegen.together_backend import TogetherBackend
from src.novel.services.asset_bible import (
    load_or_init_asset_bible,
    save_asset_bible,
)
from src.novel.services.character_portrait import generate_character_portrait
from src.utils import usage_tracker as ut
from src.video.novel_to_storyboard import (
    generate_chapter_storyboard,
    load_storyboard,
    regenerate_shot_image,
    resolve_shot_reference_image,
    save_storyboard,
)
from src.video.storyboard_auto_producer import auto_produce_chapter_storyboard


# ---------------------------------------------------------------------------
# Fixtures & Helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def isolated_usage_db(tmp_path: Path):
    """Isolate UsageTracker SQLite DB per test."""
    db_file = tmp_path / "usage_v41.db"
    ut.set_usage_db_path(db_file)
    yield db_file
    ut.set_usage_db_path(None)


def _png_bytes(size: tuple[int, int] = (64, 96), color: tuple[int, int, int] = (50, 100, 170)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=color).save(buf, format="PNG")
    return buf.getvalue()


def _make_png_file(
    path: Path,
    size: tuple[int, int] = (128, 192),
    color: tuple[int, int, int] = (60, 120, 190),
    mode: str = "RGB",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fill = (*color, 255) if mode == "RGBA" else color
    Image.new(mode, size, color=fill).save(path, format="PNG")
    return path


def _make_mock_httpx_resp(
    *,
    status_code: int = 200,
    json_data: dict[str, Any] | None = None,
    content: bytes = b"",
) -> MagicMock:
    import httpx

    resp = MagicMock()
    resp.status_code = status_code
    resp.content = content
    resp.request = MagicMock()
    if json_data is not None:
        resp.json.return_value = json_data
    if status_code >= 400:
        resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            f"HTTP {status_code}",
            request=resp.request,
            response=resp,
        )
    else:
        resp.raise_for_status.return_value = None
    return resp


def _create_sample_novel(workspace: Path, novel_id: str = "novel_v41_01") -> Path:
    novel_dir = workspace / "novels" / novel_id
    (novel_dir / "chapters").mkdir(parents=True, exist_ok=True)

    novel_data: dict[str, Any] = {
        "novel_id": novel_id,
        "title": "霜剑定妆志",
        "genre": "仙侠",
        "characters": [
            {
                "name": "沈砚",
                "gender": "男",
                "age": 24,
                "role": "主角",
                "occupation": "落魄剑修",
                "appearance": {
                    "hair": "墨黑高束长发",
                    "eyes": "寒星冷眸",
                    "clothing_style": "青灰窄袖道袍",
                    "weapon": "缺口青霜古剑",
                },
            },
            {
                "name": "林青鸾",
                "gender": "女",
                "age": 20,
                "role": "女主",
                "occupation": "丹宗弟子",
                "appearance": {
                    "hair": "青丝垂肩配玉簪",
                    "clothing_style": "月白流云广袖裙",
                },
            },
        ],
        "outline": {
            "chapters": [{"chapter_number": 1, "title": "寒山初雪"}]
        },
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    ch_text = "\n\n".join(
        [
            "暮雪覆盖寒山古道，青石阶上寒雾弥漫，远山剑影若隐若现。",
            "沈砚立在石阶尽头，玄青长袍被风雪吹起，指尖轻抚背后缺口古剑。",
            "林青鸾提着暖黄灯笼走来，月白裙裾轻拂落雪，低声问道：“你今夜真要独闯剑冢？”",
            "地底剑气骤然炸裂，沈砚反手拔剑挥斩，漫天冰霜在火光中化作璀璨星雨！",
        ]
    )
    (novel_dir / "chapters" / "chapter_001.txt").write_text(ch_text, encoding="utf-8")
    (novel_dir / "chapters" / "chapter_001.json").write_text(
        json.dumps(
            {"chapter_number": 1, "title": "寒山初雪", "full_text": ch_text},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return novel_dir


class _SequencedDecisionGate:
    """Fake d1-2B vision gate returning scripted QC responses per call."""

    def __init__(self, responses: list[dict[str, dict[str, Any]]]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def evaluate(
        self,
        state: Any,
        questions: dict[str, dict[str, Any]],
        *,
        media: Any = None,
    ) -> tuple[dict[str, dict[str, Any]], float]:
        idx = min(len(self.calls), len(self.responses) - 1)
        self.calls.append({"state": state, "questions": questions, "media": media})
        return dict(self.responses[idx]), 48.0


# ---------------------------------------------------------------------------
# 1. ImageGenerator Reference I2I Protocol & Cost Tracking Tests
# ---------------------------------------------------------------------------


def test_encode_reference_image_data_uri_and_base_fallback(tmp_path: Path):
    big_rgba = _make_png_file(tmp_path / "big_ref.png", size=(1600, 1200), mode="RGBA")
    uri = encode_reference_image_data_uri(big_rgba, max_side=512)
    assert uri.startswith("data:image/png;base64,")

    raw_bytes = base64.b64decode(uri.split(",", 1)[1])
    with Image.open(io.BytesIO(raw_bytes)) as decoded:
        assert decoded.mode == "RGB"
        assert max(decoded.width, decoded.height) == 512

    class _SimpleT2IGen(ImageGenerator):
        def __init__(self) -> None:
            self.seen: list[str] = []

        def generate(self, prompt: str) -> Image.Image:
            self.seen.append(prompt)
            return Image.new("RGB", (32, 32), (10, 20, 30))

    gen = _SimpleT2IGen()
    img, used_ref = gen.generate_with_reference("test prompt", reference_image=big_rgba)
    assert isinstance(img, Image.Image)
    assert used_ref is False
    assert gen.seen == ["test prompt"]


def test_siliconflow_generate_with_reference_success_and_400_fallback(tmp_path: Path):
    ref_file = _make_png_file(tmp_path / "ref_sf.png", size=(300, 400))
    img_payload = _png_bytes((64, 96), (90, 130, 200))

    backend = SiliconFlowBackend(
        {
            "api_key": "sf-test-key",
            "model": "black-forest-labs/FLUX.1-schnell",
            "i2i_model": "Kwai-Kolors/Kolors",
        }
    )
    mock_client = MagicMock()
    backend._client = mock_client

    # Case 1: I2I succeeds
    mock_client.post.return_value = _make_mock_httpx_resp(
        status_code=200,
        json_data={"images": [{"url": "https://cdn.example/i2i_out.png"}]},
    )
    mock_client.get.return_value = _make_mock_httpx_resp(
        status_code=200,
        content=img_payload,
    )

    with ut.usage_context(project_id="proj_sf"):
        img, used_ref = backend.generate_with_reference("国风剑客立绘", reference_image=ref_file)

    assert isinstance(img, Image.Image)
    assert used_ref is True
    sent_json = mock_client.post.call_args.kwargs["json"]
    assert sent_json["model"] == "Kwai-Kolors/Kolors"
    assert sent_json["batch_size"] == 1
    assert sent_json["image"].startswith("data:image/png;base64,")

    # Case 2: I2I rejected with HTTP 400 -> cleanly falls back to T2I
    mock_client.post.reset_mock()
    mock_client.post.side_effect = [
        _make_mock_httpx_resp(status_code=400, json_data={"error": "image not supported"}),
        _make_mock_httpx_resp(
            status_code=200,
            json_data={"images": [{"url": "https://cdn.example/t2i_fallback.png"}]},
        ),
    ]
    mock_client.get.return_value = _make_mock_httpx_resp(status_code=200, content=img_payload)

    with ut.usage_context(project_id="proj_sf"):
        img_fb, used_ref_fb = backend.generate_with_reference("雪山古道", reference_image=ref_file)

    assert isinstance(img_fb, Image.Image)
    assert used_ref_fb is False
    assert mock_client.post.call_count == 2
    fallback_json = mock_client.post.call_args_list[1].kwargs["json"]
    assert "image" not in fallback_json
    assert fallback_json["model"] == "black-forest-labs/FLUX.1-schnell"

    # Verify UsageTracker recorded both imagegen_i2i and imagegen_t2i
    summary = ut.get_analytics_summary(days=7, project_id="proj_sf")
    assert summary["totals"]["image_calls"] == 2
    stages = {e["stage"] for e in summary["recent_events"]}
    assert stages == {"imagegen_i2i", "imagegen_t2i"}
    assert all(e["category"] == "image" and e["provider"] == "siliconflow" for e in summary["recent_events"])


def test_dashscope_generate_with_reference_success_and_400_fallback(tmp_path: Path):
    ref_file = _make_png_file(tmp_path / "ref_ds.png", size=(300, 400))
    img_payload = _png_bytes((64, 96), (160, 80, 120))

    backend = DashScopeBackend(
        {
            "api_key": "ds-test-key",
            "model": "wan2.6-t2i",
            "i2i_model": "wan2.6-image",
        }
    )
    mock_client = MagicMock()
    backend._client = mock_client

    ok_json = {
        "output": {
            "choices": [
                {"message": {"content": [{"image": "https://dash.example/out.png"}]}}
            ]
        }
    }
    mock_client.post.return_value = _make_mock_httpx_resp(status_code=200, json_data=ok_json)
    mock_client.get.return_value = _make_mock_httpx_resp(status_code=200, content=img_payload)

    with ut.usage_context(project_id="proj_ds"):
        img, used_ref = backend.generate_with_reference("仙侠少年", reference_image=ref_file)

    assert isinstance(img, Image.Image)
    assert used_ref is True
    sent_json = mock_client.post.call_args.kwargs["json"]
    assert sent_json["model"] == "wan2.6-image"
    content_items = sent_json["input"]["messages"][0]["content"]
    assert len(content_items) == 2
    assert content_items[0]["image"].startswith("data:image/png;base64,")
    assert content_items[1]["text"] == "仙侠少年"

    # HTTP 400 on I2I -> fallback to T2I
    mock_client.post.reset_mock()
    mock_client.post.side_effect = [
        _make_mock_httpx_resp(status_code=400, json_data={"message": "invalid multimodal input"}),
        _make_mock_httpx_resp(status_code=200, json_data=ok_json),
    ]
    with ut.usage_context(project_id="proj_ds"):
        img_fb, used_ref_fb = backend.generate_with_reference("仙侠少年回退", reference_image=ref_file)

    assert isinstance(img_fb, Image.Image)
    assert used_ref_fb is False
    assert mock_client.post.call_count == 2
    fb_content = mock_client.post.call_args_list[1].kwargs["json"]["input"]["messages"][0]["content"]
    assert fb_content == [{"text": "仙侠少年回退"}]

    summary = ut.get_analytics_summary(days=7, project_id="proj_ds")
    assert summary["totals"]["image_calls"] == 2
    assert summary["totals"]["total_cost_usd"] == pytest.approx(0.04, abs=1e-6)
    stages = {e["stage"] for e in summary["recent_events"]}
    assert stages == {"imagegen_i2i", "imagegen_t2i"}


def test_together_and_diffusers_record_image_usage(monkeypatch: pytest.MonkeyPatch):
    # TogetherBackend
    img_b64 = base64.b64encode(_png_bytes((32, 32))).decode("ascii")
    tg = TogetherBackend({"api_key": "tg-key"})
    mock_client = MagicMock()
    mock_client.post.return_value = _make_mock_httpx_resp(
        status_code=200,
        json_data={"data": [{"b64_json": img_b64}]},
    )
    tg._client = mock_client

    with ut.usage_context(project_id="proj_media"):
        tg_img = tg.generate("cyberpunk alley")
    assert isinstance(tg_img, Image.Image)

    # DiffusersBackend with stubbed torch & _pipe
    class _NoGrad:
        def __enter__(self):
            return None

        def __exit__(self, *exc):
            return False

    fake_torch = ModuleType("torch")
    fake_torch.no_grad = lambda: _NoGrad()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "torch", fake_torch)

    df = DiffusersBackend({"device": "cpu", "model": "local/sd-test", "width": 64, "height": 64})
    df._pipe = MagicMock(return_value=SimpleNamespace(images=[Image.new("RGB", (64, 64), (10, 20, 30))]))
    with ut.usage_context(project_id="proj_media"):
        df_img = df.generate("mountain mist")
    assert isinstance(df_img, Image.Image)

    summary = ut.get_analytics_summary(days=7, project_id="proj_media")
    assert summary["totals"]["image_calls"] == 2
    assert summary["totals"]["total_cost_usd"] == pytest.approx(0.005, abs=1e-6)
    providers = {e["provider"] for e in summary["recent_events"]}
    assert providers == {"together", "diffusers"}


# ---------------------------------------------------------------------------
# 2. Character Portrait Generation Service & REST API Tests
# ---------------------------------------------------------------------------


def test_generate_character_portrait_qc_retry_and_asset_bible_binding(tmp_path: Path):
    ws = tmp_path / "workspace"
    novel_dir = _create_sample_novel(ws)

    prompts_seen: list[str] = []

    def _fake_gen(prompt: str, out_path: Path) -> Path:
        prompts_seen.append(prompt)
        color = (180, 40, 40) if len(prompts_seen) == 1 else (40, 160, 120)
        return _make_png_file(out_path, size=(256, 384), color=color)

    gate = _SequencedDecisionGate(
        [
            # Attempt 1: fail QC
            {
                "matches_prompt": {"noul": 0.30},
                "no_anatomy_defect": {"noul": 0.40},
                "no_garbled_text": {"noul": 0.85},
                "visual_appeal": {
                    "score": 1,
                    "probabilities": {"0": 0.2, "1": 0.6, "2": 0.15, "3": 0.05},
                },
            },
            # Attempt 2: pass QC
            {
                "matches_prompt": {"noul": 0.94},
                "no_anatomy_defect": {"noul": 0.92},
                "no_garbled_text": {"noul": 0.96},
                "visual_appeal": {
                    "score": 3,
                    "probabilities": {"0": 0.01, "1": 0.04, "2": 0.20, "3": 0.75},
                },
            },
        ]
    )

    res = generate_character_portrait(
        novel_dir,
        "沈砚",
        style="新中式电影感",
        appearance_prompt="剑眉星目，玄青窄袖道袍，左眉浅疤",
        max_qc_retries=2,
        generate_image_fn=_fake_gen,
        decision_gate=gate,
    )

    assert res["status"] == "ok"
    assert res["character_name"] == "沈砚"
    assert res["generation_mode"] == "imagegen"
    assert res["attempts"] == 2
    assert res["qc_passed"] is True
    assert res["qc_score"] is not None and res["qc_score"] >= 7.0
    assert res["rel_path"].startswith("assets/portrait_")
    assert res["rel_path"].endswith(".png")
    assert len(prompts_seen) == 2
    assert "修正要求：" in prompts_seen[1]
    assert "剑眉星目" in res["prompt_used"]

    saved_file = novel_dir / res["rel_path"]
    assert saved_file.is_file()
    with Image.open(saved_file) as im:
        assert im.size == (256, 384)
        # Should keep attempt 2 (greenish) rather than attempt 1 (reddish)
        assert im.getpixel((10, 10)) == (40, 160, 120)

    bible = load_or_init_asset_bible(novel_dir, persist_if_new=False)
    char = next(c for c in bible.characters if c.name == "沈砚")
    assert char.reference_image == res["rel_path"]
    assert char.locked is True
    assert char.appearance_prompt == "剑眉星目，玄青窄袖道袍，左眉浅疤"


def test_generate_character_portrait_offline_card_and_rest_endpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    for env_name in ("SILICONFLOW_API_KEY", "DASHSCOPE_API_KEY", "TOGETHER_API_KEY"):
        monkeypatch.delenv(env_name, raising=False)

    ws = tmp_path / "workspace"
    novel_dir = _create_sample_novel(ws, novel_id="novel_portrait_api")

    # Ensure config_manager does not pick up any local machine key
    with patch("src.config_manager.load_config", return_value={"imagegen": {"backend": "siliconflow"}}):
        # 1. Offline card mode works cleanly
        res = generate_character_portrait(
            novel_dir,
            "林青鸾",
            use_decision_gate=False,
            allow_offline_card=True,
        )
        assert res["generation_mode"] == "offline_card"
        assert res["attempts"] == 1
        card_path = novel_dir / res["rel_path"]
        assert card_path.is_file()
        with Image.open(card_path) as card_img:
            assert card_img.size == (768, 1024)
            assert card_img.mode == "RGB"

        # 2. allow_offline_card=False raises RuntimeError when no backend available
        with pytest.raises(RuntimeError):
            generate_character_portrait(
                novel_dir,
                "林青鸾",
                use_decision_gate=False,
                allow_offline_card=False,
            )

        # 3. REST endpoint happy path + 404 on missing character
        orig_ws = api_helpers.get_workspace()
        api_helpers.set_workspace(str(ws))
        app = FastAPI()
        app.include_router(asset_bible_router)
        client = TestClient(app)
        try:
            r_ok = client.post(
                "/api/novels/novel_portrait_api/asset-bible/characters/沈砚/generate-portrait",
                json={"use_decision_gate": False, "allow_offline_card": True},
            )
            assert r_ok.status_code == 200
            body = r_ok.json()
            assert body["status"] == "ok"
            assert body["character_name"] == "沈砚"
            assert body["generation_mode"] == "offline_card"
            assert body["rel_path"].startswith("assets/portrait_")
            assert "asset_bible" in body and "stills" in body and "stats" in body

            # Media endpoint streams generated portrait PNG
            r_media = client.get(body["url"])
            assert r_media.status_code == 200
            assert r_media.headers["content-type"] == "image/png"

            # Missing character -> HTTP 404
            r_404 = client.post(
                "/api/novels/novel_portrait_api/asset-bible/characters/不存在的角色/generate-portrait",
                json={"use_decision_gate": False},
            )
            assert r_404.status_code == 404
        finally:
            api_helpers.set_workspace(orig_ws)


# ---------------------------------------------------------------------------
# 3. Storyboard Reference-Image Injection & Security Tests
# ---------------------------------------------------------------------------


def test_storyboard_reference_image_resolution_regen_and_auto_produce(tmp_path: Path):
    ws = tmp_path / "workspace"
    novel_dir = _create_sample_novel(ws, novel_id="novel_ref_sb")

    # Lock a real portrait for 沈砚 in asset_bible.json
    portrait_path = _make_png_file(
        novel_dir / "assets" / "portrait_shenyan_1234abcd.png",
        size=(256, 384),
        color=(80, 110, 180),
    )
    bible = load_or_init_asset_bible(novel_dir, persist_if_new=False)
    for ch in bible.characters:
        if ch.name == "沈砚":
            ch.reference_image = "assets/portrait_shenyan_1234abcd.png"
            ch.locked = True
    save_asset_bible(novel_dir, bible)

    # Generate storyboard (inherits character_anchors & reference_image)
    sb = generate_chapter_storyboard(novel_dir, 1, target_shots=4, decision_gate=None)
    shenyan_shot = next(s for s in sb.shots if "沈砚" in s.characters_in_shot)

    # 1. resolve_shot_reference_image resolves valid locked portrait
    ref_abs, ref_rel, ref_char = resolve_shot_reference_image(sb, shenyan_shot, novel_dir)
    assert ref_abs == portrait_path.resolve()
    assert ref_rel == "assets/portrait_shenyan_1234abcd.png"
    assert ref_char == "沈砚"

    # 2. Traversal / missing reference paths are safely ignored
    sb_bad = sb.model_copy(deep=True)
    for anc in sb_bad.character_anchors:
        if anc.name == "沈砚":
            anc.reference_image = "../../etc/passwd.png"
    # Also remove asset_bible.json fallback temporarily to verify traversal alone is rejected
    bible_file = novel_dir / "asset_bible.json"
    bible_backup = bible_file.read_text(encoding="utf-8")
    bible_file.write_text(
        json.dumps(
            {
                **json.loads(bible_backup),
                "characters": [
                    {
                        "name": "沈砚",
                        "reference_image": "assets/does_not_exist.png",
                        "locked": True,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert resolve_shot_reference_image(sb_bad, shenyan_shot, novel_dir) == (None, None, None)
    # Restore valid asset_bible.json
    bible_file.write_text(bible_backup, encoding="utf-8")

    # 3. regenerate_shot_image invokes generate_with_reference with exact path
    class _RecordingRefImageGen(ImageGenerator):
        def __init__(self) -> None:
            self.ref_calls: list[tuple[str, Path | str | None]] = []
            self.t2i_calls: list[str] = []

        def generate(self, prompt: str) -> Image.Image:
            self.t2i_calls.append(prompt)
            return Image.new("RGB", (64, 96), (30, 40, 50))

        def generate_with_reference(
            self,
            prompt: str,
            reference_image: Path | str | None = None,
            *,
            reference_strength: float = 0.65,
        ) -> tuple[Image.Image, bool]:
            self.ref_calls.append((prompt, reference_image))
            return Image.new("RGB", (64, 96), (70, 130, 210)), True

    fake_gen = _RecordingRefImageGen()
    updated_shot = regenerate_shot_image(
        novel_dir,
        1,
        shenyan_shot.shot_id,
        image_gen=fake_gen,
        run_d1_qc=False,
    )
    assert len(fake_gen.ref_calls) == 1
    assert fake_gen.ref_calls[0][1] == portrait_path.resolve()
    assert updated_shot.used_reference_image == "assets/portrait_shenyan_1234abcd.png"
    assert updated_shot.reference_character == "沈砚"

    reloaded = load_storyboard(novel_dir, 1)
    assert reloaded is not None
    persisted_shot = next(s for s in reloaded.shots if s.shot_id == shenyan_shot.shot_id)
    assert persisted_shot.used_reference_image == "assets/portrait_shenyan_1234abcd.png"
    assert persisted_shot.reference_character == "沈砚"

    # 4. auto_produce_chapter_storyboard passes reference_image and counts reference_guided_shots
    auto_gen = _RecordingRefImageGen()
    with (
        patch(
            "src.video.storyboard_auto_producer._create_default_image_generator",
            return_value=auto_gen,
        ),
        patch(
            "src.video.storyboard_auto_producer.render_storyboard_to_video",
            return_value={
                "video_path": str(novel_dir / "storyboards" / "chapter_001_drama.mp4"),
                "srt_path": str(novel_dir / "storyboards" / "chapter_001_drama.srt"),
                "duration_sec": 12.0,
                "size_bytes": 1024,
            },
        ),
    ):
        summary = auto_produce_chapter_storyboard(
            novel_dir,
            1,
            force_regenerate_images=True,
            use_decision_gate=False,
            use_audio_drama=False,
            sync_to_asset_bible=False,
        )

    assert summary["status"] == "ok"
    assert summary["reference_guided_shots"] >= 1
    assert len(auto_gen.ref_calls) == summary["reference_guided_shots"]
    assert all(ref_p == portrait_path.resolve() for _, ref_p in auto_gen.ref_calls)

    final_sb = load_storyboard(novel_dir, 1)
    assert final_sb is not None
    ref_shots = [s for s in final_sb.shots if s.used_reference_image is not None]
    assert len(ref_shots) == summary["reference_guided_shots"]
    assert all(
        s.used_reference_image == "assets/portrait_shenyan_1234abcd.png"
        and s.reference_character == "沈砚"
        for s in ref_shots
    )
